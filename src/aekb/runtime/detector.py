"""Phase 3 Cross-platform environment and capability detector."""

from __future__ import annotations

import ctypes
import importlib.util
import os
import platform
import shutil
import socket
import ssl
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from aekb.config import AEKBSettings
from aekb.retrieval.index_config import _has_local_bge_cache
from aekb.runtime.home import resolve_runtime_home
from aekb.runtime.providers import _sqlite_supports_fts5


class EnvironmentCapabilities(BaseModel):
    """Detected host, Python, database, vector/model, network, permissions, and agent capabilities."""

    model_config = ConfigDict(extra="forbid")

    os_name: str  # "windows" | "linux" | "macos"
    is_wsl: bool = False
    is_container: bool = False
    host_mode: str = "native"  # "native" | "wsl" | "container"
    cpu_arch: str = "x64"  # "x64" | "arm64" | "other"
    python_version: str
    python_supported: bool = True
    memory_total_mb: int = 4096
    memory_available_mb: int = 2048
    disk_free_mb: int = 4096
    sqlite_fts5_available: bool = True
    postgres_available: bool = False
    duckdb_available: bool = False
    docker_available: bool = False
    onnx_available: bool = False
    bge_model_available: bool = False
    core_pack_available: bool = False
    network_reachable: bool = False
    remote_api_configured: bool = False
    remote_api_reachable: bool = False
    tls_ok: bool = True
    proxy_configured: bool = False
    target_dir_writable: bool = True
    runtime_home_writable: bool = True
    detected_agents: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def _detect_os_name() -> str:
    plat = sys.platform.lower()
    if plat.startswith("win"):
        return "windows"
    if plat == "darwin":
        return "macos"
    return "linux"


def _detect_arch() -> str:
    m = platform.machine().lower()
    if m in {"x86_64", "amd64", "x64"}:
        return "x64"
    if m in {"arm64", "aarch64"}:
        return "arm64"
    return "other"


def _detect_wsl_and_container() -> tuple[bool, bool]:
    is_wsl = False
    is_container = False
    if _detect_os_name() == "linux":
        proc_ver = Path("/proc/version")
        if proc_ver.exists():
            txt = proc_ver.read_text(encoding="utf-8", errors="ignore").lower()
            is_wsl = "microsoft" in txt or "wsl" in txt
        if Path("/.dockerenv").exists():
            is_container = True
        else:
            cg = Path("/proc/1/cgroup")
            if cg.exists():
                cg_txt = cg.read_text(encoding="utf-8", errors="ignore").lower()
                is_container = any(tok in cg_txt for tok in ("docker", "kubepods", "containerd"))
    return is_wsl, is_container


