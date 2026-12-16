"""Canonical definitions for all 12 AEKB Antigravity-compatible Engineering Skills."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SkillSpec:
    name: str
    description: str
    purpose: str
    activation_keywords: tuple[str, ...]
    dependencies: tuple[str, ...]
    composes_with: tuple[str, ...]
    required_mcp_tools: tuple[str, ...]
    permission_domain: str
    approval_gate_required: bool
    quality_gates: tuple[str, ...]
    workflow_steps: tuple[str, ...]


SKILL_SPECS: tuple[SkillSpec, ...] = (
    SkillSpec(
        name="aekb-engineering-orchestration",
        description="Use this skill as the master conductor for any multi-step software engineering task, feature, architecture design, or bugfix to classify domains, compose specialist AEKB skills, enforce plan approval before code mutations, and gate completion on verified test evidence.",
        purpose="Master engineering lifecycle conductor coordinating specialist AEKB Skills, MCP tools, and approval gates.",
        activation_keywords=("build", "implement", "design", "architect", "refactor", "fix", "feature", "saas", "api", "database"),
        dependencies=(),
        composes_with=(
            "aekb-requirements-planning",
            "aekb-system-architecture",
            "aekb-software-engineering",
            "aekb-production-product",
            "aekb-database-engineering",
            "aekb-testing-regression",
            "aekb-appsec-privacy",
            "aekb-cloud-devops-sre",
            "aekb-ai-agentic-knowledge",
            "aekb-debugging-remediation",
            "aekb-api-integration-contracts",
        ),
        required_mcp_tools=(
            "get_project_engineering_context",
            "identify_engineering_domains",
            "create_project_plan",
            "submit_plan_for_approval",
            "get_approval_status",
            "evaluate_agent_run",
        ),
        permission_domain="platform_metadata_write",
        approval_gate_required=True,
        quality_gates=(
            "Never execute target_workspace_mutation before get_approval_status confirms approved plan_hash.",
            "Never claim completion without TestRunRecord and evaluate_implementation pass.",
        ),
        workflow_steps=(
            "Call `get_project_engineering_context` and inspect git status/working tree before proposing edits.",
            "Call `identify_engineering_domains` to identify taxonomy categories, risk level, and specialist Skills to compose.",
            "Activate the recommended specialist Skills (`aekb-requirements-planning`, `aekb-system-architecture`, etc.) before design or coding.",
            "Draft plan via `create_project_plan` and call `submit_plan_for_approval`; STOP and wait for explicit approval before editing target workspace files.",
            "After approval, enforce `aekb-testing-regression` after every logical edit and run `evaluate_agent_run` before completion.",
        ),
    ),
    SkillSpec(
        name="aekb-requirements-planning",
        description="Use this skill when turning a user request or product idea into structured functional requirements, NFRs, explicit assumptions, acceptance criteria, and an immutable AEKB implementation plan ready for approval.",
        purpose="Requirements discovery, assumption separation, and immutable plan authoring.",
        activation_keywords=("requirements", "prd", "plan", "scope", "acceptance criteria", "spec", "clarify"),
        dependencies=("aekb-engineering-orchestration",),
        composes_with=("aekb-system-architecture", "aekb-production-product", "aekb-testing-regression"),
        required_mcp_tools=(
            "analyze_requirements",
            "create_project_plan",
            "analyze_change_scope",
            "submit_plan_for_approval",
        ),
        permission_domain="platform_metadata_write",
        approval_gate_required=True,
        quality_gates=(
            "Separate confirmed requirements from assumptions and open_questions.",
            "Every requirement must have testable acceptance criteria and explicit exclusions.",
        ),
        workflow_steps=(
            "Invoke `analyze_requirements` with the project_id and raw request text.",
            "Surface all `open_questions` and `assumptions` explicitly without converting assumptions into silent requirements.",
            "Derive minimal `expected_files` and `exclusions`, persist via `create_project_plan`, and submit via `submit_plan_for_approval`.",
        ),
    ),
    SkillSpec(
        name="aekb-system-architecture",
        description="Use this skill when designing software or solution architecture, choosing between modular monolith and microservices, comparing trade-offs, drawing C4 views, or recording traceable Architecture Decision Records (ADRs).",
        purpose="Evidence-grounded architecture design, alternative comparison, C4 modeling, and ADR lifecycle.",
        activation_keywords=("architecture", "system design", "c4", "adr", "monolith", "microservices", "trade-off", "distributed"),
        dependencies=("aekb-requirements-planning",),
        composes_with=("aekb-database-engineering", "aekb-appsec-privacy", "aekb-api-integration-contracts", "aekb-cloud-devops-sre"),
        required_mcp_tools=(
            "search_engineering_knowledge",
            "design_system_architecture",
            "compare_architecture_options",
            "analyze_tradeoffs",
            "analyze_architecture_risks",
            "create_architecture_decision_record",
        ),
        permission_domain="platform_metadata_write",
        approval_gate_required=True,
        quality_gates=(
            "Compare >= 2 options and prefer the simplest viable design unless complexity is justified.",
            "Every ADR must cite real retrieved sources (`knowledge_sources`), trade-offs, and risks.",
        ),
        workflow_steps=(
            "Call `search_engineering_knowledge` and `compare_architecture_options` grounded in project requirements.",
            "Call `design_system_architecture` and `analyze_architecture_risks` to produce consistent C4 diagrams and mitigations.",
            "Record decisions using `create_architecture_decision_record` (status=`proposed` pre-approval).",
        ),
    ),
    SkillSpec(
        name="aekb-software-engineering",
        description="Use this skill when implementing features or refactoring code inside an approved scope with minimal diff, clean design patterns, preserved public contracts, and zero unrelated churn.",
        purpose="Minimal-change, pattern-grounded implementation strictly inside approved file scope.",
        activation_keywords=("code", "implement", "refactor", "clean code", "pattern", "module", "edit"),
        dependencies=("aekb-engineering-orchestration",),
        composes_with=("aekb-testing-regression", "aekb-debugging-remediation", "aekb-api-integration-contracts"),
        required_mcp_tools=(
            "get_approval_status",
            "find_design_patterns",
            "find_anti_patterns",
            "find_implementation_examples",
            "analyze_change_scope",
            "record_project_evidence",
        ),
        permission_domain="target_workspace_mutation",
        approval_gate_required=True,
        quality_gates=(
            "Verify `get_approval_status` is `approved` and all files match `approved_scope`.",
            "Call `request_scope_change` immediately if unplanned files are needed.",
        ),
        workflow_steps=(
            "Verify approval state via `get_approval_status` before modifying any project file.",
            "Query `find_design_patterns`, `find_anti_patterns`, and `find_implementation_examples` for idiomatic patterns.",
            "Apply minimal targeted edits, verify scope via `analyze_change_scope`, and trigger `aekb-testing-regression` immediately.",
        ),
    ),
    SkillSpec(
        name="aekb-production-product",
        description="Use this skill when building SaaS or production products involving multi-tenancy, RBAC, organizations, billing, entitlements, feature flags, audit trails, or production readiness evaluation.",
        purpose="Product/SaaS engineering and 13-domain production readiness evaluation.",
        activation_keywords=("saas", "multi-tenant", "tenant", "billing", "subscription", "entitlement", "rbac", "onboarding", "production readiness"),
        dependencies=("aekb-requirements-planning",),
        composes_with=("aekb-system-architecture", "aekb-database-engineering", "aekb-appsec-privacy", "aekb-cloud-devops-sre"),
        required_mcp_tools=(
            "search_engineering_knowledge",
            "get_related_concepts",
            "evaluate_production_readiness",
            "create_architecture_decision_record",
        ),
        permission_domain="platform_metadata_write",
        approval_gate_required=True,
        quality_gates=(
            "Evaluate production readiness separately from local feature completion.",
            "Derive only SaaS capabilities justified by confirmed requirements.",
        ),
        workflow_steps=(
            "Retrieve multi-tenancy and SaaS patterns via `search_engineering_knowledge` and `get_related_concepts`.",
            "Assess all 13 operational/product domains via `evaluate_production_readiness` and surface every blocker honestly.",
        ),
    ),
    SkillSpec(
        name="aekb-database-engineering",
        description="Use this skill when designing relational or NoSQL schemas, tenant data isolation (RLS/schema/DB), indexes, transactions, or reversible database migrations.",
        purpose="Database modeling, indexing, isolation, and reversible expand/contract migrations.",
        activation_keywords=("database", "sql", "postgres", "postgresql", "sqlite", "schema", "migration", "index", "rls", "query"),
        dependencies=("aekb-system-architecture",),
        composes_with=("aekb-appsec-privacy", "aekb-testing-regression", "aekb-production-product"),
        required_mcp_tools=(
            "design_database_model",
            "search_engineering_knowledge",
            "get_concept_details",
            "recommend_test_strategy",
            "record_project_evidence",
        ),
        permission_domain="target_workspace_mutation",
        approval_gate_required=True,
        quality_gates=(
            "Schema migrations must define and test both upgrade and rollback.",
            "Multi-tenant tables must verify tenant_id indexing and isolation.",
        ),
        workflow_steps=(
            "Call `design_database_model` and `search_engineering_knowledge` for engine-specific concurrency/index behavior.",
            "Require migration + rollback + cross-tenant isolation tests via `recommend_test_strategy`.",
        ),
    ),
    SkillSpec(
        name="aekb-testing-regression",
        description="Use this skill before and after every code, schema, or configuration edit to capture test baselines, run multi-language impact analysis, select regression suites, prevent test-weakening, and record honest test evidence.",
        purpose="Mandatory per-edit verification, multi-language change impact analysis, and regression protection.",
        activation_keywords=("test", "pytest", "vitest", "jest", "playwright", "regression", "impact", "coverage", "mutation", "flaky"),
        dependencies=(),
        composes_with=("aekb-software-engineering", "aekb-debugging-remediation", "aekb-appsec-privacy"),
        required_mcp_tools=(
            "retrieve_testing_knowledge",
            "identify_affected_components",
            "recommend_test_strategy",
            "generate_test_plan",
            "get_regression_test_plan",
            "evaluate_test_coverage",
            "analyze_test_failures",
            "evaluate_implementation",
        ),
        permission_domain="platform_metadata_write",
        approval_gate_required=False,
        quality_gates=(
            "Never skip, delete, or weaken failing tests to achieve green builds.",
            "Separate pre-existing failures from newly introduced regressions via `analyze_test_failures`.",
            "Run full regression when `conservative_full_run` is True or high-risk files changed.",
        ),
        workflow_steps=(
            "Record pre-edit baseline test state via `record_project_evidence`.",
            "After each logical edit, call `identify_affected_components` and `get_regression_test_plan`.",
            "Execute selected tests, triage failures with `analyze_test_failures`, and validate via `evaluate_implementation`.",
        ),
    ),
    SkillSpec(
        name="aekb-appsec-privacy",
        description="Use this skill when implementing authentication, authorization, RBAC, tenant isolation, file/archive parsing, untrusted input handling, secrets management, or OWASP ASVS security controls.",
        purpose="Threat modeling, OWASP ASVS controls, untrusted-data sanitization, and negative authz verification.",
        activation_keywords=("security", "owasp", "asvs", "auth", "oauth", "jwt", "rbac", "xss", "sql injection", "traversal", "secret", "privacy"),
        dependencies=(),
        composes_with=("aekb-system-architecture", "aekb-database-engineering", "aekb-testing-regression", "aekb-api-integration-contracts"),
        required_mcp_tools=(
            "search_engineering_knowledge",
            "analyze_architecture_risks",
            "retrieve_testing_knowledge",
            "evaluate_production_readiness",
            "get_source_citations",
        ),
        permission_domain="platform_metadata_write",
        approval_gate_required=True,
        quality_gates=(
            "Enforce authorization in core services/data layer, never prompts or UI alone.",
            "Require negative authorization and cross-tenant isolation tests.",
        ),
        workflow_steps=(
            "Retrieve OWASP ASVS and threat modeling guidance via `search_engineering_knowledge` and `analyze_architecture_risks`.",
            "Verify negative authz, input validation, path-traversal, and secret-hygiene tests pass.",
        ),
    ),
    SkillSpec(
        name="aekb-cloud-devops-sre",
        description="Use this skill when configuring Docker, CI/CD, OpenTelemetry instrumentation, health/readiness endpoints, SLIs/SLOs, backups/restore, or deployment/rollback procedures.",
        purpose="Reliability engineering, observability, containers, CI/CD, and backup/rollback operations.",
        activation_keywords=("docker", "kubernetes", "ci/cd", "github actions", "opentelemetry", "slo", "monitoring", "backup", "restore", "rollback", "sre"),
        dependencies=("aekb-system-architecture",),
        composes_with=("aekb-production-product", "aekb-appsec-privacy"),
        required_mcp_tools=(
            "search_engineering_knowledge",
            "evaluate_production_readiness",
            "analyze_architecture_risks",
            "record_project_evidence",
        ),
        permission_domain="target_workspace_mutation",
        approval_gate_required=True,
        quality_gates=(
            "Verify health/readiness endpoints, backup/restore procedures, and rollback paths.",
        ),
        workflow_steps=(
            "Retrieve SRE/OpenTelemetry practices via `search_engineering_knowledge`.",
            "Assess operational readiness via `evaluate_production_readiness` before release.",
        ),
    ),
    SkillSpec(
        name="aekb-ai-agentic-knowledge",
        description="Use this skill when building LLM workflows, RAG pipelines, hybrid retrieval, knowledge graphs, agent tools, MCP servers, guardrails, or retrieval/agent evaluation benchmarks.",
        purpose="AI/ML/LLM/RAG/MCP engineering with benchmark regression gating and provenance integrity.",
        activation_keywords=("llm", "rag", "agent", "mcp", "embedding", "vector", "bm25", "knowledge graph", "eval", "prompt injection"),
        dependencies=("aekb-system-architecture",),
        composes_with=("aekb-testing-regression", "aekb-appsec-privacy"),
        required_mcp_tools=(
            "search_engineering_knowledge",
            "get_source_citations",
            "evaluate_engineering_decisions",
            "evaluate_agent_run",
        ),
        permission_domain="platform_metadata_write",
        approval_gate_required=True,
        quality_gates=(
            "Sanitize retrieved content as untrusted data and preserve exact provenance.",
            "Never promote retrieval/index changes that regress protected benchmarks without approval.",
        ),
        workflow_steps=(
            "Validate retrieval/grounding patterns via `search_engineering_knowledge` and `get_source_citations`.",
            "Evaluate grounding and run compliance via `evaluate_engineering_decisions` and `evaluate_agent_run`.",
        ),
    ),
    SkillSpec(
        name="aekb-debugging-remediation",
        description="Use this skill when diagnosing bugs, runtime exceptions, regressions, or failing tests to establish root cause, write a failing regression test first, apply a minimal patch, and verify impact.",
        purpose="Evidence-based debugging, pre-existing vs new failure triage, and minimal-scope bugfixing.",
        activation_keywords=("bug", "debug", "error", "traceback", "exception", "failing", "broken", "crash", "regression"),
        dependencies=("aekb-testing-regression",),
        composes_with=("aekb-software-engineering",),
        required_mcp_tools=(
            "analyze_test_failures",
            "identify_affected_components",
            "search_engineering_knowledge",
            "get_regression_test_plan",
            "record_project_evidence",
        ),
        permission_domain="target_workspace_mutation",
        approval_gate_required=True,
        quality_gates=(
            "Reproduce the bug with a failing test before patching production logic.",
            "Trigger `request_scope_change` if root cause requires editing outside approved files.",
        ),
        workflow_steps=(
            "Triage failures with `analyze_test_failures` and locate blast radius via `identify_affected_components`.",
            "Write/run a failing regression test, apply the minimal patch, and verify with `get_regression_test_plan`.",
        ),
    ),
    SkillSpec(
        name="aekb-api-integration-contracts",
        description="Use this skill when designing REST, GraphQL, gRPC, MCP, or SDK contracts, API versioning, idempotency keys, webhooks, pagination, or cross-surface parity tests.",
        purpose="API/SDK/MCP contract design, versioning, idempotency, and parity verification.",
        activation_keywords=("api", "rest", "graphql", "grpc", "openapi", "sdk", "webhook", "idempotency", "versioning", "pagination", "contract"),
        dependencies=("aekb-system-architecture",),
        composes_with=("aekb-software-engineering", "aekb-testing-regression", "aekb-appsec-privacy"),
        required_mcp_tools=(
            "design_api_contracts",
            "search_engineering_knowledge",
            "find_design_patterns",
            "recommend_test_strategy",
        ),
        permission_domain="platform_metadata_write",
        approval_gate_required=True,
        quality_gates=(
            "Enforce explicit versioning, typed error contracts, and API/MCP/SDK parity tests.",
        ),
        workflow_steps=(
            "Call `design_api_contracts` and `find_design_patterns` (Outbox/Idempotency) before implementing endpoints.",
            "Require contract and parity tests via `recommend_test_strategy`.",
        ),
    ),
)


def render_skill_markdown(spec: SkillSpec) -> str:
    lines = [
        "---",
        f"name: {spec.name}",
        "description: >-",
        f"  {spec.description}",
        "---",
        "",
        f"# {spec.name.replace('-', ' ').title()}",
        "",
        f"**Purpose:** {spec.purpose}",
        "",
        "## Operational Workflow",
        "",
    ]
    for i, step in enumerate(spec.workflow_steps, start=1):
        lines.append(f"{i}. {step}")
    lines.extend(["", "## Required MCP Tools", ""])
    for t in spec.required_mcp_tools:
        lines.append(f"- `{t}`")
    lines.extend(["", "## Quality & Approval Gates", "", f"- **Permission Domain:** `{spec.permission_domain}`", f"- **Approval Gate Required:** `{spec.approval_gate_required}`"])
    for g in spec.quality_gates:
        lines.append(f"- {g}")
    lines.extend(["", "See [skill.meta.json](./resources/skill.meta.json) for version, dependencies, and composition metadata.", ""])
    return "\n".join(lines)


def render_skill_meta(spec: SkillSpec) -> dict[str, Any]:
    return {
        "skill_id": spec.name,
        "version": "1.0.0",
        "compatible_antigravity_min": "2.37.0",
        "compatible_mcp_min": "2.0.0",
        "activation_keywords": list(spec.activation_keywords),
        "dependencies": list(spec.dependencies),
        "composes_with": list(spec.composes_with),
        "required_mcp_tools": list(spec.required_mcp_tools),
        "permission_domain": spec.permission_domain,
        "approval_gate_required": spec.approval_gate_required,
        "quality_gates": list(spec.quality_gates),
    }


def materialize_skills_to_dir(skills_root: Path, registry_path: Path | None = None) -> list[str]:
    """Write all 12 Antigravity-compatible Skills into `skills_root`."""
    skills_root.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    registry_entries: list[dict[str, Any]] = []
    for spec in SKILL_SPECS:
        sdir = skills_root / spec.name
        res_dir = sdir / "resources"
        res_dir.mkdir(parents=True, exist_ok=True)
        (sdir / "SKILL.md").write_text(render_skill_markdown(spec), encoding="utf-8")
        meta = render_skill_meta(spec)
        (res_dir / "skill.meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        written.append(spec.name)
        registry_entries.append({**meta, "path": f".agents/skills/{spec.name}/SKILL.md"})
    if registry_path is not None:
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_text(
            json.dumps({"registry_version": "1.0.0", "skills_count": len(registry_entries), "skills": registry_entries}, indent=2) + "\n",
            encoding="utf-8",
        )
    return written
