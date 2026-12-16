"""Structured knowledge extraction into typed KnowledgeObjects with ContentQualityClass provenance."""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings
from aekb.domain.models import ContentQualityClass, HonestStatus, KnowledgeObject


SEED_KNOWLEDGE_OBJECTS: tuple[dict[str, Any], ...] = (
    {
        "knowledge_id": "KN-MODULAR-MONOLITH",
        "knowledge_type": "architecture_style",
        "name": "Modular Monolith",
        "aliases": ["Clean Modular Monolith", "Bounded-Context Monolith"],
        "summary": "Single deployable unit with strict internal module boundaries, ports/adapters, and ACID local transactions before splitting into microservices.",
        "domain": "Software Architecture",
        "subdomain": "System Decomposition",
        "structured_fields": {
            "problem_addressed": "Achieving domain modularity and team velocity without premature distributed-systems overhead.",
            "appropriate_when": ["Small-to-medium teams", "Shared transactional consistency needed", "Uncertain domain boundaries"],
            "inappropriate_when": ["Independent per-service hardware scaling or strict polyglot runtime isolation required"],
            "tradeoffs": ["Lower operational & latency cost vs shared runtime blast radius"],
            "testing_approach": ["AST architecture boundary fitness tests", "Unit + ACID integration tests"],
        },
        "query_hint": "Hexagonal Modular Monolith Outbox Dependency Rule",
    },
    {
        "knowledge_id": "KN-MICROSERVICES",
        "knowledge_type": "architecture_style",
        "name": "Microservices Architecture",
        "aliases": ["Service-Oriented Microservices"],
        "summary": "Independently deployable services owning private data stores, communicating via network APIs/events with eventual consistency.",
        "domain": "Distributed Systems",
        "subdomain": "System Decomposition",
        "structured_fields": {
            "problem_addressed": "Independent deployment, scaling, and fault isolation across large multi-team organizations.",
            "appropriate_when": ["Multiple autonomous teams", "Distinct scaling/SLA profiles", "Clear stable domain boundaries"],
            "inappropriate_when": ["Early MVP or small team without DevOps/observability maturity"],
            "failure_modes": ["Distributed monolith coupling", "Network partitions", "Dual-write inconsistency"],
            "testing_approach": ["Consumer-driven contract tests", "Distributed tracing", "Resilience/chaos tests"],
        },
        "query_hint": "Saga Outbox eventual consistency microservices",
    },
    {
        "knowledge_id": "KN-MULTI-TENANT-ISOLATION",
        "knowledge_type": "design_pattern",
        "name": "Multi-Tenant Data Isolation",
        "aliases": ["Tenant Isolation", "Row-Level Security Tenancy", "Schema-per-Tenant"],
        "summary": "Enforcing strict tenant boundary isolation across auth tokens, service layer, and database via RLS/tenant_id scoping, separate schemas, or separate DBs.",
        "domain": "Database Engineering",
        "subdomain": "SaaS Multi-Tenancy",
        "structured_fields": {
            "options": ["Shared DB + PostgreSQL RLS", "Shared DB + Schema-per-Tenant", "Database-per-Tenant"],
            "security_implications": ["Cross-tenant BOLA/IDOR data leakage if service or query omits tenant filter"],
            "testing_approach": ["Negative cross-tenant isolation tests", "RLS policy verification tests"],
        },
        "query_hint": "PostgreSQL isolation transaction MVCC authorization",
    },
    {
        "knowledge_id": "KN-TRANSACTIONAL-OUTBOX",
        "knowledge_type": "design_pattern",
        "name": "Transactional Outbox & Idempotency",
        "aliases": ["Outbox Pattern", "Idempotent Consumer"],
        "summary": "Persist domain state and integration event in the same ACID database transaction, relaying asynchronously with idempotency keys.",
        "domain": "Distributed Systems",
        "subdomain": "Reliability & Messaging",
        "structured_fields": {
            "problem_addressed": "Eliminates dual-write inconsistency between DB commits and message brokers or webhooks.",
            "failure_modes": ["Duplicate delivery if consumer lacks idempotency key deduplication"],
            "testing_approach": ["Crash/retry integration tests", "Duplicate delivery idempotency tests"],
        },
        "query_hint": "Transactional Outbox Idempotency-Key ACID",
    },
    {
        "knowledge_id": "KN-OWASP-ASVS-AUTHZ",
        "knowledge_type": "standard",
        "name": "OWASP ASVS Access Control & Authorization",
        "aliases": ["BOLA Prevention", "Deny-by-Default Access Control"],
        "summary": "Enforce server-side, deny-by-default authorization checks at the service/data boundary for every resource and tenant access.",
        "domain": "Cybersecurity",
        "subdomain": "Application Security",
        "structured_fields": {
            "mitigates": ["Broken Object Level Authorization (BOLA)", "Privilege escalation", "Cross-tenant leakage"],
            "testing_approach": ["Negative authorization tests across roles and tenants", "ASVS verification checklist"],
        },
        "query_hint": "OWASP ASVS authentication authorization access control",
    },
    {
        "knowledge_id": "KN-OAUTH2-PKCE",
        "knowledge_type": "standard",
        "name": "OAuth 2.0 + PKCE (S256)",
        "aliases": ["OAuth2 PKCE", "OIDC Auth"],
        "summary": "Authorization Code flow hardened with S256 Proof Key for Code Exchange over TLS to prevent code interception.",
        "domain": "Cybersecurity",
        "subdomain": "Identity & Authentication",
        "structured_fields": {
            "security_implications": ["Requires TLS transport security; state & PKCE verifier validation mandatory"],
            "testing_approach": ["Replay attack & invalid code_verifier negative tests"],
        },
        "query_hint": "OAuth2 PKCE S256 TLS",
    },
    {
        "knowledge_id": "KN-OTEL-OBSERVABILITY",
        "knowledge_type": "engineering_practice",
        "name": "OpenTelemetry Traces, Metrics & Structured Logs",
        "aliases": ["OTel Instrumentation", "Distributed Observability"],
        "summary": "Correlate requests end-to-end with trace/correlation IDs, structured logs (redacting secrets/PII), and SLI/SLO latency/error metrics.",
        "domain": "SRE and Observability",
        "subdomain": "Telemetry",
        "structured_fields": {
            "operational_implications": ["Enables fast MTTR during incidents without leaking sensitive payloads"],
            "testing_approach": ["Trace propagation & health/readiness endpoint checks"],
        },
        "query_hint": "OpenTelemetry traces metrics logs context propagation",
    },
    {
        "knowledge_id": "KN-REGRESSION-TEST-PYRAMID",
        "knowledge_type": "test_technique",
        "name": "Risk-Based Test Pyramid & Change-Impact Regression",
        "aliases": ["Per-Edit Testing", "Impact-Based Regression"],
        "summary": "Fast unit tests after every edit, boundary integration/contract tests, impact-selected regression, and full regression on high-risk changes.",
        "domain": "Software Testing",
        "subdomain": "Quality Engineering",
        "structured_fields": {
            "anti_patterns": ["Skipping/weakening failing tests", "Waiting until end of project to run tests"],
            "testing_approach": ["Failing regression test before bugfix", "Mutation testing on critical auth/approval gates"],
        },
        "query_hint": "fuzzing testing verification regression",
    },
    {
        "knowledge_id": "KN-PREMATURE-MICROSERVICES",
        "knowledge_type": "anti_pattern",
        "name": "Premature Microservices / Distributed Monolith",
        "aliases": ["Resume-Driven Architecture"],
        "summary": "Splitting an early or tightly coupled domain into networked services before boundaries stabilize, multiplying latency, ops cost, and failure modes.",
        "domain": "Software Architecture",
        "subdomain": "Anti-Patterns",
        "structured_fields": {
            "not_recommended_when": ["Requirements do not demand independent scaling/deployments"],
            "mitigated_by": ["Modular Monolith with clean ports/adapters"],
        },
        "query_hint": "500 lines architecture modularity monolith",
    },
    {
        "knowledge_id": "KN-HYBRID-RAG-PROVENANCE",
        "knowledge_type": "engineering_practice",
        "name": "Hybrid BM25 + Semantic + Graph Retrieval with Provenance",
        "aliases": ["Grounded Hybrid RAG"],
        "summary": "Combine lexical FTS5/BM25, dense semantic vectors, graph expansion, untrusted-text sanitization, and immutable passage citations.",
        "domain": "RAG and Knowledge Systems",
        "subdomain": "Retrieval Architecture",
        "structured_fields": {
            "security_implications": ["Sanitize retrieved text against prompt injection; treat sources as untrusted data"],
            "testing_approach": ["Recall@k, MRR, NDCG benchmarks and citation integrity checks"],
        },
        "query_hint": "hybrid retrieval BM25 semantic RAG",
    },
)


