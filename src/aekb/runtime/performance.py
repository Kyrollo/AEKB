"""Phase 8 Warm engine registry, Agent context capping (3-5 items), and per-profile SLO measurement."""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from pydantic import BaseModel, ConfigDict, Field

from aekb.config import AEKBSettings
from aekb.domain.contracts import EvidenceBundle
from aekb.runtime.home import resolve_runtime_home
from aekb.runtime.providers import (
    BGEOnnxEmbeddingProvider,
    BM25FTS5SearchProvider,
    BasicTextSearchProvider,
    HybridSearchProvider,
    NoOpEmbeddingProvider,
    RemoteAPIStorageProvider,
    RemoteSearchProvider,
    SQLiteStorageProvider,
    SessionMemoryCacheProvider,
)

SLO_TARGETS: dict[str, dict[str, float]] = {
    "Lite": {"startup_ms": 3000.0, "search_p95_ms": 500.0},
    "Standard": {"startup_ms": 5000.0, "search_p95_ms": 250.0},
    "FastLocal": {"startup_ms": 5000.0, "search_p95_ms": 150.0},
    "Remote": {"startup_ms": 3000.0, "search_p95_ms": 1000.0},
}


def get_process_rss_mb() -> float:
    """Measure current process resident set size (MB) without third-party dependencies."""
    if sys.platform.startswith("win"):
        try:
            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = _PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
            k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            handle = ctypes.c_void_p(k32.GetCurrentProcess())
            fn = getattr(k32, "K32GetProcessMemoryInfo", None)
            if fn is None:
                fn = ctypes.WinDLL("psapi").GetProcessMemoryInfo
            fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS), ctypes.c_ulong]
            fn.restype = ctypes.c_int
            if fn(handle, ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024 * 1024), 2)
        except Exception:
            pass
    elif Path("/proc/self/statm").exists():
        try:
            parts = Path("/proc/self/statm").read_text(encoding="utf-8").split()
            pages = int(parts[1])
            page_sz = os.sysconf("SC_PAGE_SIZE")
            return round((pages * page_sz) / (1024 * 1024), 2)
        except Exception:
            pass
    try:
        import resource

        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        div = 1024 * 1024 if sys.platform == "darwin" else 1024
        return round(ru / div, 2)
    except Exception:
        return 0.0


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def limit_evidence_for_agent_context(bundle: EvidenceBundle, *, max_items: int = 5) -> EvidenceBundle:
    """Cap returned items to top 3-5 evidence entries for lean Agent context budgets."""
    cap = max(1, min(int(max_items), 5))
    if len(bundle.items) <= cap:
        return bundle
    capped = bundle.model_copy(deep=True)
    capped.items = capped.items[:cap]
    for idx, item in enumerate(capped.items, start=1):
        item.rank = idx
    return capped


class WarmEngineRegistry:
    """Keeps one warm engine/service per process keyed by (root_dir, index_version)."""

    _lock = threading.Lock()
    _instances: dict[tuple[str, str], Any] = {}

    @classmethod
    def get_or_create(
        cls,
        key: tuple[str, str],
        factory: Callable[[], Any],
    ) -> tuple[Any, bool]:
        with cls._lock:
            if key in cls._instances:
                return cls._instances[key], True
            inst = factory()
            cls._instances[key] = inst
            return inst, False

    @classmethod
    def clear(cls) -> None:
        with cls._lock:
            cls._instances.clear()


class ProfilePerformanceReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: str
    measured: bool = True
    startup_ms: float
    cache_miss_p50_ms: float
    cache_miss_p95_ms: float
    cache_hit_p50_ms: float
    cache_hit_p95_ms: float
    rss_mb: float
    disk_mb: float
    concurrency_qps: float
    slo_targets: dict[str, float] = Field(default_factory=dict)
    slo_met: bool = True
    slo_failures: list[str] = Field(default_factory=list)
    downgrade_notice: Optional[str] = None
    notes: list[str] = Field(default_factory=list)


