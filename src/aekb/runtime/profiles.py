"""Phase 3 Runtime Profile selection policy, downgrade reporting, and config precedence."""

from __future__ import annotations

import json
import os
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from aekb.runtime.detector import EnvironmentCapabilities
from aekb.runtime.home import resolve_runtime_home

USER_OVERRIDES_FILENAME = "user_overrides.json"


class RuntimeProfileName(str, Enum):
    LITE = "Lite"
    STANDARD = "Standard"
    FAST_LOCAL = "FastLocal"
    OFFLINE = "Offline"
    REMOTE = "Remote"
    ENTERPRISE = "Enterprise"


class ProfileDowngrade(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_profile: str
    to_profile: str
    reason: str


class ProfileSelectionReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selected_profile: RuntimeProfileName
    requested_profile: Optional[str] = None
    storage_summary: str
    search_summary: str
    embedding_summary: str
    offline_mode: str  # "full" | "partial" | "none"
    remote_api_status: str
    downgrades: list[ProfileDowngrade] = Field(default_factory=list)
    privacy_boundary_preserved: bool = True
    explanation: str = ""


class ConfigPrecedenceResolver:
    """Resolves config with precedence: CLI > env > project > user > default, preserving user overrides."""

    def __init__(self, home_dir: Optional[Path] = None) -> None:
        self.home_dir = resolve_runtime_home(home_dir)

    @property
    def user_overrides_path(self) -> Path:
        return self.home_dir / "state" / USER_OVERRIDES_FILENAME

    def load_user_overrides(self) -> dict[str, Any]:
        if not self.user_overrides_path.exists():
            return {}
        try:
            data = json.loads(self.user_overrides_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save_user_overrides(self, updates: dict[str, Any]) -> dict[str, Any]:
        current = self.load_user_overrides()
        merged = {**current, **{k: v for k, v in updates.items() if v is not None}}
        self.user_overrides_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.user_overrides_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.user_overrides_path)
        return merged

    def resolve(
        self,
        *,
        cli_overrides: Optional[dict[str, Any]] = None,
        env_overrides: Optional[dict[str, Any]] = None,
        project_dir: Optional[Path] = None,
        defaults: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        base: dict[str, Any] = dict(defaults or {"profile": None, "agent": "antigravity", "offline": False, "remote_trusted": False})
        user_ovr = self.load_user_overrides()
        proj_ovr: dict[str, Any] = {}
        if project_dir is not None:
            mf = Path(project_dir) / ".aekb-install.json"
            if mf.exists():
                try:
                    raw = json.loads(mf.read_text(encoding="utf-8"))
                    if isinstance(raw.get("user_overrides"), dict):
                        proj_ovr = raw["user_overrides"]
                except Exception:
                    proj_ovr = {}

        env_raw: dict[str, Any] = {}
        if env_overrides is not None:
            env_raw = dict(env_overrides)
        else:
            if os.environ.get("AEKB_PROFILE"):
                env_raw["profile"] = os.environ["AEKB_PROFILE"].strip()
            if os.environ.get("AEKB_AGENT"):
                env_raw["agent"] = os.environ["AEKB_AGENT"].strip()
            if os.environ.get("AEKB_OFFLINE", "").lower() in {"1", "true", "yes"}:
                env_raw["offline"] = True
            if os.environ.get("AEKB_API_URL"):
                env_raw["remote_url"] = os.environ["AEKB_API_URL"].strip()

        cli_clean = {k: v for k, v in (cli_overrides or {}).items() if v is not None}

        resolved = dict(base)
        sources: dict[str, str] = {k: "default" for k in base}
        for layer_name, layer in (
            ("user", user_ovr),
            ("project", proj_ovr),
            ("env", env_raw),
            ("cli", cli_clean),
        ):
            for k, v in layer.items():
                if v is not None:
                    resolved[k] = v
                    sources[k] = layer_name
        resolved["_precedence_sources"] = sources
        return resolved


def select_runtime_profile(
    caps: EnvironmentCapabilities,
    *,
    requested_profile: Optional[str] = None,
    offline_only: bool = False,
    remote_trusted: bool = False,
    enterprise_policy: bool = False,
    privacy_local_only: bool = False,
) -> ProfileSelectionReport:
    """Select the highest safe profile satisfying resource, network, and privacy constraints."""
    downgrades: list[ProfileDowngrade] = []

    req_norm: Optional[RuntimeProfileName] = None
    if requested_profile:
        clean_req = requested_profile.strip().lower().replace("-", "").replace("_", "")
        mapping = {
            "lite": RuntimeProfileName.LITE,
            "standard": RuntimeProfileName.STANDARD,
            "fastlocal": RuntimeProfileName.FAST_LOCAL,
            "offline": RuntimeProfileName.OFFLINE,
            "remote": RuntimeProfileName.REMOTE,
            "enterprise": RuntimeProfileName.ENTERPRISE,
        }
        req_norm = mapping.get(clean_req)

    # Privacy/network boundary: never use Remote when offline_only, privacy_local_only, or untrusted remote
    allow_remote = (
        caps.remote_api_configured
        and remote_trusted
        and not offline_only
        and not privacy_local_only
        and caps.tls_ok
    )

    def _can_run(prof: RuntimeProfileName) -> tuple[bool, str]:
        if prof == RuntimeProfileName.ENTERPRISE:
            if not (enterprise_policy or (caps.remote_api_configured and remote_trusted and caps.tls_ok)):
                return False, "Enterprise policy or trusted private API with TLS not configured"
            return True, ""
        if prof == RuntimeProfileName.FAST_LOCAL:
            if not caps.sqlite_fts5_available:
                return False, "SQLite FTS5 unavailable"
            if not (caps.onnx_available and caps.bge_model_available):
                return False, "ONNX runtime or local BGE model missing"
            if caps.memory_available_mb < 1536:
                return False, f"Available memory {caps.memory_available_mb} MB < 1536 MB required for FastLocal"
            if not caps.core_pack_available:
                return False, "Local corpus or core pack not available"
            return True, ""
        if prof == RuntimeProfileName.OFFLINE:
            if not caps.core_pack_available:
                return False, "Local pack or index missing for Offline profile"
            return True, ""
        if prof == RuntimeProfileName.STANDARD:
            if not caps.sqlite_fts5_available:
                return False, "SQLite FTS5 unavailable"
            if not caps.core_pack_available:
                return False, "Local pack or index missing"
            if caps.memory_available_mb < 256:
                return False, f"Available memory {caps.memory_available_mb} MB too low for Standard"
            return True, ""
        if prof == RuntimeProfileName.REMOTE:
            if offline_only or privacy_local_only:
                return False, "Privacy/offline policy forbids crossing network boundary to Remote API"
            if not caps.remote_api_configured:
                return False, "Remote API URL not configured"
            if not remote_trusted:
                return False, "Remote API is not marked trusted"
            if not caps.tls_ok:
                return False, "TLS verification failed"
            if not (caps.remote_api_reachable or caps.network_reachable):
                return False, "Remote API unreachable"
            return True, ""
        return True, ""

    selected = RuntimeProfileName.LITE
    if req_norm is not None:
        ok, reason = _can_run(req_norm)
        if ok:
            selected = req_norm
        else:
            # Explicit fallback chain respecting privacy boundaries
            fallback_order = (
                [RuntimeProfileName.OFFLINE, RuntimeProfileName.STANDARD, RuntimeProfileName.LITE]
                if offline_only or privacy_local_only
                else [RuntimeProfileName.STANDARD, RuntimeProfileName.REMOTE, RuntimeProfileName.LITE]
            )
            chosen = RuntimeProfileName.LITE
            for cand in fallback_order:
                c_ok, _ = _can_run(cand)
                if c_ok:
                    chosen = cand
                    break
            downgrades.append(ProfileDowngrade(from_profile=req_norm.value, to_profile=chosen.value, reason=reason))
            selected = chosen
    else:
        # Automatic highest capability selection (local-first)
        if enterprise_policy and _can_run(RuntimeProfileName.ENTERPRISE)[0]:
            selected = RuntimeProfileName.ENTERPRISE
        elif offline_only:
            if _can_run(RuntimeProfileName.FAST_LOCAL)[0]:
                selected = RuntimeProfileName.OFFLINE
            elif _can_run(RuntimeProfileName.OFFLINE)[0]:
                selected = RuntimeProfileName.OFFLINE
            else:
                downgrades.append(
                    ProfileDowngrade(
                        from_profile=RuntimeProfileName.OFFLINE.value,
                        to_profile=RuntimeProfileName.LITE.value,
                        reason="Local pack unavailable for full Offline profile",
                    )
                )
                selected = RuntimeProfileName.LITE
        elif _can_run(RuntimeProfileName.FAST_LOCAL)[0]:
            selected = RuntimeProfileName.FAST_LOCAL
        else:
            if not _can_run(RuntimeProfileName.FAST_LOCAL)[0]:
                _, r_fl = _can_run(RuntimeProfileName.FAST_LOCAL)
                if _can_run(RuntimeProfileName.STANDARD)[0]:
                    selected = RuntimeProfileName.STANDARD
                    downgrades.append(ProfileDowngrade(from_profile="FastLocal", to_profile="Standard", reason=r_fl))
                elif allow_remote and _can_run(RuntimeProfileName.REMOTE)[0]:
                    selected = RuntimeProfileName.REMOTE
                    downgrades.append(ProfileDowngrade(from_profile="Standard", to_profile="Remote", reason="Local corpus missing; using trusted Remote API"))
                else:
                    _, r_st = _can_run(RuntimeProfileName.STANDARD)
                    selected = RuntimeProfileName.LITE
                    downgrades.append(ProfileDowngrade(from_profile="Standard", to_profile="Lite", reason=r_st))

    # Derive honest capability summaries (Rule #4: never claim Dense/Full/Offline unless actually provided)
    if caps.postgres_available:
        storage_summary = "PostgreSQL (+ SQLite fallback)"
    elif caps.sqlite_fts5_available:
        storage_summary = "SQLite + FTS5"
    else:
        storage_summary = "SQLite (basic text)"

    if selected in {RuntimeProfileName.FAST_LOCAL, RuntimeProfileName.STANDARD, RuntimeProfileName.OFFLINE} and caps.onnx_available and caps.bge_model_available:
        search_summary = "BM25 + dense retrieval"
        emb_summary = "BAAI/bge-small-en-v1.5 ONNX"
    elif selected == RuntimeProfileName.REMOTE:
        storage_summary = "Remote API (thin local client)"
        search_summary = "Remote API retrieval"
        emb_summary = "Remote server-side"
    elif caps.sqlite_fts5_available:
        search_summary = "BM25 lexical retrieval (FTS5)"
        emb_summary = "none (lexical only)"
    else:
        search_summary = "Basic text fallback"
        emb_summary = "none"

    if selected == RuntimeProfileName.OFFLINE or (caps.core_pack_available and caps.bge_model_available):
        offline_mode = "full"
    elif caps.core_pack_available:
        offline_mode = "partial"
    else:
        offline_mode = "none"

    if offline_only or privacy_local_only:
        remote_status = "disabled by offline/privacy policy"
    elif not caps.remote_api_configured:
        remote_status = "not configured"
    elif not remote_trusted:
        remote_status = "configured (untrusted; blocked by policy)"
    elif caps.remote_api_reachable or caps.network_reachable:
        remote_status = "available as fallback"
    else:
        remote_status = "configured (unreachable)"

    explanation = (
        "; ".join(f"{d.from_profile}->{d.to_profile}: {d.reason}" for d in downgrades)
        if downgrades
        else f"Selected {selected.value} without downgrades."
    )

    return ProfileSelectionReport(
        selected_profile=selected,
        requested_profile=requested_profile,
        storage_summary=storage_summary,
        search_summary=search_summary,
        embedding_summary=emb_summary,
        offline_mode=offline_mode,
        remote_api_status=remote_status,
        downgrades=downgrades,
        privacy_boundary_preserved=True,
        explanation=explanation,
    )


__all__ = [
    "ConfigPrecedenceResolver",
    "ProfileDowngrade",
    "ProfileSelectionReport",
    "RuntimeProfileName",
    "select_runtime_profile",
]
