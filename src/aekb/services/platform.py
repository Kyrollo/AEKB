"""Shared AEKB Engineering Intelligence Core Service (single source of truth for MCP, FastAPI, SDK, CLI)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.adapters.sqlite_registry import SQLiteRegistryAdapter
from aekb.config import AEKBSettings, open_sqlite_ro
from aekb.domain.contracts import (
    EvidenceItem,
    EvidenceProvenance,
    EvidenceQuality,
    EvidenceRetrievalMeta,
    EvidenceSupportState,
    KnowledgeTypeTag,
    PackManifest,
    RuntimeHealth,
    SourceRef,
)
from aekb.domain.models import (
    ADRStatus,
    ApprovalStatus,
    HonestStatus,
    ProjectRecord,
    TestRunRecord,
)
from aekb.evaluation.outcome_evaluator import OutcomeEvaluator
from aekb.graph.knowledge_graph import KnowledgeGraphService
from aekb.ingestion.extractor import KnowledgeExtractor
from aekb.reasoning.engine import EngineeringReasoningService
from aekb.retrieval.entity_linker import TrustGatedEntityLinker
from aekb.retrieval.index_config import ResolvedIndexConfig, resolve_active_index_config
from aekb.retrieval.orchestrator import RetrievalOrchestrator
from aekb.taxonomy.software_taxonomy import CATEGORIES
from aekb.testing.impact_analyzer import MultiLanguageImpactAnalyzer
from aekb.testing.intelligence import TestingIntelligenceService
from aekb.governance.services import ProjectAccessDeniedError, ProjectGovernanceService


class AEKBPlatformService:
    """Unified application service backing MCP, FastAPI /v1, Python SDK, and CLI."""

    def __init__(
        self,
        settings: Optional[AEKBSettings] = None,
        index_config: Optional[ResolvedIndexConfig] = None,
    ) -> None:
        self.settings = settings or AEKBSettings()
        self.index_config = index_config or resolve_active_index_config(self.settings)
        self.store = SQLitePlatformStore(self.index_config.runtime_db_path)
        self.registry = SQLiteRegistryAdapter(self.settings.source_registry_db)
        self.retrieval = RetrievalOrchestrator(
            self.settings,
            self.store,
            index_config=self.index_config,
        )
        self.kg = KnowledgeGraphService(self.settings, self.store)
        self.extractor = KnowledgeExtractor(self.settings, self.store)
        if not self.store.list_knowledge_objects():
            self.extractor.seed_and_ground_core_objects()
            self.kg.seed_core_relationships()
        self.reasoning = EngineeringReasoningService(self.settings, self.store, self.retrieval, self.kg)
        self.governance = ProjectGovernanceService(self.store)
        self.testing = TestingIntelligenceService(self.settings, self.store, self.retrieval)
        self.impact = MultiLanguageImpactAnalyzer()
        self.evaluator = OutcomeEvaluator(self.store)

    # =========================================================================
    # Group A: Knowledge Retrieval (11 tools)
    # =========================================================================
    def search_engineering_knowledge(
        self,
        query: str,
        top_k: int = 8,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        include_non_primary: bool = False,
        use_graph: bool = True,
    ) -> dict[str, Any]:
        out = self.retrieval.search(
            query=query,
            top_k=top_k,
            mode=mode,
            domain=domain,
            source_type=source_type,
            include_non_primary=include_non_primary,
            use_graph=use_graph,
        )
        return {
            "query": out["query"],
            "query_route": out["query_route"],
            "total_candidates": out["total_candidates"],
            "support_state": out.get("support_state"),
            "semantic_notices": out.get("semantic_notices", []),
            "index_version": out.get("index_version"),
            "index_id": out.get("index_id"),
            "degraded": out.get("degraded", False),
            "results": [r.model_dump() for r in out["results"]],
        }

    def search_books_and_sources(
        self,
        query: Optional[str] = None,
        category: Optional[str] = None,
        completeness_only: bool = True,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        rows, total = self.registry.list_sources(
            category_or_domain=category,
            completeness_only=completeness_only,
            limit=max(1, min(limit, 100)),
            offset=max(0, offset),
        )
        if query:
            ql = query.lower()
            rows = [r for r in rows if ql in str(r.get("title", "")).lower() or ql in str(r.get("domain", "")).lower()]
        return {"items": rows, "total": total, "limit": limit, "offset": offset}

    def get_source_details(self, source_id: str) -> dict[str, Any]:
        src = self.registry.get_source(source_id)
        if not src:
            raise KeyError(f"Unknown source_id: {source_id}")
        return src

    def _locate_book_dir(self, work_or_source_id: str) -> Optional[Path]:
        for base in (self.settings.books_dir, self.settings.acquired_library_dir):
            if not base.exists():
                continue
            for mp in base.rglob("metadata.json"):
                try:
                    m = json.loads(mp.read_text(encoding="utf-8"))
                    if work_or_source_id in (m.get("source_id"), m.get("book_id"), m.get("work_id"), mp.parent.name):
                        return mp.parent
                except Exception:
                    continue
        return None

    def get_book_structure(self, work_id: str) -> dict[str, Any]:
        bdir = self._locate_book_dir(work_id)
        if not bdir:
            raise KeyError(f"Book structure not found for work_id: {work_id}")
        meta = json.loads((bdir / "metadata.json").read_text(encoding="utf-8"))
        chaps = sorted((bdir / "chapters").glob("*.md")) if (bdir / "chapters").exists() else []
        return {
            "work_id": meta.get("work_id", work_id),
            "source_id": meta.get("source_id", ""),
            "title": meta.get("title", bdir.name),
            "chapters": [
                {"chapter_id": cf.stem, "file": cf.name, "word_count": len(cf.read_text(encoding="utf-8", errors="replace").split())}
                for cf in chaps
            ],
        }

    def get_chapter_content(self, work_id: str, chapter_id: str, max_tokens: int = 2500) -> dict[str, Any]:
        bdir = self._locate_book_dir(work_id)
        if not bdir:
            raise KeyError(f"Book not found for work_id: {work_id}")
        chaps_dir = bdir / "chapters"
        target = chaps_dir / f"{chapter_id}.md"
        if not target.exists():
            matches = list(chaps_dir.glob(f"*{chapter_id}*.md")) if chaps_dir.exists() else []
            if not matches:
                raise KeyError(f"Chapter '{chapter_id}' not found in {work_id}")
            target = matches[0]
        raw = target.read_text(encoding="utf-8", errors="replace")
        cleaned, flagged = self.retrieval._sanitize(raw)
        words = cleaned.split()
        max_words = int(max_tokens * 0.75)
        truncated = len(words) > max_words
        content = " ".join(words[:max_words]) if truncated else cleaned
        return {
            "work_id": work_id,
            "chapter_id": target.stem,
            "sanitized_prompt_injection": flagged,
            "truncated": truncated,
            "content": content,
            "provenance_uri": str(target),
        }

    def get_concept_details(self, knowledge_id_or_name: str) -> dict[str, Any]:
        obj = self.store.get_knowledge_object(knowledge_id_or_name)
        if not obj:
            low = knowledge_id_or_name.lower()
            for cand in self.store.list_knowledge_objects():
                if low == cand.name.lower() or low in [a.lower() for a in cand.aliases] or low in cand.name.lower():
                    obj = cand
                    break
        if not obj:
            raise KeyError(f"Knowledge object not found: {knowledge_id_or_name}")
        return obj.model_dump()

    def get_related_concepts(
        self, knowledge_id: str, relationship_types: Optional[list[str]] = None, depth: int = 1
    ) -> dict[str, Any]:
        return self.kg.get_neighbors(knowledge_id, relationship_types=relationship_types, depth=depth)

    def find_implementation_examples(self, topic: str, language: Optional[str] = None, top_k: int = 5) -> dict[str, Any]:
        q = f"{topic} {language}" if language else topic
        out = self.retrieval.search(q, top_k=top_k, mode="hybrid", source_type="implementation_module")
        if not out["results"]:
            out = self.retrieval.search(q, top_k=top_k, mode="hybrid")
        return {"topic": topic, "language": language, "examples": [r.model_dump() for r in out["results"]]}

    def find_design_patterns(self, problem_context: str, domain: Optional[str] = None, top_k: int = 5) -> dict[str, Any]:
        objs = [
            o.model_dump()
            for o in self.store.list_knowledge_objects(domain=domain)
            if o.knowledge_type in ("design_pattern", "architecture_style")
        ]
        hits = self.search_engineering_knowledge(f"design pattern {problem_context}", top_k=top_k, domain=domain)
        return {"patterns": objs[:top_k], "supporting_passages": hits["results"]}

    def find_anti_patterns(self, design_or_code_summary: str, domain: Optional[str] = None) -> dict[str, Any]:
        objs = [
            o.model_dump()
            for o in self.store.list_knowledge_objects(domain=domain, knowledge_type="anti_pattern")
        ]
        hits = self.search_engineering_knowledge(f"anti-pattern failure mode {design_or_code_summary}", top_k=4, domain=domain)
        return {"anti_patterns": objs, "supporting_passages": hits["results"]}

    def get_source_citations(self, passage_ids: list[str]) -> dict[str, Any]:
        return self.retrieval.resolve_citations(passage_ids)

    # =========================================================================
    # Group B: Engineering Analysis (10 tools)
    # =========================================================================
    def identify_engineering_domains(self, task_description: str, changed_files: Optional[list[str]] = None) -> dict[str, Any]:
        return self.reasoning.identify_engineering_domains(task_description, changed_files)

    def analyze_requirements(self, project_id: str, request_text: str, repo_context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        return self.reasoning.analyze_requirements(project_id, request_text, repo_context)

    def design_system_architecture(self, project_id: str, requirement_ids: list[str], constraints: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        return self.reasoning.design_system_architecture(project_id, requirement_ids, constraints)

    def compare_architecture_options(
        self, project_id: str, question: str, options: Optional[list[str]] = None, constraints: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        return self.reasoning.compare_architecture_options(project_id, question, options, constraints)

    def analyze_tradeoffs(self, project_id: str, option: str, context: str) -> dict[str, Any]:
        return self.reasoning.analyze_tradeoffs(project_id, option, context)

    def analyze_architecture_risks(self, project_id: str, architecture_summary: str, domains: list[str]) -> dict[str, Any]:
        return self.reasoning.analyze_architecture_risks(project_id, architecture_summary, domains)

    def design_database_model(
        self, project_id: str, entities: list[dict[str, Any]], tenancy_model: str = "shared_rls", workload: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        return self.reasoning.design_database_model(project_id, entities, tenancy_model, workload)

    def design_api_contracts(self, project_id: str, capabilities: list[str], style: str = "rest") -> dict[str, Any]:
        return self.reasoning.design_api_contracts(project_id, capabilities, style)

    def create_architecture_decision_record(
        self,
        project_id: str,
        title: str,
        context: str,
        options: list[dict[str, Any]],
        decision: str,
        rationale: str,
        tradeoffs: list[str],
        risks: list[dict[str, str]],
        knowledge_sources: list[dict[str, str]],
        assumptions: Optional[list[str]] = None,
        verification_plan: str = "",
        status: str = "proposed",
        approval_id: Optional[str] = None,
    ) -> dict[str, Any]:
        adr = self.reasoning.create_adr(
            project_id=project_id,
            title=title,
            context=context,
            options=options,
            decision=decision,
            rationale=rationale,
            tradeoffs=tradeoffs,
            risks=risks,
            knowledge_sources=knowledge_sources,
            assumptions=assumptions,
            verification_plan=verification_plan,
            status=ADRStatus(status),
            approval_id=approval_id,
        )
        return adr.model_dump()

    def evaluate_production_readiness(self, project_id: str, system_state: dict[str, Any]) -> dict[str, Any]:
        return self.reasoning.evaluate_production_readiness(project_id, system_state)

    # =========================================================================
    # Group C: Planning & Project Context (7 tools)
    # =========================================================================
    def register_project(self, project_id: str, project_name: str, scope_summary: str, repo_path: str) -> dict[str, Any]:
        return self.governance.register_project(project_id, project_name, scope_summary, repo_path).model_dump()

    def get_project_engineering_context(self, project_id: str, caller_project_id: Optional[str] = None) -> dict[str, Any]:
        return self.governance.get_project_context(project_id, caller_project_id=caller_project_id)

    def create_project_plan(
        self,
        project_id: str,
        plan_id: str,
        content: str,
        scope: list[str],
        expected_files: list[str],
        exclusions: Optional[list[str]] = None,
        risks: Optional[list[str]] = None,
        test_strategy: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        return self.governance.create_plan(project_id, plan_id, content, scope, expected_files, exclusions, risks, test_strategy).model_dump()

    def get_implementation_plan(self, project_id: str, plan_id: str, version: Optional[int] = None) -> dict[str, Any]:
        plan = self.store.get_plan(project_id, plan_id, version)
        if not plan:
            raise ProjectAccessDeniedError("Plan not found for project_id.")
        return plan.model_dump()

    def analyze_change_scope(self, project_id: str, plan_id: str, touched_files: list[str]) -> dict[str, Any]:
        return self.governance.analyze_change_scope(project_id, plan_id, touched_files)

    def identify_affected_components(
        self, project_id: str, repo_path: str, changed_files: Optional[list[str]] = None, diff_text: Optional[str] = None
    ) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise ProjectAccessDeniedError("Unknown project_id.")
        return self.impact.analyze(Path(repo_path), changed_files=changed_files, diff_text=diff_text)

    def get_project_decisions(self, project_id: str, status: Optional[str] = None) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise ProjectAccessDeniedError("Unknown project_id.")
        adrs = self.store.list_adrs(project_id)
        if status:
            adrs = [a for a in adrs if a.status.value == status]
        return {"project_id": project_id, "adrs": [a.model_dump() for a in adrs]}

    def record_project_evidence(
        self,
        project_id: str,
        test_level: str,
        command: str,
        exit_code: int,
        passed_count: int = 0,
        failed_count: int = 0,
        skipped_count: int = 0,
        change_id: str = "",
        pre_existing_failures: Optional[list[str]] = None,
        new_failures: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise ProjectAccessDeniedError("Unknown project_id.")
        status = HonestStatus.PASSED if exit_code == 0 and not new_failures else HonestStatus.FAILED
        run = TestRunRecord(
            test_run_id=f"TR-{uuid.uuid4().hex[:10].upper()}",
            project_id=project_id,
            change_id=change_id,
            test_level=test_level,
            command=command,
            exit_code=exit_code,
            passed_count=passed_count,
            failed_count=failed_count,
            skipped_count=skipped_count,
            pre_existing_failures=pre_existing_failures or [],
            new_failures=new_failures or [],
            status=status,
        )
        return self.store.save_test_run(run).model_dump()

    # =========================================================================
    # Group D: Testing & Evaluation Guidance (9 tools)
    # =========================================================================
    def retrieve_testing_knowledge(self, topic: str, top_k: int = 5) -> dict[str, Any]:
        return self.search_engineering_knowledge(f"software testing {topic}", top_k=top_k)

    def recommend_test_strategy(self, project_id: str, domains: list[str], risk_level: str = "medium") -> dict[str, Any]:
        return self.testing.recommend_test_strategy(project_id, domains, risk_level)

    def generate_test_plan(self, project_id: str, acceptance_criteria: list[str], affected_files: list[str]) -> dict[str, Any]:
        return self.testing.generate_test_plan(project_id, acceptance_criteria, affected_files)

    def get_regression_test_plan(self, project_id: str, repo_path: str, changed_files: list[str]) -> dict[str, Any]:
        return self.testing.get_regression_test_plan(project_id, repo_path, changed_files)

    def evaluate_test_coverage(
        self, project_id: str, coverage_data: Optional[dict[str, float]], critical_paths: list[str]
    ) -> dict[str, Any]:
        return self.testing.evaluate_test_coverage(project_id, coverage_data, critical_paths)

    def analyze_test_failures(
        self,
        project_id: str,
        current_failing_tests: list[str],
        baseline_failing_tests: Optional[list[str]] = None,
        retry_passing_tests: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        return self.testing.analyze_test_failures(project_id, current_failing_tests, baseline_failing_tests, retry_passing_tests)

    def evaluate_implementation(self, project_id: str, change_id: str, diff_summary: dict[str, Any]) -> dict[str, Any]:
        return self.evaluator.evaluate_implementation(project_id, change_id, diff_summary).model_dump()

    def evaluate_engineering_decisions(self, project_id: str, adr_ids: list[str]) -> dict[str, Any]:
        return self.evaluator.evaluate_engineering_decisions(project_id, adr_ids).model_dump()

    def evaluate_agent_run(self, project_id: str, run_summary: dict[str, Any]) -> dict[str, Any]:
        return self.evaluator.evaluate_agent_run(project_id, run_summary).model_dump()

    # =========================================================================
    # Group E: Approval & Controlled Actions (5 tools)
    # =========================================================================
    def submit_plan_for_approval(self, project_id: str, plan_id: str, version: Optional[int] = None) -> dict[str, Any]:
        return self.governance.submit_for_approval(project_id, plan_id, version).model_dump()

    def get_approval_status(self, project_id: str, plan_id: Optional[str] = None) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise ProjectAccessDeniedError("Unknown project_id.")
        apr = self.store.get_latest_approval(project_id, plan_id)
        return {"project_id": project_id, "approval": apr.model_dump() if apr else None}

    def request_scope_change(self, project_id: str, plan_id: str, reason: str, new_files: list[str]) -> dict[str, Any]:
        return self.governance.request_scope_change(project_id, plan_id, reason, new_files).model_dump()

    def record_approval_decision(
        self, project_id: str, approval_id: str, decision: str, approver_reference: str
    ) -> dict[str, Any]:
        return self.governance.record_approval_decision(
            project_id, approval_id, ApprovalStatus(decision), approver_reference
        ).model_dump()

    def record_execution_result(
        self,
        project_id: str,
        change_id: str,
        approval_id: str,
        plan_id: str,
        files_changed: list[str],
        status: str,
        baseline_commit: str = "",
        test_run_ids: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        return self.governance.record_execution_result(
            project_id=project_id,
            change_id=change_id,
            approval_id=approval_id,
            plan_id=plan_id,
            files_changed=files_changed,
            status=HonestStatus(status),
            baseline_commit=baseline_commit,
            test_run_ids=test_run_ids,
        ).model_dump()

    # =========================================================================
    # Resource Snapshots (8 read-only MCP resources)
    # =========================================================================
    def get_taxonomy_snapshot(self) -> dict[str, Any]:
        return {
            "categories": [
                {"code": c.code, "name": c.name, "recommended_skills": list(c.recommended_skills)}
                for c in CATEGORIES
            ]
        }

    def get_runtime_health(self, requested_version: Optional[str] = None) -> RuntimeHealth:
        """Return typed W1 RuntimeHealth report using ResolvedIndexConfig."""
        cfg = (
            resolve_active_index_config(self.settings, requested_version=requested_version)
            if requested_version is not None
            else self.index_config
        )
        fts_ok = cfg.search_db_path.exists()
        dense_ok = cfg.dense_vectors_path is not None and cfg.dense_vectors_path.exists()
        bge_ok = cfg.offline_ready if cfg.active_version == "V3_7" else False

        installed_packs: list[str] = []
        if self.settings.packs_dir.exists():
            for mf in sorted(self.settings.packs_dir.glob("*/PACK_MANIFEST.json")):
                try:
                    data = json.loads(mf.read_text(encoding="utf-8"))
                    parsed = PackManifest.model_validate(data)
                    installed_packs.append(f"{parsed.pack_id}@{parsed.pack_version}")
                except Exception:
                    installed_packs.append(mf.parent.name)

        rss_mb: Optional[float] = None
        try:
            import psutil  # type: ignore

            rss_mb = round(psutil.Process().memory_info().rss / (1024 * 1024), 2)
        except Exception:
            rss_mb = None

        return cfg.to_runtime_health(
            fts_available=fts_ok,
            dense_available=dense_ok,
            bge_model_available=bge_ok,
            rss_mb=rss_mb,
            installed_packs=installed_packs,
        )

    def reload_index_config(
        self,
        requested_version: Optional[str] = None,
        *,
        verify_hashes: bool = False,
    ) -> ResolvedIndexConfig:
        """Reload index configuration atomically onto retrieval orchestrator."""
        cfg = self.retrieval.reload_index(requested_version=requested_version, verify_hashes=verify_hashes)
        self.index_config = cfg
        return cfg

    # =========================================================================
    # Group W4: Concise Public Evidence & Runtime Health Surface (7 Tools)
    # =========================================================================
    def _open_active_search_db_ro(self) -> sqlite3.Connection:
        return open_sqlite_ro(self.index_config.search_db_path, timeout=30.0)

    def aekb_search_evidence(
        self,
        query: str,
        top_k: int = 6,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        author: Optional[str] = None,
        edition: Optional[str] = None,
    ) -> dict[str, Any]:
        """Return structured EvidenceBundle for concise public evidence retrieval."""
        return self.retrieval.search_evidence(
            query=query,
            top_k=top_k,
            mode=mode,
            domain=domain,
            source_type=source_type,
            author=author,
            edition=edition,
        ).model_dump()

    def aekb_get_source(self, source_id: str) -> dict[str, Any]:
        """Return verified SourceRef attribution & rights metadata for a source_id."""
        reg = self.registry.get_source(source_id) if self.settings.source_registry_db.exists() else None
        db_row: Optional[sqlite3.Row] = None
        if self.index_config.search_db_path.exists():
            conn = self._open_active_search_db_ro()
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(passages)").fetchall()}
                page_expr = (
                    "SUM(CASE WHEN page_start IS NOT NULL AND page_start >= 1 THEN 1 ELSE 0 END)"
                    if "page_start" in cols
                    else "0"
                )
                db_row = conn.execute(
                    f"SELECT COUNT(*) AS cnt, {page_expr} AS verified_pages, "
                    "MIN(title) AS title, MIN(authors) AS authors, MIN(domain) AS domain, "
                    "MIN(source_type) AS source_type, MIN(license) AS license, MIN(edition) AS edition, "
                    "MIN(official_url) AS official_url, MIN(file_path) AS file_path "
                    "FROM passages WHERE source_id = ?",
                    (source_id,),
                ).fetchone()
            finally:
                conn.close()

        has_passages = db_row is not None and int(db_row["cnt"] or 0) > 0
        if not reg and not has_passages:
            raise KeyError(f"Unknown source_id: {source_id}")

        title = str((reg or {}).get("title") or (db_row["title"] if db_row else "") or source_id)
        author = str((reg or {}).get("authors") or (db_row["authors"] if db_row else "") or "")
        edition = str((reg or {}).get("edition") or (db_row["edition"] if db_row else "") or "")
        license_id = str((reg or {}).get("license_name") or (reg or {}).get("license") or (db_row["license"] if db_row else "") or "unknown")
        rights = (reg or {}).get("rights_metadata") or {}
        rights_status = str(rights.get("status") or "verified")

        ref = SourceRef(
            source_id=source_id,
            work_id=str((reg or {}).get("work_id") or f"WORK-{source_id}"),
            edition_id=str((reg or {}).get("edition_id") or f"{source_id}::{edition or '1.0'}"),
            title=title,
            author=author,
            published_at=str((reg or {}).get("publication_year") or ""),
            edition=edition,
            domain=str((reg or {}).get("domain") or (db_row["domain"] if db_row else "") or ""),
            subdomain=str((reg or {}).get("subdomain") or ""),
            source_type=str((reg or {}).get("source_type") or (db_row["source_type"] if db_row else "") or "book"),
            license_id=license_id,
            rights_status=rights_status,
            attribution_text=f"{title} — {author} ({license_id})".strip(" —"),
            source_url=str((reg or {}).get("source_url") or (db_row["official_url"] if db_row else "") or ""),
            file_path=str((db_row["file_path"] if db_row else "") or (reg or {}).get("file_path") or ""),
            sha256=str((reg or {}).get("sha256") or ""),
            passage_count=int(db_row["cnt"] or 0) if db_row else 0,
            verified_page_count=int(db_row["verified_pages"] or 0) if db_row else 0,
            index_version=self.index_config.active_version,
        )
        return ref.model_dump()

    def aekb_get_passage(self, passage_id: str, context_window: int = 1) -> dict[str, Any]:
        """Fetch verified passage EvidenceItem and adjacent same-source context chunks."""
        if "::chunk_" not in passage_id:
            raise KeyError(f"Invalid passage_id format: {passage_id}")
        sid_part, cid_raw = passage_id.rsplit("::chunk_", 1)
        try:
            cid = int(cid_raw)
        except ValueError as exc:
            raise KeyError(f"Invalid chunk ID in passage_id: {passage_id}") from exc
        if not self.index_config.search_db_path.exists():
            raise KeyError(f"Search DB unavailable for passage_id: {passage_id}")

        cw = max(0, min(int(context_window), 3))
        conn = self._open_active_search_db_ro()
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(passages)").fetchall()}
            target = conn.execute(
                "SELECT * FROM passages WHERE chunk_id = ? AND source_id = ?",
                (cid, sid_part),
            ).fetchone()
            if target is None and not sid_part:
                target = conn.execute("SELECT * FROM passages WHERE chunk_id = ?", (cid,)).fetchone()
            if target is None:
                raise KeyError(f"Unknown passage_id: {passage_id}")

            actual_sid = str(target["source_id"])
            ctx_rows = conn.execute(
                "SELECT * FROM passages WHERE source_id = ? AND chunk_id BETWEEN ? AND ? ORDER BY chunk_id ASC",
                (actual_sid, max(1, cid - cw), cid + cw),
            ).fetchall()
        finally:
            conn.close()

        def _row_to_item(r: sqlite3.Row, rank: int) -> dict[str, Any]:
            r_cid = int(r["chunk_id"])
            r_sid = str(r["source_id"])
            cleaned, _ = self.retrieval._sanitize(str(r["passage_text"] or ""))
            has_pg = "page_start" in cols and r["page_start"] is not None and int(r["page_start"]) >= 1
            ps = int(r["page_start"]) if has_pg else None
            pe = (
                int(r["page_end"])
                if (ps is not None and "page_end" in cols and r["page_end"] is not None and int(r["page_end"]) >= ps)
                else ps
            )
            chap = str(r["chapter_title"] or "")
            sec = str(r["section_title"] or "")
            spath = f"{chap} > {sec}".strip(" >")
            pid = f"{r_sid}::chunk_{r_cid}"
            ktype_raw = str(r["source_type"] or "passage").lower()
            ktype = KnowledgeTypeTag(ktype_raw) if ktype_raw in {t.value for t in KnowledgeTypeTag} else KnowledgeTypeTag.PASSAGE
            return EvidenceItem(
                rank=rank,
                passage_id=pid,
                content=cleaned,
                provenance=EvidenceProvenance(
                    source_id=r_sid,
                    work_id=f"WORK-{r_sid}",
                    edition_id=f"{r_sid}::{r['edition'] or '1.0'}",
                    chapter_id=f"{r_sid}::ch_{hashlib.md5(chap.encode('utf-8')).hexdigest()[:8]}",
                    section_id=pid,
                    passage_id=pid,
                    title=str(r["title"] or ""),
                    author=str(r["authors"] or ""),
                    edition=str(r["edition"] or ""),
                    license_id=str(r["license"] or "unknown"),
                    file_path=str(r["file_path"] or ""),
                    provenance_uri=str(r["file_path"] or ""),
                    section_path=spath,
                    page_start=ps,
                    page_end=pe,
                    page_verified=has_pg,
                    page_extraction_method="page_marker" if has_pg else "none",
                    citation=f"{r['title']} ({r_sid}, {spath or 'Section'}) [{pid}]",
                ),
                retrieval=EvidenceRetrievalMeta(
                    index_version=self.index_config.active_version,
                    index_id=self.index_config.index_id,
                    retrieval_method="direct_lookup",
                    confidence=1.0,
                    reranker_applied=False,
                    reranker_score=None,
                ),
                quality=EvidenceQuality(
                    domain=str(r["domain"] or ""),
                    domain_scope=str(r["scope_class"] or "software_primary"),
                    knowledge_type=ktype,
                ),
                is_agent_reasoning=False,
            ).model_dump()

        primary_item = _row_to_item(target, 1)
        context_before = [_row_to_item(r, i) for i, r in enumerate([x for x in ctx_rows if int(x["chunk_id"]) < cid], 1)]
        context_after = [_row_to_item(r, i) for i, r in enumerate([x for x in ctx_rows if int(x["chunk_id"]) > cid], 1)]
        return {
            "passage": primary_item,
            "context_before": context_before,
            "context_after": context_after,
            "index_version": self.index_config.active_version,
        }

    def aekb_find_examples(
        self,
        topic: str,
        language: Optional[str] = None,
        domain: Optional[str] = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        """Return EvidenceBundle targeting code, pattern, and implementation examples."""
        q = f"{topic} {language or ''} implementation pattern example code".strip()
        bundle = self.retrieval.search_evidence(
            query=q,
            top_k=top_k,
            mode="hybrid",
            domain=domain,
            filters={"language": language} if language else None,
        )
        return bundle.model_dump()

    def aekb_get_related_evidence(self, target: str, top_k: int = 5) -> dict[str, Any]:
        """Return related evidence and linked KG entities for a passage_id, concept, or query."""
        search_q = target
        if "::chunk_" in target:
            try:
                pinfo = self.aekb_get_passage(target, context_window=0)
                prov = pinfo["passage"]["provenance"]
                search_q = f"{prov['title']} {prov['section_path']}".strip()
            except KeyError:
                pass
        linker = TrustGatedEntityLinker(self.index_config.knowledge_platform_db_path)
        kg_res = linker.link(search_q, allow_extracted=False)
        bundle = self.retrieval.search_evidence(query=search_q, top_k=top_k, mode="hybrid")
        if kg_res.matched_entities and not bundle.related_entities:
            bundle.related_entities = kg_res.matched_entities
        return bundle.model_dump()

    def aekb_check_evidence(
        self,
        claim: str,
        passage_ids: Optional[list[str]] = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        """Evaluate whether a technical claim is supported by cited passage IDs or retrieved evidence."""
        resolved = self.retrieval.resolve_citations(passage_ids or [])
        bundle = self.retrieval.search_evidence(query=claim, top_k=top_k, mode="hybrid")
        return {
            "contract_version": "1.0.0",
            "claim": claim,
            "support_state": bundle.support_state.value,
            "support_summary": bundle.support_summary,
            "verified_citations": resolved["citations"],
            "unverified_ids": resolved["unverified_ids"],
            "conflicts": bundle.diagnostics.edition_conflicts_detected,
            "warnings": bundle.diagnostics.warnings,
            "evidence_bundle": bundle.model_dump(),
        }

    def aekb_health(self) -> dict[str, Any]:
        """Return versioned RuntimeHealth diagnostics."""
        return self.get_runtime_health().model_dump()
