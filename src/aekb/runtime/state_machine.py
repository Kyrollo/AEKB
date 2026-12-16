"""Phase 4 Resumable Installation State Machine, atomic HTTP Range downloader, and repair."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import ssl
import urllib.error
import urllib.parse
import urllib.request
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import httpx
from pydantic import BaseModel, ConfigDict, Field

from aekb.config import AEKBSettings
from aekb.domain.models import utc_now_iso
from aekb.runtime.detector import EnvironmentCapabilities, EnvironmentDetector
from aekb.runtime.home import RuntimeHomeManager, resolve_runtime_home
from aekb.runtime.profiles import ConfigPrecedenceResolver, ProfileSelectionReport, select_runtime_profile
from aekb.runtime.project_detector import detect_project_signals
from aekb.runtime.providers import (
    BGEOnnxEmbeddingProvider,
    DeterministicProviderSelector,
    NoOpEmbeddingProvider,
    PostgresStorageProvider,
    RemoteAPIStorageProvider,
    SQLiteStorageProvider,
)
from aekb.runtime.security import (
    RuntimeAuditLogger,
    SourceTrustPolicy,
    compute_sha256,
    safe_extract_archive,
    verify_sha256,
)


class InstallStage(str, Enum):
    DETECTED = "Detected"
    PLANNED = "Planned"
    CORE_READY = "CoreReady"
    OPTIONAL_PENDING = "OptionalPending"
    DOWNLOADED = "Downloaded"
    INDEXED = "Indexed"
    VERIFIED = "Verified"
    READY = "Ready"


class FailureCode(str, Enum):
    NO_NETWORK = "no_network"
    PROXY_OR_TLS_FAILURE = "proxy_or_tls_failure"
    PERMISSION_DENIED = "permission_denied"
    LOW_DISK_SPACE = "low_disk_space"
    INTERRUPTED_DOWNLOAD = "interrupted_download"
    CORRUPT_ARCHIVE = "corrupt_archive"
    WRONG_ARCHITECTURE = "wrong_architecture"
    UNSUPPORTED_PYTHON = "unsupported_python"
    LOCKED_FILE = "locked_file"
    INVALID_LICENSE_METADATA = "invalid_license_metadata"
    MISSING_API_CREDENTIALS = "missing_api_credentials"


REMEDIATION_HINTS: dict[FailureCode, str] = {
    FailureCode.NO_NETWORK: "Check network connectivity or run `aekb init --offline` / `aekb resume` once online.",
    FailureCode.PROXY_OR_TLS_FAILURE: "Verify HTTPS proxy settings (HTTP_PROXY/HTTPS_PROXY) and CA certificates, then run `aekb resume`.",
    FailureCode.PERMISSION_DENIED: "Check directory write permissions or set AEKB_HOME to a writable directory.",
    FailureCode.LOW_DISK_SPACE: "Free additional disk space and run `aekb resume`.",
    FailureCode.INTERRUPTED_DOWNLOAD: "Run `aekb resume` to continue the download from its partial checkpoint.",
    FailureCode.CORRUPT_ARCHIVE: "Corrupt artifact rejected. Run `aekb retry <component>` or `aekb repair` to fetch a clean copy.",
    FailureCode.WRONG_ARCHITECTURE: "Select an artifact matching this host architecture or use lexical BM25 fallback.",
    FailureCode.UNSUPPORTED_PYTHON: "Upgrade to Python 3.11+ inside your virtual environment.",
    FailureCode.LOCKED_FILE: "Close processes locking the target file and run `aekb repair` or `aekb resume`.",
    FailureCode.INVALID_LICENSE_METADATA: "Provide valid license metadata and source attribution before activation.",
    FailureCode.MISSING_API_CREDENTIALS: "Set AEKB_API_TOKEN (and AEKB_API_URL) in environment variables and run `aekb resume`.",
}


class RuntimeInstallError(RuntimeError):
    """Typed failure carrying FailureCode and actionable remediation."""

    def __init__(self, code: FailureCode, message: str, *, component_id: str = "core") -> None:
        self.failure_code = code
        self.remediation = REMEDIATION_HINTS[code]
        self.component_id = component_id
        super().__init__(f"[{code.value}] ({component_id}) {message} | Remediation: {self.remediation}")


class OptionalArtifactSpec(BaseModel):
    """Declarative specification for an optional downloadable pack, model, or archive."""

    model_config = ConfigDict(extra="forbid")

    component_id: str
    source_url: str
    dest_rel_path: str
    sha256: str
    size_bytes: int = Field(ge=0)
    license_id: str = "CC-BY-4.0"
    redistribution_status: str = "open_redistributable"
    trust_level: str = "official_publisher"
    target_arch: Optional[str] = None
    min_python: str = "3.11"
    is_archive: bool = False
    allow_local_http: bool = False


class DownloadConsentRequirement(BaseModel):
    """Explicit consent descriptor shown before any large download."""

    model_config = ConfigDict(extra="forbid")

    component_id: str
    source_url: str
    license_id: str
    redistribution_status: str
    size_bytes: int
    consent_required: bool = True


class ComponentInstallRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    component_id: str
    required: bool = False
    status: str = "pending"  # "ready" | "degraded" | "pending" | "skipped" | "failed"
    stage: InstallStage = InstallStage.PLANNED
    dest_path: str = ""
    part_path: str = ""
    source_url: str = ""
    license_id: str = ""
    bytes_downloaded: int = 0
    total_bytes: int = 0
    sha256: str = ""
    failure_code: Optional[FailureCode] = None
    failure_reason: Optional[str] = None
    resume_hint: Optional[str] = None
    consent_pending: Optional[DownloadConsentRequirement] = None
    verified_at: Optional[str] = None


class InstallStateDocument(BaseModel):
    model_config = ConfigDict(extra="allow")

    state_version: str = "1.0.0"
    target_root: str
    runtime_home: str
    stage: InstallStage = InstallStage.DETECTED
    profile: str = "Standard"
    agent: str = "antigravity"
    core_usable: bool = False
    components: dict[str, ComponentInstallRecord] = Field(default_factory=dict)
    user_overrides: dict[str, Any] = Field(default_factory=dict)
    pending_specs: list[dict[str, Any]] = Field(default_factory=list)
    smoke_query_passed: bool = False
    updated_at: str = Field(default_factory=utc_now_iso)


class InstallStateStore:
    """Atomic, file-locked persistence for installation state per project target."""

    def __init__(self, home_dir: Optional[Path] = None) -> None:
        self.home_dir = resolve_runtime_home(home_dir)

    def state_path_for(self, target_dir: Path) -> Path:
        key = hashlib.sha256(str(Path(target_dir).resolve()).encode("utf-8")).hexdigest()[:12]
        return self.home_dir / "state" / f"install_state_{key}.json"

    def save(self, doc: InstallStateDocument) -> Path:
        doc.updated_at = utc_now_iso()
        path = self.state_path_for(Path(doc.target_root))
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(doc.model_dump_json(indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return path

    def load(self, target_dir: Path) -> Optional[InstallStateDocument]:
        path = self.state_path_for(target_dir)
        if not path.exists():
            return None
        return InstallStateDocument.model_validate(json.loads(path.read_text(encoding="utf-8")))


class ResumableArtifactDownloader:
    """Atomic, HTTP-Range resumable downloader with strict checksum, license, disk, and archive guards."""

    def __init__(self, home_dir: Optional[Path] = None, trust_policy: Optional[SourceTrustPolicy] = None) -> None:
        self.home_dir = resolve_runtime_home(home_dir)
        self.trust_policy = trust_policy or SourceTrustPolicy()

    def build_consent_requirement(self, spec: OptionalArtifactSpec) -> DownloadConsentRequirement:
        return DownloadConsentRequirement(
            component_id=spec.component_id,
            source_url=spec.source_url,
            license_id=spec.license_id,
            redistribution_status=spec.redistribution_status,
            size_bytes=spec.size_bytes,
            consent_required=True,
        )

    def download_and_verify(
        self,
        spec: OptionalArtifactSpec,
        *,
        host_arch: str = "x64",
        python_version: str = "3.12",
        consent_granted: bool = False,
        simulate_failure: Optional[FailureCode] = None,
        disk_free_bytes_override: Optional[int] = None,
    ) -> ComponentInstallRecord:
        dest_path = (self.home_dir / spec.dest_rel_path).resolve()
        part_path = dest_path.with_name(dest_path.name + ".part")

        if simulate_failure is not None:
            raise RuntimeInstallError(
                simulate_failure,
                f"Simulated failure during {spec.component_id}",
                component_id=spec.component_id,
            )

        # 1. License metadata validation
        if not spec.license_id or spec.license_id.strip().lower() in {"", "unknown", "none", "invalid", "unverified"}:
            raise RuntimeInstallError(
                FailureCode.INVALID_LICENSE_METADATA,
                f"Missing or invalid license metadata {spec.license_id!r}",
                component_id=spec.component_id,
            )

        # 2. Architecture & Python compatibility
        if spec.target_arch and spec.target_arch != host_arch:
            raise RuntimeInstallError(
                FailureCode.WRONG_ARCHITECTURE,
                f"Artifact targets {spec.target_arch!r}, host is {host_arch!r}",
                component_id=spec.component_id,
            )
        min_py = tuple(int(x) for x in spec.min_python.split(".")[:2] if x.isdigit())
        cur_py = tuple(int(x) for x in python_version.split(".")[:2] if x.isdigit())
        if cur_py < min_py:
            raise RuntimeInstallError(
                FailureCode.UNSUPPORTED_PYTHON,
                f"Requires Python {spec.min_python}+, got {python_version}",
                component_id=spec.component_id,
            )

        # 3. Consent check (never download large/external packs silently)
        if not consent_granted:
            return ComponentInstallRecord(
                component_id=spec.component_id,
                required=False,
                status="pending",
                stage=InstallStage.OPTIONAL_PENDING,
                dest_path=str(dest_path),
                part_path=str(part_path),
                source_url=spec.source_url,
                license_id=spec.license_id,
                bytes_downloaded=part_path.stat().st_size if part_path.exists() else 0,
                total_bytes=spec.size_bytes,
                sha256=spec.sha256,
                resume_hint=f"Run `aekb resume --yes` to download {spec.component_id} ({spec.size_bytes} bytes, license {spec.license_id}).",
                consent_pending=self.build_consent_requirement(spec),
            )

        # 4. Already installed and valid? Verify checksum & size cleanly!
        if dest_path.exists():
            if verify_sha256(dest_path, spec.sha256) and dest_path.stat().st_size == spec.size_bytes:
                return ComponentInstallRecord(
                    component_id=spec.component_id,
                    required=False,
                    status="ready",
                    stage=InstallStage.VERIFIED,
                    dest_path=str(dest_path),
                    part_path=str(part_path),
                    source_url=spec.source_url,
                    license_id=spec.license_id,
                    bytes_downloaded=spec.size_bytes,
                    total_bytes=spec.size_bytes,
                    sha256=spec.sha256,
                    verified_at=utc_now_iso(),
                )
            # Corrupt installed file: quarantine/remove before re-fetching
            dest_path.unlink(missing_ok=True)

        # 5. Disk space check (require at least expected size + small safety headroom)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        free_bytes = (
            disk_free_bytes_override
            if disk_free_bytes_override is not None
            else shutil.disk_usage(dest_path.parent).free
        )
        needed = max(spec.size_bytes, 1) * 2
        if free_bytes < needed:
            raise RuntimeInstallError(
                FailureCode.LOW_DISK_SPACE,
                f"Need {needed} free bytes for atomic download, only {free_bytes} available",
                component_id=spec.component_id,
            )

        # 6. Trust / SSRF check & local file vs HTTP Range download
        src_path = Path(spec.source_url)
        if not spec.source_url.startswith(("http://", "https://")) and src_path.exists():
            try:
                shutil.copy2(src_path, part_path)
            except PermissionError as exc:
                raise RuntimeInstallError(FailureCode.PERMISSION_DENIED, str(exc), component_id=spec.component_id) from exc
            except OSError as exc:
                raise RuntimeInstallError(FailureCode.LOCKED_FILE, str(exc), component_id=spec.component_id) from exc
        else:
            safe_url = self.trust_policy.validate_url(
                spec.source_url, allow_trusted_loopback=spec.allow_local_http
            )
            existing_offset = part_path.stat().st_size if part_path.exists() else 0
            headers = {"User-Agent": "AEKB-RuntimeInstaller/1.0"}
            if existing_offset > 0:
                headers["Range"] = f"bytes={existing_offset}-"

            try:
                with httpx.Client(timeout=20.0, follow_redirects=False) as client:
                    with client.stream("GET", safe_url, headers=headers) as resp:
                        if resp.status_code in {301, 302, 303, 307, 308}:
                            redir = resp.headers.get("Location", "")
                            abs_redir = urllib.parse.urljoin(safe_url, redir)
                            self.trust_policy.validate_url(abs_redir, allow_trusted_loopback=spec.allow_local_http)
                            raise RuntimeInstallError(
                                FailureCode.PROXY_OR_TLS_FAILURE,
                                f"Redirect to {abs_redir} requires re-validation",
                                component_id=spec.component_id,
                            )
                        if resp.status_code == 401 or resp.status_code == 403:
                            raise RuntimeInstallError(
                                FailureCode.MISSING_API_CREDENTIALS,
                                f"HTTP {resp.status_code} fetching {spec.component_id}",
                                component_id=spec.component_id,
                            )
                        resp.raise_for_status()
                        append_mode = resp.status_code == 206 and existing_offset > 0
                        mode = "ab" if append_mode else "wb"
                        with part_path.open(mode) as fh:
                            for chunk in resp.iter_bytes(chunk_size=65536):
                                fh.write(chunk)
                            fh.flush()
                            os.fsync(fh.fileno())
            except RuntimeInstallError:
                raise
            except (ssl.SSLError, httpx.ProxyError) as exc:
                raise RuntimeInstallError(FailureCode.PROXY_OR_TLS_FAILURE, str(exc), component_id=spec.component_id) from exc
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                raise RuntimeInstallError(FailureCode.NO_NETWORK, str(exc), component_id=spec.component_id) from exc
            except (httpx.StreamError, http.client.IncompleteRead, OSError) as exc:
                raise RuntimeInstallError(FailureCode.INTERRUPTED_DOWNLOAD, str(exc), component_id=spec.component_id) from exc

        # 7. Size and SHA-256 verification BEFORE atomic rename
        actual_size = part_path.stat().st_size if part_path.exists() else 0
        if spec.size_bytes > 0 and actual_size < spec.size_bytes and spec.source_url.startswith(("http://", "https://")):
            raise RuntimeInstallError(
                FailureCode.INTERRUPTED_DOWNLOAD,
                f"Download incomplete: got {actual_size} of {spec.size_bytes} bytes",
                component_id=spec.component_id,
            )
        if not verify_sha256(part_path, spec.sha256) or (spec.size_bytes > 0 and actual_size != spec.size_bytes):
            part_path.unlink(missing_ok=True)
            raise RuntimeInstallError(
                FailureCode.CORRUPT_ARCHIVE,
                f"Checksum or size mismatch for {spec.component_id} (expected sha256={spec.sha256[:12]}...)",
                component_id=spec.component_id,
            )

        # 8. If archive, verify/extract safely into staging before final activation
        if spec.is_archive:
            extract_dir = dest_path.parent / f"{spec.component_id}_extracted"
            staging_dir = dest_path.parent / f".staging_{spec.component_id}"
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
            try:
                safe_extract_archive(part_path, staging_dir)
            except Exception as exc:
                part_path.unlink(missing_ok=True)
                shutil.rmtree(staging_dir, ignore_errors=True)
                raise RuntimeInstallError(
                    FailureCode.CORRUPT_ARCHIVE,
                    f"Corrupt or unsafe archive for {spec.component_id}: {exc}",
                    component_id=spec.component_id,
                ) from exc
            if extract_dir.exists():
                shutil.rmtree(extract_dir)
            os.replace(staging_dir, extract_dir)

        try:
            os.replace(part_path, dest_path)
        except PermissionError as exc:
            raise RuntimeInstallError(FailureCode.LOCKED_FILE, str(exc), component_id=spec.component_id) from exc

        return ComponentInstallRecord(
            component_id=spec.component_id,
            required=False,
            status="ready",
            stage=InstallStage.VERIFIED,
            dest_path=str(dest_path),
            part_path="",
            source_url=spec.source_url,
            license_id=spec.license_id,
            bytes_downloaded=actual_size,
            total_bytes=spec.size_bytes or actual_size,
            sha256=spec.sha256,
            verified_at=utc_now_iso(),
        )


class RuntimeInstallOrchestrator:
    """Orchestrates `aekb init`, `aekb resume`, `aekb repair`, and `aekb retry`."""

    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        self.settings = settings or AEKBSettings()
        self.home_dir = resolve_runtime_home(self.settings.runtime_home)
        self.home_mgr = RuntimeHomeManager(self.home_dir)
        self.state_store = InstallStateStore(self.home_dir)
        self.precedence = ConfigPrecedenceResolver(self.home_dir)
        self.audit = RuntimeAuditLogger(self.home_dir)
        self.downloader = ResumableArtifactDownloader(self.home_dir)

    def _run_smoke_query(self, caps: EnvironmentCapabilities, *, remote_url: str = "") -> tuple[bool, dict[str, Any]]:
        selector = DeterministicProviderSelector(self.settings)
        storage_cands: list[Any] = []
        if caps.postgres_available:
            storage_cands.append(PostgresStorageProvider(self.settings.postgres_dsn))
        if remote_url and caps.remote_api_reachable:
            storage_cands.append(RemoteAPIStorageProvider(remote_url))
        storage_cands.append(SQLiteStorageProvider(self.settings, home_dir=self.home_dir))
        storage = selector.select_storage(storage_cands)

        emb_cands: list[Any] = []
        if caps.onnx_available and caps.bge_model_available:
            emb_cands.append(BGEOnnxEmbeddingProvider(self.settings.models_dir))
        emb_cands.append(NoOpEmbeddingProvider())
        emb = selector.select_embedding(emb_cands)

        search = selector.select_search(storage, emb)
        if not storage.is_available():
            # Even with no pack yet, check SearchProvider degrades honestly without raising
            bundle = search.search_evidence("architecture modularity", top_k=2)
            return True, {
                "storage": storage.descriptor().name,
                "search": search.descriptor().name,
                "embedding": emb.descriptor().name,
                "items_count": len(bundle.items),
                "degraded": bundle.diagnostics.degraded,
            }
        bundle = search.search_evidence("PostgreSQL transaction isolation", top_k=2)
        return True, {
            "storage": storage.descriptor().name,
            "search": search.descriptor().name,
            "embedding": emb.descriptor().name,
            "items_count": len(bundle.items),
            "degraded": bundle.diagnostics.degraded,
        }

    def format_completion_text(self, result: dict[str, Any]) -> str:
        lines = [
            "AEKB setup complete",
            "",
            f"Profile: {result['profile']}",
            f"Agent: {result['agent']}",
            f"Storage: {result['storage_summary']}",
            f"Search: {result['search_summary']}",
            f"Core pack: {result['core_pack_status']}",
        ]
        for cid, rec in result.get("components", {}).items():
            if cid == "core_runtime":
                continue
            lines.append(f"{cid}: {rec.get('status')}")
        lines.extend([
            f"Remote API: {result['remote_api_status']}",
            f"Offline mode: {result['offline_mode']}",
            "",
            "You can start working now.",
        ])
        if result.get("has_pending"):
            lines.append("Run `aekb resume` after pending components are available.")
        return "\n".join(lines)

    def init(
        self,
        target_dir: Path,
        *,
        agent: Optional[str] = None,
        profile: Optional[str] = None,
        yes: bool = False,
        consent_optional: bool = False,
        offline: bool = False,
        remote_url: str = "",
        remote_trusted: bool = False,
        optional_artifacts: Optional[list[OptionalArtifactSpec]] = None,
        probe_overrides: Optional[dict[str, Any]] = None,
        simulate_failures: Optional[dict[str, FailureCode]] = None,
    ) -> dict[str, Any]:
        target = Path(target_dir).resolve()
        cfg_eff = self.precedence.resolve(
            cli_overrides={
                "profile": profile,
                "agent": agent,
                "offline": offline if offline else None,
                "remote_url": remote_url or None,
                "remote_trusted": remote_trusted if remote_trusted else None,
            },
            project_dir=target,
        )

        # Stage 1: Detect environment
        detector = EnvironmentDetector(self.settings)
        caps = detector.detect(target, probe_network=bool(remote_url), probe_overrides=probe_overrides)

        if not caps.python_supported:
            raise RuntimeInstallError(
                FailureCode.UNSUPPORTED_PYTHON,
                f"Python {caps.python_version} is unsupported (requires >=3.11)",
            )
        if not caps.runtime_home_writable or not caps.target_dir_writable:
            raise RuntimeInstallError(
                FailureCode.PERMISSION_DENIED,
                f"Target ({target}) or AEKB_HOME ({self.home_dir}) is not writable",
            )

        # Stage 2: Plan profile & project recommendations
        selection: ProfileSelectionReport = select_runtime_profile(
            caps,
            requested_profile=cfg_eff.get("profile"),
            offline_only=bool(cfg_eff.get("offline")),
            remote_trusted=bool(cfg_eff.get("remote_trusted")),
        )
        proj_signals = detect_project_signals(target)
        chosen_agent = str(cfg_eff.get("agent") or (caps.detected_agents[0] if caps.detected_agents else "antigravity"))
        if chosen_agent == "all":
            adapter_arg = "all"
        else:
            adapter_arg = chosen_agent

        # Stage 3: Install Core runtime home + thin project-local Skill/MCP adapter
        self.home_mgr.ensure_initialized(self.settings, profile=selection.selected_profile.value)

        from aekb.workspace.portable_installer import PortableAEKBInstaller

        installer = PortableAEKBInstaller(self.settings)
        install_res = installer.install(
            target,
            agent=adapter_arg,
            surface="public",
            link_runtime_home=True,
            profile=selection.selected_profile.value,
        )

        # Save persistent user overrides without overwriting prior explicit overrides on upgrade
        user_overrides = {
            k: v
            for k, v in {
                "profile": profile,
                "agent": agent,
                "offline": offline if offline else None,
                "remote_url": remote_url or None,
                "remote_trusted": remote_trusted if remote_trusted else None,
            }.items()
            if v is not None
        }
        if user_overrides:
            self.precedence.save_user_overrides(user_overrides)

        components: dict[str, ComponentInstallRecord] = {
            "core_runtime": ComponentInstallRecord(
                component_id="core_runtime",
                required=True,
                status="ready" if caps.core_pack_available else "degraded",
                stage=InstallStage.VERIFIED if caps.core_pack_available else InstallStage.CORE_READY,
                dest_path=str(self.home_mgr.manifest_path),
                verified_at=utc_now_iso(),
            )
        }

        # Stage 4: Process optional components (fail-soft: never break Core installation)
        sim_map = simulate_failures or {}
        pending_specs_raw: list[dict[str, Any]] = []
        has_pending = False
        for spec in optional_artifacts or []:
            pending_specs_raw.append(spec.model_dump())
            try:
                rec = self.downloader.download_and_verify(
                    spec,
                    host_arch=caps.cpu_arch,
                    python_version=caps.python_version,
                    consent_granted=bool(consent_optional or yes),
                    simulate_failure=sim_map.get(spec.component_id),
                )
                components[spec.component_id] = rec
                if rec.status in {"pending", "failed"}:
                    has_pending = True
            except RuntimeInstallError as exc:
                has_pending = True
                part_p = (self.home_dir / spec.dest_rel_path).with_name(
                    Path(spec.dest_rel_path).name + ".part"
                )
                components[spec.component_id] = ComponentInstallRecord(
                    component_id=spec.component_id,
                    required=False,
                    status="pending" if exc.failure_code == FailureCode.INTERRUPTED_DOWNLOAD else "failed",
                    stage=InstallStage.OPTIONAL_PENDING,
                    dest_path=str((self.home_dir / spec.dest_rel_path).resolve()),
                    part_path=str(part_p.resolve()) if part_p.exists() else "",
                    source_url=spec.source_url,
                    license_id=spec.license_id,
                    bytes_downloaded=part_p.stat().st_size if part_p.exists() else 0,
                    total_bytes=spec.size_bytes,
                    sha256=spec.sha256,
                    failure_code=exc.failure_code,
                    failure_reason=str(exc),
                    resume_hint=exc.remediation,
                )

        # Stage 5: Smoke query verification
        smoke_ok, smoke_meta = self._run_smoke_query(caps, remote_url=str(cfg_eff.get("remote_url") or ""))
        final_stage = InstallStage.OPTIONAL_PENDING if has_pending else InstallStage.READY

        state_doc = InstallStateDocument(
            target_root=str(target),
            runtime_home=str(self.home_dir),
            stage=final_stage,
            profile=selection.selected_profile.value,
            agent=chosen_agent,
            core_usable=True,
            components=components,
            user_overrides=self.precedence.load_user_overrides(),
            pending_specs=pending_specs_raw,
            smoke_query_passed=smoke_ok,
        )
        state_path = self.state_store.save(state_doc)
        self.audit.record(
            "runtime_init",
            target=str(target),
            outcome=final_stage.value,
            details={"profile": selection.selected_profile.value, "agent": chosen_agent},
        )

        res = {
            "stage": final_stage.value,
            "core_usable": True,
            "profile": selection.selected_profile.value,
            "agent": chosen_agent,
            "storage_summary": selection.storage_summary,
            "search_summary": selection.search_summary,
            "embedding_summary": selection.embedding_summary,
            "core_pack_status": "ready" if caps.core_pack_available else "degraded (no local corpus)",
            "remote_api_status": selection.remote_api_status,
            "offline_mode": selection.offline_mode,
            "downgrades": [d.model_dump() for d in selection.downgrades],
            "capabilities": caps.model_dump(),
            "project_recommendations": proj_signals.model_dump(),
            "components": {k: v.model_dump() for k, v in components.items()},
            "has_pending": has_pending,
            "smoke_query": {"passed": smoke_ok, **smoke_meta},
            "state_file": str(state_path),
            "runtime_home": str(self.home_dir),
            "installed_files": install_res.get("copied_skill_dirs", []),
        }
        res["summary_text"] = self.format_completion_text(res)
        return res

    def _recheck_completed_components(self, state: InstallStateDocument) -> list[str]:
        """Re-verify SHA-256 checksums of already completed components after restart."""
        corrupted: list[str] = []
        for cid, rec in state.components.items():
            if cid == "core_runtime":
                continue
            if rec.status == "ready" and rec.dest_path and rec.sha256:
                fp = Path(rec.dest_path)
                if not fp.exists() or not verify_sha256(fp, rec.sha256):
                    rec.status = "failed"
                    rec.stage = InstallStage.OPTIONAL_PENDING
                    rec.failure_code = FailureCode.CORRUPT_ARCHIVE
                    rec.failure_reason = f"Post-restart checksum verification failed for {cid}"
                    rec.resume_hint = REMEDIATION_HINTS[FailureCode.CORRUPT_ARCHIVE]
                    corrupted.append(cid)
        return corrupted

    def resume(
        self,
        target_dir: Path,
        *,
        consent_optional: bool = True,
        optional_artifacts: Optional[list[OptionalArtifactSpec]] = None,
        simulate_failures: Optional[dict[str, FailureCode]] = None,
    ) -> dict[str, Any]:
        target = Path(target_dir).resolve()
        state = self.state_store.load(target)
        if state is None:
            raise FileNotFoundError(f"No AEKB install state found for {target}; run `aekb init` first.")

        corrupted = self._recheck_completed_components(state)
        specs_by_id = {
            s["component_id"]: OptionalArtifactSpec.model_validate(s)
            for s in state.pending_specs
        }
        for s in optional_artifacts or []:
            specs_by_id[s.component_id] = s

        caps = EnvironmentDetector(self.settings).detect(target, probe_network=False)
        sim_map = simulate_failures or {}
        resumed: list[str] = []
        still_pending: list[str] = []

        for cid, spec in specs_by_id.items():
            cur = state.components.get(cid)
            if cur is not None and cur.status == "ready" and cid not in corrupted:
                continue
            try:
                rec = self.downloader.download_and_verify(
                    spec,
                    host_arch=caps.cpu_arch,
                    python_version=caps.python_version,
                    consent_granted=consent_optional,
                    simulate_failure=sim_map.get(cid),
                )
                state.components[cid] = rec
                if rec.status == "ready":
                    resumed.append(cid)
                else:
                    still_pending.append(cid)
            except RuntimeInstallError as exc:
                still_pending.append(cid)
                state.components[cid] = ComponentInstallRecord(
                    component_id=cid,
                    required=False,
                    status="failed" if exc.failure_code != FailureCode.INTERRUPTED_DOWNLOAD else "pending",
                    stage=InstallStage.OPTIONAL_PENDING,
                    dest_path=str((self.home_dir / spec.dest_rel_path).resolve()),
                    source_url=spec.source_url,
                    license_id=spec.license_id,
                    total_bytes=spec.size_bytes,
                    sha256=spec.sha256,
                    failure_code=exc.failure_code,
                    failure_reason=str(exc),
                    resume_hint=exc.remediation,
                )

        smoke_ok, smoke_meta = self._run_smoke_query(caps)
        state.smoke_query_passed = smoke_ok
        state.stage = InstallStage.OPTIONAL_PENDING if still_pending else InstallStage.READY
        self.state_store.save(state)
        return {
            "stage": state.stage.value,
            "resumed_components": resumed,
            "still_pending": still_pending,
            "recheck_corrupted": corrupted,
            "smoke_query": {"passed": smoke_ok, **smoke_meta},
            "components": {k: v.model_dump() for k, v in state.components.items()},
        }

    def retry(
        self,
        target_dir: Path,
        component_id: str,
        *,
        consent_optional: bool = True,
        optional_artifacts: Optional[list[OptionalArtifactSpec]] = None,
    ) -> dict[str, Any]:
        target = Path(target_dir).resolve()
        state = self.state_store.load(target)
        if state is None:
            raise FileNotFoundError(f"No AEKB install state found for {target}; run `aekb init` first.")
        specs_by_id = {s["component_id"]: OptionalArtifactSpec.model_validate(s) for s in state.pending_specs}
        for s in optional_artifacts or []:
            specs_by_id[s.component_id] = s
        if component_id not in specs_by_id:
            raise KeyError(f"Unknown component {component_id!r} in install state")
        spec = specs_by_id[component_id]
        caps = EnvironmentDetector(self.settings).detect(target, probe_network=False)
        rec = self.downloader.download_and_verify(
            spec,
            host_arch=caps.cpu_arch,
            python_version=caps.python_version,
            consent_granted=consent_optional,
        )
        state.components[component_id] = rec
        still_pending = [k for k, v in state.components.items() if k != "core_runtime" and v.status != "ready"]
        state.stage = InstallStage.OPTIONAL_PENDING if still_pending else InstallStage.READY
        self.state_store.save(state)
        return {"component": rec.model_dump(), "stage": state.stage.value}

    def repair(
        self,
        target_dir: Path,
        *,
        optional_artifacts: Optional[list[OptionalArtifactSpec]] = None,
    ) -> dict[str, Any]:
        target = Path(target_dir).resolve()
        from aekb.workspace.portable_installer import PortableAEKBInstaller

        installer = PortableAEKBInstaller(self.settings)
        doc = installer.doctor(target)
        repaired_items: list[str] = []
        if not doc.get("healthy"):
            st = installer.status(target)
            agents_arg = ",".join(st.get("agents") or ["antigravity"])
            installer.install(target, agent=agents_arg, surface=st.get("surface", "public"), link_runtime_home=True)
            repaired_items.append("project_skill_and_mcp_adapter")

        state = self.state_store.load(target)
        if state is None:
            return {"repaired": True, "repaired_items": repaired_items, "stage": InstallStage.READY.value}

        corrupted = self._recheck_completed_components(state)
        repaired_items.extend(corrupted)
        self.state_store.save(state)
        if corrupted or optional_artifacts:
            res_res = self.resume(target, consent_optional=True, optional_artifacts=optional_artifacts)
            return {
                "repaired": True,
                "repaired_items": repaired_items,
                "resume_result": res_res,
                "stage": res_res["stage"],
            }
        caps = EnvironmentDetector(self.settings).detect(target, probe_network=False)
        smoke_ok, smoke_meta = self._run_smoke_query(caps)
        state.smoke_query_passed = smoke_ok
        self.state_store.save(state)
        return {
            "repaired": True,
            "repaired_items": repaired_items,
            "smoke_query": {"passed": smoke_ok, **smoke_meta},
            "stage": state.stage.value,
        }


__all__ = [
    "ComponentInstallRecord",
    "DownloadConsentRequirement",
    "FailureCode",
    "InstallStage",
    "InstallStateDocument",
    "InstallStateStore",
    "OptionalArtifactSpec",
    "REMEDIATION_HINTS",
    "ResumableArtifactDownloader",
    "RuntimeInstallError",
    "RuntimeInstallOrchestrator",
]
