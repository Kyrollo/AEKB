"""Service resilience: circuit breaker and fallback-wrapping storage provider."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

from aekb.observability.telemetry import log_structured_event, redact_sensitive
from aekb.runtime.contracts import ProviderDescriptor

_LOG = logging.getLogger("aekb.runtime.resilience")


class CircuitBreaker:
    """closed -> open (after N failures) -> half_open (after reset_timeout) -> closed on success."""

    def __init__(
        self,
        failure_threshold: int = 3,
        reset_timeout: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.reset_timeout = reset_timeout
        self._clock = clock
        self._failures = 0
        self._opened_at: Optional[float] = None
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        with self._lock:
            if self._opened_at is None:
                return "closed"
            if self._clock() - self._opened_at >= self.reset_timeout:
                return "half_open"
            return "open"

    def allow(self) -> bool:
        return self.state in {"closed", "half_open"}

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold:
                self._opened_at = self._clock()


class ResilientStorageProvider:
    """Wraps a primary StorageProvider with retry, circuit breaker, and fallback provider.

    Never raises for service failures: falls back and tags rows with `_fallback_reason`.
    """

    def __init__(
        self,
        primary: Any,
        fallback: Any,
        *,
        breaker: Optional[CircuitBreaker] = None,
        retries: int = 1,
        backoff_seconds: float = 0.05,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.breaker = breaker or CircuitBreaker()
        self.retries = max(0, retries)
        self.backoff_seconds = backoff_seconds
        self.last_fallback_reason: Optional[str] = None
        self.fallback_count = 0

    def _primary_ok(self) -> bool:
        if not self.breaker.allow():
            self.last_fallback_reason = "circuit_open"
            return False
        try:
            ok = bool(self.primary.is_available())
        except Exception as exc:  # noqa: BLE001
            self.last_fallback_reason = redact_sensitive(str(exc)).splitlines()[0]
            ok = False
        if ok:
            self.breaker.record_success()
        else:
            if self.last_fallback_reason in (None, "circuit_open"):
                self.last_fallback_reason = self.primary.descriptor().unavailable_reason or "primary_unavailable"
            self.breaker.record_failure()
        return ok

    def is_available(self) -> bool:
        return self._primary_ok() or bool(self.fallback.is_available())

    def descriptor(self) -> ProviderDescriptor:
        base = self.primary.descriptor() if self._primary_ok() else self.fallback.descriptor()
        return base.model_copy(
            update={
                "degraded": base.degraded or base.name != self.primary.descriptor().name,
                "limitations": [*base.limitations, f"breaker={self.breaker.state}"],
            }
        )

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        if self._primary_ok():
            err: Optional[Exception] = None
            for attempt in range(self.retries + 1):
                try:
                    out = getattr(self.primary, name)(*args, **kwargs)
                    self.breaker.record_success()
                    return out
                except KeyError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    err = exc
                    time.sleep(self.backoff_seconds * (attempt + 1))
            self.breaker.record_failure()
            self.last_fallback_reason = f"{type(err).__name__}: {redact_sensitive(str(err)).splitlines()[0]}"
        self.fallback_count += 1
        log_structured_event(_LOG, "storage_fallback", reason=self.last_fallback_reason or "unknown", op=name)
        out = getattr(self.fallback, name)(*args, **kwargs)
        if name == "query_passages":
            for r in out:
                r["_fallback_reason"] = self.last_fallback_reason
        return out

    def query_passages(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self._call("query_passages", *args, **kwargs)

    def get_passage(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._call("get_passage", *args, **kwargs)

    def get_source(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._call("get_source", *args, **kwargs)

    def health(self) -> dict[str, Any]:
        return {
            "provider": "resilient",
            "breaker": self.breaker.state,
            "primary": self.primary.descriptor().name,
            "primary_available": self._primary_ok(),
            "fallback": self.fallback.descriptor().name,
            "last_fallback_reason": self.last_fallback_reason,
            "fallback_count": self.fallback_count,
        }


def check_services(settings: Any) -> dict[str, Any]:
    """Report status/latency of every configured external service plus the fallback plan."""
    from aekb.runtime.providers import (
        DuckDBStorageProvider,
        PostgresStorageProvider,
        RedisCacheProvider,
        RemoteAPIStorageProvider,
        SQLiteStorageProvider,
    )

    report: dict[str, Any] = {}

    def _time(fn: Callable[[], Any]) -> tuple[Any, float]:
        t0 = time.perf_counter()
        try:
            v = fn()
        except Exception as exc:  # noqa: BLE001
            v = False
            report.setdefault("_errors", []).append(redact_sensitive(str(exc)).splitlines()[0])
        return v, round((time.perf_counter() - t0) * 1000.0, 1)

    sq = SQLiteStorageProvider(settings)
    ok, ms = _time(sq.is_available)
    report["sqlite"] = {"available": bool(ok), "latency_ms": ms, "role": "primary-fallback"}

    for name, prov, configured in (
        ("postgres", PostgresStorageProvider(settings.postgres_dsn), bool(settings.postgres_dsn)),
        ("duckdb", DuckDBStorageProvider(settings.duckdb_path), settings.duckdb_path is not None),
        ("redis", RedisCacheProvider(__import__("os").environ.get("AEKB_REDIS_URL", "")), bool(__import__("os").environ.get("AEKB_REDIS_URL"))),
        ("remote_api", RemoteAPIStorageProvider(settings.remote_api_url, api_token=settings.api_token), bool(settings.remote_api_url)),
    ):
        if not configured:
            report[name] = {"configured": False, "available": False, "reason": "not configured", "fallback": "sqlite"}
            continue
        ok, ms = _time(prov.is_available)
        desc = prov.descriptor()
        report[name] = {
            "configured": True,
            "available": bool(ok),
            "latency_ms": ms,
            "reason": None if ok else (desc.unavailable_reason or "unavailable"),
            "fallback": None if ok else "sqlite",
        }
    return report


__all__ = ["CircuitBreaker", "ResilientStorageProvider", "check_services"]
