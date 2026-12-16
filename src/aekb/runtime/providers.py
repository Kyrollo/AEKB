"""Phase 2 Provider implementations and deterministic selection for AEKB Universal Runtime."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
import numpy as np

from aekb.config import AEKBSettings, open_sqlite_ro
from aekb.domain.contracts import (
    EvidenceBundle,
    EvidenceDiagnostics,
    EvidenceItem,
    EvidenceProvenance,
    EvidenceQuality,
    EvidenceQueryInfo,
    EvidenceRetrievalMeta,
    EvidenceSupportState,
    KnowledgeTypeTag,
)
from aekb.ingestion.factory import IncrementalKnowledgeFactory, SourceSpec, validate_remote_source_url
from aekb.observability.telemetry import log_structured_event, redact_sensitive
from aekb.retrieval.index_config import ResolvedIndexConfig, _has_local_bge_cache, resolve_active_index_config
from aekb.retrieval.orchestrator import RetrievalOrchestrator
from aekb.retrieval.v37_engine import BGEQueryEmbedder
from aekb.runtime.contracts import (
    AgentAdapter,
    CacheProvider,
    DocumentParser,
    EmbeddingProvider,
    PackProvider,
    ProviderDescriptor,
    ProviderSelectionDecision,
    SearchProvider,
    StorageProvider,
    TransportProvider,
)
from aekb.runtime.home import resolve_runtime_home
from aekb.runtime.security import sanitize_evidence_text

_LOGGER = logging.getLogger("aekb.runtime.providers")
_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}", re.IGNORECASE)


def _sqlite_supports_fts5() -> bool:
    conn = sqlite3.connect(":memory:")
    try:
        opts = {str(r[0]).upper() for r in conn.execute("PRAGMA compile_options").fetchall()}
        if "ENABLE_FTS5" in opts:
            return True
        conn.execute("CREATE VIRTUAL TABLE _fts5_chk USING fts5(body)")
        return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _open_sqlite_ro(db_path: Path) -> sqlite3.Connection:
    return open_sqlite_ro(db_path, timeout=15.0)


def _fts5_query_expr(query: str) -> str:
    tokens = [t for t in _TOKEN_RE.findall(query or "") if len(t) >= 2]
    if not tokens:
        return ""
    uniq: list[str] = []
    seen: set[str] = set()
    for tok in tokens[:10]:
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            uniq.append(f'"{low}"')
    return " OR ".join(uniq)


def _row_to_evidence_item(
    row: dict[str, Any],
    *,
    rank: int,
    index_version: str,
    index_id: str,
    retrieval_method: str,
    bm25_score: float = 0.0,
    bm25_rank: Optional[int] = None,
    dense_score: float = 0.0,
    dense_rank: Optional[int] = None,
    fusion_score: float = 0.0,
    confidence: float = 0.0,
) -> EvidenceItem:
    sid = str(row.get("source_id") or "UNKNOWN")
    cid = int(row.get("chunk_id") or rank)
    pid = str(row.get("passage_id") or f"{sid}::chunk_{cid}")
    title = str(row.get("title") or sid)
    chap = str(row.get("chapter_title") or "")
    sec = str(row.get("section_title") or "")
    section_path = f"{chap} > {sec}".strip(" >")
    cleaned, _ = sanitize_evidence_text(str(row.get("passage_text") or ""))

    raw_ps = row.get("page_start")
    raw_pe = row.get("page_end")
    page_verified = raw_ps is not None and int(raw_ps) >= 1
    page_start = int(raw_ps) if page_verified else None
    page_end = (
        int(raw_pe)
        if (page_start is not None and raw_pe is not None and int(raw_pe) >= page_start)
        else page_start
    )

    ktype_raw = str(row.get("source_type") or "passage").lower()
    ktype = KnowledgeTypeTag(ktype_raw) if ktype_raw in {t.value for t in KnowledgeTypeTag} else KnowledgeTypeTag.PASSAGE

    return EvidenceItem(
        rank=rank,
        passage_id=pid,
        content=cleaned,
        provenance=EvidenceProvenance(
            source_id=sid,
            work_id=f"WORK-{sid}",
            edition_id=f"{sid}::{row.get('edition') or '1.0'}",
            chapter_id=f"{sid}::ch_{hashlib.md5(chap.encode('utf-8')).hexdigest()[:8]}",
            section_id=pid,
            passage_id=pid,
            title=title,
            author=str(row.get("authors") or ""),
            published_at="",
            edition=str(row.get("edition") or ""),
            license_id=str(row.get("license") or "unknown"),
            rights_status="verified",
            file_path=str(row.get("file_path") or ""),
            provenance_uri=str(row.get("official_url") or row.get("file_path") or ""),
            section_path=section_path,
            page_start=page_start,
            page_end=page_end,
            page_verified=page_verified,
            page_extraction_method="page_marker" if page_verified else "none",
            citation=f"{title} ({sid}, {section_path or 'Section'}) [{pid}]",
        ),
        retrieval=EvidenceRetrievalMeta(
            index_version=index_version,
            index_id=index_id,
            retrieval_method=retrieval_method,
            bm25_score=round(float(bm25_score), 4),
            bm25_rank=bm25_rank,
            dense_score=round(float(dense_score), 4),
            dense_rank=dense_rank,
            fusion_score=round(float(fusion_score), 6),
            reranker_applied=False,
            reranker_score=None,
            confidence=round(min(1.0, max(0.0, float(confidence))), 4),
            kg_expanded=False,
            kg_terms_added=[],
        ),
        quality=EvidenceQuality(
            domain=str(row.get("domain") or ""),
            subdomain="",
            domain_scope=str(row.get("scope_class") or "software_primary"),
            quality_class="primary_source",
            knowledge_type=ktype,
            sanitized=True,
        ),
        is_agent_reasoning=False,
    )


def _rows_to_bundle(
    rows: list[dict[str, Any]],
    *,
    query: str,
    top_k: int,
    mode: str,
    domain: Optional[str],
    source_type: Optional[str],
    index_version: str,
    index_id: str,
    retrieval_method: str,
    degraded: bool,
    fallback_used: bool,
    fallback_reason: Optional[str],
    elapsed_ms: float,
    warnings: Optional[list[str]] = None,
) -> EvidenceBundle:
    items: list[EvidenceItem] = []
    for idx, row in enumerate(rows[: max(1, top_k)], start=1):
        score = float(row.get("_score") or 0.0)
        bm25_sc = float(row.get("_bm25_score") or (score if retrieval_method == "bm25_fts5" else 0.0))
        conf = float(row.get("_confidence") or min(0.95, max(0.15, score / (score + 1.0) if score > 0 else 0.25)))
        items.append(
            _row_to_evidence_item(
                row,
                rank=idx,
                index_version=index_version,
                index_id=index_id,
                retrieval_method=retrieval_method,
                bm25_score=bm25_sc,
                bm25_rank=idx if retrieval_method == "bm25_fts5" else None,
                dense_score=float(row.get("_dense_score") or 0.0),
                dense_rank=None,
                fusion_score=score,
                confidence=conf,
            )
        )

    if not items:
        state = EvidenceSupportState.INSUFFICIENT
        summary = "No verified matching passages found in the active storage provider."
    elif degraded or items[0].retrieval.confidence < 0.45:
        state = EvidenceSupportState.PARTIAL
        summary = f"Retrieved {len(items)} passages via {retrieval_method}."
    else:
        state = EvidenceSupportState.DIRECT
        summary = f"Retrieved {len(items)} source-grounded passages via {retrieval_method}."

    filters: dict[str, Any] = {}
    if domain:
        filters["domain"] = domain
    if source_type:
        filters["source_type"] = source_type

    return EvidenceBundle(
        bundle_id=f"EB-{uuid.uuid4().hex[:12].upper()}",
        query=EvidenceQueryInfo(
            raw_query=query,
            normalized_query=" ".join((query or "").split()),
            detected_symbols=[],
            filters_applied=filters,
            top_k=max(1, top_k),
            mode=mode,
        ),
        support_state=state,
        support_summary=summary,
        items=items,
        related_entities=[],
        diagnostics=EvidenceDiagnostics(
            total_candidates_bm25=len(rows) if retrieval_method in {"bm25_fts5", "hybrid_rrf"} else 0,
            total_candidates_dense=0,
            total_after_filter=len(items),
            deduplicated_count=0,
            cache_hit=False,
            degraded=degraded,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
            stage_timings_ms={"total_ms": round(elapsed_ms, 2)},
            warnings=list(warnings or []),
        ),
    )


# ---------------------------------------------------------------------------
# Storage Providers
# ---------------------------------------------------------------------------


class SQLiteStorageProvider:
    """SQLite + optional FTS5 storage provider covering active index, packs, and user library."""

    def __init__(
        self,
        settings: Optional[AEKBSettings] = None,
        *,
        search_db_paths: Optional[list[Path]] = None,
        home_dir: Optional[Path] = None,
        force_disable_fts5: bool = False,
    ) -> None:
        self.settings = settings or AEKBSettings()
        self.home_dir = resolve_runtime_home(home_dir or self.settings.runtime_home)
        self._explicit_db_paths = [Path(p) for p in search_db_paths] if search_db_paths is not None else None
        self._force_disable_fts5 = force_disable_fts5
        self._fts5_compiled = _sqlite_supports_fts5() and not force_disable_fts5

    def _candidate_db_paths(self) -> list[Path]:
        if self._explicit_db_paths is not None:
            return [p for p in self._explicit_db_paths if p.exists() and p.stat().st_size > 0]

        paths: list[Path] = []
        idx_cfg = resolve_active_index_config(self.settings)
        if idx_cfg.search_db_path.exists() and idx_cfg.search_db_path.stat().st_size > 0:
            paths.append(idx_cfg.search_db_path)

        # Include user-added library DB under AEKB_HOME if present
        user_db = self.home_dir / "indexes" / "user_library" / "library_search_user.db"
        if user_db.exists() and user_db.stat().st_size > 0 and user_db not in paths:
            paths.append(user_db)

        # If canonical index missing, also discover installed packs under AEKB_HOME/packs or settings.packs_dir
        if not paths:
            for packs_root in (self.home_dir / "packs", self.settings.packs_dir):
                if packs_root.exists():
                    for cand in sorted(packs_root.glob("*/library_search*.db")):
                        if cand.exists() and cand.stat().st_size > 0 and cand not in paths:
                            paths.append(cand)
        return paths

    def is_available(self) -> bool:
        for dbp in self._candidate_db_paths():
            try:
                conn = _open_sqlite_ro(dbp)
                try:
                    row = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='passages'"
                    ).fetchone()
                    if row is not None:
                        return True
                finally:
                    conn.close()
            except sqlite3.Error:
                continue
        return False

    def has_fts5(self) -> bool:
        if not self._fts5_compiled:
            return False
        for dbp in self._candidate_db_paths():
            try:
                conn = _open_sqlite_ro(dbp)
                try:
                    row = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='passages_fts'"
                    ).fetchone()
                    if row is not None:
                        return True
                finally:
                    conn.close()
            except sqlite3.Error:
                continue
        return False

    def descriptor(self) -> ProviderDescriptor:
        avail = self.is_available()
        fts = self.has_fts5() if avail else False
        caps = ["query_passages", "get_passage", "get_source"]
        if fts:
            caps.append("fts5_bm25")
        lims: list[str] = []
        if not fts:
            lims.append("FTS5 unavailable; basic text scan fallback only")
        return ProviderDescriptor(
            name="sqlite",
            kind="storage",
            version=sqlite3.sqlite_version,
            capabilities=caps,
            resource_requirements={"min_ram_mb": 64, "disk_based": True},
            limitations=lims,
            available=avail,
            degraded=avail and not fts,
            unavailable_reason=None if avail else "No readable SQLite passages database found",
        )

    def _query_single_db(
        self,
        dbp: Path,
        query: str,
        *,
        top_k: int,
        domain: Optional[str],
        source_type: Optional[str],
        use_fts5: bool,
    ) -> list[dict[str, Any]]:
        conn = _open_sqlite_ro(dbp)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(passages)").fetchall()}
            if not cols:
                return []
            has_fts = (
                use_fts5
                and self._fts5_compiled
                and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='passages_fts'"
                ).fetchone()
                is not None
            )

            where_clauses = ["1=1"]
            params: list[Any] = []
            if "scope_class" in cols:
                where_clauses.append("p.scope_class != 'ambiguous_requires_review'")
            if domain and "domain" in cols:
                where_clauses.append("LOWER(p.domain) LIKE ?")
                params.append(f"%{domain.strip().lower()}%")
            if source_type and "source_type" in cols:
                where_clauses.append("LOWER(p.source_type) = ?")
                params.append(source_type.strip().lower())

            fts_expr = _fts5_query_expr(query) if has_fts else ""
            if has_fts and fts_expr:
                sql = (
                    "SELECT p.*, (-bm25(passages_fts)) AS _bm25_raw "
                    "FROM passages_fts JOIN passages p ON p.chunk_id = passages_fts.rowid "
                    f"WHERE passages_fts MATCH ? AND {' AND '.join(where_clauses)} "
                    "ORDER BY bm25(passages_fts) ASC LIMIT ?"
                )
                try:
                    rows = conn.execute(sql, [fts_expr, *params, max(1, top_k * 2)]).fetchall()
                    out: list[dict[str, Any]] = []
                    for r in rows:
                        d = dict(r)
                        raw_bm25 = max(0.0, float(d.pop("_bm25_raw", 0.0) or 0.0))
                        d["_bm25_score"] = raw_bm25
                        d["_score"] = raw_bm25
                        d["_confidence"] = min(0.95, 0.35 + (raw_bm25 / (raw_bm25 + 8.0)) * 0.6)
                        d["_used_fts5"] = True
                        out.append(d)
                    return out
                except sqlite3.Error:
                    pass

            # Basic text scan fallback
            q_tokens = [t.lower() for t in _TOKEN_RE.findall(query or "")]
            sql = f"SELECT p.* FROM passages p WHERE {' AND '.join(where_clauses)} LIMIT 2000"
            rows = conn.execute(sql, params).fetchall()
            scored: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                hay = f"{d.get('title', '')} {d.get('chapter_title', '')} {d.get('section_title', '')} {d.get('passage_text', '')}".lower()
                if q_tokens:
                    matches = sum(1 for tok in q_tokens if tok in hay)
                    if matches == 0:
                        continue
                    overlap = matches / len(set(q_tokens))
                else:
                    overlap = 0.1
                d["_score"] = overlap
                d["_bm25_score"] = 0.0
                d["_confidence"] = round(min(0.8, 0.25 + overlap * 0.55), 4)
                d["_used_fts5"] = False
                scored.append(d)
            scored.sort(key=lambda x: x["_score"], reverse=True)
            return scored[: max(1, top_k * 2)]
        finally:
            conn.close()

    def query_passages(
        self,
        query: str,
        *,
        top_k: int = 8,
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        use_fts5: bool = True,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for dbp in self._candidate_db_paths():
            try:
                results.extend(
                    self._query_single_db(
                        dbp,
                        query,
                        top_k=top_k,
                        domain=domain,
                        source_type=source_type,
                        use_fts5=use_fts5,
                    )
                )
            except sqlite3.Error:
                continue
        results.sort(key=lambda r: float(r.get("_score") or 0.0), reverse=True)
        return results[: max(1, top_k)]

    def get_passage(self, passage_id: str, context_window: int = 1) -> dict[str, Any]:
        if "::chunk_" not in passage_id:
            raise KeyError(f"Invalid passage_id: {passage_id}")
        sid, cid_s = passage_id.rsplit("::chunk_", 1)
        cid = int(cid_s)
        for dbp in self._candidate_db_paths():
            conn = _open_sqlite_ro(dbp)
            try:
                row = conn.execute(
                    "SELECT * FROM passages WHERE chunk_id = ? AND source_id = ?", (cid, sid)
                ).fetchone()
                if row is not None:
                    ctx = conn.execute(
                        "SELECT * FROM passages WHERE source_id = ? AND chunk_id BETWEEN ? AND ? ORDER BY chunk_id ASC",
                        (sid, max(1, cid - context_window), cid + context_window),
                    ).fetchall()
                    return {
                        "passage": _row_to_evidence_item(
                            dict(row),
                            rank=1,
                            index_version="SQLITE",
                            index_id=dbp.name,
                            retrieval_method="direct_lookup",
                            confidence=1.0,
                        ).model_dump(),
                        "context_before": [dict(r) for r in ctx if int(r["chunk_id"]) < cid],
                        "context_after": [dict(r) for r in ctx if int(r["chunk_id"]) > cid],
                    }
            finally:
                conn.close()
        raise KeyError(f"Unknown passage_id: {passage_id}")

    def get_source(self, source_id: str) -> dict[str, Any]:
        for dbp in self._candidate_db_paths():
            conn = _open_sqlite_ro(dbp)
            try:
                row = conn.execute(
                    "SELECT source_id, MIN(title) AS title, MIN(authors) AS author, MIN(domain) AS domain, "
                    "MIN(license) AS license_id, COUNT(*) AS passage_count FROM passages WHERE source_id = ?",
                    (source_id,),
                ).fetchone()
                if row is not None and int(row["passage_count"] or 0) > 0:
                    return dict(row)
            finally:
                conn.close()
        raise KeyError(f"Unknown source_id: {source_id}")

    def health(self) -> dict[str, Any]:
        dbs = [str(p) for p in self._candidate_db_paths()]
        return {
            "provider": "sqlite",
            "available": self.is_available(),
            "fts5_available": self.has_fts5(),
            "databases": dbs,
        }


class RemoteAPIStorageProvider:
    """Remote AEKB HTTP/HTTPS API storage & evidence provider."""

    def __init__(
        self,
        base_url: str = "",
        *,
        api_token: str = "",
        timeout_seconds: float = 2.0,
        http_client: Optional[Any] = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("AEKB_API_URL", "")).strip().rstrip("/")
        self.api_token = (api_token or os.environ.get("AEKB_API_TOKEN", "")).strip()
        self.timeout_seconds = max(0.05, float(timeout_seconds))
        self._client = http_client
        self._last_error: Optional[str] = None

    def _headers(self) -> dict[str, str]:
        hdrs = {"Accept": "application/json"}
        if self.api_token:
            hdrs["Authorization"] = f"Bearer {self.api_token}"
        return hdrs

    def _request(self, method: str, path: str, *, json_body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if self._client is not None:
            kwargs: dict[str, Any] = {"json": json_body, "headers": self._headers()}
            if type(self._client).__name__ != "TestClient":
                kwargs["timeout"] = self.timeout_seconds
            resp = self._client.request(method, path, **kwargs)
            resp.raise_for_status()
            return resp.json()
        if not self.base_url:
            raise RuntimeError("Remote API URL not configured")
        with httpx.Client(base_url=self.base_url, timeout=self.timeout_seconds, headers=self._headers()) as cli:
            resp = cli.request(method, path, json=json_body)
            resp.raise_for_status()
            return resp.json()

    def is_available(self) -> bool:
        if not self.base_url and self._client is None:
            self._last_error = "Remote API URL not configured"
            return False
        try:
            data = self._request("GET", "/health")
            ok = data.get("status") in {"ok", "healthy", "ready"}
            self._last_error = None if ok else "Remote health check returned non-ok status"
            return ok
        except Exception as exc:
            self._last_error = redact_sensitive(str(exc))
            return False

    def descriptor(self) -> ProviderDescriptor:
        avail = bool(self.base_url or self._client is not None)
        return ProviderDescriptor(
            name="remote_api",
            kind="storage",
            version="1.0.0",
            capabilities=["remote_search", "evidence_bundle", "capabilities_negotiation"],
            resource_requirements={"network_required": True, "timeout_seconds": self.timeout_seconds},
            limitations=["Depends on remote AEKB API reachability and timeout budget"],
            available=avail,
            degraded=False,
            unavailable_reason=None if avail else "Remote API URL not configured",
        )

    def query_passages(
        self,
        query: str,
        *,
        top_k: int = 8,
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        use_fts5: bool = True,
    ) -> list[dict[str, Any]]:
        payload = self.search_evidence(query, top_k=top_k, mode="hybrid", domain=domain, source_type=source_type)
        return [
            {
                "source_id": it.provenance.source_id,
                "passage_id": it.passage_id,
                "title": it.provenance.title,
                "authors": it.provenance.author,
                "edition": it.provenance.edition,
                "license": it.provenance.license_id,
                "file_path": it.provenance.file_path,
                "passage_text": it.content,
                "domain": it.quality.domain,
                "page_start": it.provenance.page_start,
                "page_end": it.provenance.page_end,
            }
            for it in payload.items
        ]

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
    ) -> EvidenceBundle:
        data = self._request(
            "POST",
            "/v1/evidence/search",
            json_body={
                "query": query,
                "top_k": top_k,
                "mode": mode,
                "domain": domain,
                "source_type": source_type,
                "author": author,
                "edition": edition,
            },
        )
        return EvidenceBundle.model_validate(data)

    def get_passage(self, passage_id: str, context_window: int = 1) -> dict[str, Any]:
        return self._request("GET", f"/v1/evidence/passages/{passage_id}?context_window={context_window}")

    def get_source(self, source_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/evidence/sources/{source_id}")

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/v1/health/runtime")


# ---------------------------------------------------------------------------
# Embedding Providers
# ---------------------------------------------------------------------------


class BGEOnnxEmbeddingProvider:
    """Local BAAI/bge-small-en-v1.5 ONNX embedding provider."""

    def __init__(self, models_dir: Optional[Path] = None, model_id: str = "BAAI/bge-small-en-v1.5") -> None:
        self.models_dir = Path(models_dir) if models_dir else AEKBSettings().models_dir
        self.model_id = model_id
        self._last_error: Optional[str] = None

    def is_available(self) -> bool:
        if importlib.util.find_spec("fastembed") is None or importlib.util.find_spec("onnxruntime") is None:
            self._last_error = "fastembed or onnxruntime not installed"
            return False
        if not _has_local_bge_cache(self.models_dir):
            self._last_error = f"Local BGE ONNX model cache missing under {self.models_dir}"
            return False
        self._last_error = None
        return True

    def descriptor(self) -> ProviderDescriptor:
        avail = self.is_available()
        return ProviderDescriptor(
            name="bge_onnx",
            kind="embedding",
            version="1.5",
            capabilities=["embed_query", "embed_documents", "dense_384d"],
            resource_requirements={"min_ram_mb": 512, "dim": 384},
            limitations=[] if avail else [self._last_error or "Model unavailable"],
            available=avail,
            degraded=False,
            unavailable_reason=None if avail else self._last_error,
        )

    def embed_query(self, text: str) -> Optional[np.ndarray]:
        if not self.is_available():
            return None
        embedder = BGEQueryEmbedder.get_instance(self.model_id, self.models_dir)
        return embedder.encode_text(f"query: {text}")

    def embed_documents(self, texts: list[str]) -> Optional[np.ndarray]:
        if not self.is_available() or not texts:
            return None
        embedder = BGEQueryEmbedder.get_instance(self.model_id, self.models_dir)
        model = embedder._ensure_loaded()
        vecs = np.vstack([np.asarray(v, dtype=np.float32) for v in model.embed(texts, batch_size=32)])
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0.0] = 1.0
        return vecs / norms


class LightweightLocalEmbeddingProvider:
    """Zero-download deterministic feature-hashing local embedder (384-d L2 normalized)."""

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def is_available(self) -> bool:
        return True

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            name="lightweight_local",
            kind="embedding",
            version="1.0.0",
            capabilities=["embed_query", "embed_documents", "zero_download"],
            resource_requirements={"min_ram_mb": 32, "dim": self.dim},
            limitations=["Feature-hashing approximation; not vector-space compatible with BGE ONNX"],
            available=True,
            degraded=True,
        )

    def _encode_one(self, text: str) -> np.ndarray:
        vec = np.zeros((self.dim,), dtype=np.float32)
        tokens = _TOKEN_RE.findall((text or "").lower())
        for tok in tokens:
            idx = int(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).hexdigest(), 16) % self.dim
            vec[idx] += 1.0
        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec /= norm
        return vec

    def embed_query(self, text: str) -> Optional[np.ndarray]:
        return self._encode_one(text)

    def embed_documents(self, texts: list[str]) -> Optional[np.ndarray]:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return np.vstack([self._encode_one(t) for t in texts])


class RemoteEmbeddingProvider:
    """Remote HTTP/HTTPS embedding provider (OpenAI-compatible /v1/embeddings payload)."""

    def __init__(
        self,
        endpoint_url: str = "",
        *,
        api_key: str = "",
        timeout_seconds: float = 3.0,
        http_client: Optional[Any] = None,
    ) -> None:
        self.endpoint_url = (endpoint_url or os.environ.get("AEKB_REMOTE_EMBEDDING_URL", "")).strip()
        self.api_key = (api_key or os.environ.get("AEKB_REMOTE_EMBEDDING_KEY", "")).strip()
        self.timeout_seconds = timeout_seconds
        self._client = http_client

    def is_available(self) -> bool:
        return bool(self.endpoint_url or self._client is not None)

    def descriptor(self) -> ProviderDescriptor:
        avail = self.is_available()
        return ProviderDescriptor(
            name="remote_embedding",
            kind="embedding",
            version="1.0.0",
            capabilities=["embed_query", "embed_documents", "remote_api"],
            resource_requirements={"network_required": True},
            limitations=["Requires reachable remote embedding endpoint"],
            available=avail,
            degraded=False,
            unavailable_reason=None if avail else "Remote embedding endpoint not configured",
        )

    def embed_documents(self, texts: list[str]) -> Optional[np.ndarray]:
        if not self.is_available() or not texts:
            return None
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {"input": texts}
        if self._client is not None:
            resp = self._client.post(self.endpoint_url or "/v1/embeddings", json=payload, headers=headers, timeout=self.timeout_seconds)
        else:
            safe = validate_remote_source_url(self.endpoint_url)
            with httpx.Client(timeout=self.timeout_seconds) as cli:
                resp = cli.post(safe, json=payload, headers=headers)
        resp.raise_for_status()
        body = resp.json()
        rows = [item["embedding"] for item in body.get("data", [])]
        if not rows:
            return None
        arr = np.asarray(rows, dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0.0] = 1.0
        return arr / norms

    def embed_query(self, text: str) -> Optional[np.ndarray]:
        arr = self.embed_documents([text])
        return arr[0] if arr is not None and len(arr) else None


class NoOpEmbeddingProvider:
    """Explicit no-embedding fallback provider."""

    def is_available(self) -> bool:
        return True

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            name="none",
            kind="embedding",
            version="1.0.0",
            capabilities=[],
            resource_requirements={"min_ram_mb": 0},
            limitations=["Dense vector retrieval disabled; lexical BM25/text fallback only"],
            available=True,
            degraded=True,
        )

    def embed_query(self, text: str) -> Optional[np.ndarray]:
        return None

    def embed_documents(self, texts: list[str]) -> Optional[np.ndarray]:
        return None


# ---------------------------------------------------------------------------
# Search Providers (all emit unified EvidenceBundle)
# ---------------------------------------------------------------------------


class BasicTextSearchProvider:
    """Token-overlap search fallback when FTS5 and dense vectors are unavailable."""

    def __init__(self, storage: StorageProvider) -> None:
        self.storage = storage

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            name="basic_text",
            kind="search",
            version="1.0.0",
            capabilities=["basic_text"],
            resource_requirements={"min_ram_mb": 32},
            limitations=["Degraded lexical fallback without FTS5 BM25 or dense embeddings"],
            available=self.storage.is_available(),
            degraded=True,
        )

    def search_evidence(
        self,
        query: str,
        *,
        top_k: int = 6,
        mode: str = "basic",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        author: Optional[str] = None,
        edition: Optional[str] = None,
    ) -> EvidenceBundle:
        t0 = time.perf_counter()
        if not self.storage.is_available():
            return _rows_to_bundle(
                [],
                query=query,
                top_k=top_k,
                mode=mode,
                domain=domain,
                source_type=source_type,
                index_version="NONE",
                index_id="NO-STORAGE",
                retrieval_method="basic_text",
                degraded=True,
                fallback_used=True,
                fallback_reason="no_local_or_remote_search_store_available",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                warnings=["No storage provider available; returning empty EvidenceBundle."],
            )
        rows = self.storage.query_passages(
            query, top_k=top_k, domain=domain, source_type=source_type, use_fts5=False
        )
        return _rows_to_bundle(
            rows,
            query=query,
            top_k=top_k,
            mode=mode,
            domain=domain,
            source_type=source_type,
            index_version="LOCAL_TEXT",
            index_id=f"{self.storage.descriptor().name}-basic",
            retrieval_method="basic_text",
            degraded=True,
            fallback_used=True,
            fallback_reason="fts5_unavailable_basic_text_fallback",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            warnings=["Running in degraded basic_text fallback mode."],
        )


class BM25FTS5SearchProvider:
    """SQLite/storage BM25 FTS5 provider with automatic basic_text fallback."""

    def __init__(self, storage: StorageProvider) -> None:
        self.storage = storage
        self._basic_fallback = BasicTextSearchProvider(storage)

    def descriptor(self) -> ProviderDescriptor:
        fts = "fts5_bm25" in self.storage.descriptor().capabilities
        return ProviderDescriptor(
            name="bm25_fts5",
            kind="search",
            version="1.0.0",
            capabilities=["bm25_fts5", "offline_lexical"] if fts else ["basic_text"],
            resource_requirements={"min_ram_mb": 64},
            limitations=["Lexical BM25 only; no dense semantic retrieval"],
            available=self.storage.is_available(),
            degraded=not fts,
        )

    def search_evidence(
        self,
        query: str,
        *,
        top_k: int = 6,
        mode: str = "bm25",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        author: Optional[str] = None,
        edition: Optional[str] = None,
    ) -> EvidenceBundle:
        t0 = time.perf_counter()
        if not self.storage.is_available():
            return self._basic_fallback.search_evidence(
                query, top_k=top_k, mode=mode, domain=domain, source_type=source_type
            )
        fts_ok = bool({"fts5_bm25", "fulltext_rank"} & set(self.storage.descriptor().capabilities))
        if not fts_ok:
            return self._basic_fallback.search_evidence(
                query, top_k=top_k, mode=mode, domain=domain, source_type=source_type
            )
        rows = self.storage.query_passages(
            query, top_k=top_k, domain=domain, source_type=source_type, use_fts5=True
        )
        used_fts = all(r.get("_used_fts5", True) for r in rows) if rows else True
        return _rows_to_bundle(
            rows,
            query=query,
            top_k=top_k,
            mode="bm25",
            domain=domain,
            source_type=source_type,
            index_version="FTS5_BM25",
            index_id=f"{self.storage.descriptor().name}-fts5",
            retrieval_method=(str(rows[0].get("_engine") or "bm25_fts5") if (rows and used_fts) else ("bm25_fts5" if used_fts else "basic_text")),
            degraded=not used_fts,
            fallback_used=not used_fts,
            fallback_reason=None if used_fts else "fts5_query_fell_back_to_basic_text",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )


class HybridSearchProvider:
    """Hybrid BM25 + dense vector SearchProvider with honest fallback to BM25/basic text."""

    def __init__(
        self,
        settings: AEKBSettings,
        storage: StorageProvider,
        embedding: EmbeddingProvider,
        *,
        index_config: Optional[ResolvedIndexConfig] = None,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.embedding = embedding
        self.index_config = index_config or resolve_active_index_config(settings)
        self._bm25 = BM25FTS5SearchProvider(storage)
        self._orchestrator: Optional[RetrievalOrchestrator] = None

    def _can_run_hybrid_engine(self) -> tuple[bool, Optional[str]]:
        if not isinstance(self.storage, SQLiteStorageProvider):
            return False, f"storage_provider_{self.storage.descriptor().name}_uses_bm25_path"
        if not self.embedding.is_available() or self.embedding.descriptor().name == "none":
            return False, "dense_model_unavailable_fell_back_to_bm25"
        if not self.index_config.search_db_path.exists():
            return False, "canonical_index_db_missing_fell_back_to_bm25"
        if self.index_config.active_version == "V3_7" and not self.index_config.offline_ready:
            return False, "v37_dense_artifacts_incomplete_fell_back_to_bm25"
        return True, None

    def descriptor(self) -> ProviderDescriptor:
        can_hybrid, reason = self._can_run_hybrid_engine()
        return ProviderDescriptor(
            name="hybrid",
            kind="search",
            version="1.0.0",
            capabilities=["hybrid_rrf", "bm25_fts5", "dense_bge"] if can_hybrid else ["bm25_fts5"],
            resource_requirements={"min_ram_mb": 512},
            limitations=[] if can_hybrid else [reason or "Degraded to lexical retrieval"],
            available=self.storage.is_available(),
            degraded=not can_hybrid,
            unavailable_reason=None if self.storage.is_available() else "No storage provider available",
        )

    def _get_orchestrator(self) -> RetrievalOrchestrator:
        if self._orchestrator is None:
            self._orchestrator = RetrievalOrchestrator(self.settings, index_config=self.index_config)
        return self._orchestrator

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
    ) -> EvidenceBundle:
        can_hybrid, fallback_reason = self._can_run_hybrid_engine()
        if mode == "bm25" or not can_hybrid:
            bundle = self._bm25.search_evidence(
                query,
                top_k=top_k,
                mode="bm25",
                domain=domain,
                source_type=source_type,
                author=author,
                edition=edition,
            )
            if not can_hybrid and fallback_reason:
                bundle.diagnostics.degraded = True
                bundle.diagnostics.fallback_used = True
                bundle.diagnostics.fallback_reason = fallback_reason
                if fallback_reason not in bundle.diagnostics.warnings:
                    bundle.diagnostics.warnings.append(fallback_reason)
            return bundle

        try:
            orch = self._get_orchestrator()
            bundle = orch.search_evidence(
                query=query,
                top_k=top_k,
                mode=mode,
                domain=domain,
                source_type=source_type,
                author=author,
                edition=edition,
            )
            # Also query isolated user-added library DB if present so user books participate seamlessly
            user_db = resolve_runtime_home(self.settings.runtime_home) / "indexes" / "user_library" / "library_search_user.db"
            if user_db.exists() and user_db.stat().st_size > 0:
                user_storage = SQLiteStorageProvider(self.settings, search_db_paths=[user_db])
                user_rows = user_storage.query_passages(query, top_k=2, domain=domain, source_type=source_type)
                existing_pids = {it.passage_id for it in bundle.items}
                for urow in user_rows:
                    item = _row_to_evidence_item(
                        urow,
                        rank=len(bundle.items) + 1,
                        index_version="USER_LIBRARY",
                        index_id="user_library_fts5",
                        retrieval_method="bm25_fts5",
                        bm25_score=float(urow.get("_bm25_score") or 0.0),
                        confidence=float(urow.get("_confidence") or 0.6),
                    )
                    if item.passage_id not in existing_pids:
                        bundle.items.append(item)
                if len(bundle.items) > top_k:
                    bundle.items = bundle.items[:top_k]
                for idx, it in enumerate(bundle.items, start=1):
                    it.rank = idx
            return bundle
        except Exception as exc:
            bundle = self._bm25.search_evidence(
                query,
                top_k=top_k,
                mode="bm25",
                domain=domain,
                source_type=source_type,
            )
            bundle.diagnostics.degraded = True
            bundle.diagnostics.fallback_used = True
            bundle.diagnostics.fallback_reason = f"hybrid_engine_error_fell_back_to_bm25: {exc}"
            return bundle


class RemoteSearchProvider:
    """SearchProvider backed by RemoteAPIStorageProvider returning validated EvidenceBundle."""

    def __init__(self, remote_storage: RemoteAPIStorageProvider) -> None:
        self.remote_storage = remote_storage

    def descriptor(self) -> ProviderDescriptor:
        avail = self.remote_storage.is_available()
        return ProviderDescriptor(
            name="remote_search",
            kind="search",
            version="1.0.0",
            capabilities=["remote_evidence_bundle"],
            resource_requirements={"network_required": True},
            limitations=["Depends on remote AEKB API"],
            available=avail,
            degraded=False,
            unavailable_reason=None if avail else "Remote API unreachable",
        )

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
    ) -> EvidenceBundle:
        return self.remote_storage.search_evidence(
            query,
            top_k=top_k,
            mode=mode,
            domain=domain,
            source_type=source_type,
            author=author,
            edition=edition,
        )


# ---------------------------------------------------------------------------
# Pack, DocumentParser, Transport, Cache, and Agent Providers
# ---------------------------------------------------------------------------


class LocalPackProvider:
    """PackProvider backed by KnowledgePackManager."""

    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        from aekb.packs.manager import KnowledgePackManager

        self.settings = settings or AEKBSettings()
        self.manager = KnowledgePackManager(self.settings)

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            name="local_packs",
            kind="pack",
            version="1.0.0",
            capabilities=["list", "install", "remove", "verify", "update"],
            resource_requirements={"disk_based": True},
            limitations=[],
            available=True,
        )

    def list_packs(self) -> list[dict[str, Any]]:
        return self.manager.list_packs()

    def install_pack(self, source: str | Path, **kwargs: Any) -> dict[str, Any]:
        return self.manager.install_pack(source)

    def remove_pack(self, pack_id: str) -> dict[str, Any]:
        return self.manager.remove_pack(pack_id)

    def verify_pack(self, pack_id: str) -> dict[str, Any]:
        return self.manager.verify_pack(pack_id)

    def update_pack(self, pack_id: str, **kwargs: Any) -> dict[str, Any]:
        new_version = str(kwargs.get("new_version") or "1.0.1")
        return self.manager.update_pack(pack_id, new_version=new_version)


class MultiFormatDocumentParser:
    """DocumentParser delegating to IncrementalKnowledgeFactory's safe multi-format extractor."""

    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        self.settings = settings or AEKBSettings()
        self._factory: Optional[IncrementalKnowledgeFactory] = None

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            name="multi_format_parser",
            kind="document_parser",
            version="1.0.0",
            capabilities=["pdf", "epub", "html", "markdown", "txt", "zip_slip_guard", "injection_sanitization"],
            resource_requirements={},
            limitations=[],
            available=True,
        )

    def parse_document(self, file_path: Path, metadata: dict[str, Any]) -> list[dict[str, Any]]:
        if self._factory is None:
            self._factory = IncrementalKnowledgeFactory(self.settings)
        spec = SourceSpec(
            source_id=str(metadata.get("source_id") or "USER-DOC"),
            title=str(metadata.get("title") or Path(file_path).stem),
            location=str(file_path),
            domain=str(metadata.get("domain") or "user-library"),
            license_id=str(metadata.get("license_id") or "LOCAL-USER-AUTHORIZED"),
        )
        return self._factory._extract_chunks(Path(file_path), spec)