def _detect_memory_mb() -> tuple[int, int]:
    os_name = _detect_os_name()
    if os_name == "windows":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return int(stat.ullTotalPhys // (1024 * 1024)), int(stat.ullAvailPhys // (1024 * 1024))
        except Exception:
            pass
    elif os_name == "linux":
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            vals: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split(":")
                if len(parts) == 2:
                    num_part = parts[1].strip().split()[0]
                    if num_part.isdigit():
                        vals[parts[0]] = int(num_part) // 1024
            tot = vals.get("MemTotal", 4096)
            avail = vals.get("MemAvailable", vals.get("MemFree", tot // 2))
            return tot, avail
    return 4096, 2048


def _is_dir_writable(path: Path) -> bool:
    try:
        probe_dir = path
        while not probe_dir.exists() and probe_dir.parent != probe_dir:
            probe_dir = probe_dir.parent
        if not probe_dir.exists():
            return False
        probe_file = probe_dir / f".aekb_write_probe_{os.getpid()}.tmp"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _probe_tcp(host: str, port: int, timeout: float = 0.8) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class EnvironmentDetector:
    """Detects host OS, resources, storage engines, models, network, and agent surfaces."""

    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        self.settings = settings or AEKBSettings()

    def detect(
        self,
        target_dir: Optional[Path] = None,
        *,
        probe_network: bool = False,
        probe_overrides: Optional[dict[str, Any]] = None,
    ) -> EnvironmentCapabilities:
        overrides = dict(probe_overrides or {})
        home_dir = resolve_runtime_home(self.settings.runtime_home)
        target = Path(target_dir).resolve() if target_dir else self.settings.root_dir.resolve()

        os_name = str(overrides.get("os_name") or _detect_os_name())
        is_wsl_real, is_cont_real = _detect_wsl_and_container()
        is_wsl = bool(overrides.get("is_wsl", is_wsl_real))
        is_container = bool(overrides.get("is_container", is_cont_real))
        host_mode = "container" if is_container else ("wsl" if is_wsl else "native")
        cpu_arch = str(overrides.get("cpu_arch") or _detect_arch())

        py_ver = str(overrides.get("python_version") or f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
        py_parts = tuple(int(x) for x in py_ver.split(".")[:2] if x.isdigit())
        py_supported = bool(overrides.get("python_supported", py_parts >= (3, 11)))

        mem_tot, mem_avail = _detect_memory_mb()
        mem_tot = int(overrides.get("memory_total_mb", mem_tot))
        mem_avail = int(overrides.get("memory_available_mb", mem_avail))

        disk_anchor = target if target.exists() else home_dir
        while not disk_anchor.exists() and disk_anchor.parent != disk_anchor:
            disk_anchor = disk_anchor.parent
        try:
            disk_mb = int(shutil.disk_usage(disk_anchor).free // (1024 * 1024))
        except OSError:
            disk_mb = 0
        disk_mb = int(overrides.get("disk_free_mb", disk_mb))

        fts5 = bool(overrides.get("sqlite_fts5_available", _sqlite_supports_fts5()))
        pg_drv = importlib.util.find_spec("psycopg") is not None or importlib.util.find_spec("psycopg2") is not None
        pg_dsn = bool((self.settings.postgres_dsn or os.environ.get("AEKB_POSTGRES_DSN", "")).strip())
        pg_avail = bool(overrides.get("postgres_available", pg_drv and pg_dsn))

        duck_avail = bool(
            overrides.get(
                "duckdb_available",
                importlib.util.find_spec("duckdb") is not None and self.settings.duckdb_path is not None,
            )
        )
        docker_avail = bool(overrides.get("docker_available", shutil.which("docker") is not None))
        onnx_avail = bool(
            overrides.get(
                "onnx_available",
                importlib.util.find_spec("onnxruntime") is not None and importlib.util.find_spec("fastembed") is not None,
            )
        )
        bge_avail = bool(
            overrides.get(
                "bge_model_available",
                _has_local_bge_cache(self.settings.models_dir) or _has_local_bge_cache(home_dir / "models"),
            )
        )
        core_pack = bool(
            overrides.get(
                "core_pack_available",
                (self.settings.packs_dir / "aekb-core-v1" / "PACK_MANIFEST.json").exists()
                or (home_dir / "packs" / "aekb-core-v1" / "PACK_MANIFEST.json").exists()
                or self.settings.library_search_db.exists()
                or (self.settings.indexes_dir / "v3_7" / "MANIFEST_V3_7.json").exists(),
            )
        )

        proxy_cfg = bool(
            overrides.get(
                "proxy_configured",
                any(os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")),
            )
        )
        api_url = (self.settings.remote_api_url or os.environ.get("AEKB_API_URL", "")).strip()
        remote_cfg = bool(overrides.get("remote_api_configured", bool(api_url)))

        net_ok = bool(overrides.get("network_reachable", False))
        remote_reach = bool(overrides.get("remote_api_reachable", False))
        tls_ok = bool(overrides.get("tls_ok", True))

        if probe_network and "network_reachable" not in overrides:
            if api_url:
                parsed = urllib.parse.urlsplit(api_url)
                host = parsed.hostname or ""
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                if host:
                    remote_reach = _probe_tcp(host, port, timeout=1.0)
                    net_ok = remote_reach
                    if parsed.scheme == "https" and remote_reach:
                        try:
                            ctx = ssl.create_default_context()
                            with socket.create_connection((host, port), timeout=1.0) as sock:
                                with ctx.wrap_socket(sock, server_hostname=host):
                                    tls_ok = True
                        except Exception:
                            tls_ok = False
            else:
                net_ok = _probe_tcp("1.1.1.1", 443, timeout=0.6)

        agents: list[str] = []
        if "detected_agents" in overrides:
            agents = list(overrides["detected_agents"])
        else:
            if (target / ".agents").exists() or shutil.which("antigravity"):
                agents.append("antigravity")
            if (target / ".claude").exists() or (target / ".mcp.json").exists() or shutil.which("claude"):
                agents.append("claude-code")
            if (target / ".codex").exists() or shutil.which("codex"):
                agents.append("codex")
            if not agents:
                agents.append("antigravity")

        return EnvironmentCapabilities(
            os_name=os_name,
            is_wsl=is_wsl,
            is_container=is_container,
            host_mode=host_mode,
            cpu_arch=cpu_arch,
            python_version=py_ver,
            python_supported=py_supported,
            memory_total_mb=mem_tot,
            memory_available_mb=mem_avail,
            disk_free_mb=disk_mb,
            sqlite_fts5_available=fts5,
            postgres_available=pg_avail,
            duckdb_available=duck_avail,
            docker_available=docker_avail,
            onnx_available=onnx_avail,
            bge_model_available=bge_avail,
            core_pack_available=core_pack,
            network_reachable=net_ok,
            remote_api_configured=remote_cfg,
            remote_api_reachable=remote_reach,
            tls_ok=tls_ok,
            proxy_configured=proxy_cfg,
            target_dir_writable=bool(overrides.get("target_dir_writable", _is_dir_writable(target))),
            runtime_home_writable=bool(overrides.get("runtime_home_writable", _is_dir_writable(home_dir))),
            detected_agents=agents,
        )


__all__ = ["EnvironmentCapabilities", "EnvironmentDetector"]
