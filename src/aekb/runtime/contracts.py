"""Phase 2 Capability Contracts and Protocol interfaces for AEKB Universal Runtime."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from aekb.domain.contracts import EvidenceBundle
from aekb.domain.models import utc_now_iso


class ProviderDescriptor(BaseModel):
    """Self-describing capability, resource, version, and limitation metadata for a provider."""

    model_config = ConfigDict(extra="forbid")

    name: str
    kind: str
    version: str = "1.0.0"
    capabilities: list[str] = Field(default_factory=list)
    resource_requirements: dict[str, Any] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)
    available: bool = True
    degraded: bool = False
    unavailable_reason: Optional[str] = None


class ProviderSelectionDecision(BaseModel):
    """Logged deterministic provider selection record."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    selected_provider: str
    candidates_evaluated: list[str] = Field(default_factory=list)
    degraded: bool = False
    fallback_reason: Optional[str] = None
    decided_at: str = Field(default_factory=utc_now_iso)


@runtime_checkable
class StorageProvider(Protocol):
    def descriptor(self) -> ProviderDescriptor: ...

    def is_available(self) -> bool: ...

    def query_passages(
        self,
        query: str,
        *,
        top_k: int = 8,
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        use_fts5: bool = True,
    ) -> list[dict[str, Any]]: ...

    def get_passage(self, passage_id: str, context_window: int = 1) -> dict[str, Any]: ...

    def get_source(self, source_id: str) -> dict[str, Any]: ...

    def health(self) -> dict[str, Any]: ...


@runtime_checkable
class SearchProvider(Protocol):
    def descriptor(self) -> ProviderDescriptor: ...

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
    ) -> EvidenceBundle: ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    def descriptor(self) -> ProviderDescriptor: ...

    def is_available(self) -> bool: ...

    def embed_query(self, text: str) -> Optional[np.ndarray]: ...

    def embed_documents(self, texts: list[str]) -> Optional[np.ndarray]: ...


@runtime_checkable
class PackProvider(Protocol):
    def descriptor(self) -> ProviderDescriptor: ...

    def list_packs(self) -> list[dict[str, Any]]: ...

    def install_pack(self, source: str | Path, **kwargs: Any) -> dict[str, Any]: ...

    def remove_pack(self, pack_id: str) -> dict[str, Any]: ...

    def verify_pack(self, pack_id: str) -> dict[str, Any]: ...

    def update_pack(self, pack_id: str, **kwargs: Any) -> dict[str, Any]: ...


@runtime_checkable
class DocumentParser(Protocol):
    def descriptor(self) -> ProviderDescriptor: ...

    def parse_document(self, file_path: Path, metadata: dict[str, Any]) -> list[dict[str, Any]]: ...


@runtime_checkable
class TransportProvider(Protocol):
    def descriptor(self) -> ProviderDescriptor: ...

    def is_available(self) -> bool: ...

    def send(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]: ...


@runtime_checkable
class CacheProvider(Protocol):
    def descriptor(self) -> ProviderDescriptor: ...

    def get(self, key: str) -> Optional[Any]: ...

    def set(self, key: str, value: Any, ttl_seconds: int = 300) -> None: ...

    def invalidate(self, prefix: str = "") -> int: ...

    def stats(self) -> dict[str, int]: ...


@runtime_checkable
class AgentAdapter(Protocol):
    def descriptor(self) -> ProviderDescriptor: ...

    def install(self, target_dir: Path, **kwargs: Any) -> dict[str, Any]: ...

    def update(self, target_dir: Path, **kwargs: Any) -> dict[str, Any]: ...

    def uninstall(self, target_dir: Path) -> dict[str, Any]: ...

    def doctor(self, target_dir: Path) -> dict[str, Any]: ...


__all__ = [
    "AgentAdapter",
    "CacheProvider",
    "DocumentParser",
    "EmbeddingProvider",
    "PackProvider",
    "ProviderDescriptor",
    "ProviderSelectionDecision",
    "SearchProvider",
    "StorageProvider",
    "TransportProvider",
]
