"""Internal Hybrid Retrieval Orchestrator returning Section 7.4 RetrievalResult with provenance & quarantine enforcement."""

from __future__ import annotations

from dataclasses import replace
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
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
from aekb.domain.models import ContentQualityClass, CorpusScopeClass, RetrievalResult
from aekb.retrieval.evidence_validator import infer_provenance_format
from aekb.retrieval.index_config import ResolvedIndexConfig, resolve_active_index_config
from aekb.retrieval.v37_engine import V37RetrievalEngine, V37RetrievalParams


from aekb.retrieval.support_policy import exact_symbol_state as exact_symbol_state


class RetrievalOrchestrator:
    """Internal knowledge-access service combining FTS5 BM25, semantic vectors, KG expansion, and injection sanitization."""

    def __init__(
        self,
        settings: AEKBSettings,
        store: Optional[SQLitePlatformStore] = None,
        index_config: Optional[ResolvedIndexConfig] = None,
        v37_params: Optional[V37RetrievalParams] = None,
    ) -> None:
        self.settings = settings
        self.index_config = index_config or resolve_active_index_config(settings)
        self.store = store or SQLitePlatformStore(self.index_config.runtime_db_path)
        self._v37_params = v37_params
        pdir_path = settings.root_dir / "scripts" / "pipeline"
        if not pdir_path.exists():
            pdir_path = Path(__file__).resolve().parents[3] / "scripts" / "pipeline"
        pdir = str(pdir_path)
        if pdir not in sys.path:
            sys.path.insert(0, pdir)
        from build_search_index import LibrarySearchEngine  # type: ignore
        from grounding_engine import sanitize_untrusted_text  # type: ignore

        self._LibrarySearchEngine = LibrarySearchEngine
        self._sanitize = sanitize_untrusted_text
        self._quarantine_cache: tuple[int, set[str]] | None = None
        self._v37_engine: Optional[V37RetrievalEngine] = None
        self._v37_init_error: Optional[str] = None
        self._init_engines()

    def _init_engines(self) -> None:
        v36_search_db = self.settings.library_search_db if self.settings.library_search_db.exists() else self.index_config.search_db_path
        npz_path = (
            self.settings.semantic_vectors_npz
            if self.settings.semantic_vectors_npz.exists()
            else None
        )
        self._engine = self._LibrarySearchEngine(
            db_path=v36_search_db if self.index_config.active_version == "V3_6" else self.index_config.search_db_path,
            npz_path=npz_path if self.index_config.active_version == "V3_6" else None,
        )
        self._v37_engine = None
        self._v37_init_error = None
        if self.index_config.active_version == "V3_7":
            try:
                self._v37_engine = V37RetrievalEngine(
                    self.index_config,
                    self.settings,
                    params=self._v37_params,
                    catalog_notice_fn=self._check_semantic_catalog_notices,
                )
            except Exception as exc:
                self._v37_init_error = f"V3_7 runtime initialization failed; fell back to V3_6: {exc}"
                fallback_cfg = resolve_active_index_config(self.settings, requested_version="V3_6")
                self.index_config = replace(
                    fallback_cfg,
                    requested_version="V3_7",
                    degraded=True,
                    fallback_reasons=tuple([*fallback_cfg.fallback_reasons, self._v37_init_error]),
                )
                self._engine = self._LibrarySearchEngine(
                    db_path=self.index_config.search_db_path,
                    npz_path=self.index_config.dense_vectors_path,
                )

    def reload_index(
        self,
        requested_version: Optional[str] = None,
        *,
        verify_hashes: bool = False,
        v37_params: Optional[V37RetrievalParams] = None,
    ) -> ResolvedIndexConfig:
        """Re-resolve index configuration and reinitialize runtime retrieval engines."""
        if v37_params is not None:
            self._v37_params = v37_params
        self.index_config = resolve_active_index_config(
            self.settings,
            requested_version=requested_version,
            verify_hashes=verify_hashes,
        )
        self._quarantine_cache = None
        self._init_engines()
        return self.index_config

    def _quarantined_source_ids(self) -> set[str]:
        db_path = self.index_config.search_db_path
        if not db_path.exists():
            return set()
        mtime_ns = db_path.stat().st_mtime_ns
        if self._quarantine_cache is not None and self._quarantine_cache[0] == mtime_ns:
            return self._quarantine_cache[1]
        conn = open_sqlite_ro(db_path)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(passages)").fetchall()}
            if "scope_class" not in cols:
                res: set[str] = set()
            else:
                rows = conn.execute(
                    "SELECT DISTINCT source_id FROM passages WHERE scope_class = 'ambiguous_requires_review'"
                ).fetchall()
                res = {r[0] for r in rows}
            self._quarantine_cache = (mtime_ns, res)
            return res
        finally:
            conn.close()

    def _run_legacy_search(
        self,
        *,
        query: str,
        top_k: int,
        mode: str,
        domain: Optional[str],
        source_type: Optional[str],
        include_non_primary: bool,
        use_graph: bool,
        max_tokens: int,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        top_k = max(1, min(int(top_k), self.settings.max_top_k))
        route = self._engine.route_query(query)
        quarantined = self._quarantined_source_ids()

        # Fetch extra candidates so quarantine & dedup filtering never starve top_k
        raw_hits = self._engine.search(
            query=query,
            top_k=min(top_k * 3, 50),
            mode=mode,
            domain=domain,
            source_type=source_type,
            use_routing=True,
            max_per_chapter=2,
            adaptive_diversity=True,
            deduplicate_near_identical=True,
            use_graph=use_graph,
        )

        results: list[RetrievalResult] = []
        evidence_rows: list[tuple[RetrievalResult, dict[str, Any]]] = []
        seen_passages: set[str] = set()
        token_budget_words = int(max_tokens * 0.75)
        words_used = 0

        for h in raw_hits:
            sid = h.get("source_id", "")
            if sid in quarantined:
                continue
            pid = h.get("passage_id", "")
            if pid in seen_passages:
                continue
            seen_passages.add(pid)

            cleaned_snippet, _ = self._sanitize(h.get("snippet", ""))
            wc = len(cleaned_snippet.split())
            if results and (words_used + wc) > token_budget_words:
                break
            words_used += wc

            fp_stem = Path(h.get("converted_md_path", h.get("file_path", ""))).stem
            bm25_val = float(h.get("bm25_score", 0.0) or 0.0)
            fusion_val = float(h.get("score", 0.0) or 0.0)
            sem_cos = float(h.get("semantic_cosine", 0.0) or 0.0)
            conf_val = sem_cos if sem_cos > 0.0 else min(1.0, max(0.0, fusion_val))
            conf_val = min(1.0, max(0.0, conf_val))

            reranker_applied = bool(h.get("reranker_applied", False))
            reranked_val = float(h.get("reranked_score", 0.0) or 0.0) if reranker_applied else 0.0

            raw_p_start = h.get("page_start")
            raw_p_end = h.get("page_end")
            p_verified = bool(h.get("page_verified", False)) and raw_p_start is not None
            page_start = int(raw_p_start) if (p_verified and int(raw_p_start) >= 1) else None
            page_end = (
                int(raw_p_end)
                if (page_start is not None and raw_p_end is not None and int(raw_p_end) >= page_start)
                else page_start
            )
            if page_start is None:
                p_verified = False

            rr = RetrievalResult(
                source_id=sid,
                work_id=h.get("work_id", f"WORK-{sid}"),
                edition_id=h.get("edition_id", f"{sid}::1.0"),
                chapter_id=f"{sid}::{fp_stem}" if fp_stem else f"{sid}::ch_{h.get('chapter_number', 1)}",
                section_id=pid,
                passage_id=pid,
                title=h.get("title", ""),
                author=h.get("authors", ""),
                published_at=str(h.get("published_at", h.get("publication_year", ""))),
                license_id=h.get("license", "UNKNOWN"),
                domain=h.get("domain", ""),
                subdomain=h.get("subdomain", ""),
                domain_scope=h.get("scope_class", CorpusScopeClass.SOFTWARE_PRIMARY.value),
                knowledge_type=h.get("source_type", "passage"),
                quality_class=ContentQualityClass.PRIMARY_SOURCE.value,
                content=cleaned_snippet,
                page_start=page_start,
                page_end=page_end,
                page_verified=p_verified,
                section_path=f"{h.get('chapter_title', '')} > {h.get('section_title', '')}".strip(" >"),
                retrieval_method=mode,
                raw_score=bm25_val,
                fusion_score=fusion_val,
                reranker_applied=reranker_applied,
                reranked_score=reranked_val,
                confidence=conf_val,
                support_state=EvidenceSupportState.DIRECT.value if conf_val >= 0.45 else EvidenceSupportState.PARTIAL.value,
                provenance_uri=h.get("converted_md_path", h.get("file_path", "")),
                citation=h.get("citation", ""),
            )
            results.append(rr)
            evidence_rows.append((rr, h))
            if len(results) >= top_k:
                break

        notices = self._check_semantic_catalog_notices(query)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "query": query,
            "query_route": route.get("intent", "general"),
            "results": results,
            "evidence_rows": evidence_rows,
            "total_candidates": len(raw_hits),
            "semantic_notices": notices,
            "index_version": self.index_config.active_version,
            "index_id": self.index_config.index_id,
            "degraded": self.index_config.degraded,
            "elapsed_ms": elapsed_ms,
        }

    def _bundle_to_legacy_search_dict(self, bundle: EvidenceBundle, query_route: str = "general") -> dict[str, Any]:
        results: list[RetrievalResult] = []
        for item in bundle.items:
            p = item.provenance
            r = item.retrieval
            q = item.quality
            results.append(
                RetrievalResult(
                    source_id=p.source_id,
                    work_id=p.work_id,
                    edition_id=p.edition_id,
                    chapter_id=p.chapter_id,
                    section_id=p.section_id,
                    passage_id=p.passage_id,
                    title=p.title,
                    author=p.author,
                    published_at=p.published_at,
                    license_id=p.license_id,
                    domain=q.domain,
                    subdomain=q.subdomain,
                    domain_scope=q.domain_scope,
                    knowledge_type=q.knowledge_type.value,
                    quality_class=q.quality_class,
                    content=item.content,
                    page_start=p.page_start,
                    page_end=p.page_end,
                    page_verified=p.page_verified,
                    section_path=p.section_path,
                    retrieval_method=r.retrieval_method,
                    raw_score=r.bm25_score,
                    fusion_score=r.fusion_score,
                    reranker_applied=r.reranker_applied,
                    reranked_score=r.reranker_score if r.reranker_score is not None else 0.0,
                    confidence=r.confidence,
                    support_state=bundle.support_state.value,
                    provenance_uri=p.provenance_uri,
                    citation=p.citation,
                )
            )
        return {
            "query": bundle.query.raw_query,
            "query_route": query_route,
            "results": results,
            "total_candidates": max(
                bundle.diagnostics.total_candidates_bm25,
                bundle.diagnostics.total_candidates_dense,
                len(results),
            ),
            "semantic_notices": list(bundle.diagnostics.warnings),
            "index_version": self.index_config.active_version,
            "index_id": self.index_config.index_id,
            "degraded": bundle.diagnostics.degraded,
            "support_state": bundle.support_state.value,
        }

    def search(
        self,
        query: str,
        top_k: int = 8,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        include_non_primary: bool = False,
        use_graph: bool = True,
        max_tokens: int = 4000,
        author: Optional[str] = None,
        edition: Optional[str] = None,
        source_id: Optional[str] = None,
        concept_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if self._v37_engine is not None:
            bundle = self.search_evidence(
                query=query,
                top_k=top_k,
                mode=mode,
                domain=domain,
                source_type=source_type,
                include_non_primary=include_non_primary,
                use_graph=use_graph,
                max_tokens=max_tokens,
                author=author,
                edition=edition,
                source_id=source_id,
                concept_id=concept_id,
            )
            route = self._engine.route_query(query)
            return self._bundle_to_legacy_search_dict(bundle, query_route=route.get("intent", "general"))
        out = self._run_legacy_search(
            query=query,
            top_k=top_k,
            mode=mode,
            domain=domain,
            source_type=source_type,
            include_non_primary=include_non_primary,
            use_graph=use_graph,
            max_tokens=max_tokens,
        )
        out.pop("evidence_rows", None)
        out.pop("elapsed_ms", None)
        return out

    def search_evidence(
        self,
        query: str,
        top_k: int = 8,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        include_non_primary: bool = False,
        use_graph: bool = True,
        max_tokens: int = 4000,
        filters: Optional[dict[str, Any]] = None,
        author: Optional[str] = None,
        edition: Optional[str] = None,
        source_id: Optional[str] = None,
        concept_id: Optional[str] = None,
        allow_extracted_kg: Optional[bool] = None,
    ) -> EvidenceBundle:
        """Return versioned W1 EvidenceBundle with explicit provenance and boundaries."""
        if self._v37_engine is not None:
            try:
                bundle = self._v37_engine.search_evidence(
                    query,
                    top_k=top_k,
                    mode=mode,
                    domain=domain or (filters or {}).get("domain"),
                    source_type=source_type or (filters or {}).get("source_type"),
                    author=author or (filters or {}).get("author"),
                    edition=edition or (filters or {}).get("edition"),
                    source_id=source_id or (filters or {}).get("source_id"),
                    concept_id=concept_id or (filters or {}).get("concept_id"),
                    use_graph=use_graph,
                    allow_extracted_kg=allow_extracted_kg,
                    max_tokens=max_tokens,
                )
                return bundle
            except Exception as exc:
                # Fail-safe runtime downgrade to V3_6 preserving continuity cleanly
                v36_fallback_note = f"V3_7 runtime error; fell back to V3_6: {exc}"
                self.reload_index(requested_version="V3_6")
                bundle = self.search_evidence(
                    query=query,
                    top_k=top_k,
                    mode=mode,
                    domain=domain,
                    source_type=source_type,
                    include_non_primary=include_non_primary,
                    use_graph=use_graph,
                    max_tokens=max_tokens,
                    filters=filters,
                )
                bundle.diagnostics.degraded = True
                bundle.diagnostics.fallback_used = True
                bundle.diagnostics.fallback_reason = v36_fallback_note
                if v36_fallback_note not in bundle.diagnostics.warnings:
                    bundle.diagnostics.warnings.append(v36_fallback_note)
                return bundle
        raw = self._run_legacy_search(
            query=query,
            top_k=top_k,
            mode=mode,
            domain=domain,
            source_type=source_type,
            include_non_primary=include_non_primary,
            use_graph=use_graph,
            max_tokens=max_tokens,
        )
        items: list[EvidenceItem] = []
        for idx, (rr, raw_hit) in enumerate(raw["evidence_rows"], start=1):
            rerank_applied = bool(rr.reranker_applied)
            ktype = KnowledgeTypeTag.PASSAGE
            if rr.knowledge_type in {tag.value for tag in KnowledgeTypeTag}:
                ktype = KnowledgeTypeTag(rr.knowledge_type)
            items.append(
                EvidenceItem(
                    rank=idx,
                    passage_id=rr.passage_id,
                    content=rr.content,
                    provenance=EvidenceProvenance(
                        source_id=rr.source_id,
                        work_id=rr.work_id,
                        edition_id=rr.edition_id,
                        chapter_id=rr.chapter_id,
                        section_id=rr.section_id,
                        passage_id=rr.passage_id,
                        title=rr.title,
                        author=rr.author,
                        published_at=rr.published_at,
                        edition=str(raw_hit.get("edition", "")),
                        license_id=rr.license_id,
                        rights_status="verified",
                        file_path=str(raw_hit.get("file_path", "")),
                        provenance_uri=rr.provenance_uri,
                        provenance_format=infer_provenance_format(str(raw_hit.get("file_path", ""))),
                        section_path=rr.section_path,
                        page_start=rr.page_start,
                        page_end=rr.page_end,
                        page_verified=rr.page_verified,
                        page_extraction_method=str(raw_hit.get("page_provenance_method", "none") if rr.page_verified else "none"),
                        citation=rr.citation,
                    ),
                    retrieval=EvidenceRetrievalMeta(
                        index_version=self.index_config.active_version,
                        index_id=self.index_config.index_id,
                        retrieval_method=rr.retrieval_method,
                        bm25_score=rr.raw_score,
                        bm25_rank=idx if mode in {"bm25", "hybrid"} else None,
                        dense_score=float(raw_hit.get("semantic_cosine", 0.0) or 0.0),
                        dense_rank=idx if mode in {"semantic", "hybrid"} else None,
                        fusion_score=rr.fusion_score,
                        reranker_applied=rerank_applied,
                        reranker_score=rr.reranked_score if rerank_applied else None,
                        confidence=rr.confidence,
                        kg_expanded=bool(use_graph),
                        kg_terms_added=[],
                    ),
                    quality=EvidenceQuality(
                        domain=rr.domain,
                        subdomain=rr.subdomain,
                        domain_scope=rr.domain_scope,
                        quality_class=rr.quality_class,
                        knowledge_type=ktype,
                        sanitized=True,
                    ),
                    is_agent_reasoning=False,
                )
            )

        notices: list[str] = raw["semantic_notices"]
        if not items:
            support_state = EvidenceSupportState.INSUFFICIENT
            support_summary = "No verified primary passages matched the query."
        elif any("edition" in n.lower() or "EQUIVALENT" in n for n in notices):
            support_state = EvidenceSupportState.CONFLICTING
            support_summary = f"Retrieved {len(items)} passages with edition/catalog notices requiring verification."
        elif items[0].retrieval.confidence >= 0.45:
            support_state = EvidenceSupportState.DIRECT
            support_summary = f"Retrieved {len(items)} source-grounded passages."
        else:
            support_state = EvidenceSupportState.PARTIAL
            support_summary = f"Retrieved {len(items)} partially supporting passages."

        applied_filters = dict(filters or {})
        if domain:
            applied_filters["domain"] = domain
        if source_type:
            applied_filters["source_type"] = source_type

        fb_reason = "; ".join(self.index_config.fallback_reasons) or None
        diag_warnings = list(notices)
        if fb_reason and fb_reason not in diag_warnings:
            diag_warnings.append(fb_reason)
        return EvidenceBundle(
            bundle_id=f"EB-{uuid.uuid4().hex[:12].upper()}",
            query=EvidenceQueryInfo(
                raw_query=query,
                normalized_query=" ".join(query.split()),
                detected_symbols=[],
                filters_applied=applied_filters,
                top_k=max(1, min(int(top_k), self.settings.max_top_k)),
                mode=mode,
            ),
            support_state=support_state,
            support_summary=support_summary,
            items=items,
            related_entities=[],
            diagnostics=EvidenceDiagnostics(
                total_candidates_bm25=int(raw["total_candidates"]),
                total_candidates_dense=int(raw["total_candidates"]) if mode in {"hybrid", "semantic"} else 0,
                total_after_filter=len(items),
                deduplicated_count=0,
                cache_hit=False,
                degraded=self.index_config.degraded,
                fallback_used=self.index_config.degraded,
                fallback_reason=fb_reason,
                stage_timings_ms={"total_ms": raw["elapsed_ms"]},
                warnings=diag_warnings,
            ),
        )

    def _check_semantic_catalog_notices(self, query: str) -> list[str]:
        """Warn explicitly when a query targets a named catalog book not acquired, partial, or covered via an equivalent/different edition."""
        if not self.settings.source_registry_db.exists():
            return []
        q_low = " ".join(query.lower().split())
        if len(q_low) < 4:
            return []
        notices: list[str] = []
        conn = open_sqlite_ro(self.settings.source_registry_db)
        try:
            tbl = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='catalog_book_entries'").fetchone()
            if not tbl:
                return []
            cols = {r[1] for r in conn.execute("PRAGMA table_info(catalog_book_entries)").fetchall()}
            if "semantic_relation" not in cols:
                return []
            has_rel_tbl = bool(conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='asset_book_relationships'").fetchone())
            has_asset_tbl = bool(conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='book_assets'").fetchone())
            if has_rel_tbl and has_asset_tbl:
                sql = (
                    "SELECT c.book_id, c.title, c.semantic_relation, c.counts_as_covered, "
                    "COALESCE(a.canonical_asset_title, '') AS actual_source_title "
                    "FROM catalog_book_entries c "
                    "LEFT JOIN asset_book_relationships r ON r.book_id = c.book_id "
                    "LEFT JOIN book_assets a ON a.asset_id = r.asset_id "
                    "WHERE c.counts_as_covered = 0 OR c.semantic_relation IN ('VERIFIED_EQUIVALENT', 'SAME_WORK_ALIAS_OR_EDITION')"
                )
            else:
                sql = (
                    "SELECT book_id, title, semantic_relation, counts_as_covered, '' AS actual_source_title "
                    "FROM catalog_book_entries "
                    "WHERE counts_as_covered = 0 OR semantic_relation IN ('VERIFIED_EQUIVALENT', 'SAME_WORK_ALIAS_OR_EDITION')"
                )
            seen_ids: set[str] = set()
            for r in conn.execute(sql).fetchall():
                if r["book_id"] in seen_ids:
                    continue
                t_low = r["title"].lower().split(",")[0].strip()
                if len(t_low) >= 6 and t_low in q_low:
                    seen_ids.add(r["book_id"])
                    src_label = f" ('{r['actual_source_title']}')" if r["actual_source_title"] else ""
                    if int(r["counts_as_covered"] or 0) == 0:
                        if r["semantic_relation"] == "SAME_WORK_ALIAS_OR_EDITION":
                            notices.append(
                                f"Exact requested edition of '{r['title']}' ({r['book_id']}) is NOT satisfied ({r['semantic_relation']}); "
                                f"an older or language-variant edition{src_label} is available under strict edition policy."
                            )
                        else:
                            notices.append(
                                f"Exact named book '{r['title']}' ({r['book_id']}) is NOT in the corpus ({r['semantic_relation']}). "
                                f"Any returned passages come from related supporting resources{src_label} under their actual titles."
                            )
                    elif r["semantic_relation"] == "VERIFIED_EQUIVALENT":
                        notices.append(
                            f"Exact named book '{r['title']}' ({r['book_id']}) is covered via an independently verified equivalent source{src_label} "
                            f"(VERIFIED_EQUIVALENT), not the literal named edition."
                        )
                    elif r["semantic_relation"] == "SAME_WORK_ALIAS_OR_EDITION":
                        notices.append(
                            f"Named book '{r['title']}' ({r['book_id']}) is acquired under a different edition or volume{src_label} "
                            f"(SAME_WORK_ALIAS_OR_EDITION); verify edition alignment for edition-specific details."
                        )
        finally:
            conn.close()
        return notices[:5]

    def resolve_citations(self, passage_ids: list[str]) -> dict[str, Any]:
        """Resolve real passage IDs to citations without fabricating missing IDs."""
        db_path = self.index_config.search_db_path
        if not db_path.exists() or not passage_ids:
            return {"citations": [], "unverified_ids": list(passage_ids)}
        conn = open_sqlite_ro(db_path)
        conn.row_factory = sqlite3.Row
        verified: list[dict[str, Any]] = []
        unverified: list[str] = []
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(passages)").fetchall()}
            has_pages = "page_start" in cols and "page_end" in cols
            select_cols = (
                "chunk_id, source_id, title, chapter_title, section_title, file_path, edition, page_start, page_end"
                if has_pages
                else "chunk_id, source_id, title, chapter_title, section_title, file_path, edition"
            )
            for pid in passage_ids:
                # Format: <SOURCE_ID>::chunk_<N>
                chunk_num: Optional[int] = None
                if "::chunk_" in pid:
                    try:
                        chunk_num = int(pid.rsplit("::chunk_", 1)[1])
                    except ValueError:
                        chunk_num = None
                row = None
                if chunk_num is not None:
                    row = conn.execute(
                        f"SELECT {select_cols} FROM passages WHERE chunk_id = ?"
                        + (" AND scope_class != 'ambiguous_requires_review'" if "scope_class" in cols else ""),
                        (chunk_num,),
                    ).fetchone()
                if row is None or pid != f"{row['source_id']}::chunk_{row['chunk_id']}":
                    unverified.append(pid)
                else:
                    p_start = row["page_start"] if has_pages and row["page_start"] is not None else None
                    p_end = row["page_end"] if has_pages and row["page_end"] is not None else p_start
                    if not (isinstance(p_start, int) and isinstance(p_end, int) and 1 <= p_start <= p_end):
                        p_start = p_end = None
                    verified.append({
                        "passage_id": pid,
                        "source_id": row["source_id"],
                        "title": row["title"],
                        "chapter": row["chapter_title"],
                        "section": row["section_title"],
                        "edition": row["edition"],
                        "provenance_uri": row["file_path"],
                        "page_start": int(p_start) if p_start is not None else None,
                        "page_end": int(p_end) if p_end is not None else None,
                        "page_verified": p_start is not None,
                    })
        finally:
            conn.close()
        return {"citations": verified, "unverified_ids": unverified}
