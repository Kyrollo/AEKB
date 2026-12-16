"""Engineering reasoning engine: domain routing, requirements, architecture, trade-offs, ADRs, and readiness."""

from __future__ import annotations

import re
import uuid
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings
from aekb.domain.models import (
    ADRRecord,
    ADRStatus,
    DecisionConfidence,
    HonestStatus,
    RequirementRecord,
)
from aekb.graph.knowledge_graph import KnowledgeGraphService
from aekb.retrieval.orchestrator import RetrievalOrchestrator
from aekb.taxonomy.software_taxonomy import CATEGORIES, map_categories


class EngineeringReasoningService:
    """Applies retrieved AEKB knowledge and KG evidence to project requirements and architecture."""

    def __init__(
        self,
        settings: AEKBSettings,
        store: SQLitePlatformStore,
        retrieval: RetrievalOrchestrator,
        kg: KnowledgeGraphService,
    ) -> None:
        self.settings = settings
        self.store = store
        self.retrieval = retrieval
        self.kg = kg

    def identify_engineering_domains(
        self, task_description: str, changed_files: Optional[list[str]] = None
    ) -> dict[str, Any]:
        combined = task_description + " " + " ".join(changed_files or [])
        codes = map_categories(combined)
        if not codes:
            codes = ["C", "M"]
        cat_map = {c.code: c for c in CATEGORIES}
        domains = [cat_map[c].name for c in codes if c in cat_map]
        skills: list[str] = ["aekb-engineering-orchestration"]
        for c in codes:
            if c in cat_map:
                for sk in cat_map[c].recommended_skills:
                    if sk not in skills:
                        skills.append(sk)
        if "aekb-testing-regression" not in skills:
            skills.append("aekb-testing-regression")

        low = combined.lower()
        high_risk = any(
            k in low
            for k in ("auth", "tenant", "migration", "sql", "security", "billing", "payment", "secret", "delete", "deploy", "schema")
        )
        return {
            "category_codes": codes,
            "domains": domains,
            "recommended_skills": skills,
            "risk_level": "high" if high_risk else "medium",
        }

    def analyze_requirements(
        self,
        project_id: str,
        request_text: str,
        repo_context: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")

        clauses = [c.strip() for c in re.split(r"[.;\n]+", request_text) if len(c.strip()) >= 5]
        reqs: list[RequirementRecord] = []
        assumptions: list[str] = []
        open_questions: list[str] = []

        low_all = request_text.lower()
        for idx, clause in enumerate(clauses, start=1):
            cl = clause.lower()
            rtype = "functional"
            if any(k in cl for k in ("tenant", "isolation", "auth", "rbac", "encrypt", "owasp", "privacy")):
                rtype = "security"
            elif any(k in cl for k in ("latency", "uptime", "availability", "scale", "throughput", "p95", "slo")):
                rtype = "non_functional"
            elif any(k in cl for k in ("postgres", "mysql", "sqlite", "redis", "api", "webhook", "stripe")):
                rtype = "integration"

            req = RequirementRecord(
                requirement_id=f"REQ-{project_id}-{idx:03d}-{uuid.uuid4().hex[:4]}",
                project_id=project_id,
                requirement_type=rtype,
                statement=clause,
                priority="must",
                source="user_request",
                status="confirmed",
                acceptance_criteria=[f"Verify behavior satisfies: {clause}"],
                assumptions=[],
            )
            self.store.save_requirement(req)
            reqs.append(req)

        if "scale" not in low_all and "users" not in low_all and "rps" not in low_all:
            assumptions.append("Assumed initial traffic fits single-region modular deployment; target RPS/concurrency not specified.")
            open_questions.append("What are the expected peak RPS, tenant count, and availability SLO?")
        if "multi-tenant" in low_all or "saas" in low_all:
            if "rls" not in low_all and "schema" not in low_all and "database-per-tenant" not in low_all:
                open_questions.append("Is shared database with PostgreSQL RLS acceptable, or do compliance rules require database-per-tenant isolation?")
        if not repo_context:
            assumptions.append("Target repository stack/constraints derived from request text without live lockfile inspection.")

        return {
            "project_id": project_id,
            "requirements": [r.model_dump() for r in reqs],
            "assumptions": assumptions,
            "open_questions": open_questions,
            "confidence": DecisionConfidence.ASSUMPTION_DEPENDENT.value if open_questions else DecisionConfidence.REQUIREMENT_INFERENCE.value,
        }

    def compare_architecture_options(
        self,
        project_id: str,
        question: str,
        options: Optional[list[str]] = None,
        constraints: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")

        q_low = question.lower()
        if not options:
            if any(k in q_low for k in ("monolith", "microservice")):
                options = ["Modular Monolith", "Microservices"]
            elif any(k in q_low for k in ("tenant", "isolation", "saas")):
                options = ["Shared DB + PostgreSQL RLS", "Schema-per-Tenant", "Database-per-Tenant"]
            elif any(k in q_low for k in ("sql", "nosql", "database", "postgres")):
                options = ["PostgreSQL (Relational + JSONB)", "Document/NoSQL Store"]
            else:
                options = ["Simplest Modular Design", "Distributed Event-Driven Design"]

        evidence_out = self.retrieval.search(question, top_k=5, mode="hybrid")
        citations = [
            {"passage_id": r.passage_id, "source_id": r.source_id, "title": r.title, "citation": r.citation}
            for r in evidence_out["results"]
        ]

        team_size = int((constraints or {}).get("team_size", 3))
        high_scale = bool((constraints or {}).get("independent_service_scaling", False))
        strict_isolation = bool((constraints or {}).get("regulatory_physical_db_isolation", False))

        evaluations: list[dict[str, Any]] = []
        for opt in options:
            opt_low = opt.lower()
            is_simple = any(k in opt_low for k in ("monolith", "simplest", "rls", "postgresql"))
            complexity = "low" if is_simple else "high"
            ops_cost = "low" if is_simple else "high"
            fit_score = 0.88 if is_simple and not high_scale and not strict_isolation else 0.72
            if "database-per-tenant" in opt_low and strict_isolation:
                fit_score = 0.92
            if "microservices" in opt_low and (high_scale or team_size >= 25):
                fit_score = 0.89

            evaluations.append({
                "option": opt,
                "functional_fit": fit_score,
                "operational_complexity": complexity,
                "infrastructure_cost": ops_cost,
                "consistency_and_correctness": "strong_acid" if is_simple else "eventual_or_sharded",
                "security_isolation_risk": "requires_strict_rls_and_service_checks" if "rls" in opt_low else "physical_or_schema_boundary",
                "testing_complexity": "low_local_integration" if is_simple else "high_distributed_contracts",
                "rollback_risk": "low" if is_simple else "high",
            })

        evaluations.sort(key=lambda x: x["functional_fit"], reverse=True)
        recommended = evaluations[0]["option"]
        return {
            "project_id": project_id,
            "question": question,
            "options_evaluated": evaluations,
            "recommended": recommended,
            "simplest_viable": next((e["option"] for e in evaluations if e["operational_complexity"] == "low"), evaluations[0]["option"]),
            "citations": citations,
            "confidence": DecisionConfidence.EVIDENCE_BACKED.value if citations else DecisionConfidence.REQUIREMENT_INFERENCE.value,
        }

    def design_system_architecture(
        self,
        project_id: str,
        requirement_ids: list[str],
        constraints: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")

        all_reqs = {r.requirement_id: r for r in self.store.list_requirements(project_id)}
        selected_reqs = [all_reqs[rid] for rid in requirement_ids if rid in all_reqs] or list(all_reqs.values())
        req_text = " ".join(r.statement for r in selected_reqs) or "modular backend system architecture"

        arch_hits = self.retrieval.search(f"architecture boundaries security testing {req_text}", top_k=6, mode="hybrid")
        kg_info = self.kg.get_neighbors("KN-MODULAR-MONOLITH", depth=1)

        is_saas = "tenant" in req_text.lower() or "saas" in req_text.lower()
        arch_comp = self.compare_architecture_options(
            project_id,
            f"Modular Monolith vs Microservices for: {req_text}",
            options=["Modular Monolith", "Microservices"],
            constraints=constraints,
        )
        db_comp = (
            self.compare_architecture_options(
                project_id,
                f"Tenant isolation database model for: {req_text}",
                options=["Shared DB + PostgreSQL RLS", "Schema-per-Tenant", "Database-per-Tenant"],
                constraints=constraints,
            )
            if is_saas
            else None
        )

        c4_context = "\n".join([
            "flowchart TB",
            '    User["Tenant User / Admin"] --> API["Application API Gateway / BFF"]',
            '    API --> Core["Modular Monolith Core Services"]',
            '    Core --> Auth["Auth / RBAC / Tenant Guard"]',
            '    Core --> DB[("PostgreSQL (ACID + Outbox)")]',
            '    Core --> Obs["OpenTelemetry Logs/Metrics/Traces"]',
        ])

        risks = [
            {"risk": "Cross-tenant BOLA / missing tenant_id filter", "mitigation": "Enforce tenant_id in service layer + PostgreSQL RLS + negative cross-tenant integration tests."},
            {"risk": "Dual-write inconsistency on async jobs/webhooks", "mitigation": "Use Transactional Outbox in the same ACID DB transaction with idempotent consumers."},
        ]
        citations = [
            {"passage_id": r.passage_id, "source_id": r.source_id, "title": r.title, "citation": r.citation}
            for r in arch_hits["results"]
        ]

        return {
            "project_id": project_id,
            "recommended_style": arch_comp["recommended"],
            "tenant_isolation_recommendation": db_comp["recommended"] if db_comp else "Not applicable (single-tenant)",
            "c4_diagrams": {"system_and_container": c4_context},
            "components": [
                {"name": "API & Auth Boundary", "responsibility": "Input validation, OAuth2/JWT verification, tenant context extraction"},
                {"name": "Domain & Application Services", "responsibility": "Business invariants, authorization checks, ACID unit-of-work"},
                {"name": "Data & Outbox Persistence", "responsibility": "Relational tables, indexes, migrations, transactional outbox"},
                {"name": "Observability & Health", "responsibility": "Structured logs, correlation IDs, /health and /ready probes"},
            ],
            "risks": risks,
            "kg_relationships": kg_info["edges"],
            "citations": citations,
            "confidence": DecisionConfidence.EVIDENCE_BACKED.value if citations else DecisionConfidence.REQUIREMENT_INFERENCE.value,
        }

    def analyze_tradeoffs(self, project_id: str, option: str, context: str) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        hits = self.retrieval.search(f"{option} tradeoffs failure modes {context}", top_k=4, mode="hybrid")
        return {
            "project_id": project_id,
            "option": option,
            "context": context,
            "benefits": [f"Addresses {context} with established engineering pattern ({option})."],
            "costs": ["Introduces migration, testing, and operational ownership obligations that must be verified."],
            "failure_modes": ["Misconfiguration of boundaries, missing rollback strategy, or unmonitored tail latency."],
            "citations": [{"passage_id": r.passage_id, "source_id": r.source_id, "citation": r.citation} for r in hits["results"]],
        }

    def analyze_architecture_risks(self, project_id: str, architecture_summary: str, domains: list[str]) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        hits = self.retrieval.search(f"security risks failure modes {' '.join(domains)} {architecture_summary}", top_k=5, mode="hybrid")
        risks = [
            {"category": "authorization", "severity": "high", "risk": "Broken object/tenant authorization if enforced only in UI/prompts.", "mitigation": "Enforce server-side authz & test negative cross-tenant access."},
            {"category": "migrations", "severity": "high", "risk": "Backward-incompatible schema change breaking running code.", "mitigation": "Use expand/contract migrations with tested rollback."},
            {"category": "observability", "severity": "medium", "risk": "Silent background failures or missing correlation IDs.", "mitigation": "Instrument structured JSON logs, metrics, and health checks."},
        ]
        return {
            "project_id": project_id,
            "risks": risks,
            "mitigations": [r["mitigation"] for r in risks],
            "citations": [{"passage_id": r.passage_id, "source_id": r.source_id, "citation": r.citation} for r in hits["results"]],
        }

    def design_database_model(
        self,
        project_id: str,
        entities: list[dict[str, Any]],
        tenancy_model: str = "shared_rls",
        workload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        hits = self.retrieval.search("PostgreSQL indexing foreign key isolation migration", top_k=4, mode="hybrid")
        indexes = []
        for ent in entities:
            name = ent.get("name", "entity").lower()
            if tenancy_model != "single_tenant":
                indexes.append(f"CREATE INDEX idx_{name}_tenant_id ON {name}(tenant_id, id);")
            indexes.append(f"CREATE INDEX idx_{name}_created_at ON {name}(created_at);")
        return {
            "project_id": project_id,
            "tenancy_model": tenancy_model,
            "entities": entities,
            "recommended_indexes": indexes,
            "migration_strategy": "Expand-and-contract reversible SQL migrations with pre-migration backup and rollback verification.",
            "citations": [{"passage_id": r.passage_id, "source_id": r.source_id, "citation": r.citation} for r in hits["results"]],
        }

    def design_api_contracts(self, project_id: str, capabilities: list[str], style: str = "rest") -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        hits = self.retrieval.search(f"API design versioning idempotency error contract {style}", top_k=4, mode="hybrid")
        endpoints = [
            {"capability": cap, "path": f"/v1/{re.sub(r'[^a-z0-9]+', '-', cap.lower()).strip('-')}", "idempotency_key_required": True}
            for cap in capabilities
        ]
        return {
            "project_id": project_id,
            "style": style,
            "versioning": "Explicit URI prefix (/v1) with additive backward-compatible evolution.",
            "error_contract": {"fields": ["code", "message", "retryable", "correlation_id"]},
            "endpoints": endpoints,
            "citations": [{"passage_id": r.passage_id, "source_id": r.source_id, "citation": r.citation} for r in hits["results"]],
        }

    def create_adr(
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
        status: ADRStatus = ADRStatus.PROPOSED,
        approval_id: Optional[str] = None,
    ) -> ADRRecord:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        if status == ADRStatus.APPROVED and not approval_id:
            raise PermissionError("Transitioning an ADR to 'approved' requires an active approval_id.")
        adr = ADRRecord(
            adr_id=f"ADR-{project_id}-{uuid.uuid4().hex[:6].upper()}",
            project_id=project_id,
            title=title,
            context=context,
            assumptions=assumptions or [],
            options=options,
            decision=decision,
            rationale=rationale,
            tradeoffs=tradeoffs,
            risks=risks,
            knowledge_sources=knowledge_sources,
            confidence=DecisionConfidence.EVIDENCE_BACKED if knowledge_sources else DecisionConfidence.ASSUMPTION_DEPENDENT,
            approval_id=approval_id,
            verification_plan=verification_plan,
            status=status,
        )
        return self.store.save_adr(adr)

    def evaluate_production_readiness(self, project_id: str, system_state: dict[str, Any]) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        required_domains = (
            "security_and_threat_model",
            "identity_and_access_control",
            "data_integrity_and_migrations",
            "reliability_and_availability",
            "performance_and_scalability",
            "observability",
            "deployment_and_rollback",
            "backup_and_disaster_recovery",
            "configuration_and_secrets",
            "cost_and_resource_usage",
            "incident_response_and_runbooks",
            "privacy_and_compliance",
            "operational_ownership",
        )
        blockers: list[str] = []
        scores: dict[str, str] = {}
        for dom in required_domains:
            val = system_state.get(dom)
            if val is True or val == "verified":
                scores[dom] = HonestStatus.PASSED.value
            else:
                scores[dom] = HonestStatus.NOT_RUN.value if val is None else HonestStatus.BLOCKED.value
                blockers.append(f"Unverified readiness domain: {dom}")

        overall = HonestStatus.PASSED if not blockers else HonestStatus.BLOCKED
        return {
            "project_id": project_id,
            "overall_status": overall.value,
            "domain_statuses": scores,
            "blockers": blockers,
            "note": "Production readiness is evaluated separately from local feature tests.",
        }