class StdioTransportProvider:
    """Local MCP/CLI stdio transport provider."""

    def __init__(self, *, enabled: bool = True, service_fn: Optional[Callable[[], Any]] = None) -> None:
        self._enabled = enabled
        self._service_fn = service_fn

    def is_available(self) -> bool:
        return self._enabled

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            name="stdio",
            kind="transport",
            version="1.0.0",
            capabilities=["mcp_stdio", "cli_bridge"],
            resource_requirements={},
            limitations=[] if self._enabled else ["MCP stdio transport disabled"],
            available=self._enabled,
            unavailable_reason=None if self._enabled else "MCP stdio disabled",
        )

    def send(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._enabled:
            raise RuntimeError("MCP stdio transport is disabled")
        from aekb.services.platform import AEKBPlatformService

        svc = self._service_fn() if self._service_fn else AEKBPlatformService(AEKBSettings())
        if operation == "health":
            return svc.aekb_health()
        if operation == "search":
            return svc.aekb_search_evidence(**payload)
        raise ValueError(f"Unsupported stdio operation: {operation}")


class HttpTransportProvider:
    """Local HTTP transport provider."""

    def __init__(self, base_url: str = "http://127.0.0.1:8765", *, http_client: Optional[Any] = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = http_client

    def is_available(self) -> bool:
        return bool(self.base_url or self._client is not None)

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            name="http",
            kind="transport",
            version="1.0.0",
            capabilities=["http_bridge", "evidence_rest"],
            resource_requirements={"network_loopback": True},
            limitations=[],
            available=self.is_available(),
        )

    def send(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        storage = RemoteAPIStorageProvider(self.base_url, http_client=self._client)
        if operation == "health":
            return storage.health()
        if operation == "search":
            return storage.search_evidence(**payload).model_dump()
        raise ValueError(f"Unsupported http operation: {operation}")


class RemoteHttpsTransportProvider:
    """Remote HTTPS-only transport provider for untrusted/public networks."""

    def __init__(self, base_url: str = "", *, api_token: str = "", http_client: Optional[Any] = None) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_token = api_token
        self._client = http_client

    def is_available(self) -> bool:
        if self._client is not None:
            return True
        if not self.base_url:
            return False
        return self.base_url.lower().startswith("https://")

    def descriptor(self) -> ProviderDescriptor:
        avail = self.is_available()
        return ProviderDescriptor(
            name="remote_https",
            kind="transport",
            version="1.0.0",
            capabilities=["https_tls", "remote_api"],
            resource_requirements={"tls": True},
            limitations=["Requires HTTPS URL"],
            available=avail,
            unavailable_reason=None if avail else "HTTPS endpoint not configured or non-HTTPS URL rejected",
        )

    def send(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_available():
            raise ValueError("RemoteHttpsTransportProvider requires HTTPS URL or configured client")
        if self.base_url:
            validate_remote_source_url(self.base_url)
        storage = RemoteAPIStorageProvider(self.base_url, api_token=self.api_token, http_client=self._client)
        if operation == "health":
            return storage.health()
        if operation == "search":
            return storage.search_evidence(**payload).model_dump()
        raise ValueError(f"Unsupported remote_https operation: {operation}")


class SessionMemoryCacheProvider:
    """Thread-safe in-memory LRU CacheProvider with TTL and hit/miss metrics."""

    def __init__(self, maxsize: int = 256) -> None:
        self.maxsize = max(1, maxsize)
        self._lock = threading.Lock()
        self._store: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._hits = 0
        self._misses = 0

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            name="session_memory_cache",
            kind="cache",
            version="1.0.0",
            capabilities=["lru", "ttl", "stats"],
            resource_requirements={"memory_mb": 16},
            limitations=["Process-local ephemeral cache"],
            available=True,
        )

    def get(self, key: str) -> Optional[Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self._misses += 1
                return None
            exp, val = entry
            if exp < now:
                del self._store[key]
                self._misses += 1
                return None
            self._store.move_to_end(key)
            self._hits += 1
            return val

    def set(self, key: str, value: Any, ttl_seconds: int = 300) -> None:
        exp = time.monotonic() + max(1, int(ttl_seconds))
        with self._lock:
            self._store[key] = (exp, value)
            self._store.move_to_end(key)
            while len(self._store) > self.maxsize:
                self._store.popitem(last=False)

    def invalidate(self, prefix: str = "") -> int:
        with self._lock:
            if not prefix:
                cnt = len(self._store)
                self._store.clear()
                return cnt
            keys = [k for k in self._store if k.startswith(prefix)]
            for k in keys:
                del self._store[k]
            return len(keys)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"hits": self._hits, "misses": self._misses, "entries": len(self._store)}


class DiskCacheProvider:
    """Persistent JSON disk CacheProvider under ~/.aekb/cache."""

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else (resolve_runtime_home() / "cache")
        self._hits = 0
        self._misses = 0

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            name="disk_cache",
            kind="cache",
            version="1.0.0",
            capabilities=["persistent", "ttl"],
            resource_requirements={"disk_based": True},
            limitations=["JSON-serializable values only"],
            available=True,
        )

    def _path_for(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.json"

    def get(self, key: str) -> Optional[Any]:
        fp = self._path_for(key)
        if not fp.exists():
            self._misses += 1
            return None
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            if float(data.get("expires_at", 0.0)) < time.time():
                fp.unlink(missing_ok=True)
                self._misses += 1
                return None
            self._hits += 1
            return data.get("value")
        except Exception:
            self._misses += 1
            return None

    def set(self, key: str, value: Any, ttl_seconds: int = 300) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        fp = self._path_for(key)
        payload = {"key_prefix": key[:64], "expires_at": time.time() + max(1, ttl_seconds), "value": value}
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, fp)

    def invalidate(self, prefix: str = "") -> int:
        if not self.cache_dir.exists():
            return 0
        removed = 0
        for fp in self.cache_dir.glob("*.json"):
            if not prefix:
                fp.unlink(missing_ok=True)
                removed += 1
            else:
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if str(data.get("key_prefix", "")).startswith(prefix):
                        fp.unlink(missing_ok=True)
                        removed += 1
                except Exception:
                    continue
        return removed

    def stats(self) -> dict[str, int]:
        cnt = len(list(self.cache_dir.glob("*.json"))) if self.cache_dir.exists() else 0
        return {"hits": self._hits, "misses": self._misses, "entries": cnt}


class _PortableAgentAdapter:
    """AgentAdapter implementation backed by PortableAEKBInstaller for a single agent surface."""

    def __init__(self, agent_id: str, settings: Optional[AEKBSettings] = None) -> None:
        self.agent_id = agent_id
        self.settings = settings or AEKBSettings()

    def descriptor(self) -> ProviderDescriptor:
        from aekb.adapters.agents import ADAPTER_SPECS

        spec = ADAPTER_SPECS[self.agent_id]
        caps = ["skills_install", "update", "uninstall", "doctor"]
        if spec.mcp_config_rel_path:
            caps.append(f"mcp_{spec.mcp_format}")
        return ProviderDescriptor(
            name=self.agent_id,
            kind="agent_adapter",
            version="1.0.0",
            capabilities=caps,
            resource_requirements={},
            limitations=[],
            available=True,
        )

    def install(self, target_dir: Path, **kwargs: Any) -> dict[str, Any]:
        from aekb.workspace.portable_installer import PortableAEKBInstaller

        return PortableAEKBInstaller(self.settings).install(target_dir, agent=self.agent_id, **kwargs)

    def update(self, target_dir: Path, **kwargs: Any) -> dict[str, Any]:
        from aekb.workspace.portable_installer import PortableAEKBInstaller

        return PortableAEKBInstaller(self.settings).update(target_dir, **kwargs)

    def uninstall(self, target_dir: Path) -> dict[str, Any]:
        from aekb.workspace.portable_installer import PortableAEKBInstaller

        return PortableAEKBInstaller(self.settings).uninstall(target_dir)

    def doctor(self, target_dir: Path) -> dict[str, Any]:
        from aekb.workspace.portable_installer import PortableAEKBInstaller

        return PortableAEKBInstaller(self.settings).doctor(target_dir)


class ClaudeCodeAdapter(_PortableAgentAdapter):
    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        super().__init__("claude-code", settings)


class CodexAdapter(_PortableAgentAdapter):
    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        super().__init__("codex", settings)


class AntigravityAdapter(_PortableAgentAdapter):
    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        super().__init__("antigravity", settings)


class GenericAgentAdapter(_PortableAgentAdapter):
    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        super().__init__("generic", settings)


# ---------------------------------------------------------------------------
# Deterministic Provider Selector
# ---------------------------------------------------------------------------


class DeterministicProviderSelector:
    """Deterministically selects active Storage, Embedding, Search, Transport, and Cache providers and logs decisions."""

    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        self.settings = settings or AEKBSettings()
        self.decisions: list[ProviderSelectionDecision] = []

    def select_storage(self, candidates: list[StorageProvider]) -> StorageProvider:
        evaluated: list[str] = []
        for idx, cand in enumerate(candidates):
            desc = cand.descriptor()
            evaluated.append(desc.name)
            if cand.is_available():
                dec = ProviderSelectionDecision(
                    kind="storage",
                    selected_provider=desc.name,
                    candidates_evaluated=evaluated,
                    degraded=idx > 0 or desc.degraded,
                    fallback_reason=candidates[0].descriptor().unavailable_reason if idx > 0 else None,
                )
                self.decisions.append(dec)
                log_structured_event(_LOGGER, "provider_selected", **dec.model_dump())
                return cand
        fallback = candidates[-1]
        dec = ProviderSelectionDecision(
            kind="storage",
            selected_provider=fallback.descriptor().name,
            candidates_evaluated=evaluated,
            degraded=True,
            fallback_reason="no_available_storage_provider",
        )
        self.decisions.append(dec)
        log_structured_event(_LOGGER, "provider_selected", **dec.model_dump())
        return fallback

    def select_embedding(self, candidates: list[EmbeddingProvider]) -> EmbeddingProvider:
        evaluated: list[str] = []
        for idx, cand in enumerate(candidates):
            desc = cand.descriptor()
            evaluated.append(desc.name)
            if cand.is_available():
                dec = ProviderSelectionDecision(
                    kind="embedding",
                    selected_provider=desc.name,
                    candidates_evaluated=evaluated,
                    degraded=idx > 0 or desc.degraded,
                    fallback_reason=candidates[0].descriptor().unavailable_reason if idx > 0 else None,
                )
                self.decisions.append(dec)
                log_structured_event(_LOGGER, "provider_selected", **dec.model_dump())
                return cand
        noop = NoOpEmbeddingProvider()
        self.decisions.append(
            ProviderSelectionDecision(
                kind="embedding",
                selected_provider="none",
                candidates_evaluated=[*evaluated, "none"],
                degraded=True,
                fallback_reason="all_embedding_providers_unavailable",
            )
        )
        return noop

    def select_transport(self, candidates: list[TransportProvider]) -> TransportProvider:
        evaluated: list[str] = []
        for idx, cand in enumerate(candidates):
            desc = cand.descriptor()
            evaluated.append(desc.name)
            if cand.is_available():
                dec = ProviderSelectionDecision(
                    kind="transport",
                    selected_provider=desc.name,
                    candidates_evaluated=evaluated,
                    degraded=idx > 0 or desc.degraded,
                    fallback_reason=candidates[0].descriptor().unavailable_reason if idx > 0 else None,
                )
                self.decisions.append(dec)
                log_structured_event(_LOGGER, "provider_selected", **dec.model_dump())
                return cand
        raise RuntimeError(f"No transport provider available among: {evaluated}")

    def select_search(
        self,
        storage: StorageProvider,
        embedding: EmbeddingProvider,
        *,
        index_config: Optional[ResolvedIndexConfig] = None,
    ) -> SearchProvider:
        if isinstance(storage, RemoteAPIStorageProvider):
            prov: SearchProvider = RemoteSearchProvider(storage)
            self.decisions.append(
                ProviderSelectionDecision(
                    kind="search",
                    selected_provider="remote_search",
                    candidates_evaluated=["remote_search"],
                    degraded=False,
                )
            )
            return prov

        stor_desc = storage.descriptor()
        emb_desc = embedding.descriptor()
        fts_ok = "fts5_bm25" in stor_desc.capabilities or "fulltext_rank" in stor_desc.capabilities

        if emb_desc.name == "bge_onnx" and emb_desc.available and fts_ok:
            prov = HybridSearchProvider(self.settings, storage, embedding, index_config=index_config)
            cand_desc = prov.descriptor()
            if not cand_desc.degraded:
                self.decisions.append(
                    ProviderSelectionDecision(
                        kind="search",
                        selected_provider="hybrid",
                        candidates_evaluated=["hybrid"],
                        degraded=False,
                    )
                )
                return prov
            # Hybrid degraded because dense model or artifacts missing -> fall back to BM25 FTS5 explicitly
            bm25_prov = BM25FTS5SearchProvider(storage)
            self.decisions.append(
                ProviderSelectionDecision(
                    kind="search",
                    selected_provider="bm25_fts5",
                    candidates_evaluated=["hybrid", "bm25_fts5"],
                    degraded=True,
                    fallback_reason="; ".join(cand_desc.limitations) or "hybrid_unavailable",
                )
            )
            return bm25_prov

        if fts_ok:
            bm25_prov = BM25FTS5SearchProvider(storage)
            self.decisions.append(
                ProviderSelectionDecision(
                    kind="search",
                    selected_provider="bm25_fts5",
                    candidates_evaluated=["hybrid", "bm25_fts5"],
                    degraded=True,
                    fallback_reason=f"embedding_provider={emb_desc.name}",
                )
            )
            return bm25_prov

        basic = BasicTextSearchProvider(storage)
        self.decisions.append(
            ProviderSelectionDecision(
                kind="search",
                selected_provider="basic_text",
                candidates_evaluated=["hybrid", "bm25_fts5", "basic_text"],
                degraded=True,
                fallback_reason="fts5_unavailable",
            )
        )
        return basic


__all__ = [
    "AntigravityAdapter",
    "BGEOnnxEmbeddingProvider",
    "BM25FTS5SearchProvider",
    "BasicTextSearchProvider",
    "ClaudeCodeAdapter",
    "CodexAdapter",
    "DeterministicProviderSelector",
    "DiskCacheProvider",
    "DuckDBStorageProvider",
    "GenericAgentAdapter",
    "HttpTransportProvider",
    "HybridSearchProvider",
    "LightweightLocalEmbeddingProvider",
    "LocalPackProvider",
    "MultiFormatDocumentParser",
    "NoOpEmbeddingProvider",
    "PostgresStorageProvider",
    "RemoteAPIStorageProvider",
    "RemoteEmbeddingProvider",
    "RemoteHttpsTransportProvider",
    "RemoteSearchProvider",
    "SQLiteStorageProvider",
    "SessionMemoryCacheProvider",
    "StdioTransportProvider",
    "sanitize_evidence_text",
]


from aekb.runtime.backends import DuckDBStorageProvider, PostgresStorageProvider, RedisCacheProvider  # noqa: E402,F401
