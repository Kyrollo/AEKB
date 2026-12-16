"""Phase 7 Unified Evidence Fallback Chain: Session cache -> local index -> trusted remote API -> offline fallback."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Optional

from aekb.config import AEKBSettings
from aekb.domain.contracts import (
    EvidenceBundle,
    EvidenceDiagnostics,
    EvidenceQueryInfo,
    EvidenceSupportState,
)
from aekb.observability.telemetry import log_structured_event
from aekb.runtime.contracts import CacheProvider, SearchProvider
from aekb.runtime.providers import (
    BGEOnnxEmbeddingProvider,
    BasicTextSearchProvider,
    DeterministicProviderSelector,
    NoOpEmbeddingProvider,
    RemoteAPIStorageProvider,
    SQLiteStorageProvider,
    SessionMemoryCacheProvider,
)
from aekb.runtime.security import sanitize_evidence_bundle

_LOGGER = logging.getLogger("aekb.runtime.fallback")


class UnifiedEvidenceResolver:
    """Resolves EvidenceBundle across Session Cache -> Local Index -> Trusted Remote API -> Offline Fallback."""

    def __init__(
        self,
        settings: Optional[AEKBSettings] = None,
        *,
        cache: Optional[CacheProvider] = None,
        local_search: Optional[SearchProvider] = None,
        remote_storage: Optional[RemoteAPIStorageProvider] = None,
        offline_fallback: Optional[SearchProvider] = None,
        remote_timeout_seconds: float = 2.0,
        local_enabled: bool = True,
        offline_only: bool = False,
        remote_trusted: bool = False,
    ) -> None:
        self.settings = settings or AEKBSettings()
        self.cache: CacheProvider = cache or SessionMemoryCacheProvider()
        self.remote_timeout_seconds = max(0.05, float(remote_timeout_seconds))
        self.local_enabled = local_enabled
        self.offline_only = offline_only
        self.remote_trusted = remote_trusted

        self._sqlite_storage = SQLiteStorageProvider(self.settings, home_dir=self.settings.runtime_home)
        self._local_selector_degraded = False
        self._local_selector_reason: Optional[str] = None
        if local_search is not None:
            self.local_search: Optional[SearchProvider] = local_search
        elif local_enabled and self._sqlite_storage.is_available():
            sel = DeterministicProviderSelector(self.settings)
            emb = sel.select_embedding(
                [BGEOnnxEmbeddingProvider(self.settings.models_dir), NoOpEmbeddingProvider()]
            )
            self.local_search = sel.select_search(self._sqlite_storage, emb)
            degraded_reasons = [d.fallback_reason for d in sel.decisions if d.degraded and d.fallback_reason]
            if any(d.degraded for d in sel.decisions):
                self._local_selector_degraded = True
                self._local_selector_reason = "; ".join(degraded_reasons) or "local_search_provider_degraded"
        else:
            self.local_search = None

        if remote_storage is not None:
            self.remote_storage: Optional[RemoteAPIStorageProvider] = remote_storage
        elif self.settings.remote_api_url and remote_trusted and not offline_only:
            self.remote_storage = RemoteAPIStorageProvider(
                self.settings.remote_api_url,
                api_token=self.settings.api_token,
                timeout_seconds=self.remote_timeout_seconds,
            )
        else:
            self.remote_storage = None

        self.offline_fallback: SearchProvider = offline_fallback or BasicTextSearchProvider(
            self._sqlite_storage
        )

    @staticmethod
    def _cache_key(
        query: str,
        top_k: int,
        mode: str,
        domain: Optional[str],
        source_type: Optional[str],
        author: Optional[str],
        edition: Optional[str],
    ) -> str:
        raw = json.dumps(
            {
                "q": query,
                "k": top_k,
                "m": mode,
                "d": domain,
                "st": source_type,
                "a": author,
                "e": edition,
            },
            sort_keys=True,
        )
        return "eb:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def search_evidence(
        self,
        query: str,
        *,
        top_k: int = 6,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        author: Optional[str] = None,
        edition: Optional[str] = None,
        use_cache: bool = True,
    ) -> EvidenceBundle:
        key = self._cache_key(query, top_k, mode, domain, source_type, author, edition)

        # Tier 1: Session Cache
        if use_cache:
            cached = self.cache.get(key)
            if cached is not None:
                bundle = EvidenceBundle.model_validate(cached)
                bundle.diagnostics.cache_hit = True
                return sanitize_evidence_bundle(bundle)

        fallback_reasons: list[str] = []

        # Tier 2: Local Index
        if self.local_enabled and self.local_search is not None:
            try:
                bundle = self.local_search.search_evidence(
                    query,
                    top_k=top_k,
                    mode=mode,
                    domain=domain,
                    source_type=source_type,
                    author=author,
                    edition=edition,
                )
                if bundle.items or self.remote_storage is None or self.offline_only:
                    if self._local_selector_degraded:
                        bundle.diagnostics.degraded = True
                        bundle.diagnostics.fallback_used = True
                        if self._local_selector_reason:
                            existing_reason = bundle.diagnostics.fallback_reason
                            bundle.diagnostics.fallback_reason = (
                                f"{self._local_selector_reason}; {existing_reason}"
                                if existing_reason and self._local_selector_reason not in existing_reason
                                else (existing_reason or self._local_selector_reason)
                            )
                            if self._local_selector_reason not in bundle.diagnostics.warnings:
                                bundle.diagnostics.warnings.append(self._local_selector_reason)
                    elif bundle.diagnostics.degraded and not bundle.diagnostics.fallback_used:
                        bundle.diagnostics.fallback_used = True
                    bundle = sanitize_evidence_bundle(bundle)
                    if use_cache:
                        self.cache.set(key, bundle.model_dump())
                    return bundle
                fallback_reasons.append("local_index_returned_no_items")
            except Exception as exc:
                fallback_reasons.append(f"local_index_error: {exc}")
                log_structured_event(_LOGGER, "local_search_fallback", reason=str(exc))
        else:
            fallback_reasons.append("local_index_unavailable")

        # Tier 3: Trusted Remote API (with strict timeout)
        if self.remote_storage is not None and self.remote_trusted and not self.offline_only:
            try:
                bundle = self.remote_storage.search_evidence(
                    query,
                    top_k=top_k,
                    mode=mode,
                    domain=domain,
                    source_type=source_type,
                    author=author,
                    edition=edition,
                )
                bundle.diagnostics.cache_hit = False
                if fallback_reasons:
                    bundle.diagnostics.fallback_used = True
                    bundle.diagnostics.fallback_reason = "; ".join(fallback_reasons)
                bundle = sanitize_evidence_bundle(bundle)
                if use_cache:
                    self.cache.set(key, bundle.model_dump())
                return bundle
            except Exception as exc:
                fallback_reasons.append(f"remote_api_fallback: {type(exc).__name__}")
                log_structured_event(_LOGGER, "remote_api_timeout_or_error", error=str(exc))

        # Tier 4: Offline Fallback
        try:
            bundle = self.offline_fallback.search_evidence(
                query,
                top_k=top_k,
                mode="basic",
                domain=domain,
                source_type=source_type,
                author=author,
                edition=edition,
            )
            bundle.diagnostics.degraded = True
            bundle.diagnostics.fallback_used = True
            bundle.diagnostics.fallback_reason = "; ".join(fallback_reasons) or "offline_fallback"
            return sanitize_evidence_bundle(bundle)
        except Exception as exc:
            return EvidenceBundle(
                bundle_id="EB-FALLBACK-EMPTY",
                query=EvidenceQueryInfo(
                    raw_query=query,
                    normalized_query=" ".join((query or "").split()),
                    top_k=max(1, top_k),
                    mode=mode,
                ),
                support_state=EvidenceSupportState.INSUFFICIENT,
                support_summary="No local, remote, or offline evidence store available.",
                items=[],
                diagnostics=EvidenceDiagnostics(
                    degraded=True,
                    fallback_used=True,
                    fallback_reason="; ".join([*fallback_reasons, str(exc)]),
                    warnings=["All retrieval tiers unavailable."],
                ),
            )


__all__ = ["UnifiedEvidenceResolver"]