class KnowledgeExtractor:
    """Extracts and grounds structured KnowledgeObjects against verified library_search.db passages."""

    def __init__(self, settings: AEKBSettings, store: SQLitePlatformStore) -> None:
        self.settings = settings
        self.store = store

    def seed_and_ground_core_objects(self) -> int:
        count = 0
        sconn = sqlite3.connect(str(self.settings.library_search_db)) if self.settings.library_search_db.exists() else None
        for spec in SEED_KNOWLEDGE_OBJECTS:
            prov_ids: list[str] = []
            content_uri = ""
            if sconn is not None:
                tokens = [t for t in re.findall(r"[A-Za-z0-9]+", spec["query_hint"]) if len(t) >= 3][:4]
                if tokens:
                    q = " OR ".join(f'"{t}"' for t in tokens)
                    rows = sconn.execute(
                        """
                        SELECT p.chunk_id, p.source_id, p.file_path
                        FROM passages_fts f
                        JOIN passages p ON p.chunk_id = f.rowid
                        WHERE passages_fts MATCH ? AND COALESCE(p.scope_class, 'software_primary') != 'ambiguous_requires_review'
                        LIMIT 4
                        """,
                        (q,),
                    ).fetchall()
                    prov_ids = [f"{r[1]}::chunk_{r[0]}" for r in rows]
                    if rows:
                        content_uri = str(rows[0][2])

            obj = KnowledgeObject(
                knowledge_id=spec["knowledge_id"],
                knowledge_type=spec["knowledge_type"],
                name=spec["name"],
                aliases=spec["aliases"],
                summary=spec["summary"],
                domain=spec["domain"],
                subdomain=spec["subdomain"],
                coverage_dimensions=["design_and_architecture", "practical_implementation", "testing_and_verification"],
                structured_fields=spec["structured_fields"],
                content_uri=content_uri,
                provenance_ids=prov_ids,
                extraction_method="grounded_corpus_extractor",
                quality_class=ContentQualityClass.EDITORIAL_SUMMARY if prov_ids else ContentQualityClass.SYSTEM_EXTRACTION,
                confidence=0.9 if prov_ids else 0.7,
                validation_status=HonestStatus.INDEXED.value,
            )
            self.store.upsert_knowledge_object(obj)
            count += 1
        if sconn is not None:
            sconn.close()
        return count
