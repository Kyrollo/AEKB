"""AEKB MCP Server (mcp 2.3.0 MCPServer) exposing all 42 tools and 8 resources over the shared Core."""

import json
import os
from typing import Any, Optional

from mcp.server.mcpserver import MCPServer

from aekb.config import AEKBSettings
from aekb.services.platform import AEKBPlatformService

_SERVICE_SINGLETON: Optional[AEKBPlatformService] = None


def get_service() -> AEKBPlatformService:
    global _SERVICE_SINGLETON
    if _SERVICE_SINGLETON is None:
        _SERVICE_SINGLETON = AEKBPlatformService(AEKBSettings())
    return _SERVICE_SINGLETON


VALID_MCP_SURFACES: frozenset[str] = frozenset({"public", "maintainer", "legacy_v1", "all"})


def create_mcp_server(
    service: Optional[AEKBPlatformService] = None,
    surface: Optional[str] = None,
) -> MCPServer:
    """Create AEKB MCP server configured for `public` (7 tools), `maintainer`, `legacy_v1` (42 tools), or `all`."""
    svc = service or get_service()
    eff_surface = (surface or os.environ.get("AEKB_MCP_SURFACE") or "legacy_v1").strip().lower()
    if eff_surface not in VALID_MCP_SURFACES:
        eff_surface = "legacy_v1"

    srv = MCPServer(
        "aekb",
        version="1.0.0",
        instructions=(
            "AEKB Engineering Intelligence Platform. Returns structured, source-grounded engineering evidence "
            "(EvidenceBundle) and source attribution. Host agent performs reasoning, architecture, coding, and testing."
        ),
    )

    if eff_surface in {"public", "maintainer", "all"}:
        # ---- W4 Concise Public Read-Only Evidence & Health Surface (7 Tools) ----
        @srv.tool()
        def aekb_search_evidence(
            query: str,
            top_k: int = 6,
            mode: str = "hybrid",
            domain: Optional[str] = None,
            source_type: Optional[str] = None,
            author: Optional[str] = None,
            edition: Optional[str] = None,
        ) -> dict[str, Any]:
            """Retrieve structured engineering evidence (EvidenceBundle) from AEKB."""
            return svc.aekb_search_evidence(
                query=query,
                top_k=top_k,
                mode=mode,
                domain=domain,
                source_type=source_type,
                author=author,
                edition=edition,
            )

        @srv.tool()
        def aekb_get_source(source_id: str) -> dict[str, Any]:
            """Retrieve canonical SourceRef attribution, rights status, and passage counts for source_id."""
            return svc.aekb_get_source(source_id)

        @srv.tool()
        def aekb_get_passage(passage_id: str, context_window: int = 1) -> dict[str, Any]:
            """Retrieve a verified passage and adjacent same-source context chunks."""
            return svc.aekb_get_passage(passage_id, context_window=context_window)

        @srv.tool()
        def aekb_find_examples(
            topic: str,
            language: Optional[str] = None,
            domain: Optional[str] = None,
            top_k: int = 5,
        ) -> dict[str, Any]:
            """Retrieve concrete implementation patterns and code examples from AEKB sources."""
            return svc.aekb_find_examples(topic=topic, language=language, domain=domain, top_k=top_k)

        @srv.tool()
        def aekb_get_related_evidence(target: str, top_k: int = 5) -> dict[str, Any]:
            """Retrieve graph-linked entities and related evidence for a passage_id or engineering concept."""
            return svc.aekb_get_related_evidence(target=target, top_k=top_k)

        @srv.tool()
        def aekb_check_evidence(
            claim: str,
            passage_ids: Optional[list[str]] = None,
            top_k: int = 5,
        ) -> dict[str, Any]:
            """Verify whether a technical claim is supported by cited passage IDs or retrieved evidence."""
            return svc.aekb_check_evidence(claim=claim, passage_ids=passage_ids, top_k=top_k)

        @srv.tool()
        def aekb_health() -> dict[str, Any]:
            """Return AEKB runtime readiness, active index status, fallback diagnostics, and pack list."""
            return svc.aekb_health()

    if eff_surface in {"maintainer", "all"}:
        @srv.tool()
        def aekb_list_packs() -> dict[str, Any]:
            """List installed Knowledge Packs and manifests under AEKB packs_dir."""
            from aekb.packs.manager import KnowledgePackManager

            return {"packs": KnowledgePackManager(svc.settings).list_packs()}

        @srv.tool()
        def aekb_verify_pack(pack_id: str) -> dict[str, Any]:
            """Verify cryptographic SHA-256 integrity and SQLite/vector compatibility of a Knowledge Pack."""
            from aekb.packs.manager import KnowledgePackManager

            return KnowledgePackManager(svc.settings).verify_pack(pack_id)

        @srv.tool()
        def aekb_switch_index(target_version: str, reason: str = "maintainer_switch") -> dict[str, Any]:
            """Atomically switch active index pointer (V3_6 / V3_7) after integrity validation."""
            from aekb.retrieval.index_config import atomic_switch_active_index

            res = atomic_switch_active_index(svc.settings, target_version, reason=reason, verify_hashes=True)
            svc.reload_index_config(requested_version=target_version)
            return res

    if eff_surface not in {"legacy_v1", "all"}:
        @srv.resource("aekb://catalog/sources")
        def res_public_sources() -> str:
            return json.dumps(svc.search_books_and_sources(limit=50), default=str)

        @srv.resource("aekb://taxonomy/domains")
        def res_public_taxonomy() -> str:
            return json.dumps(svc.get_taxonomy_snapshot())

        @srv.resource("aekb://runtime/health")
        def res_public_health() -> str:
            return json.dumps(svc.aekb_health(), default=str)

        return srv

    # ---- Group A: Knowledge Retrieval (11 Tools) ----
    @srv.tool()
    def search_engineering_knowledge(
        query: str,
        top_k: int = 8,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        include_non_primary: bool = False,
        use_graph: bool = True,
    ) -> dict[str, Any]:
        """Hybrid search over verified AEKB software/computing knowledge with provenance."""
        return svc.search_engineering_knowledge(query, top_k, mode, domain, source_type, include_non_primary, use_graph)

    @srv.tool()
    def search_books_and_sources(
        query: Optional[str] = None,
        category: Optional[str] = None,
        completeness_only: bool = True,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search and paginate AEKB source registry works."""
        return svc.search_books_and_sources(query, category, completeness_only, limit, offset)

    @srv.tool()
    def get_source_details(source_id: str) -> dict[str, Any]:
        """Retrieve full source metadata and 7-field item-level rights for a source_id."""
        return svc.get_source_details(source_id)

    @srv.tool()
    def get_book_structure(work_id: str) -> dict[str, Any]:
        """Retrieve table of contents and chapter word counts for an indexed book."""
        return svc.get_book_structure(work_id)

    @srv.tool()
    def get_chapter_content(work_id: str, chapter_id: str, max_tokens: int = 2500) -> dict[str, Any]:
        """Read bounded, prompt-injection-sanitized content from a verified book chapter."""
        return svc.get_chapter_content(work_id, chapter_id, max_tokens)

    @srv.tool()
    def get_concept_details(knowledge_id_or_name: str) -> dict[str, Any]:
        """Retrieve a structured KnowledgeObject with provenance and quality classification."""
        return svc.get_concept_details(knowledge_id_or_name)

    @srv.tool()
    def get_related_concepts(
        knowledge_id: str, relationship_types: Optional[list[str]] = None, depth: int = 1
    ) -> dict[str, Any]:
        """Traverse typed Knowledge Graph neighbors up to depth 3."""
        return svc.get_related_concepts(knowledge_id, relationship_types, depth)

    @srv.tool()
    def find_implementation_examples(topic: str, language: Optional[str] = None, top_k: int = 5) -> dict[str, Any]:
        """Find tested reference implementations and code examples."""
        return svc.find_implementation_examples(topic, language, top_k)

    @srv.tool()
    def find_design_patterns(problem_context: str, domain: Optional[str] = None, top_k: int = 5) -> dict[str, Any]:
        """Find architectural and design patterns grounded in AEKB."""
        return svc.find_design_patterns(problem_context, domain, top_k)

    @srv.tool()
    def find_anti_patterns(design_or_code_summary: str, domain: Optional[str] = None) -> dict[str, Any]:
        """Find anti-patterns and failure modes relevant to a design or code summary."""
        return svc.find_anti_patterns(design_or_code_summary, domain)

    @srv.tool()
    def get_source_citations(passage_ids: list[str]) -> dict[str, Any]:
        """Resolve passage IDs into verified citations without fabricating missing IDs."""
        return svc.get_source_citations(passage_ids)

    # ---- Group B: Engineering Analysis (10 Tools) ----
    @srv.tool()
    def analyze_requirements(
        project_id: str, request_text: str, repo_context: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        """Analyze request into confirmed requirements, NFRs, assumptions, and open questions."""
        return svc.analyze_requirements(project_id, request_text, repo_context)

    @srv.tool()
    def identify_engineering_domains(
        task_description: str, changed_files: Optional[list[str]] = None
    ) -> dict[str, Any]:
        """Map a task to AEKB taxonomy categories A-Q, recommended Skills, and risk level."""
        return svc.identify_engineering_domains(task_description, changed_files)

    @srv.tool()
    def design_system_architecture(
        project_id: str, requirement_ids: list[str], constraints: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        """Generate grounded system architecture, C4 Mermaid diagrams, risks, and citations."""
        return svc.design_system_architecture(project_id, requirement_ids, constraints)

    @srv.tool()
    def compare_architecture_options(
        project_id: str,
        question: str,
        options: Optional[list[str]] = None,
        constraints: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Compare architectural options across requirements, complexity, cost, and risk."""
        return svc.compare_architecture_options(project_id, question, options, constraints)

    @srv.tool()
    def analyze_tradeoffs(project_id: str, option: str, context: str) -> dict[str, Any]:
        """Analyze benefits, costs, and failure modes of an engineering option."""
        return svc.analyze_tradeoffs(project_id, option, context)

    @srv.tool()
    def analyze_architecture_risks(
        project_id: str, architecture_summary: str, domains: list[str]
    ) -> dict[str, Any]:
        """Identify authorization, migration, reliability, and operational risks."""
        return svc.analyze_architecture_risks(project_id, architecture_summary, domains)

    @srv.tool()
    def design_database_model(
        project_id: str,
        entities: list[dict[str, Any]],
        tenancy_model: str = "shared_rls",
        workload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Recommend relational/NoSQL model, tenant isolation indexes, and reversible migrations."""
        return svc.design_database_model(project_id, entities, tenancy_model, workload)

    @srv.tool()
    def design_api_contracts(
        project_id: str, capabilities: list[str], style: str = "rest"
    ) -> dict[str, Any]:
        """Recommend API contract structure, versioning, idempotency, and error schema."""
        return svc.design_api_contracts(project_id, capabilities, style)

    @srv.tool()
    def create_architecture_decision_record(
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
        """Create a traceable ADR linked to options, trade-offs, and retrieved sources."""
        return svc.create_architecture_decision_record(
            project_id, title, context, options, decision, rationale, tradeoffs, risks,
            knowledge_sources, assumptions, verification_plan, status, approval_id,
        )

    @srv.tool()
    def evaluate_production_readiness(project_id: str, system_state: dict[str, Any]) -> dict[str, Any]:
        """Evaluate production readiness across 13 operational domains separately from feature tests."""
        return svc.evaluate_production_readiness(project_id, system_state)

    # ---- Group C: Planning & Project Context (7 Tools) ----
    @srv.tool()
    def get_project_engineering_context(
        project_id: str, caller_project_id: Optional[str] = None
    ) -> dict[str, Any]:
        """Get isolated project context snapshot (enforces cross-project denial)."""
        return svc.get_project_engineering_context(project_id, caller_project_id)

    @srv.tool()
    def create_project_plan(
        project_id: str,
        plan_id: str,
        content: str,
        scope: list[str],
        expected_files: list[str],
        exclusions: Optional[list[str]] = None,
        risks: Optional[list[str]] = None,
        test_strategy: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Create a versioned implementation plan with an immutable SHA-256 content_hash."""
        return svc.create_project_plan(project_id, plan_id, content, scope, expected_files, exclusions, risks, test_strategy)

    @srv.tool()
    def get_implementation_plan(
        project_id: str, plan_id: str, version: Optional[int] = None
    ) -> dict[str, Any]:
        """Retrieve a specific or latest plan version for a project."""
        return svc.get_implementation_plan(project_id, plan_id, version)

    @srv.tool()
    def analyze_change_scope(project_id: str, plan_id: str, touched_files: list[str]) -> dict[str, Any]:
        """Verify whether touched files fit within the approved plan scope or represent drift."""
        return svc.analyze_change_scope(project_id, plan_id, touched_files)

    @srv.tool()
    def identify_affected_components(
        project_id: str,
        repo_path: str,
        changed_files: Optional[list[str]] = None,
        diff_text: Optional[str] = None,
    ) -> dict[str, Any]:
        """Run 3-tier multi-language change impact analysis with conservative expansion."""
        return svc.identify_affected_components(project_id, repo_path, changed_files, diff_text)

    @srv.tool()
    def get_project_decisions(project_id: str, status: Optional[str] = None) -> dict[str, Any]:
        """List Architecture Decision Records for a project."""
        return svc.get_project_decisions(project_id, status)

    @srv.tool()
    def record_project_evidence(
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
        """Record verifiable TestRunRecord execution evidence."""
        return svc.record_project_evidence(
            project_id, test_level, command, exit_code, passed_count, failed_count,
            skipped_count, change_id, pre_existing_failures, new_failures,
        )

    # ---- Group D: Testing & Evaluation Guidance (9 Tools) ----
    @srv.tool()
    def retrieve_testing_knowledge(topic: str, top_k: int = 5) -> dict[str, Any]:
        """Retrieve software testing, regression, mutation, and QA practices."""
        return svc.retrieve_testing_knowledge(topic, top_k)

    @srv.tool()
    def recommend_test_strategy(
        project_id: str, domains: list[str], risk_level: str = "medium"
    ) -> dict[str, Any]:
        """Recommend risk-weighted test levels and integrity rules."""
        return svc.recommend_test_strategy(project_id, domains, risk_level)

    @srv.tool()
    def generate_test_plan(
        project_id: str, acceptance_criteria: list[str], affected_files: list[str]
    ) -> dict[str, Any]:
        """Generate positive, negative, boundary, and regression test cases."""
        return svc.generate_test_plan(project_id, acceptance_criteria, affected_files)

    @srv.tool()
    def get_regression_test_plan(
        project_id: str, repo_path: str, changed_files: list[str]
    ) -> dict[str, Any]:
        """Select targeted and conservative full-regression test commands from impact analysis."""
        return svc.get_regression_test_plan(project_id, repo_path, changed_files)

    @srv.tool()
    def evaluate_test_coverage(
        project_id: str, coverage_data: Optional[dict[str, float]], critical_paths: list[str]
    ) -> dict[str, Any]:
        """Evaluate coverage against critical security/domain paths."""
        return svc.evaluate_test_coverage(project_id, coverage_data, critical_paths)

    @srv.tool()
    def analyze_test_failures(
        project_id: str,
        current_failing_tests: list[str],
        baseline_failing_tests: Optional[list[str]] = None,
        retry_passing_tests: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Classify failing tests into pre-existing debt, new regressions, and flaky tests."""
        return svc.analyze_test_failures(project_id, current_failing_tests, baseline_failing_tests, retry_passing_tests)

    @srv.tool()
    def evaluate_implementation(
        project_id: str, change_id: str, diff_summary: dict[str, Any]
    ) -> dict[str, Any]:
        """Evaluate code change scope adherence, test execution, and test integrity."""
        return svc.evaluate_implementation(project_id, change_id, diff_summary)

    @srv.tool()
    def evaluate_engineering_decisions(project_id: str, adr_ids: list[str]) -> dict[str, Any]:
        """Evaluate whether ADRs are grounded in real retrieved knowledge and alternatives."""
        return svc.evaluate_engineering_decisions(project_id, adr_ids)

    @srv.tool()
    def evaluate_agent_run(project_id: str, run_summary: dict[str, Any]) -> dict[str, Any]:
        """Evaluate end-to-end compliance of an engineering agent run."""
        return svc.evaluate_agent_run(project_id, run_summary)

    # ---- Group E: Approval & Controlled Actions (5 Tools) ----
    @srv.tool()
    def submit_plan_for_approval(
        project_id: str, plan_id: str, version: Optional[int] = None
    ) -> dict[str, Any]:
        """Submit an immutable plan version for explicit user approval."""
        return svc.submit_plan_for_approval(project_id, plan_id, version)

    @srv.tool()
    def get_approval_status(project_id: str, plan_id: Optional[str] = None) -> dict[str, Any]:
        """Get current approval state, approved scope, and plan hash."""
        return svc.get_approval_status(project_id, plan_id)

    @srv.tool()
    def request_scope_change(
        project_id: str, plan_id: str, reason: str, new_files: list[str]
    ) -> dict[str, Any]:
        """Halt out-of-scope execution and mint a new plan version requiring renewed approval."""
        return svc.request_scope_change(project_id, plan_id, reason, new_files)

    @srv.tool()
    def record_approval_decision(
        project_id: str, approval_id: str, decision: str, approver_reference: str
    ) -> dict[str, Any]:
        """Record explicit user approval, rejection, or requested changes."""
        return svc.record_approval_decision(project_id, approval_id, decision, approver_reference)

    @srv.tool()
    def record_execution_result(
        project_id: str,
        change_id: str,
        approval_id: str,
        plan_id: str,
        files_changed: list[str],
        status: str,
        baseline_commit: str = "",
        test_run_ids: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Record execution result (hard-blocked unless active approved plan covers all changed files)."""
        return svc.record_execution_result(
            project_id, change_id, approval_id, plan_id, files_changed, status, baseline_commit, test_run_ids
        )

    # ---- 8 Read-Only MCP Resources ----
    @srv.resource("aekb://catalog/sources")
    def res_catalog_sources() -> str:
        return json.dumps(svc.search_books_and_sources(limit=50), default=str)

    @srv.resource("aekb://taxonomy/domains")
    def res_taxonomy_domains() -> str:
        return json.dumps(svc.get_taxonomy_snapshot())

    @srv.resource("aekb://skills/registry")
    def res_skills_registry() -> str:
        reg_path = svc.settings.root_dir / ".agents" / "skill_registry.json"
        if reg_path.exists():
            return reg_path.read_text(encoding="utf-8")
        return json.dumps({"skills": []})

    @srv.resource("aekb://projects/{project_id}/context")
    def res_project_context(project_id: str) -> str:
        return json.dumps(svc.get_project_engineering_context(project_id), default=str)

    @srv.resource("aekb://projects/{project_id}/plans/latest")
    def res_project_plan_latest(project_id: str) -> str:
        plan = svc.store.get_latest_plan_for_project(project_id)
        return json.dumps(plan.model_dump() if plan else None, default=str)

    @srv.resource("aekb://projects/{project_id}/adrs")
    def res_project_adrs(project_id: str) -> str:
        return json.dumps(svc.get_project_decisions(project_id), default=str)

    @srv.resource("aekb://templates/test-strategy")
    def res_test_strategy_template() -> str:
        return json.dumps({
            "levels": ["unit", "integration", "contract", "e2e", "regression", "security", "mutation"],
            "rules": ["Run unit tests after every logical edit", "Never weaken or skip failing tests"],
        })

    @srv.resource("aekb://rubrics/evaluation")
    def res_evaluation_rubric() -> str:
        return json.dumps({
            "retrieval": ["recall_at_k", "precision_at_k", "mrr", "ndcg", "latency_ms"],
            "decisions": ["knowledge_sources_cited", "alternatives_compared", "tradeoffs_documented"],
            "code_change": ["scope_adherence", "test_exit_code", "zero_new_regressions", "test_integrity"],
        })

    return srv


def main() -> None:
    transport = os.environ.get("AEKB_MCP_TRANSPORT", "stdio").lower()
    srv = create_mcp_server()
    if transport == "streamable_http":
        srv.run(transport="streamable-http")
    else:
        srv.run(transport="stdio")


if __name__ == "__main__":
    main()
