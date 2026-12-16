"""Shared user runtime home (~/.aekb or AEKB_HOME), versioned manifest, migrations, and project linking."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from aekb import __version__ as AEKB_VERSION
from aekb.config import AEKBSettings
from aekb.domain.models import utc_now_iso

RUNTIME_MANIFEST_FILENAME = "RUNTIME_MANIFEST.json"
CURRENT_RUNTIME_SCHEMA_VERSION = "1.0.0"
PROJECTS_INDEX_FILENAME = "projects.json"

RUNTIME_SUBDIRS: tuple[str, ...] = (
    "runtime",
    "packs",
    "models",
    "indexes",
    "cache",
    "state",
    "books",
    "audit",
)


def resolve_runtime_home(override: Optional[Path] = None) -> Path:
    """Resolve shared AEKB home directory (~/.aekb or AEKB_HOME override)."""
    if override is not None:
        return Path(override).expanduser().resolve()
    env_home = os.environ.get("AEKB_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".aekb").resolve()


def _logical_target_str(target_dir: Path) -> str:
    """Return canonical absolute path string without Windows extended-path prefix."""
    raw = str(Path(target_dir).expanduser())
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return os.path.abspath(raw)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class RuntimeManifest(BaseModel):
    """Versioned runtime manifest persisted in the shared AEKB home directory."""

    model_config = ConfigDict(extra="allow")

    schema_version: str = CURRENT_RUNTIME_SCHEMA_VERSION
    runtime_version: str = AEKB_VERSION
    installed_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    canonical_repo_root: str = ""
    active_profile: str = "Standard"
    registered_packs: dict[str, str] = Field(default_factory=dict)
    registered_models: dict[str, str] = Field(default_factory=dict)
    registered_indexes: dict[str, str] = Field(default_factory=dict)
    migrations_applied: list[str] = Field(default_factory=list)


def migrate_runtime_manifest(raw: dict[str, Any]) -> dict[str, Any]:
    """Losslessly migrate older runtime manifest formats to CURRENT_RUNTIME_SCHEMA_VERSION."""
    data = dict(raw or {})
    ver = str(data.get("schema_version") or "0.0.0")
    migrations = list(data.get("migrations_applied") or [])

    if ver != CURRENT_RUNTIME_SCHEMA_VERSION:
        data.setdefault("runtime_version", AEKB_VERSION)
        data.setdefault("installed_at", utc_now_iso())
        data.setdefault("canonical_repo_root", "")
        data.setdefault("active_profile", "Standard")
        data.setdefault("registered_packs", {})
        data.setdefault("registered_models", {})
        data.setdefault("registered_indexes", {})
        mig_tag = f"migrate_{ver}_to_{CURRENT_RUNTIME_SCHEMA_VERSION}"
        if mig_tag not in migrations:
            migrations.append(mig_tag)
        data["schema_version"] = CURRENT_RUNTIME_SCHEMA_VERSION

    data["migrations_applied"] = migrations
    data["updated_at"] = utc_now_iso()
    return data


class RuntimeHomeManager:
    """Manages shared AEKB runtime storage so multiple projects never duplicate packs/models/indexes."""

    def __init__(self, home_dir: Optional[Path] = None) -> None:
        self.home_dir = resolve_runtime_home(home_dir)

    @property
    def manifest_path(self) -> Path:
        return self.home_dir / "runtime" / RUNTIME_MANIFEST_FILENAME

    @property
    def projects_path(self) -> Path:
        return self.home_dir / "state" / PROJECTS_INDEX_FILENAME

    @property
    def packs_dir(self) -> Path:
        return self.home_dir / "packs"

    @property
    def models_dir(self) -> Path:
        return self.home_dir / "models"

    @property
    def indexes_dir(self) -> Path:
        return self.home_dir / "indexes"

    @property
    def cache_dir(self) -> Path:
        return self.home_dir / "cache"

    @property
    def state_dir(self) -> Path:
        return self.home_dir / "state"

    @property
    def books_dir(self) -> Path:
        return self.home_dir / "books"

    @property
    def audit_dir(self) -> Path:
        return self.home_dir / "audit"

    def ensure_layout(self) -> None:
        self.home_dir.mkdir(parents=True, exist_ok=True)
        for sub in RUNTIME_SUBDIRS:
            (self.home_dir / sub).mkdir(parents=True, exist_ok=True)

    def load_manifest(self) -> Optional[RuntimeManifest]:
        if not self.manifest_path.exists():
            return None
        raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        migrated = migrate_runtime_manifest(raw)
        if migrated.get("migrations_applied") != raw.get("migrations_applied") or raw.get("schema_version") != CURRENT_RUNTIME_SCHEMA_VERSION:
            _atomic_write_json(self.manifest_path, migrated)
        return RuntimeManifest.model_validate(migrated)

    def ensure_initialized(
        self,
        settings: Optional[AEKBSettings] = None,
        *,
        profile: Optional[str] = None,
    ) -> RuntimeManifest:
        cfg = settings or AEKBSettings()
        self.ensure_layout()
        existing = self.load_manifest()

        reg_packs: dict[str, str] = dict(existing.registered_packs) if existing else {}
        reg_models: dict[str, str] = dict(existing.registered_models) if existing else {}
        reg_indexes: dict[str, str] = dict(existing.registered_indexes) if existing else {}

        # Register canonical/shared packs by reference without duplicating multi-MB blobs
        for pack_root in (cfg.packs_dir, self.packs_dir):
            if pack_root.exists():
                for pdir in sorted(p for p in pack_root.iterdir() if p.is_dir()):
                    if (pdir / "PACK_MANIFEST.json").exists():
                        reg_packs[pdir.name] = str(pdir.resolve())

        if cfg.models_dir.exists():
            reg_models["BAAI/bge-small-en-v1.5"] = str(cfg.models_dir.resolve())
        if (self.models_dir / "bge-small-en-v1.5").exists():
            reg_models["BAAI/bge-small-en-v1.5"] = str((self.models_dir / "bge-small-en-v1.5").resolve())

        if (cfg.indexes_dir / "v3_7" / "MANIFEST_V3_7.json").exists():
            reg_indexes["V3_7"] = str((cfg.indexes_dir / "v3_7").resolve())
        if cfg.library_search_db.exists():
            reg_indexes["V3_6"] = str(cfg.library_search_db.resolve())

        manifest = RuntimeManifest(
            schema_version=CURRENT_RUNTIME_SCHEMA_VERSION,
            runtime_version=AEKB_VERSION,
            installed_at=existing.installed_at if existing else utc_now_iso(),
            updated_at=utc_now_iso(),
            canonical_repo_root=str(cfg.root_dir.resolve()),
            active_profile=profile or (existing.active_profile if existing else "Standard"),
            registered_packs=reg_packs,
            registered_models=reg_models,
            registered_indexes=reg_indexes,
            migrations_applied=existing.migrations_applied if existing else [],
        )
        _atomic_write_json(self.manifest_path, manifest.model_dump())
        return manifest

    def link_project(self, target_dir: Path, project_manifest: dict[str, Any]) -> dict[str, Any]:
        self.ensure_layout()
        resolved = _logical_target_str(target_dir)
        projects: dict[str, Any] = {}
        if self.projects_path.exists():
            try:
                projects = json.loads(self.projects_path.read_text(encoding="utf-8"))
            except Exception:
                projects = {}
        if not isinstance(projects, dict):
            projects = {}
        projects[resolved] = {
            "target_root": resolved,
            "agents": project_manifest.get("agents", []),
            "profile": project_manifest.get("profile", "Standard"),
            "surface": project_manifest.get("surface", "public"),
            "pack_id": project_manifest.get("pack_id"),
            "runtime_home": str(self.home_dir),
            "linked_at": utc_now_iso(),
        }
        _atomic_write_json(self.projects_path, projects)
        return projects[resolved]

    def unlink_project(self, target_dir: Path) -> bool:
        if not self.projects_path.exists():
            return False
        resolved = _logical_target_str(target_dir)
        try:
            projects = json.loads(self.projects_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(projects, dict) or resolved not in projects:
            return False
        del projects[resolved]
        _atomic_write_json(self.projects_path, projects)
        return True

    def list_linked_projects(self) -> dict[str, Any]:
        if not self.projects_path.exists():
            return {}
        try:
            data = json.loads(self.projects_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def verify_thin_skill_footprint(skill_dir: Path, *, max_bytes: int = 512 * 1024) -> dict[str, Any]:
        from aekb.workspace.installer import _io_path

        sdir = _io_path(Path(_logical_target_str(skill_dir)))
        if not sdir.exists():
            return {"valid": False, "errors": [f"Missing skill directory: {sdir}"], "total_bytes": 0}
        errors: list[str] = []
        forbidden_exts = {".db", ".sqlite", ".npy", ".npz", ".onnx", ".pdf", ".epub", ".bin", ".safetensors"}
        total_bytes = 0
        file_count = 0
        for item in sdir.rglob("*"):
            if item.is_file():
                file_count += 1
                sz = item.stat().st_size
                total_bytes += sz
                if item.suffix.lower() in forbidden_exts:
                    errors.append(f"Heavy runtime/corpus artifact inside Skill directory: {item.relative_to(sdir)}")
        skill_md = sdir / "SKILL.md"
        if not skill_md.exists():
            errors.append("Missing SKILL.md")
        else:
            line_count = len(skill_md.read_text(encoding="utf-8").splitlines())
            if line_count > 250:
                errors.append(f"SKILL.md too large ({line_count} > 250 lines)")
        if total_bytes > max_bytes:
            errors.append(f"Skill directory exceeds thin footprint ({total_bytes} > {max_bytes} bytes)")
        return {
            "valid": len(errors) == 0,
            "total_bytes": total_bytes,
            "file_count": file_count,
            "errors": errors,
        }
