"""V3.7 Hybrid Retrieval Runtime: BGE-small ONNX + mmap + FTS5 pre-LIMIT pushdown + Weighted RRF (W2)."""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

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
from aekb.retrieval.entity_linker import (
    EntityLinkResult,
    TECHNICAL_EXPANSION_REL_TYPES,
    TrustGatedEntityLinker,
)
from aekb.retrieval.candidates import CandidateRecord, aggregate_candidates
from aekb.retrieval.evidence_selector import SelectableCandidate, select_evidence_candidates
from aekb.retrieval.evidence_validator import (
    assess_grounding_and_calibrate_state,
    infer_provenance_format,
)
from aekb.retrieval.index_config import ResolvedIndexConfig
from aekb.retrieval.query_normalizer import NormalizedQuery, _quote_fts_token, normalize_engineering_query
from aekb.retrieval.query_router import (
    QUERY_CLASS_CONCEPTUAL_GENERAL,
    QUERY_CLASS_EDITION_COMPARISON,
    QUERY_CLASS_EXACT_SYMBOL,
    QUERY_CLASS_MULTI_HOP_DIAGNOSTIC,
    QueryPolicyDecision,
    classify_query,
    extract_eligible_exact_symbols,
    is_mixed_case_camel_symbol,
)

_WORD_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")
_EXACT_FTS_TERM_RE = re.compile(r"[A-Za-z0-9_]+")
COMPOUND_IDENT_RE = re.compile(
    r"\b(?:[A-Za-z0-9]*[a-z][A-Z][A-Za-z0-9_]*|[A-Z]{2,}[a-z][A-Za-z0-9_]*)\b"
)
_COMPARISON_OR_EDITION_RE = re.compile(
    r"\b(\d+(?:st|nd|rd|th)\s+(?:internet\s+)?edition|(?:19|20)\d{2}\s+edition|edition\s+\d+|volume\s+\d+|"
    r"v\d+(?:\.\d+)?|es20\d{2}|postgresql\s*\d+|python\s*\d+(?:\.\d+)?|vs\.?|versus|older|newer)\b",
    re.IGNORECASE,
)


_OOS_STOPWORDS: frozenset[str] = frozenset(
    {
        "how", "what", "why", "when", "where", "which", "who", "does", "can",
        "could", "should", "would", "the", "and", "for", "with", "that", "this",
        "from", "into", "are", "was", "were", "use", "using", "best",
    }
)


def classify_oos_grounding(
    *,
    raw_query: str,
    merged_top_text_lower: str,
    mode: str,
    top_dense: float,
    top_bm25: float,
    top1_overlap: float,
    max_overlap: float,
    oos_max_dense: float,
    oos_max_overlap: float,
) -> tuple[bool, bool]:
    """Return (is_oos, unmatched_compound_ident) without hardcoding any corpus/benchmark strings."""
    compound_idents = COMPOUND_IDENT_RE.findall(raw_query or "")
    unmatched_compound = bool(
        compound_idents
        and any(tok.lower() not in merged_top_text_lower for tok in compound_idents)
        and top_bm25 < 38.0
    )
    q_toks = {
        w
        for w in re.findall(r"[a-z0-9_]+", (raw_query or "").lower())
        if len(w) > 2 and w not in _OOS_STOPWORDS
    }
    if q_toks:
        m_toks = set(re.findall(r"[a-z0-9_]+", merged_top_text_lower or ""))
        union_cov = len(q_toks & m_toks) / len(q_toks)
    else:
        union_cov = 1.0

    weak_dense = mode != "bm25" and top_dense < oos_max_dense
    weak_overlap = top1_overlap < oos_max_overlap and max_overlap < 0.45
    if unmatched_compound and top_dense < 0.80 and max_overlap < 0.65:
        return True, unmatched_compound
    if mode != "bm25" and top_dense < 0.70 and max_overlap < 0.65:
        return True, unmatched_compound
    if mode != "bm25" and top_dense < 0.73 and top_bm25 < 25.0:
        return True, unmatched_compound
    if mode != "bm25" and union_cov < 0.50 and top_dense < 0.80:
        return True, unmatched_compound
    if weak_dense and weak_overlap and top_bm25 < 24.0:
        return True, unmatched_compound
    if mode == "bm25" and top_bm25 < 10.0 and max_overlap < 0.35:
        return True, unmatched_compound
    return False, unmatched_compound


@dataclass(frozen=True)
class V37RetrievalParams:
    """Frozen V3.7 retrieval & RuleBaseline calibration parameters (tuned only on Dev/Val)."""

    w_bm25: float = 0.55
    w_dense: float = 0.45
    rrf_k: float = 30.0
    cand_k: int = 100
    max_per_chapter: int = 4
    max_per_source: int = 4
    source_coherence_weight: float = 0.45
    header_overlap_weight: float = 0.30
    adaptive_source_dominance_ratio: float = 0.0
    fifth_slot_base_ratio: float = 0.0
    magnitude_weight: float = 0.018
    include_missing_bm25_prior: bool = False
    large_source_dampening: float = 0.10
    multi_chapter_bonus: float = 0.08
    edition_query_max_per_source: int = 2
    allow_extracted_kg: bool = False
    oos_max_dense: float = 0.74
    oos_max_overlap_with_weak_dense: float = 0.35
    direct_min_conf: float = 0.55
    enable_query_router: bool = True
    enable_policy_channel_routing: bool = True
    enable_exact_match: bool = True
    exact_match_alpha: float = 0.15
    exact_match_min_dense: float = 0.50
    exact_match_max_terms: int = 6
    exact_match_cand_per_term: int = 30
    exact_match_max_cands: int = 20
    use_graph_default: bool = False
    use_evidence_selector: bool = True
    use_evidence_validator: bool = True


class BGEQueryEmbedder:
    """Process-wide thread-safe singleton loader and encoder for BAAI/bge-small-en-v1.5 ONNX."""

    _registry_lock = threading.Lock()
    _instances: dict[tuple[str, str], "BGEQueryEmbedder"] = {}

    def __init__(self, model_id: str, model_cache_dir: Path) -> None:
        self.model_id = model_id
        self.model_cache_dir = Path(model_cache_dir)
        self._model_lock = threading.Lock()
        self._encode_lock = threading.Lock()
        self._model: Any = None
        self.load_count: int = 0
        self.embed_call_count: int = 0
        self._query_cache: OrderedDict[str, np.ndarray] = OrderedDict()

    @classmethod
    def get_instance(cls, model_id: str, model_cache_dir: Path) -> "BGEQueryEmbedder":
        key = (model_id, str(Path(model_cache_dir).resolve()))
        with cls._registry_lock:
            inst = cls._instances.get(key)
            if inst is None:
                inst = cls(model_id=model_id, model_cache_dir=Path(model_cache_dir))
                cls._instances[key] = inst
            return inst

    @classmethod
    def reset_for_testing(cls) -> None:
        with cls._registry_lock:
            cls._instances.clear()

    @classmethod
    def get_load_count(cls) -> int:
        with cls._registry_lock:
            return sum(inst.load_count for inst in cls._instances.values())

    @classmethod
    def get_embed_call_count(cls) -> int:
        with cls._registry_lock:
            return sum(inst.embed_call_count for inst in cls._instances.values())

    def clear_query_cache(self) -> None:
        with self._encode_lock:
            self._query_cache.clear()

    def _ensure_loaded(self) -> Any:
        if self._model is not None:
            return self._model
        with self._model_lock:
            if self._model is None:
                from fastembed import TextEmbedding

                self._model = TextEmbedding(
                    model_name=self.model_id,
                    cache_dir=str(self.model_cache_dir),
                    local_files_only=True,
                )
                self.load_count += 1
        return self._model

    def encode_text(self, text_with_prefix: str) -> np.ndarray:
        """Encode already-prefixed text (`query: ...`) into a normalized float32 384-d vector."""
        with self._encode_lock:
            cached = self._query_cache.get(text_with_prefix)
            if cached is not None:
                self._query_cache.move_to_end(text_with_prefix)
                return cached
        model = self._ensure_loaded()
        with self._encode_lock:
            # Double-check cache after waiting
            cached = self._query_cache.get(text_with_prefix)
            if cached is not None:
                self._query_cache.move_to_end(text_with_prefix)
                return cached
            vec = np.asarray(next(iter(model.embed([text_with_prefix]))), dtype=np.float32)
            self.embed_call_count += 1
            norm = float(np.linalg.norm(vec))
            if norm > 0.0:
                vec = vec / norm
            self._query_cache[text_with_prefix] = vec
            if len(self._query_cache) > 512:
                self._query_cache.popitem(last=False)
            return vec


