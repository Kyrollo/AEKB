"""Immutable ResolvedIndexConfig, integrity verification, and atomic index switching (W1)."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from aekb.config import AEKBSettings, ensure_seeded_runtime_db, open_sqlite_ro
from aekb.domain.contracts import IndexFamily, RuntimeHealth, RuntimeStatus

ACTIVE_INDEX_FILENAME = "ACTIVE_INDEX.json"


@dataclass(frozen=True)
class ResolvedIndexConfig:
    """Single canonical resolved index configuration shared across MCP, CLI, API, and SDK."""

    requested_version: Optional[str]
    active_version: str
    index_id: str
    index_dir: Path
    manifest_path: Optional[Path]
    search_db_path: Path
    knowledge_platform_db_path: Path
    runtime_db_path: Path
    dense_vectors_path: Optional[Path]
    chunk_ids_path: Optional[Path]
    valid_mask_path: Optional[Path]
    model_id: str
    model_cache_dir: Optional[Path]
    embedding_dim: int
    query_prefix: str
    passage_prefix: str
    reranker_enabled: bool
    degraded: bool
    fallback_reasons: tuple[str, ...]
    offline_ready: bool

    def to_runtime_health(
        self,
        *,
        fts_available: bool = True,
        dense_available: bool = True,
        bge_model_available: Optional[bool] = None,
        rss_mb: Optional[float] = None,
        installed_packs: Optional[list[str]] = None,
        extra_checks: Optional[dict[str, bool]] = None,
    ) -> RuntimeHealth:
        """Convert this resolved index config into the versioned RuntimeHealth contract."""
        bge_ok = (
            self.offline_ready if self.active_version == IndexFamily.V3_7.value else False
        ) if bge_model_available is None else bge_model_available
        checks = {
            "search_db_exists": self.search_db_path.exists(),
            "platform_db_exists": self.knowledge_platform_db_path.exists(),
            "runtime_db_ready": self.runtime_db_path.exists(),
            "fts_available": fts_available,
            "dense_available": dense_available,
            "bge_model_available": bge_ok,
        }
        if extra_checks:
            checks.update(extra_checks)

        if not self.search_db_path.exists():
            status = RuntimeStatus.UNAVAILABLE
        elif self.degraded or not fts_available:
            status = RuntimeStatus.DEGRADED
        else:
            status = RuntimeStatus.HEALTHY

        return RuntimeHealth(
            status=status,
            requested_index=self.requested_version,
            active_index=self.active_version,
            index_id=self.index_id,
            degraded=self.degraded,
            fallback_reasons=list(self.fallback_reasons),
            offline_ready=self.offline_ready,
            bge_model_available=bge_ok,
            fts_available=fts_available,
            dense_available=dense_available,
            reranker_enabled=self.reranker_enabled,
            runtime_db_path=str(self.runtime_db_path),
            index_dir=str(self.index_dir),
            rss_mb=rss_mb,
            installed_packs=installed_packs or [],
            checks=checks,
        )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_requested_version(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    cleaned = raw.strip().upper().replace(".", "_")
    if not cleaned:
        return None
    if cleaned in {"V36", "3_6", "36"}:
        return IndexFamily.V3_6.value
    if cleaned in {"V37", "3_7", "37"}:
        return IndexFamily.V3_7.value
    return cleaned


def _has_local_bge_cache(models_dir: Path) -> bool:
    if not models_dir.exists():
        return False
    direct_repo = models_dir / "models--Qdrant--bge-small-en-v1.5-onnx-Q"
    if direct_repo.exists():
        return True
    return any(models_dir.glob("*bge-small-en-v1.5*"))


def _resolve_v37_dir(
    settings: AEKBSettings,
    v37_dir_override: Optional[Path] = None,
) -> Path:
    """Resolve active V3.7 candidate directory, preferring explicit override or staged candidate."""
    if v37_dir_override is not None:
        return Path(v37_dir_override)
    if getattr(settings, "v37_index_dir_override", None) is not None:
        return Path(settings.v37_index_dir_override)  # type: ignore[arg-type]
    cand_dir = settings.indexes_dir / "v3_7_candidate"
    if (cand_dir / "MANIFEST_V3_7.json").exists() or (cand_dir / ".BUILDING").exists():
        return cand_dir
    return settings.indexes_dir / "v3_7"


def _read_active_pointer(settings: AEKBSettings) -> Optional[str]:
    pointer_path = settings.indexes_dir / ACTIVE_INDEX_FILENAME
    if not pointer_path.exists():
        return None
    try:
        payload = json.loads(pointer_path.read_text(encoding="utf-8"))
        val = payload.get("active_version")
        return str(val) if val else None
    except Exception:
        return None


def verify_index_cryptographic_integrity(
    index_dir: Path, manifest_path: Path
) -> tuple[bool, list[str]]:
    """Verify SHA-256 digests of all declared V3.7 artifacts in manifest."""
    reasons: list[str] = []
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, [f"Failed to read manifest {manifest_path}: {exc}"]

    artifacts = manifest.get("artifacts", {})
    if not isinstance(artifacts, dict) or not artifacts:
        return False, [f"Manifest {manifest_path} missing artifacts map"]

    for name, meta in artifacts.items():
        if not isinstance(meta, dict):
            reasons.append(f"Artifact metadata malformed for {name}")
            continue
        rel_path = meta.get("rel_path")
        expected_sha = meta.get("sha256")
        if not rel_path or not expected_sha:
            reasons.append(f"Artifact {name} missing rel_path or sha256")
            continue
        artifact_path = (index_dir / str(rel_path)).resolve()
        if not artifact_path.exists():
            reasons.append(f"Missing artifact file: {artifact_path}")
            continue
        actual_sha = _sha256_file(artifact_path)
        if actual_sha != str(expected_sha):
            reasons.append(
                f"SHA-256 mismatch for {name} ({rel_path}): expected {expected_sha[:12]}..., got {actual_sha[:12]}..."
            )

    return len(reasons) == 0, reasons


def _validate_v37_artifacts(
    settings: AEKBSettings,
    *,
    verify_hashes: bool = False,
) -> tuple[bool, list[str], Optional[dict[str, Any]], Path]:
    v37_dir = _resolve_v37_dir(settings)
    reasons: list[str] = []

    if (v37_dir / ".BUILDING").exists():
        reasons.append("V3_7 build marker .BUILDING is present")
        return False, reasons, None, v37_dir

    manifest_path = v37_dir / "MANIFEST_V3_7.json"
    if not manifest_path.exists():
        reasons.append(f"V3_7 manifest missing: {manifest_path}")
        return False, reasons, None, v37_dir

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        reasons.append(f"Invalid V3_7 manifest JSON: {exc}")
        return False, reasons, None, v37_dir

    emb = manifest.get("embedding_model", {})
    dim = int(emb.get("dimension") or 0)
    query_prefix = str(emb.get("query_prefix") or "")
    if dim != 384:
        reasons.append(f"Unsupported V3_7 embedding dimension: {dim}")
    if query_prefix != "query: ":
        reasons.append(f"Invalid V3_7 query_prefix: {query_prefix!r}")

    artifacts = manifest.get("artifacts", {})
    required_keys = ("library_search_db", "aekb_platform_db", "doc_vecs", "chunk_ids", "valid_mask")
    resolved_paths: dict[str, Path] = {}
    for key in required_keys:
        meta = artifacts.get(key)
        if not isinstance(meta, dict) or not meta.get("rel_path"):
            reasons.append(f"Manifest missing required artifact {key}")
            continue
        path = (v37_dir / str(meta["rel_path"])).resolve()
        if not path.exists() or path.stat().st_size == 0:
            reasons.append(f"V3_7 artifact missing or empty: {path}")
            continue
        resolved_paths[key] = path

    if reasons:
        return False, reasons, None, v37_dir

    # Validate memmap shapes without loading arrays into RAM.
    try:
        doc_vecs = np.load(resolved_paths["doc_vecs"], mmap_mode="r")
        chunk_ids = np.load(resolved_paths["chunk_ids"], mmap_mode="r")
        valid_mask = np.load(resolved_paths["valid_mask"], mmap_mode="r")
        try:
            if doc_vecs.ndim != 2 or doc_vecs.shape[1] != dim:
                reasons.append(f"doc_vecs shape mismatch: {doc_vecs.shape}")
            expected_n = doc_vecs.shape[0]
            if chunk_ids.shape != (expected_n,):
                reasons.append(f"chunk_ids shape mismatch: {chunk_ids.shape} vs ({expected_n},)")
            if valid_mask.shape != (expected_n,):
                reasons.append(f"valid_mask shape mismatch: {valid_mask.shape} vs ({expected_n},)")
            if str(doc_vecs.dtype) != "float32":
                reasons.append(f"doc_vecs dtype mismatch: {doc_vecs.dtype}")
        finally:
            del doc_vecs, chunk_ids, valid_mask
    except Exception as exc:
        reasons.append(f"Failed mmap validation for V3_7 numpy artifacts: {exc}")

    # Verify V3_7 SQLite files are readable SQLite databases with expected tables
    for db_key, expected_table in (
        ("library_search_db", "passages"),
        ("aekb_platform_db", "knowledge_objects"),
    ):
        db_p = resolved_paths.get(db_key)
        if db_p is None:
            continue
        try:
            conn = open_sqlite_ro(db_p)
            try:
                tbl = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                    (expected_table,),
                ).fetchone()
                if not tbl:
                    reasons.append(f"{db_key} missing table {expected_table}")
            finally:
                conn.close()
        except Exception as exc:
            reasons.append(f"{db_key} failed SQLite check: {exc}")

    if not _has_local_bge_cache(settings.models_dir):
        reasons.append(f"Local BGE ONNX cache missing under {settings.models_dir}")

    if verify_hashes and not reasons:
        ok_hash, hash_reasons = verify_index_cryptographic_integrity(v37_dir, manifest_path)
        if not ok_hash:
            reasons.extend(hash_reasons)

    if reasons:
        return False, reasons, None, v37_dir
    return True, [], manifest, v37_dir


def _build_v36_config(
    settings: AEKBSettings,
    *,
    requested_version: Optional[str],
    degraded: bool,
    fallback_reasons: list[str],
) -> ResolvedIndexConfig:
    search_db = settings.library_search_db
    platform_db = settings.platform_db
    runtime_db = ensure_seeded_runtime_db(settings, knowledge_db_path=platform_db)
    npz_path = settings.semantic_vectors_npz if settings.semantic_vectors_npz.exists() else None
    offline_ready = search_db.exists()
    if not search_db.exists():
        degraded = True
        msg = f"V3_6 search DB missing: {search_db}"
        if msg not in fallback_reasons:
            fallback_reasons.append(msg)

    return ResolvedIndexConfig(
        requested_version=requested_version,
        active_version=IndexFamily.V3_6.value,
        index_id="IDX-20261206-FINAL-V3_6",
        index_dir=search_db.parent,
        manifest_path=None,
        search_db_path=search_db,
        knowledge_platform_db_path=platform_db,
        runtime_db_path=runtime_db,
        dense_vectors_path=npz_path,
        chunk_ids_path=None,
        valid_mask_path=None,
        model_id="LSA-SVD-256",
        model_cache_dir=None,
        embedding_dim=256,
        query_prefix="",
        passage_prefix="",
        reranker_enabled=False,
        degraded=degraded,
        fallback_reasons=tuple(fallback_reasons),
        offline_ready=offline_ready,
    )


def resolve_active_index_config(
    settings: AEKBSettings,
    requested_version: Optional[str] = None,
    *,
    verify_hashes: bool = False,
) -> ResolvedIndexConfig:
    """Resolve active AEKB index deterministically with fail-safe fallback to V3_6."""
    env_override = os.environ.get("AEKB_INDEX_VERSION", "").strip()
    pointer_version = _read_active_pointer(settings)

    raw_requested = requested_version if requested_version is not None else (env_override or pointer_version or IndexFamily.V3_6.value)
    normalized = _normalize_requested_version(raw_requested)

    # TempSettings tests overriding search/platform DB paths default cleanly to their injected stores unless V3_7 explicitly requested.
    custom_search_override = (
        getattr(settings, "library_search_db_override", None) is not None
        or type(settings).library_search_db is not AEKBSettings.library_search_db
    )
    if custom_search_override and requested_version is None and not env_override:
        return _build_v36_config(
            settings,
            requested_version=IndexFamily.V3_6.value,
            degraded=False,
            fallback_reasons=[],
        )

    if normalized not in {IndexFamily.V3_6.value, IndexFamily.V3_7.value}:
        return _build_v36_config(
            settings,
            requested_version=raw_requested,
            degraded=True,
            fallback_reasons=[f"Unsupported index version {raw_requested!r}; fell back to V3_6"],
        )

    if normalized == IndexFamily.V3_6.value:
        return _build_v36_config(
            settings,
            requested_version=IndexFamily.V3_6.value,
            degraded=False,
            fallback_reasons=[],
        )

    ok_v37, reasons, manifest, v37_dir = _validate_v37_artifacts(settings, verify_hashes=verify_hashes)
    if not ok_v37 or manifest is None:
        return _build_v36_config(
            settings,
            requested_version=IndexFamily.V3_7.value,
            degraded=True,
            fallback_reasons=reasons,
        )

    artifacts = manifest["artifacts"]
    emb = manifest["embedding_model"]
    platform_db = (v37_dir / artifacts["aekb_platform_db"]["rel_path"]).resolve()
    runtime_db = ensure_seeded_runtime_db(settings, knowledge_db_path=platform_db)

    return ResolvedIndexConfig(
        requested_version=IndexFamily.V3_7.value,
        active_version=IndexFamily.V3_7.value,
        index_id=str(manifest.get("manifest_id") or "IDX-20261208-V3_7"),
        index_dir=v37_dir,
        manifest_path=v37_dir / "MANIFEST_V3_7.json",
        search_db_path=(v37_dir / artifacts["library_search_db"]["rel_path"]).resolve(),
        knowledge_platform_db_path=platform_db,
        runtime_db_path=runtime_db,
        dense_vectors_path=(v37_dir / artifacts["doc_vecs"]["rel_path"]).resolve(),
        chunk_ids_path=(v37_dir / artifacts["chunk_ids"]["rel_path"]).resolve(),
        valid_mask_path=(v37_dir / artifacts["valid_mask"]["rel_path"]).resolve(),
        model_id=str(emb["model_id"]),
        model_cache_dir=settings.models_dir,
        embedding_dim=int(emb["dimension"]),
        query_prefix=str(emb["query_prefix"]),
        passage_prefix=str(emb.get("passage_prefix") or "passage: "),
        reranker_enabled=bool(manifest.get("reranker", {}).get("enabled", False)),
        degraded=False,
        fallback_reasons=(),
        offline_ready=True,
    )


def atomic_switch_active_index(
    settings: AEKBSettings,
    target_version: str,
    *,
    reason: str,
    evidence_path: str = "",
    verify_hashes: bool = True,
) -> dict[str, Any]:
    """Validate and atomically activate target index version via ACTIVE_INDEX.json."""
    normalized = _normalize_requested_version(target_version)
    if normalized not in {IndexFamily.V3_6.value, IndexFamily.V3_7.value}:
        raise ValueError(f"Unsupported index version: {target_version}")

    resolved = resolve_active_index_config(
        settings,
        requested_version=normalized,
        verify_hashes=verify_hashes,
    )
    if resolved.degraded or resolved.active_version != normalized:
        raise RuntimeError(
            f"Cannot activate {normalized}: validation failed ({'; '.join(resolved.fallback_reasons)})"
        )

    settings.indexes_dir.mkdir(parents=True, exist_ok=True)
    pointer_path = settings.indexes_dir / ACTIVE_INDEX_FILENAME
    previous_version = _read_active_pointer(settings) or IndexFamily.V3_6.value
    prior_history: list[dict[str, Any]] = []
    if pointer_path.exists():
        try:
            old_data = json.loads(pointer_path.read_text(encoding="utf-8"))
            if isinstance(old_data.get("history"), list):
                prior_history = list(old_data["history"])
        except Exception:
            prior_history = []

    now = datetime.now(timezone.utc).isoformat()
    prior_history.append(
        {
            "timestamp": now,
            "from_version": previous_version,
            "to_version": resolved.active_version,
            "index_id": resolved.index_id,
            "reason": reason,
            "evidence_path": evidence_path,
        }
    )
    payload = {
        "active_version": resolved.active_version,
        "previous_version": previous_version,
        "index_id": resolved.index_id,
        "updated_at": now,
        "reason": reason,
        "evidence_path": evidence_path,
        "history": prior_history[-50:],
    }
    tmp_path = pointer_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, pointer_path)
    return payload


def rollback_active_index(
    settings: AEKBSettings,
    *,
    reason: str = "rollback to V3_6 fallback",
) -> dict[str, Any]:
    """Atomically switch ACTIVE_INDEX.json back to V3_6."""
    return atomic_switch_active_index(
        settings,
        IndexFamily.V3_6.value,
        reason=reason,
        verify_hashes=False,
    )


__all__ = [
    "ACTIVE_INDEX_FILENAME",
    "ResolvedIndexConfig",
    "atomic_switch_active_index",
    "resolve_active_index_config",
    "rollback_active_index",
    "verify_index_cryptographic_integrity",
]
