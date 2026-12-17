"""Developer-friendly cross-agent portable AEKB installer, status, doctor, update, and uninstall (W6)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from aekb.adapters.agents import (
    ADAPTER_SPECS,
    build_aekb_mcp_entry,
    expand_agent_selection,
    merge_codex_toml,
    merge_json_mcp_config,
    remove_codex_toml_entry,
    remove_json_mcp_entry,
    resolve_python_command,
)
from aekb.config import AEKBSettings
from aekb.packs.manager import KnowledgePackManager
from aekb.retrieval.index_config import resolve_active_index_config
from aekb.runtime.home import RuntimeHomeManager
from aekb.services.platform import AEKBPlatformService
from aekb.skills.validator import validate_portable_skills_directory
from aekb.workspace.installer import _io_path

INSTALL_MANIFEST_NAME = ".aekb-install.json"


def _logical_path(path: Path) -> Path:
    """Return canonical logical path without Windows extended-path prefix."""
    raw = str(Path(path).expanduser())
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return Path(os.path.abspath(raw))


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with _io_path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_reparse_or_symlink(path: Path) -> bool:
    io_p = _io_path(path)
    if io_p.is_symlink():
        return True
    if hasattr(io_p, "is_junction") and io_p.is_junction():
        return True
    try:
        st = os.lstat(io_p)
        reparse_flag = getattr(st, "st_file_attributes", 0) & 0x0400  # FILE_ATTRIBUTE_REPARSE_POINT
        return bool(reparse_flag)
    except OSError:
        return False


class PortableAEKBInstaller:
    """Project-local installer connecting portable AEKB Skills, MCP, CLI, and Knowledge Packs."""

    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        self.settings = settings or AEKBSettings()

    def _assert_safe_target(self, target_dir: Path) -> Path:
        raw_parts = target_dir.parts
        if ".." in raw_parts:
            raise PermissionError(f"Path traversal ('..') rejected in target directory: {target_dir}")
        for candidate in (target_dir, *target_dir.parents):
            if _io_path(candidate).exists() and _is_reparse_or_symlink(candidate):
                # Allow Windows Temp/AppData default OS paths only if outside target leaf; block target leaf symlink/junction
                if candidate == target_dir:
                    raise PermissionError(f"Refusing symlink or junction target directory: {target_dir}")
        resolved = _logical_path(target_dir)
        home_dir = Path.home().resolve()
        for forbidden_home in (home_dir / ".gemini", home_dir / ".claude", home_dir / ".codex"):
            forbidden = _logical_path(forbidden_home)
            try:
                resolved.relative_to(forbidden)
            except ValueError:
                continue
            raise PermissionError(f"Refusing to mutate global agent directory: {resolved}")
        if resolved == _logical_path(self.settings.root_dir):
            raise PermissionError("Refusing to run portable project installer against AEKB's own canonical root.")
        return resolved

    def install(
        self,
        target_dir: Path,
        *,
        agent: str = "antigravity",
        pack: Optional[str] = None,
        with_maintainer: bool = False,
        surface: str = "public",
        dry_run: bool = False,
        link_runtime_home: bool = False,
        profile: str = "Standard",
        user_overrides: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        target = self._assert_safe_target(target_dir)
        agents = expand_agent_selection(agent)
        skill_names = ["aekb-engineering"]
        # Maintainer capabilities are unified into aekb-engineering; with_maintainer kept as a deprecated CLI option.
        _ = with_maintainer

        planned_skills_dirs: list[str] = []
        planned_configs: list[str] = []
        seen_skills_dirs: set[str] = set()
        for ag in agents:
            spec = ADAPTER_SPECS[ag]
            srel = spec.skills_rel_dir
            if srel not in seen_skills_dirs:
                seen_skills_dirs.add(srel)
                for sn in skill_names:
                    planned_skills_dirs.append(f"{srel}/{sn}")
            if spec.mcp_config_rel_path and spec.mcp_config_rel_path not in planned_configs:
                planned_configs.append(spec.mcp_config_rel_path)

        pack_info: Optional[dict[str, Any]] = None
        if pack:
            pack_mgr = KnowledgePackManager(self.settings)
            pack_id = f"aekb-{pack}-v1" if not pack.startswith("aekb-") else pack
            pack_info = pack_mgr.verify_pack(pack_id)

        preview = {
            "target_root": str(target),
            "agents": agents,
            "skills": skill_names,
            "skill_paths": planned_skills_dirs,
            "mcp_configs": planned_configs,
            "surface": surface,
            "pack_check": pack_info,
            "dry_run": dry_run,
        }
        if dry_run:
            return preview

        io_target = _io_path(target)
        io_target.mkdir(parents=True, exist_ok=True)
        copied_skill_dirs: list[str] = []
        updated_configs: list[dict[str, str]] = []
        managed_file_hashes: dict[str, str] = {}
        mcp_entry = build_aekb_mcp_entry(self.settings, surface=surface)

        for sdir_rel in planned_skills_dirs:
            skill_name = Path(sdir_rel).name
            src_skill = _io_path(self.settings.skills_dir / skill_name)
            if not src_skill.exists():
                raise FileNotFoundError(f"Missing canonical portable skill: {src_skill}")
            dst_skill = _io_path(target / sdir_rel)
            if dst_skill.exists():
                if _is_reparse_or_symlink(target / sdir_rel):
                    raise PermissionError(f"Refusing to overwrite symlink/junction skill dir: {dst_skill}")
                shutil.rmtree(dst_skill)
            dst_skill.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src_skill, dst_skill)
            copied_skill_dirs.append(sdir_rel)
            for fpath in sorted(dst_skill.rglob("*")):
                if fpath.is_file():
                    rel_str = os.path.relpath(fpath, io_target).replace("\\", "/")
                    managed_file_hashes[rel_str] = _sha256_file(fpath)

        seen_cfg: set[str] = set()
        for ag in agents:
            spec = ADAPTER_SPECS[ag]
            if not spec.mcp_config_rel_path or spec.mcp_config_rel_path in seen_cfg:
                continue
            seen_cfg.add(spec.mcp_config_rel_path)
            cfg_path = _io_path(target / spec.mcp_config_rel_path)
            if cfg_path.exists() and _is_reparse_or_symlink(target / spec.mcp_config_rel_path):
                raise PermissionError(f"Refusing to mutate symlink/junction config file: {cfg_path}")
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            if spec.mcp_format == "json_mcpServers":
                json_entry = dict(mcp_entry)
                if ag == "claude-code":
                    json_entry["type"] = "stdio"
                merged = merge_json_mcp_config(cfg_path, json_entry, server_key="aekb")
                cfg_path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
                updated_configs.append({"path": spec.mcp_config_rel_path, "format": spec.mcp_format})
            elif spec.mcp_format == "toml_codex":
                merged_txt = merge_codex_toml(cfg_path, mcp_entry)
                cfg_path.write_text(merged_txt, encoding="utf-8")
                updated_configs.append({"path": spec.mcp_config_rel_path, "format": spec.mcp_format})

        existing_overrides: dict[str, Any] = {}
        existing_profile = profile
        prior_mf = io_target / INSTALL_MANIFEST_NAME
        if prior_mf.exists():
            try:
                prior_data = json.loads(prior_mf.read_text(encoding="utf-8"))
                if isinstance(prior_data.get("user_overrides"), dict):
                    existing_overrides = dict(prior_data["user_overrides"])
                if not profile and prior_data.get("profile"):
                    existing_profile = str(prior_data["profile"])
            except Exception:
                pass
        merged_overrides = {**existing_overrides, **(user_overrides or {})}

        resolved_cfg = resolve_active_index_config(self.settings)
        explicit_idx_override = os.environ.get("AEKB_INDEX_VERSION", "").strip().upper()
        manifest_data = {
            "aekb_installer_version": "1.0.0",
            "aekb_runtime_root": str(self.settings.root_dir),
            "aekb_runtime_home": str(self.settings.runtime_home),
            "aekb_index_version": resolved_cfg.active_version,
            "aekb_index_id": resolved_cfg.index_id,
            "aekb_index_version_override": explicit_idx_override if explicit_idx_override in {"V3_6", "V3_7"} else None,
            "target_root": str(target),
            "profile": existing_profile,
            "agents": agents,
            "skills": skill_names,
            "copied_skill_dirs": copied_skill_dirs,
            "updated_configs": updated_configs,
            "managed_file_hashes": managed_file_hashes,
            "surface": surface,
            "pack_id": pack_info["pack_id"] if pack_info else None,
            "user_overrides": merged_overrides,
        }
        (io_target / INSTALL_MANIFEST_NAME).write_text(
            json.dumps(manifest_data, indent=2) + "\n",
            encoding="utf-8",
        )
        if link_runtime_home or os.environ.get("AEKB_HOME", "").strip():
            rhm = RuntimeHomeManager(self.settings.runtime_home)
            rhm.ensure_initialized(self.settings, profile=existing_profile)
            rhm.link_project(target, manifest_data)
        return {**manifest_data, "installed": True}

    def detect_modified_managed_files(self, target_dir: Path) -> list[str]:
        target = _logical_path(target_dir)
        io_target = _io_path(target)
        mf_path = io_target / INSTALL_MANIFEST_NAME
        if not mf_path.exists():
            return []
        data = json.loads(mf_path.read_text(encoding="utf-8"))
        recorded: dict[str, str] = data.get("managed_file_hashes", {})
        modified: list[str] = []
        for rel_str, expected_hash in recorded.items():
            fpath = io_target / Path(rel_str)
            if fpath.is_file() and _sha256_file(fpath) != expected_hash:
                modified.append(rel_str)
        return modified

    def status(self, target_dir: Path) -> dict[str, Any]:
        target = _logical_path(target_dir)
        io_target = _io_path(target)
        mf_path = io_target / INSTALL_MANIFEST_NAME
        if not mf_path.exists():
            return {"installed": False, "target_root": str(target)}
        data = json.loads(mf_path.read_text(encoding="utf-8"))
        present_skills = [p for p in data.get("copied_skill_dirs", []) if (io_target / p / "SKILL.md").exists()]
        present_configs = [c["path"] for c in data.get("updated_configs", []) if (io_target / c["path"]).exists()]
        modified_files = self.detect_modified_managed_files(target)
        return {
            "installed": True,
            "target_root": str(target),
            "agents": data.get("agents", []),
            "skills": data.get("skills", []),
            "present_skills": present_skills,
            "present_configs": present_configs,
            "locally_modified_managed_files": modified_files,
            "surface": data.get("surface", "public"),
            "pack_id": data.get("pack_id"),
        }

    def doctor(self, target_dir: Path) -> dict[str, Any]:
        target = _logical_path(target_dir)
        io_target = _io_path(target)
        st = self.status(target)
        issues: list[str] = []
        checks: dict[str, Any] = {}

        if not st.get("installed"):
            issues.append(f"AEKB is not installed in {target} (missing {INSTALL_MANIFEST_NAME}).")
            return {"healthy": False, "target_root": str(target), "checks": checks, "issues": issues}

        # 1. Validate copied portable skill directories
        skill_roots_checked: dict[str, bool] = {}
        for rel in st.get("present_skills", []):
            sroot = (target / rel).parent
            if str(sroot) not in skill_roots_checked:
                req = tuple(st.get("skills", ["aekb-engineering"]))
                res = validate_portable_skills_directory(_io_path(sroot), required_skills=req)
                skill_roots_checked[str(sroot)] = bool(res["valid"])
                if not res["valid"]:
                    issues.extend(res["errors"])
        checks["skills_validated"] = bool(skill_roots_checked) and all(skill_roots_checked.values())

        # 2. Verify MCP configuration entries exist on disk
        cfg_ok = True
        for c in st.get("present_configs", []):
            txt = (io_target / c).read_text(encoding="utf-8")
            if "aekb.mcp.server" not in txt:
                cfg_ok = False
                issues.append(f"Config {c} does not reference aekb.mcp.server")
        expected_unique_cfgs = {
            ADAPTER_SPECS[a].mcp_config_rel_path
            for a in st.get("agents", [])
            if ADAPTER_SPECS[a].mcp_config_rel_path
        }
        checks["mcp_configs_valid"] = cfg_ok and len(st.get("present_configs", [])) >= len(expected_unique_cfgs)

        # 3. Verify script bridge runs health check cleanly
        script_candidates = list(io_target.glob("**/aekb-engineering/scripts/query_aekb.py"))
        script_ok = False
        if script_candidates:
            env = {
                **os.environ,
                "PYTHONPATH": str(self.settings.root_dir / "src"),
                "AEKB_ROOT": str(self.settings.root_dir),
                "AEKB_HOME": str(self.settings.runtime_home),
            }
            # Win32 CreateProcessW rejects cwd >= 260 chars even with extended prefix.
            run_cwd = str(target) if (os.name != "nt" or len(str(target)) < 240) else str(self.settings.root_dir)
            proc = subprocess.run(
                [resolve_python_command(self.settings), str(script_candidates[0]), "health"],
                cwd=run_cwd,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                try:
                    h = json.loads(proc.stdout)
                    checks["runtime_health_active_index"] = h.get("active_index")
                    script_ok = h.get("status") != "unavailable"
                except Exception as exc:
                    issues.append(f"query_aekb.py health returned invalid JSON: {exc}")
            else:
                issues.append(f"query_aekb.py health failed: {proc.stderr.strip()}")
        else:
            issues.append("Portable query_aekb.py script missing in target workspace")
        checks["portable_script_health"] = script_ok

        # 4. Verify runtime health & pack if configured
        svc = AEKBPlatformService(self.settings)
        rh = svc.aekb_health()
        checks["runtime_status"] = rh["status"]
        checks["claude_cli_available"] = shutil.which("claude") is not None
        checks["codex_cli_available"] = shutil.which("codex") is not None
        if st.get("pack_id"):
            pver = KnowledgePackManager(self.settings).verify_pack(st["pack_id"])
            checks["pack_valid"] = bool(pver["valid"])
            if not pver["valid"]:
                issues.extend(pver.get("errors", []))

        return {
            "healthy": len(issues) == 0 and checks.get("skills_validated") and checks.get("portable_script_health"),
            "target_root": str(target),
            "checks": checks,
            "issues": issues,
        }

    def update(
        self,
        target_dir: Path,
        *,
        with_maintainer: Optional[bool] = None,
        force: bool = False,
    ) -> dict[str, Any]:
        target = self._assert_safe_target(target_dir)
        io_target = _io_path(target)
        st = self.status(target)
        if not st.get("installed"):
            raise FileNotFoundError(f"AEKB not installed in {target}; run install first.")

        modified = self.detect_modified_managed_files(target)
        backup_dir_str: Optional[str] = None
        if modified:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_root = target / ".aekb-backups" / stamp
            io_backup_root = _io_path(backup_root)
            for rel_str in modified:
                src_f = io_target / Path(rel_str)
                dst_f = io_backup_root / Path(rel_str)
                dst_f.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_f, dst_f)
            backup_dir_str = str(backup_root)
            if not force:
                raise RuntimeError(
                    f"Conflict detected in locally modified AEKB-managed files {modified}; "
                    f"backed up to {backup_dir_str}. Pass force=True (--force) to overwrite."
                )

        # Clean up skill dirs that are being removed (e.g., maintainer toggled off)
        old_manifest = json.loads((io_target / INSTALL_MANIFEST_NAME).read_text(encoding="utf-8"))
        maint = ("aekb-knowledge-maintainer" in st.get("skills", [])) if with_maintainer is None else with_maintainer
        res = self.install(
            target,
            agent=",".join(st.get("agents", ["antigravity"])),
            pack=st.get("pack_id"),
            with_maintainer=maint,
            surface=st.get("surface", "public"),
            profile=str(old_manifest.get("profile") or "Standard"),
            user_overrides=old_manifest.get("user_overrides") if isinstance(old_manifest.get("user_overrides"), dict) else None,
        )
        new_dirs = set(res.get("copied_skill_dirs", []))
        for old_rel in old_manifest.get("copied_skill_dirs", []):
            if old_rel not in new_dirs:
                old_p = _logical_path(target / old_rel)
                io_old_p = _io_path(old_p)
                if str(old_p).startswith(str(target) + os.sep) and io_old_p.exists():
                    shutil.rmtree(io_old_p)
        res["backed_up_conflicts"] = modified
        res["backup_dir"] = backup_dir_str
        return res

    def uninstall(self, target_dir: Path) -> dict[str, Any]:
        target = self._assert_safe_target(target_dir)
        io_target = _io_path(target)
        mf_path = io_target / INSTALL_MANIFEST_NAME
        if not mf_path.exists():
            return {"uninstalled": False, "target_root": str(target), "reason": "not installed"}
        data = json.loads(mf_path.read_text(encoding="utf-8"))

        removed_dirs: list[str] = []
        for rel in data.get("copied_skill_dirs", []):
            p = _logical_path(target / rel)
            io_p = _io_path(p)
            if str(p).startswith(str(target) + os.sep) and io_p.exists():
                shutil.rmtree(io_p)
                removed_dirs.append(rel)

        cleaned_configs: list[str] = []
        for cfg in data.get("updated_configs", []):
            cp = _logical_path(target / cfg["path"])
            if not str(cp).startswith(str(target) + os.sep):
                continue
            io_cp = _io_path(cp)
            if cfg.get("format") == "json_mcpServers":
                if remove_json_mcp_entry(io_cp, server_key="aekb"):
                    cleaned_configs.append(cfg["path"])
            elif cfg.get("format") == "toml_codex":
                if remove_codex_toml_entry(io_cp):
                    cleaned_configs.append(cfg["path"])

        mf_path.unlink()
        RuntimeHomeManager(self.settings.runtime_home).unlink_project(target)
        return {
            "uninstalled": True,
            "target_root": str(target),
            "removed_skill_dirs": removed_dirs,
            "cleaned_configs": cleaned_configs,
        }


__all__ = ["INSTALL_MANIFEST_NAME", "PortableAEKBInstaller"]