def _compute_lexical_overlap(query_norm_text: str, passage_header_and_text: str) -> float:
    q_tokens = {t for t in _WORD_TOKEN_RE.findall(query_norm_text.lower()) if len(t) >= 3}
    if not q_tokens:
        return 0.0
    doc_tokens = set(_WORD_TOKEN_RE.findall(passage_header_and_text.lower()))
    if not doc_tokens:
        return 0.0
    matched = sum(1 for t in q_tokens if t in doc_tokens)
    return matched / len(q_tokens)


class V37RetrievalEngine:
    """Thread-safe V3.7 retrieval engine with mmap vectors, SQLite RO, pre-LIMIT filters, and Weighted RRF."""

    def __init__(
        self,
        index_config: ResolvedIndexConfig,
        settings: AEKBSettings,
        *,
        params: Optional[V37RetrievalParams] = None,
        catalog_notice_fn: Optional[Callable[[str], list[str]]] = None,
        cache_maxsize: int = 256,
    ) -> None:
        if index_config.active_version != "V3_7":
            raise ValueError(f"V37RetrievalEngine requires active_version=='V3_7', got {index_config.active_version}")
        if (
            index_config.dense_vectors_path is None
            or index_config.chunk_ids_path is None
            or index_config.valid_mask_path is None
            or index_config.model_cache_dir is None
        ):
            raise ValueError("ResolvedIndexConfig is missing V3.7 dense/model artifact paths")

        self.index_config = index_config
        self.settings = settings
        self.params = params or V37RetrievalParams()
        self._catalog_notice_fn = catalog_notice_fn
        self._cache_maxsize = cache_maxsize

        self.doc_vecs = np.load(index_config.dense_vectors_path, mmap_mode="r")
        self.chunk_ids = np.load(index_config.chunk_ids_path, mmap_mode="r")
        self.valid_mask = np.load(index_config.valid_mask_path, mmap_mode="r")
        if self.doc_vecs.ndim != 2 or self.doc_vecs.shape[1] != index_config.embedding_dim:
            raise ValueError(f"Unexpected doc_vecs shape: {self.doc_vecs.shape}")
        if len(self.chunk_ids) != self.doc_vecs.shape[0] or len(self.valid_mask) != self.doc_vecs.shape[0]:
            raise ValueError("Mismatched V3.7 numpy artifact lengths")

        # Validate chunk_ids strictly ascending once on init so np.searchsorted is safe
        cids_arr = np.asarray(self.chunk_ids)
        if cids_arr.size > 1 and not bool(np.all(cids_arr[1:] > cids_arr[:-1])):
            raise ValueError("chunk_ids_v3_7.npy must be strictly ascending")

        self.embedder = BGEQueryEmbedder.get_instance(
            index_config.model_id,
            index_config.model_cache_dir,
        )
        self.entity_linker = TrustGatedEntityLinker(index_config.knowledge_platform_db_path)
        self._eligible_kg_edge_count: int = self._count_eligible_kg_edges(
            index_config.knowledge_platform_db_path
        )

        pdir = str(settings.root_dir / "scripts" / "pipeline")
        if pdir not in __import__("sys").path:
            __import__("sys").path.insert(0, pdir)
        from grounding_engine import sanitize_untrusted_text  # type: ignore

        self._sanitize = sanitize_untrusted_text
        self._bundle_cache: OrderedDict[tuple[Any, ...], EvidenceBundle] = OrderedDict()
        self._cache_lock = threading.Lock()

        vmask_arr = np.asarray(self.valid_mask, dtype=bool)
        quar_set = {int(x) for x in cids_arr[~vmask_arr]}
        src_counts: dict[str, int] = {}
        init_conn = self._open_search_db_ro()
        try:
            for qrow in init_conn.execute(
                "SELECT chunk_id FROM passages WHERE scope_class = 'ambiguous_requires_review'"
            ).fetchall():
                quar_set.add(int(qrow[0]))
            for srow in init_conn.execute(
                "SELECT source_id, COUNT(*) FROM passages WHERE scope_class != 'ambiguous_requires_review' GROUP BY source_id"
            ).fetchall():
                src_counts[str(srow[0])] = int(srow[1])
        except sqlite3.OperationalError:
            pass
        finally:
            init_conn.close()
        self._quarantined_cids: frozenset[int] = frozenset(quar_set)
        self._source_chunk_counts: dict[str, int] = src_counts

    def _open_search_db_ro(self) -> sqlite3.Connection:
        return open_sqlite_ro(self.index_config.search_db_path, timeout=30.0)

    @staticmethod
    def _count_eligible_kg_edges(platform_db_path: Path) -> int:
        if not platform_db_path.exists():
            return 0
        try:
            conn = open_sqlite_ro(platform_db_path, timeout=10.0)
        except sqlite3.Error:
            return 0
        try:
            placeholders = ",".join("?" for _ in TECHNICAL_EXPANSION_REL_TYPES)
            row = conn.execute(
                f"SELECT COUNT(*) FROM knowledge_relationships "
                f"WHERE LOWER(relationship_status) = 'project_validated' "
                f"AND UPPER(relationship_type) IN ({placeholders})",
                tuple(sorted(TECHNICAL_EXPANSION_REL_TYPES)),
            ).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error:
            return 0
        finally:
            conn.close()

    def clear_cache(self, *, include_embedder_cache: bool = True) -> None:
        with self._cache_lock:
            self._bundle_cache.clear()
        if include_embedder_cache:
            self.embedder.clear_query_cache()

    def _build_filter_sql(
        self,
        *,
        domain: Optional[str],
        source_type: Optional[str],
        author: Optional[str],
        edition: Optional[str],
        source_id: Optional[str],
        concept_id: Optional[str],
    ) -> tuple[list[str], list[Any]]:
        clauses = ["p.scope_class != 'ambiguous_requires_review'"]
        args: list[Any] = []
        if domain:
            clauses.append("LOWER(p.domain) LIKE ?")
            args.append(f"%{domain.strip().lower()}%")
        if source_type:
            clauses.append("LOWER(p.source_type) = ?")
            args.append(source_type.strip().lower())
        if author:
            clauses.append("LOWER(p.authors) LIKE ?")
            args.append(f"%{author.strip().lower()}%")
        if edition:
            clauses.append("LOWER(p.edition) LIKE ?")
            args.append(f"%{edition.strip().lower()}%")
        if source_id:
            clauses.append("p.source_id = ?")
            args.append(source_id.strip())
        if concept_id:
            clauses.append("UPPER(p.concept_ids) LIKE ?")
            args.append(f"%{concept_id.strip().upper()}%")
        return clauses, args

    @staticmethod
    def _compile_exact_term_matcher(term: str) -> Callable[[str], bool]:
        """Build deterministic matcher (case-sensitive for mixed-case CamelCase identifiers)."""
        if is_mixed_case_camel_symbol(term):
            pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])")
            return lambda haystack: bool(pat.search(haystack))
        if any(ch.isupper() for ch in term) and ("-" in term or "::" in term or "->" in term or "=>" in term):
            return lambda haystack: term in haystack
        term_low = term.lower()
        return lambda haystack: term_low in haystack.lower()

    def _run_exact_match_channel(
        self,
        conn: sqlite3.Connection,
        terms: tuple[str, ...],
        *,
        filter_clauses: list[str],
        filter_params: list[Any],
        has_metadata_filter: bool,
    ) -> tuple[dict[int, float], dict[int, int], dict[int, list[str]], dict[int, str], int]:
        """Execute guarded FTS5 + literal verification for qualified structured symbols."""
        if not terms:
            return {}, {}, {}, {}, 0

        per_cid: dict[int, dict[str, Any]] = {}
        raw_fts_hits = 0
        cand_per_term = max(1, int(self.params.exact_match_cand_per_term))
        max_cands = max(1, int(self.params.exact_match_max_cands))
        sql_exact_join = (
            "SELECT p.chunk_id, p.source_id, p.title, p.section_title, p.passage_text "
            "FROM passages_fts "
            "JOIN passages p ON p.chunk_id = passages_fts.rowid "
            f"WHERE {' AND '.join(['passages_fts MATCH ?', *filter_clauses])} "
            "ORDER BY bm25(passages_fts, 8.0, 4.0, 4.0, 5.0, 1.0) ASC LIMIT ?"
        )

        for term in terms:
            sub_tokens = [t.lower() for t in _EXACT_FTS_TERM_RE.findall(term) if len(t) >= 2]
            if not sub_tokens:
                continue
            fts_expr = " AND ".join(_quote_fts_token(t) for t in sub_tokens[:6])
            try:
                if has_metadata_filter:
                    rows = conn.execute(sql_exact_join, [fts_expr, *filter_params, cand_per_term]).fetchall()
                else:
                    fetch_k = cand_per_term + min(len(self._quarantined_cids), 64)
                    rows = conn.execute(
                        "SELECT p.chunk_id, p.source_id, p.title, p.section_title, p.passage_text "
                        "FROM passages_fts "
                        "JOIN passages p ON p.chunk_id = passages_fts.rowid "
                        "WHERE passages_fts MATCH ? AND p.scope_class != 'ambiguous_requires_review' "
                        "ORDER BY bm25(passages_fts, 8.0, 4.0, 4.0, 5.0, 1.0) ASC LIMIT ?",
                        [fts_expr, fetch_k],
                    ).fetchall()
            except sqlite3.OperationalError:
                rows = []

            raw_fts_hits += len(rows)
            matcher = self._compile_exact_term_matcher(term)
            taken = 0
            for r in rows:
                cid = int(r["chunk_id"])
                if cid in self._quarantined_cids:
                    continue
                taken += 1
                if taken > cand_per_term and not has_metadata_filter:
                    break
                haystack = f"{r['title'] or ''} {r['section_title'] or ''} {r['passage_text'] or ''}"
                if not matcher(haystack):
                    continue
                entry = per_cid.get(cid)
                if entry is None:
                    entry = {
                        "chunk_id": cid,
                        "source_id": str(r["source_id"] or ""),
                        "matched_terms": [],
                    }
                    per_cid[cid] = entry
                if term not in entry["matched_terms"]:
                    entry["matched_terms"].append(term)

        ranked = sorted(
            per_cid.values(),
            key=lambda d: (len(d["matched_terms"]), sum(len(x) for x in d["matched_terms"]), -d["chunk_id"]),
            reverse=True,
        )[:max_cands]

        exact_scores: dict[int, float] = {}
        exact_ranks: dict[int, int] = {}
        exact_terms_by_cid: dict[int, list[str]] = {}
        exact_sources_by_cid: dict[int, str] = {}
        denom = max(1, len(terms))
        for idx, d in enumerate(ranked, start=1):
            cid = int(d["chunk_id"])
            exact_scores[cid] = round(len(d["matched_terms"]) / denom, 4)
            exact_ranks[cid] = idx
            exact_terms_by_cid[cid] = list(d["matched_terms"])
            exact_sources_by_cid[cid] = str(d["source_id"])
        return exact_scores, exact_ranks, exact_terms_by_cid, exact_sources_by_cid, raw_fts_hits

    def search_evidence(
        self,
        query: str,
        *,
        top_k: int = 8,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        author: Optional[str] = None,
        edition: Optional[str] = None,
        source_id: Optional[str] = None,
        concept_id: Optional[str] = None,
        use_graph: Optional[bool] = None,
        allow_extracted_kg: Optional[bool] = None,
        max_tokens: int = 4000,
        use_cache: bool = True,
    ) -> EvidenceBundle:
        """Execute hybrid V3.7 retrieval and emit the versioned EvidenceBundle contract."""
        t_start = time.perf_counter()
        eff_top_k = max(1, min(int(top_k), self.settings.max_top_k))
        eff_mode = (mode or "hybrid").strip().lower()
        if eff_mode in {"neural", "semantic_bge"}:
            eff_mode = "semantic"
        elif eff_mode in {"hybrid_neural", "hybrid_rrf", "hybrid_graph", "graph_assisted"}:
            eff_mode = "hybrid"
        requested_mode = eff_mode

        eff_use_graph = (
            self.params.use_graph_default if use_graph is None else bool(use_graph)
        )
        eff_allow_extracted = (
            self.params.allow_extracted_kg if allow_extracted_kg is None else allow_extracted_kg
        )
        cache_key = (
            query,
            eff_top_k,
            eff_mode,
            domain or "",
            source_type or "",
            author or "",
            edition or "",
            source_id or "",
            concept_id or "",
            bool(eff_use_graph),
            bool(eff_allow_extracted),
            int(max_tokens),
            self.params.w_bm25,
            self.params.w_dense,
            self.params.rrf_k,
            self.params.cand_k,
            self.params.max_per_chapter,
            self.params.max_per_source,
            self.params.source_coherence_weight,
            self.params.header_overlap_weight,
            self.params.adaptive_source_dominance_ratio,
            self.params.fifth_slot_base_ratio,
            self.params.magnitude_weight,
            bool(self.params.include_missing_bm25_prior),
            self.params.large_source_dampening,
            self.params.multi_chapter_bonus,
            self.params.edition_query_max_per_source,
            bool(self.params.enable_query_router),
            bool(self.params.enable_policy_channel_routing),
            bool(self.params.enable_exact_match),
            self.params.exact_match_alpha,
            self.params.exact_match_min_dense,
            bool(self.params.use_evidence_selector),
            bool(self.params.use_evidence_validator),
        )
        if use_cache:
            with self._cache_lock:
                cached = self._bundle_cache.get(cache_key)
                if cached is not None:
                    self._bundle_cache.move_to_end(cache_key)
                    hit_copy = cached.model_copy(deep=True)
                    hit_copy.bundle_id = f"EB-{uuid.uuid4().hex[:12].upper()}"
                    hit_copy.diagnostics.cache_hit = True
                    hit_copy.diagnostics.stage_timings_ms["total_ms"] = round(
                        (time.perf_counter() - t_start) * 1000.0, 2
                    )
                    return hit_copy

        stage_ms: dict[str, float] = {}

        # Stage 1: Engineering query normalization + deterministic policy routing (WP-2.1)
        t0 = time.perf_counter()
        nq: NormalizedQuery = normalize_engineering_query(
            query, query_prefix=self.index_config.query_prefix
        )
        stage_ms["normalize_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

        t0 = time.perf_counter()
        if self.params.enable_query_router:
            policy_decision = classify_query(nq)
        else:
            policy_decision = QueryPolicyDecision(
                query_class=QUERY_CLASS_CONCEPTUAL_GENERAL,
                recommended_channels=("dense", "bm25"),
                policy_trace={
                    "router_version": "wp2_1_v1",
                    "query_class": QUERY_CLASS_CONCEPTUAL_GENERAL,
                    "recommended_channels": ["dense", "bm25"],
                    "matched_rules": ["router_disabled_fallback"],
                    "detected_symbols": list(nq.detected_symbols),
                    "has_code_or_math": bool(nq.has_code_or_math),
                    "edition_hint": nq.edition_hint,
                    "fallback_to_default": True,
                    "routing_ms": 0.0,
                },
            )
        stage_ms["route_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

        # Stage 2: Opt-in trust-gated EntityLinker (WP-2.5B: skip hot path when 0 eligible edges)
        t0 = time.perf_counter()
        kg_executed = False
        kg_skipped_reason: Optional[str] = None
        if not eff_use_graph:
            kg_res = EntityLinkResult()
            kg_skipped_reason = "use_graph_disabled"
        elif not self.index_config.knowledge_platform_db_path.exists():
            kg_res = EntityLinkResult()
            kg_skipped_reason = "missing_platform_db"
        elif self._eligible_kg_edge_count == 0 and not eff_allow_extracted:
            kg_res = EntityLinkResult()
            kg_skipped_reason = "zero_eligible_project_validated_technical_edges"
        else:
            kg_res = self.entity_linker.link(
                nq.normalized_text,
                allow_extracted=eff_allow_extracted,
            )
            kg_executed = True

        policy_trace = dict(policy_decision.policy_trace)
        use_exact_channel = False
        if (
            requested_mode == "hybrid"
            and self.params.enable_query_router
            and self.params.enable_policy_channel_routing
        ):
            if policy_decision.query_class == QUERY_CLASS_EXACT_SYMBOL:
                eff_mode = "semantic"
                use_exact_channel = bool(self.params.enable_exact_match)
            elif policy_decision.query_class == QUERY_CLASS_EDITION_COMPARISON:
                eff_mode = "semantic"
                use_exact_channel = False
            elif policy_decision.query_class == QUERY_CLASS_MULTI_HOP_DIAGNOSTIC:
                eff_mode = "hybrid"
                use_exact_channel = False
            else:
                eff_mode = "hybrid"
                use_exact_channel = False

        policy_trace.update(
            {
                "requested_mode": requested_mode,
                "effective_mode": eff_mode,
                "exact_channel_authorized": use_exact_channel,
                "kg_eligible_edges": self._eligible_kg_edge_count,
                "kg_executed": kg_executed,
                "kg_skipped_reason": kg_skipped_reason,
            }
        )

        effective_query_text = nq.normalized_text
        if eff_use_graph and kg_res.expansion_terms:
            effective_query_text = f"{nq.normalized_text} {' '.join(kg_res.expansion_terms)}"
            nq_eff = normalize_engineering_query(
                effective_query_text,
                query_prefix=self.index_config.query_prefix,
            )
        else:
            nq_eff = nq
        stage_ms["entity_link_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

        filter_clauses, filter_params = self._build_filter_sql(
            domain=domain,
            source_type=source_type,
            author=author,
            edition=edition,
            source_id=source_id,
            concept_id=concept_id,
        )
        from aekb.retrieval.support_policy import requested_title
        catalog_title = requested_title(query)
        if catalog_title:
            # Apply the title alongside eligibility and caller filters before ranking.
            filter_clauses.append("LOWER(TRIM(p.title)) = ?")
            filter_params.append(catalog_title)
        has_metadata_filter = len(filter_clauses) > 1
        cand_limit = max(eff_top_k * 8, self.params.cand_k)

        bm25_ranks: dict[int, int] = {}
        bm25_scores: dict[int, float] = {}
        dense_ranks: dict[int, int] = {}
        dense_scores: dict[int, float] = {}
        exact_scores: dict[int, float] = {}
        exact_ranks: dict[int, int] = {}
        exact_terms_by_cid: dict[int, list[str]] = {}
        exact_sources_by_cid: dict[int, str] = {}
        exact_terms_used: tuple[str, ...] = ()
        exact_raw_fts_hits = 0
        filtered_row_count = 0

        conn = self._open_search_db_ro()
        try:
            # Stage 3: Pre-LIMIT SQL-pushed FTS5 retrieval (OR-scored BM25 + AND phrase candidate merge)
            t0 = time.perf_counter()
            if eff_mode in {"bm25", "hybrid"} and (nq_eff.fts_or_query or nq_eff.fts_match_query):
                where_sql = " AND ".join(["passages_fts MATCH ?", *filter_clauses])
                sql_fts_join = (
                    "SELECT p.chunk_id, "
                    "-bm25(passages_fts, 8.0, 4.0, 4.0, 5.0, 1.0) AS score "
                    "FROM passages_fts "
                    "JOIN passages p ON p.chunk_id = passages_fts.rowid "
                    f"WHERE {where_sql} "
                    "ORDER BY score DESC LIMIT ?"
                )
                sql_fts_pure = (
                    "SELECT rowid AS chunk_id, "
                    "-bm25(passages_fts, 8.0, 4.0, 4.0, 5.0, 1.0) AS score "
                    "FROM passages_fts "
                    "WHERE passages_fts MATCH ? "
                    "ORDER BY score DESC LIMIT ?"
                )
                merged_fts: dict[int, float] = {}

                def _run_fts_query(match_expr: str, limit_k: int) -> None:
                    try:
                        if has_metadata_filter:
                            for r in conn.execute(sql_fts_join, [match_expr, *filter_params, limit_k]).fetchall():
                                cid = int(r["chunk_id"])
                                sc = float(r["score"])
                                if cid not in merged_fts or sc > merged_fts[cid]:
                                    merged_fts[cid] = sc
                        else:
                            fetch_k = limit_k + min(len(self._quarantined_cids), 128)
                            raw_rows = conn.execute(sql_fts_pure, [match_expr, fetch_k]).fetchall()
                            taken = 0
                            for r in raw_rows:
                                cid = int(r["chunk_id"])
                                if cid in self._quarantined_cids:
                                    continue
                                sc = float(r["score"])
                                if cid not in merged_fts or sc > merged_fts[cid]:
                                    merged_fts[cid] = sc
                                taken += 1
                                if taken >= limit_k:
                                    break
                            if taken < limit_k and len(raw_rows) == fetch_k and self._quarantined_cids:
                                for r in conn.execute(sql_fts_join, [match_expr, *filter_params, limit_k]).fetchall():
                                    cid = int(r["chunk_id"])
                                    sc = float(r["score"])
                                    if cid not in merged_fts or sc > merged_fts[cid]:
                                        merged_fts[cid] = sc
                    except sqlite3.OperationalError:
                        pass

                primary_q = nq_eff.fts_or_query or nq_eff.fts_match_query
                _run_fts_query(primary_q, cand_limit)
                if nq_eff.fts_match_query and nq_eff.fts_match_query != primary_q:
                    _run_fts_query(nq_eff.fts_match_query, max(1, cand_limit // 2))

                ordered_fts = sorted(merged_fts.items(), key=lambda x: x[1], reverse=True)[:cand_limit]
                for rank_idx, (cid, sc) in enumerate(ordered_fts, start=1):
                    bm25_ranks[cid] = rank_idx
                    bm25_scores[cid] = sc
            stage_ms["fts_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

            # Stage 3B: Guarded Exact-Match channel for qualified structured symbols (WP-2.2B)
            t0 = time.perf_counter()
            if use_exact_channel:
                exact_terms_used = extract_eligible_exact_symbols(
                    nq_eff,
                    max_terms=self.params.exact_match_max_terms,
                )
                if exact_terms_used:
                    (
                        exact_scores,
                        exact_ranks,
                        exact_terms_by_cid,
                        exact_sources_by_cid,
                        exact_raw_fts_hits,
                    ) = self._run_exact_match_channel(
                        conn,
                        exact_terms_used,
                        filter_clauses=filter_clauses,
                        filter_params=filter_params,
                        has_metadata_filter=has_metadata_filter,
                    )
            stage_ms["exact_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

            # Stage 4: BGE query embedding
            t0 = time.perf_counter()
            q_vec: Optional[np.ndarray] = None
            if eff_mode in {"semantic", "hybrid"}:
                q_vec = self.embedder.encode_text(nq_eff.dense_query_text)
            stage_ms["embed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

            # Stage 5: Dense mmap vector scan with pre-LIMIT metadata filter pushdown
            t0 = time.perf_counter()
            if q_vec is not None and eff_mode in {"semantic", "hybrid"}:
                if has_metadata_filter:
                    where_sql = " AND ".join(filter_clauses)
                    elig_cids = np.fromiter(
                        (
                            int(r[0])
                            for r in conn.execute(
                                f"SELECT p.chunk_id FROM passages p WHERE {where_sql} ORDER BY p.chunk_id ASC",
                                filter_params,
                            ).fetchall()
                        ),
                        dtype=np.int64,
                    )
                    if elig_cids.size > 0:
                        pos = np.searchsorted(self.chunk_ids, elig_cids)
                        in_bounds = pos < len(self.chunk_ids)
                        pos = pos[in_bounds]
                        elig_cids = elig_cids[in_bounds]
                        exact_match = self.chunk_ids[pos] == elig_cids
                        pos = pos[exact_match]
                        mask_ok = np.asarray(self.valid_mask[pos], dtype=bool)
                        pos = pos[mask_ok]
                        if pos.size > 0:
                            sims_sub = np.asarray(self.doc_vecs[pos], dtype=np.float32) @ q_vec
                            k_take = min(cand_limit, int(sims_sub.size))
                            if k_take == sims_sub.size:
                                top_local = np.argsort(sims_sub)[::-1]
                            else:
                                part = np.argpartition(sims_sub, -k_take)[-k_take:]
                                top_local = part[np.argsort(sims_sub[part])[::-1]]
                            for rank_idx, li in enumerate(top_local, start=1):
                                arr_idx = int(pos[int(li)])
                                cid = int(self.chunk_ids[arr_idx])
                                dense_ranks[cid] = rank_idx
                                dense_scores[cid] = float(sims_sub[int(li)])
                else:
                    sims_all = np.matmul(self.doc_vecs, q_vec)
                    masked_sims = np.where(self.valid_mask, sims_all, -1e9)
                    k_take = min(cand_limit, int(masked_sims.size))
                    part = np.argpartition(masked_sims, -k_take)[-k_take:]
                    top_idx = part[np.argsort(masked_sims[part])[::-1]]
                    for rank_idx, arr_idx in enumerate(top_idx, start=1):
                        score_val = float(masked_sims[int(arr_idx)])
                        if score_val <= -1e8:
                            continue
                        cid = int(self.chunk_ids[int(arr_idx)])
                        dense_ranks[cid] = rank_idx
                        dense_scores[cid] = score_val
            stage_ms["dense_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

            # Stage 6: Weighted RRF fusion with full union dense cross-scoring + guarded Exact-Match boost
            t0 = time.perf_counter()
            base_cids_set = set(bm25_ranks.keys()) | set(dense_ranks.keys())
            all_cids = sorted(base_cids_set | set(exact_ranks.keys()))
            if q_vec is not None and eff_mode in {"semantic", "hybrid"} and all_cids:
                cids_arr = np.asarray(all_cids, dtype=np.int64)
                pos = np.searchsorted(self.chunk_ids, cids_arr)
                in_b = pos < len(self.chunk_ids)
                cids_arr = cids_arr[in_b]
                pos = pos[in_b]
                exact_m = self.chunk_ids[pos] == cids_arr
                cids_arr = cids_arr[exact_m]
                pos = pos[exact_m]
                mask_m = np.asarray(self.valid_mask[pos], dtype=bool)
                if cids_arr.size > 0:
                    sims_union = np.asarray(self.doc_vecs[pos], dtype=np.float32) @ q_vec
                    for ci, sm, mv in zip(cids_arr, sims_union, mask_m):
                        if bool(mv):
                            dense_scores[int(ci)] = float(sm)
                    union_dense_order = sorted(
                        all_cids,
                        key=lambda cid: dense_scores.get(cid, -1e9),
                        reverse=True,
                    )
                    for rank_idx, cid in enumerate(union_dense_order, start=1):
                        if cid in dense_scores:
                            dense_ranks[cid] = rank_idx

            # Reject unqualified exact-only candidates failing the dense eligibility floor
            exact_floor_rejected = 0
            exact_kept_cids: set[int] = set()
            if exact_ranks:
                filtered_all_cids: list[int] = []
                for cid in all_cids:
                    if cid in exact_ranks:
                        d_sc = dense_scores.get(cid, 0.0)
                        if cid not in base_cids_set and d_sc < self.params.exact_match_min_dense:
                            exact_floor_rejected += 1
                            continue
                        if d_sc >= self.params.exact_match_min_dense:
                            exact_kept_cids.add(cid)
                    filtered_all_cids.append(cid)
                all_cids = filtered_all_cids

            base_scores_stage6: dict[int, float] = {}
            rrf_k = self.params.rrf_k
            miss_bm25_rank = cand_limit + 40
            max_bm25_cand = max(bm25_scores.values(), default=1.0)
            for cid in all_cids:
                if eff_mode == "bm25":
                    sc = bm25_scores.get(cid, 0.0)
                elif eff_mode == "semantic":
                    sc = dense_scores.get(cid, 0.0)
                else:
                    s_lex = (
                        self.params.w_bm25 / (rrf_k + bm25_ranks[cid])
                        if cid in bm25_ranks
                        else (
                            (self.params.w_bm25 / (rrf_k + miss_bm25_rank))
                            if self.params.include_missing_bm25_prior
                            else 0.0
                        )
                    )
                    s_sem = (
                        self.params.w_dense / (rrf_k + dense_ranks[cid])
                        if cid in dense_ranks
                        else 0.0
                    )
                    sc = s_lex + s_sem
                    if self.params.magnitude_weight > 0.0:
                        bn = bm25_scores.get(cid, 0.0) / max(max_bm25_cand, 1e-6)
                        cn = max(0.0, dense_scores.get(cid, 0.0))
                        sc += self.params.magnitude_weight * (
                            self.params.w_bm25 * bn + self.params.w_dense * cn
                        )
                base_scores_stage6[cid] = sc

            max_base_cand = max(base_scores_stage6.values(), default=1.0)
            if max_base_cand <= 0.0:
                max_base_cand = 1.0
            fused: list[tuple[int, float]] = []
            for cid in all_cids:
                sc = base_scores_stage6[cid]
                ex_sc = exact_scores.get(cid, 0.0)
                if ex_sc > 0.0 and cid in exact_kept_cids and self.params.exact_match_alpha > 0.0:
                    sc += self.params.exact_match_alpha * max_base_cand * ex_sc
                fused.append((cid, sc))
            fused.sort(key=lambda x: x[1], reverse=True)
            stage_ms["rrf_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

            # Stage 7: Hydrate candidates, preserve conflicts/editions, enforce source/chapter diversity
            t0 = time.perf_counter()
            fetch_ids = [cid for cid, _ in fused[: max(eff_top_k * 8, 64)]]
            rows_by_cid: dict[int, dict[str, Any]] = {}
            if fetch_ids:
                placeholders = ",".join("?" for _ in fetch_ids)
                for r in conn.execute(
                    f"SELECT * FROM passages WHERE chunk_id IN ({placeholders})",
                    fetch_ids,
                ).fetchall():
                    rows_by_cid[int(r["chunk_id"])] = dict(r)
        finally:
            conn.close()

        # WP-2.3: Aggregate deduplicated CandidateRecord provenance before Stage 7 ranking/selection
        t_agg = time.perf_counter()
        fused_scores_map = {cid: float(sc) for cid, sc in fused}
        candidate_records: dict[str, CandidateRecord] = aggregate_candidates(
            chunk_ids_in_order=[cid for cid, _ in fused[: max(eff_top_k * 8, 64)]],
            rows_by_cid=rows_by_cid,
            bm25_scores=bm25_scores,
            bm25_ranks=bm25_ranks,
            dense_scores=dense_scores,
            dense_ranks=dense_ranks,
            exact_scores=exact_scores,
            exact_ranks=exact_ranks,
            exact_terms_by_cid=exact_terms_by_cid,
            exact_sources_by_cid=exact_sources_by_cid,
            fused_scores_by_cid=fused_scores_map,
            policy_trace=policy_trace,
        )
        candidate_by_cid: dict[int, CandidateRecord] = {
            rec.chunk_id: rec for rec in candidate_records.values()
        }
        stage_ms["candidate_agg_ms"] = round((time.perf_counter() - t_agg) * 1000.0, 2)

        base_scored: list[tuple[int, float, str]] = []
        base_score_by_cid: dict[int, float] = {}
        ranking_reasons_by_cid: dict[int, list[str]] = {}
        scores_by_source: dict[str, list[float]] = {}
        chapters_by_source: dict[str, set[str]] = {}
        for cid, sc in fused[: max(eff_top_k * 8, 64)]:
            r_meta = rows_by_cid.get(cid)
            if not r_meta or str(r_meta.get("scope_class") or "") == "ambiguous_requires_review":
                continue
            cand_rec = candidate_by_cid.get(cid)
            r_reasons: list[str] = [f"channel:{ch}" for ch in (cand_rec.channels if cand_rec else ())]
            stype = str(r_meta.get("source_type") or "")
            summary_mult = 0.68 if stype == "kb_domain_summary" else 1.0
            if summary_mult < 1.0:
                r_reasons.append("summary_dampened")
            base_sc = sc * summary_mult
            if self.params.header_overlap_weight > 0.0:
                hdr_text = (
                    f"{r_meta.get('title', '')} {r_meta.get('authors', '')} {r_meta.get('edition', '')} "
                    f"{r_meta.get('domain', '')} {r_meta.get('chapter_title', '')} "
                    f"{r_meta.get('section_title', '')} {r_meta.get('concept_ids', '')}"
                )
                hdr_ov = _compute_lexical_overlap(nq.normalized_text, hdr_text)
                if hdr_ov > 0.0:
                    r_reasons.append("header_lexical_overlap")
                base_sc *= 1.0 + self.params.header_overlap_weight * hdr_ov
            sid = str(r_meta.get("source_id") or "")
            if self.params.large_source_dampening > 0.0:
                scnt = self._source_chunk_counts.get(sid, 100)
                if scnt > 1500:
                    base_sc /= 1.0 + self.params.large_source_dampening * math.log(scnt / 1500.0)
                    r_reasons.append("large_source_dampened")
            base_scored.append((cid, base_sc, sid))
            base_score_by_cid[cid] = base_sc
            ranking_reasons_by_cid[cid] = r_reasons
            scores_by_source.setdefault(sid, []).append(base_sc)
            chapters_by_source.setdefault(sid, set()).add(str(r_meta.get("chapter_title") or ""))

        raw_src_best = {s: max(vals) for s, vals in scores_by_source.items()}
        src_coherence: dict[str, float] = {}
        if self.params.source_coherence_weight > 0.0:
            for sid, scs in scores_by_source.items():
                top_src_scores = sorted(scs, reverse=True)[:3]
                chap_mult = 1.0 + self.params.multi_chapter_bonus * min(
                    2, max(0, len(chapters_by_source.get(sid, ())) - 1)
                )
                src_coherence[sid] = (sum(top_src_scores) / 3.0) * chap_mult

        rescored: list[tuple[int, float]] = []
        for cid, base_sc, sid in base_scored:
            coh = src_coherence.get(sid, 0.0) if self.params.source_coherence_weight > 0.0 else 0.0
            if coh > 0.0:
                ranking_reasons_by_cid[cid].append("source_coherence_applied")
            rescored.append((cid, base_sc + self.params.source_coherence_weight * coh))
        rescored.sort(key=lambda x: x[1], reverse=True)
        fused = rescored

        is_comparison_or_edition = bool(nq.edition_hint or _COMPARISON_OR_EDITION_RE.search(query))
        eff_max_per_source = (
            min(self.params.max_per_source, self.params.edition_query_max_per_source)
            if is_comparison_or_edition
            else self.params.max_per_source
        )
        top_sid = str(rows_by_cid[fused[0][0]].get("source_id") or "") if fused else ""
        second_src_best = next(
            (
                sc
                for cid, sc in fused
                if str(rows_by_cid[cid].get("source_id") or "") != top_sid
            ),
            0.0,
        )
        raw_second_src_best = max((v for s, v in raw_src_best.items() if s != top_sid), default=0.0)

        items: list[EvidenceItem] = []
        title_editions: dict[str, set[str]] = {}
        item_provenance_trace: list[dict[str, Any]] = []
        overlaps: list[float] = []
        top_dense = max(dense_scores.values()) if dense_scores else 0.0
        top_bm25 = max(bm25_scores.values()) if bm25_scores else 0.0

        selected_entries: list[tuple[int, float, dict[str, Any], str, list[str]]] = []
        selection_trace: dict[str, Any] = {}
        dedup_count = 0

        if self.params.use_evidence_selector:
            t_sel = time.perf_counter()
            selectable: list[SelectableCandidate] = []
            for cid, fusion_score in fused:
                row = rows_by_cid.get(cid)
                if not row:
                    continue
                filtered_row_count += 1
                sid = str(row.get("source_id") or "")
                edition_str = str(row.get("edition") or "")
                selectable.append(
                    SelectableCandidate(
                        chunk_id=cid,
                        passage_id=f"{sid}::chunk_{cid}",
                        source_id=sid,
                        edition=edition_str,
                        chapter_title=str(row.get("chapter_title") or ""),
                        cleaned_text=str(row.get("passage_text") or ""),
                        selection_score=float(fusion_score),
                        pure_relevance_score=float(base_score_by_cid.get(cid, fusion_score)),
                        ranking_reasons=tuple(ranking_reasons_by_cid.get(cid, ())),
                        row=row,
                    )
                )
            sel_res = select_evidence_candidates(
                selectable,
                top_k=eff_top_k,
                max_tokens=max_tokens,
                max_per_chapter=self.params.max_per_chapter,
                max_per_source=self.params.max_per_source,
                edition_query_max_per_source=self.params.edition_query_max_per_source,
                is_comparison_or_edition=is_comparison_or_edition,
                source_id_filter=source_id,
                sanitize_fn=self._sanitize,
            )
            dedup_count = sel_res.deduplicated_count
            selection_trace = sel_res.selection_trace
            for sc in sel_res.selected:
                selected_entries.append(
                    (
                        sc.chunk_id,
                        sc.selection_score,
                        sc.row,
                        sc.cleaned_text,
                        sel_res.inclusion_reasons.get(sc.chunk_id, []),
                    )
                )
            stage_ms["select_ms"] = round((time.perf_counter() - t_sel) * 1000.0, 2)
        else:
            seen_same_edition_hash: set[tuple[str, str, str]] = set()
            chapter_counts: dict[tuple[str, str], int] = {}
            source_counts: dict[str, int] = {}
            token_budget_words = int(max_tokens * 0.75)
            words_used = 0
            for cid, fusion_score in fused:
                row = rows_by_cid.get(cid)
                if not row:
                    continue
                filtered_row_count += 1
                sid = str(row.get("source_id") or "")
                edition_str = str(row.get("edition") or "")
                cleaned_text, _ = self._sanitize(str(row.get("passage_text") or ""))
                norm_hash = hashlib.sha256(
                    " ".join(cleaned_text.lower().split()).encode("utf-8")
                ).hexdigest()
                dedup_key = (sid, edition_str, norm_hash)
                if dedup_key in seen_same_edition_hash:
                    dedup_count += 1
                    continue
                seen_same_edition_hash.add(dedup_key)
                chap_str = str(row.get("chapter_title") or "")
                chap_key = (sid, chap_str)
                allow_dom_bypass = (
                    self.params.adaptive_source_dominance_ratio > 0.0
                    and not is_comparison_or_edition
                    and not source_id
                    and sid == top_sid
                    and second_src_best > 0.0
                    and fusion_score >= self.params.adaptive_source_dominance_ratio * second_src_best
                )
                allow_fifth_bypass = (
                    self.params.fifth_slot_base_ratio > 0.0
                    and not is_comparison_or_edition
                    and not source_id
                    and sid == top_sid
                    and source_counts.get(sid, 0) < 5
                    and raw_second_src_best > 0.0
                    and base_score_by_cid.get(cid, 0.0) >= self.params.fifth_slot_base_ratio * raw_second_src_best
                )
                allow_bypass = allow_dom_bypass or allow_fifth_bypass
                if chapter_counts.get(chap_key, 0) >= self.params.max_per_chapter and not allow_bypass:
                    continue
                if not source_id and source_counts.get(sid, 0) >= eff_max_per_source and not allow_bypass:
                    continue
                wc = len(cleaned_text.split())
                if selected_entries and (words_used + wc) > token_budget_words:
                    break
                chapter_counts[chap_key] = chapter_counts.get(chap_key, 0) + 1
                source_counts[sid] = source_counts.get(sid, 0) + 1
                words_used += wc
                selected_entries.append((cid, fusion_score, row, cleaned_text, ["baseline_selector"]))
                if len(selected_entries) >= eff_top_k:
                    break
            selection_trace = {"selector_version": "baseline_disabled", "selected_count": len(selected_entries)}

        # Hydrate selected candidates into EvidenceItem list
        for cid, fusion_score, row, cleaned_text, sel_reasons in selected_entries:
            sid = str(row.get("source_id") or "")
            edition_str = str(row.get("edition") or "")
            title_str = str(row.get("title") or "")
            chap_str = str(row.get("chapter_title") or "")

            # Dense cosine: exact cached value if scored, else direct vector dot product if q_vec exists
            cos_val = dense_scores.get(cid)
            if cos_val is None and q_vec is not None:
                arr_pos = int(np.searchsorted(self.chunk_ids, cid))
                if arr_pos < len(self.chunk_ids) and int(self.chunk_ids[arr_pos]) == cid and bool(self.valid_mask[arr_pos]):
                    cos_val = float(self.doc_vecs[arr_pos] @ q_vec)
                else:
                    cos_val = 0.0
            elif cos_val is None:
                cos_val = 0.0
            cos_clamped = min(1.0, max(0.0, float(cos_val)))
            top_dense = max(top_dense, cos_clamped)

            bm25_val = float(bm25_scores.get(cid, 0.0))
            header_and_text = f"{title_str} {chap_str} {row.get('section_title', '')} {cleaned_text}"
            overlap = _compute_lexical_overlap(nq.normalized_text, header_and_text)
            overlaps.append(overlap)

            # Deterministic RuleBaseline confidence combining dense similarity, lexical overlap, and BM25 rank evidence
            bm25_component = min(1.0, bm25_val / 35.0) if bm25_val > 0.0 else 0.0
            if eff_mode == "bm25":
                conf = round(min(1.0, max(0.0, 0.55 * bm25_component + 0.45 * overlap)), 4)
            elif eff_mode == "semantic":
                conf = round(min(1.0, max(0.0, 0.78 * cos_clamped + 0.22 * overlap)), 4)
            else:
                conf = round(
                    min(1.0, max(0.0, 0.62 * cos_clamped + 0.23 * overlap + 0.15 * bm25_component)),
                    4,
                )

            raw_ps = row.get("page_start")
            raw_pe = row.get("page_end")
            page_verified = raw_ps is not None and int(raw_ps) >= 1
            page_start = int(raw_ps) if page_verified else None
            page_end = (
                int(raw_pe)
                if (page_start is not None and raw_pe is not None and int(raw_pe) >= page_start)
                else page_start
            )

            pid = f"{sid}::chunk_{cid}"
            file_path = str(row.get("file_path") or "")
            section_title = str(row.get("section_title") or "")
            section_path = f"{chap_str} > {section_title}".strip(" >")
            title_base = title_str.lower().split(",")[0].strip()
            if edition_str:
                title_editions.setdefault(title_base, set()).add(edition_str)

            page_cit = f"p.{page_start}" if page_verified and page_start == page_end else (
                f"pp.{page_start}-{page_end}" if page_verified else "unverified page"
            )
            citation = f"{title_str} ({sid}, {section_path or 'Section'}, {page_cit}) [{pid}]"

            ktype_raw = str(row.get("source_type") or "passage").lower()
            ktype = (
                KnowledgeTypeTag(ktype_raw)
                if ktype_raw in {tag.value for tag in KnowledgeTypeTag}
                else KnowledgeTypeTag.PASSAGE
            )

            base_ch = "bm25" if eff_mode == "bm25" else ("dense_bge" if eff_mode == "semantic" else "hybrid_rrf")
            cand_rec = candidate_by_cid.get(cid)
            in_base_ch = cid in base_cids_set
            in_exact_ch = cid in exact_ranks
            item_channels = ([base_ch] if in_base_ch else []) + (["exact_match"] if in_exact_ch else [])
            ret_method = "+".join(item_channels) if item_channels else base_ch
            item_provenance_trace.append(
                {
                    "rank": len(items) + 1,
                    "passage_id": pid,
                    "source_id": sid,
                    "document_id": cand_rec.document_id if cand_rec else "",
                    "edition_id": cand_rec.edition_id if cand_rec else "",
                    "format": cand_rec.format if cand_rec else "",
                    "channels": list(cand_rec.channels) if cand_rec else item_channels,
                    "channel_scores": dict(cand_rec.channel_scores) if cand_rec else {},
                    "channel_ranks": dict(cand_rec.channel_ranks) if cand_rec else {},
                    "base_candidate": in_base_ch,
                    "exact_candidate": in_exact_ch,
                    "exact_matched_terms": list(cand_rec.exact_matched_terms) if cand_rec else exact_terms_by_cid.get(cid, []),
                    "exact_score": exact_scores.get(cid, 0.0),
                    "pure_relevance_score": round(float(base_score_by_cid.get(cid, fusion_score)), 6),
                    "ranking_reasons": list(ranking_reasons_by_cid.get(cid, ())),
                    "selection_reasons": list(sel_reasons),
                }
            )

            items.append(
                EvidenceItem(
                    rank=len(items) + 1,
                    passage_id=pid,
                    content=cleaned_text,
                    provenance=EvidenceProvenance(
                        source_id=sid,
                        work_id=f"WORK-{sid}",
                        edition_id=f"{sid}::{edition_str or '1.0'}",
                        chapter_id=f"{sid}::ch_{hashlib.md5(chap_str.encode('utf-8')).hexdigest()[:8]}",
                        section_id=pid,
                        passage_id=pid,
                        title=title_str,
                        author=str(row.get("authors") or ""),
                        published_at="",
                        edition=edition_str,
                        license_id=str(row.get("license") or "UNKNOWN"),
                        rights_status="verified",
                        file_path=file_path,
                        provenance_uri=file_path,
                        provenance_format=infer_provenance_format(file_path),
                        section_path=section_path,
                        page_start=page_start,
                        page_end=page_end,
                        page_verified=page_verified,
                        page_extraction_method="page_marker" if page_verified else "none",
                        citation=citation,
                    ),
                    retrieval=EvidenceRetrievalMeta(
                        index_version=self.index_config.active_version,
                        index_id=self.index_config.index_id,
                        retrieval_method=ret_method,
                        bm25_score=round(bm25_val, 4),
                        bm25_rank=bm25_ranks.get(cid),
                        dense_score=round(cos_clamped, 4),
                        dense_rank=dense_ranks.get(cid),
                        fusion_score=round(float(fusion_score), 6),
                        reranker_applied=False,
                        reranker_score=None,
                        confidence=conf,
                        kg_expanded=bool(eff_use_graph and kg_res.expansion_terms),
                        kg_terms_added=list(kg_res.expansion_terms),
                    ),
                    quality=EvidenceQuality(
                        domain=str(row.get("domain") or ""),
                        subdomain="",
                        domain_scope=str(row.get("scope_class") or "software_primary"),
                        quality_class="primary_source",
                        knowledge_type=ktype,
                        sanitized=True,
                    ),
                    selection_reasons=[*sel_reasons, "content:verbatim" if cleaned_text == row.get("passage_text") else "content:transformed"],
                    ranking_reasons=list(ranking_reasons_by_cid.get(cid, ())),
                    is_agent_reasoning=False,
                )
            )
            if len(items) >= eff_top_k:
                break

        stage_ms["hydrate_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

        notices = self._catalog_notice_fn(query) if self._catalog_notice_fn else []
        conflicts_detected: list[dict[str, Any]] = []
        for tbase, eds in title_editions.items():
            if len(eds) > 1:
                conflicts_detected.append({"title_prefix": tbase, "editions": sorted(eds)})
        if notices:
            conflicts_detected.append({"catalog_notices": notices})

        max_overlap = max(overlaps) if overlaps else 0.0
        top1_overlap = overlaps[0] if overlaps else 0.0
        top1_conf = items[0].retrieval.confidence if items else 0.0

        # 5-state support classification & calibrated grounding assessment (WP-3.4 / WP-3.6)
        t_val = time.perf_counter()
        is_oos = False
        unmatched_compound = False
        grounding_assessment: dict[str, Any] = {"validator_version": "baseline_disabled"}
        if items:
            merged_top5 = " ".join(
                f"{it.provenance.title} {it.provenance.section_path} {it.content}".lower()
                for it in items[:5]
            )
            is_oos, unmatched_compound = classify_oos_grounding(
                raw_query=query,
                merged_top_text_lower=merged_top5,
                mode=eff_mode,
                top_dense=top_dense,
                top_bm25=top_bm25,
                top1_overlap=top1_overlap,
                max_overlap=max_overlap,
                oos_max_dense=self.params.oos_max_dense,
                oos_max_overlap=self.params.oos_max_overlap_with_weak_dense,
            )

        if self.params.use_evidence_validator:
            cal_outcome = assess_grounding_and_calibrate_state(
                raw_query=query,
                normalized_query=nq.normalized_text,
                items=items,
                is_oos=is_oos,
                unmatched_compound=unmatched_compound,
                conflicts_detected=conflicts_detected,
                notices=notices,
                overlaps=overlaps,
                top_dense=top_dense,
                top_bm25=top_bm25,
                direct_min_conf=self.params.direct_min_conf,
            )
            support_state = cal_outcome.support_state
            support_summary = cal_outcome.support_summary
            grounding_assessment = cal_outcome.assessment
            if (
                support_state == EvidenceSupportState.PARTIAL
                and float(grounding_assessment.get("clause_support_ratio", 1.0)) == 0.0
                and float(grounding_assessment.get("grounding_confidence", 1.0)) < 0.40
            ):
                support_state = EvidenceSupportState.INSUFFICIENT
                support_summary = (
                    f"Retrieved {len(items)} passages with zero clause coverage and low grounding "
                    f"(grounding_conf={grounding_assessment.get('grounding_confidence', 0.0):.2f}); abstaining."
                )
            for it in items:
                if it.passage_id in cal_outcome.item_confidences:
                    it.retrieval.confidence = cal_outcome.item_confidences[it.passage_id]
        else:
            if not items:
                support_state = EvidenceSupportState.INSUFFICIENT
                support_summary = "No matching non-quarantined passages found in V3.7 index."
            elif is_oos:
                support_state = EvidenceSupportState.OUT_OF_SCOPE
                support_summary = (
                    f"Low corpus grounding (top_dense={top_dense:.3f}, top_bm25={top_bm25:.1f}, "
                    f"overlap={max_overlap:.2f}, unmatched_ident={unmatched_compound}); "
                    "query appears outside covered AEKB engineering sources."
                )
            elif conflicts_detected or any("edition" in n.lower() or "EQUIVALENT" in n for n in notices):
                support_state = EvidenceSupportState.CONFLICTING
                support_summary = (
                    f"Retrieved {len(items)} passages with edition/conflict notices or divergent sources requiring review."
                )
            elif top1_conf >= self.params.direct_min_conf and (top1_overlap >= 0.40 or top_dense >= 0.68):
                support_state = EvidenceSupportState.DIRECT
                support_summary = f"Retrieved {len(items)} strongly grounded V3.7 passages."
            else:
                support_state = EvidenceSupportState.PARTIAL
                support_summary = f"Retrieved {len(items)} partially supporting V3.7 passages."
        from aekb.retrieval.support_policy import refine_support
        support_state, support_summary = refine_support(query, items, support_state, support_summary)
        stage_ms["validate_ms"] = round((time.perf_counter() - t_val) * 1000.0, 2)

        stage_ms["total_ms"] = round((time.perf_counter() - t_start) * 1000.0, 2)

        applied_filters: dict[str, Any] = {}
        for k, v in (
            ("domain", domain),
            ("source_type", source_type),
            ("author", author),
            ("edition", edition),
            ("source_id", source_id),
            ("concept_id", concept_id),
        ):
            if v:
                applied_filters[k] = v

        exact_cand_details = [
            {
                "chunk_id": cid,
                "source_id": exact_sources_by_cid.get(cid, ""),
                "matched_terms": exact_terms_by_cid.get(cid, []),
                "exact_score": exact_scores.get(cid, 0.0),
                "dense_score": round(float(dense_scores.get(cid, 0.0)), 4),
                "in_base_pool": cid in base_cids_set,
                "kept_for_fusion": cid in exact_kept_cids,
            }
            for cid, _ in sorted(exact_ranks.items(), key=lambda kv: kv[1])
        ]
        policy_trace["exact_match"] = {
            "enabled": bool(self.params.enable_exact_match),
            "active": bool(use_exact_channel and exact_terms_used),
            "terms": list(exact_terms_used),
            "raw_fts_hits": int(exact_raw_fts_hits),
            "verified_hits": len(exact_ranks),
            "dense_floor_rejected": int(exact_floor_rejected),
            "kept_after_dense_floor": len(exact_kept_cids),
            "candidate_details": exact_cand_details,
        }
        policy_trace["candidate_aggregation"] = {
            "candidate_count": len(candidate_records),
            "unique_passage_ids": len({rec.passage_id for rec in candidate_records.values()}),
            "unique_source_ids": len({rec.source_id for rec in candidate_records.values() if rec.source_id}),
            "dropped_channel_scores": 0,
            "aggregation_ms": stage_ms.get("candidate_agg_ms", 0.0),
        }
        policy_trace["item_provenance"] = item_provenance_trace

        bundle = EvidenceBundle(
            bundle_id=f"EB-{uuid.uuid4().hex[:12].upper()}",
            query=EvidenceQueryInfo(
                raw_query=query,
                normalized_query=nq.normalized_text,
                detected_symbols=list(nq.detected_symbols),
                filters_applied=applied_filters,
                top_k=eff_top_k,
                mode=requested_mode,
            ),
            support_state=support_state,
            support_summary=support_summary,
            items=items,
            related_entities=kg_res.matched_entities,
            diagnostics=EvidenceDiagnostics(
                total_candidates_bm25=len(bm25_ranks),
                total_candidates_dense=len(dense_ranks),
                total_after_filter=filtered_row_count,
                deduplicated_count=dedup_count,
                cache_hit=False,
                degraded=False,
                fallback_used=False,
                fallback_reason=None,
                stage_timings_ms=stage_ms,
                warnings=notices,
                edition_conflicts_detected=conflicts_detected,
                policy_trace=policy_trace,
                selection_trace=selection_trace,
                grounding_assessment=grounding_assessment,
            ),
        )

        if use_cache:
            with self._cache_lock:
                self._bundle_cache[cache_key] = bundle.model_copy(deep=True)
                if len(self._bundle_cache) > self._cache_maxsize:
                    self._bundle_cache.popitem(last=False)

        return bundle


__all__ = [
    "BGEQueryEmbedder",
    "V37RetrievalEngine",
    "V37RetrievalParams",
]