class ProfilePerformanceMeasurer:
    """Measures startup, cache hit/miss latency, RSS, disk, and concurrency across runtime profiles."""

    DEFAULT_QUERIES: tuple[str, ...] = (
        "PostgreSQL MVCC snapshot isolation",
        "Transactional Outbox idempotency key",
        "Circuit breaker distributed systems resilience",
        "OWASP ASVS access control authorization",
        "SQLite FTS5 BM25 ranking",
        "OpenTelemetry distributed tracing span propagation",
    )

    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        self.settings = settings or AEKBSettings()
        self.home_dir = resolve_runtime_home(self.settings.runtime_home)

    def _measure_disk_mb(self, profile: str) -> float:
        if profile == "Remote":
            return 0.0
        paths: list[Path] = []
        if profile == "Lite":
            p = self.settings.packs_dir / "aekb-core-v1"
            if p.exists():
                paths.extend(f for f in p.rglob("*") if f.is_file())
        else:
            v37_dir = self.settings.indexes_dir / "v3_7"
            if v37_dir.exists():
                paths.extend(f for f in v37_dir.rglob("*") if f.is_file())
            elif self.settings.library_search_db.exists():
                paths.append(self.settings.library_search_db)
        total = sum(p.stat().st_size for p in paths if p.exists())
        return round(total / (1024 * 1024), 2)

    def measure_profile(
        self,
        profile: str,
        *,
        queries: Optional[list[str]] = None,
        remote_client: Optional[Any] = None,
        remote_url: str = "",
        concurrency: int = 4,
    ) -> ProfilePerformanceReport:
        q_list = list(queries or self.DEFAULT_QUERIES)
        targets = SLO_TARGETS.get(profile, SLO_TARGETS["Standard"])
        notes: list[str] = []

        t0 = time.perf_counter()
        if profile == "Lite":
            core_db = self.settings.packs_dir / "aekb-core-v1" / "library_search_v3_7.db"
            storage = SQLiteStorageProvider(
                self.settings,
                search_db_paths=[core_db] if core_db.exists() else None,
                home_dir=self.home_dir,
            )
            provider: Any = BM25FTS5SearchProvider(storage)
        elif profile == "Standard":
            storage = SQLiteStorageProvider(self.settings, home_dir=self.home_dir)
            provider = BM25FTS5SearchProvider(storage)
        elif profile == "FastLocal":
            storage = SQLiteStorageProvider(self.settings, home_dir=self.home_dir)
            emb = BGEOnnxEmbeddingProvider(self.settings.models_dir)
            provider = HybridSearchProvider(self.settings, storage, emb)
            # Warm one query as part of startup warm-engine check
            provider.search_evidence(q_list[0], top_k=5)
        elif profile == "Remote":
            if remote_client is None and not remote_url:
                return ProfilePerformanceReport(
                    profile=profile,
                    measured=False,
                    startup_ms=0.0,
                    cache_miss_p50_ms=0.0,
                    cache_miss_p95_ms=0.0,
                    cache_hit_p50_ms=0.0,
                    cache_hit_p95_ms=0.0,
                    rss_mb=get_process_rss_mb(),
                    disk_mb=0.0,
                    concurrency_qps=0.0,
                    slo_targets=targets,
                    slo_met=False,
                    slo_failures=["Remote endpoint not supplied"],
                    downgrade_notice="Remote profile unmeasured: no remote_url or client provided.",
                )
            provider = RemoteSearchProvider(
                RemoteAPIStorageProvider(remote_url, http_client=remote_client)
            )
        else:
            raise ValueError(f"Unsupported benchmark profile: {profile!r}")

        startup_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        # Cache-miss measurements (direct provider calls)
        cache = SessionMemoryCacheProvider(maxsize=128)
        miss_latencies: list[float] = []
        for q in q_list:
            qs = time.perf_counter()
            bundle = limit_evidence_for_agent_context(provider.search_evidence(q, top_k=5), max_items=5)
            miss_latencies.append((time.perf_counter() - qs) * 1000.0)
            cache.set(q, bundle.model_dump())

        # Cache-hit measurements
        hit_latencies: list[float] = []
        for q in q_list:
            qs = time.perf_counter()
            cached = cache.get(q)
            if cached is not None:
                _ = cached["bundle_id"]
            hit_latencies.append((time.perf_counter() - qs) * 1000.0)

        # Concurrency throughput
        t_conc = time.perf_counter()
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            list(pool.map(lambda q: provider.search_evidence(q, top_k=5), q_list))
        conc_elapsed = max(0.001, time.perf_counter() - t_conc)
        qps = round(len(q_list) / conc_elapsed, 2)

        miss_p50 = _percentile(miss_latencies, 50)
        miss_p95 = _percentile(miss_latencies, 95)
        hit_p50 = _percentile(hit_latencies, 50)
        hit_p95 = _percentile(hit_latencies, 95)

        slo_failures: list[str] = []
        if "startup_ms" in targets and startup_ms > targets["startup_ms"]:
            slo_failures.append(f"startup_ms {startup_ms} > target {targets['startup_ms']}")
        if "search_p95_ms" in targets and miss_p95 > targets["search_p95_ms"]:
            slo_failures.append(f"search_p95_ms {miss_p95} > target {targets['search_p95_ms']}")

        downgrade_notice: Optional[str] = None
        if slo_failures:
            downgrade_notice = (
                f"SLO miss for {profile}: {'; '.join(slo_failures)}. "
                f"Recommend downgrading to lower tier (e.g. Standard or Lite)."
            )

        return ProfilePerformanceReport(
            profile=profile,
            measured=True,
            startup_ms=startup_ms,
            cache_miss_p50_ms=miss_p50,
            cache_miss_p95_ms=miss_p95,
            cache_hit_p50_ms=hit_p50,
            cache_hit_p95_ms=hit_p95,
            rss_mb=get_process_rss_mb(),
            disk_mb=self._measure_disk_mb(profile),
            concurrency_qps=qps,
            slo_targets=targets,
            slo_met=len(slo_failures) == 0,
            slo_failures=slo_failures,
            downgrade_notice=downgrade_notice,
            notes=notes,
        )


__all__ = [
    "ProfilePerformanceMeasurer",
    "ProfilePerformanceReport",
    "SLO_TARGETS",
    "WarmEngineRegistry",
    "get_process_rss_mb",
    "limit_evidence_for_agent_context",
]
