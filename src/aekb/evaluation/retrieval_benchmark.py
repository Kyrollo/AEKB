"""Retrieval benchmark & regression gate with versioned index rollback tracking (Spec Section 13.1 & Scenario H)."""

from __future__ import annotations

import math
import time
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings
from aekb.domain.models import HonestStatus
from aekb.evaluation.retrieval_metrics import source_level_metrics
from aekb.retrieval.orchestrator import RetrievalOrchestrator

SOFTWARE_BENCHMARK_CASES: tuple[dict[str, Any], ...] = (
    {
        "query_id": "SW-ARCH-01",
        "domain": "Software Architecture",
        "query": "Hexagonal Modular Monolith Outbox Dependency Rule",
        "expected_sources": ["IMPL-06-SOFTWARE-ARCHITECTURE-HEXAGONAL", "BOOK-AOSA-500-LINES-OR-LESS"],
    },
    {
        "query_id": "SW-DB-01",
        "domain": "Database Engineering",
        "query": "PostgreSQL MVCC tuple visibility VACUUM transaction isolation",
        "expected_sources": ["BOOK-POSTGRESQL-17-OFFICIAL-DOCS", "IMPL-02-DATABASE-INDEXING-BTREE"],
    },
    {
        "query_id": "SW-SEC-01",
        "domain": "Cybersecurity",
        "query": "OWASP ASVS access control authorization verification",
        "expected_sources": ["BOOK-OWASP-ASVS-5E", "BOOK-CNCF-CLOUD-NATIVE-SECURITY", "IMPL-05-SECURE-AUTHENTICATION-OAUTH2-PKCE"],
    },
    {
        "query_id": "SW-TEST-01",
        "domain": "Software Testing",
        "query": "fuzzing mutation coverage automated software testing",
        "expected_sources": ["BOOK-ZELLER-FUZZING-BOOK", "IMPL-07-SOFTWARE-TESTING-VERIFICATION"],
    },
    {
        "query_id": "SW-SRE-01",
        "domain": "SRE and Observability",
        "query": "OpenTelemetry traces metrics logs context propagation",
        "expected_sources": ["BOOK-OPENTELEMETRY-SPECIFICATION", "IMPL-10-RELIABILITY-CIRCUIT-BREAKER-RATE-LIMITER"],
    },
    {
        "query_id": "SW-AI-01",
        "domain": "AI and RAG",
        "query": "scaled dot product attention transformer hybrid retrieval",
        "expected_sources": ["BOOK-ZHANG-DIVE-INTO-DEEP-LEARNING", "IMPL-03-TRANSFORMER-ATTENTION-PYTORCH", "IMPL-04-INFORMATION-RETRIEVAL-HYBRID-RAG"],
    },
    {
        "query_id": "SW-LANG-01",
        "domain": "Programming Languages",
        "query": "Rust ownership borrowing lifetime safety",
        "expected_sources": ["BOOK-KLABNIK-RUST-PROGRAMMING-LANGUAGE", "BOOK-RUST-EMBEDDED-BOOK"],
    },
    {
        "query_id": "SW-OS-01",
        "domain": "Operating Systems",
        "query": "xv6 virtual memory page table scheduler",
        "expected_sources": ["BOOK-COX-KAASHOEK-MORRIS-XV6-RISCV", "BOOK-DOWNEY-THINK-OS"],
    },
)


def evaluate_retrieval_suite(
    orchestrator: RetrievalOrchestrator,
    store: SQLitePlatformStore,
    cases: tuple[dict[str, Any], ...] = SOFTWARE_BENCHMARK_CASES,
    top_k: int = 5,
    mode: str = "hybrid",
    max_allowed_recall_drop: float = 0.05,
    override_regression: bool = False,
) -> dict[str, Any]:
    recall_scores: list[float] = []
    precision_scores: list[float] = []
    mrr_scores: list[float] = []
    ndcg_scores: list[float] = []
    latencies_ms: list[float] = []
    details: list[dict[str, Any]] = []
    evaluation_valid = True
    degraded_queries = 0
    observed_active_indices: set[str] = set()

    for case in cases:
        t0 = time.perf_counter()
        use_evidence_bundle = hasattr(orchestrator, "search_evidence")
        degraded = False
        fallback_used = False
        fallback_reason: Optional[str] = None
        support_state: Optional[str] = None
        active_index: Optional[str] = getattr(
            getattr(orchestrator, "index_config", None),
            "active_version",
            None,
        )
        if use_evidence_bundle:
            bundle = orchestrator.search_evidence(case["query"], top_k=top_k, mode=mode)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            hits = bundle.items
            hit_sources = [it.provenance.source_id for it in hits]
            passage_ids = [it.passage_id for it in hits]
            support_state = bundle.support_state.value
            if hits:
                active_index = hits[0].retrieval.index_version or active_index
            degraded = bool(bundle.diagnostics.degraded)
            fallback_used = bool(bundle.diagnostics.fallback_used)
            fallback_reason = bundle.diagnostics.fallback_reason
        else:
            out = orchestrator.search(case["query"], top_k=top_k, mode=mode)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            hits = out["results"]
            hit_sources = [r.source_id for r in hits]
            passage_ids = [getattr(r, "passage_id", None) for r in hits]
        latencies_ms.append(elapsed_ms)
        if degraded or fallback_used:
            degraded_queries += 1
        if active_index:
            observed_active_indices.add(str(active_index))

        expected = set(case["expected_sources"])
        passage_error = None
        if any(not passage_id for passage_id in passage_ids) or len(set(passage_ids)) != len(passage_ids):
            passage_error = "missing or duplicate passage_id in retrieval results"
            evaluation_valid = False
        rel = [1 if s in expected else 0 for s in hit_sources]

        recall = 1.0 if any(rel) else 0.0
        precision = sum(rel) / max(len(hits), 1)
        mrr = 0.0
        for idx, flag in enumerate(rel, start=1):
            if flag:
                mrr = 1.0 / idx
                break
        metric_error = passage_error
        ndcg: Optional[float] = None
        if metric_error is None:
            try:
                source_metrics = source_level_metrics(hit_sources, expected, k=top_k)
                ndcg = source_metrics["ndcg"]
                for metric_name, score in source_metrics.items():
                    if not math.isfinite(score) or not 0.0 <= score <= 1.0:
                        raise ValueError(f"{metric_name} outside [0, 1]: {score!r}")
            except (ArithmeticError, TypeError, ValueError) as exc:
                metric_error = f"invalid source-level nDCG: {exc}"
                evaluation_valid = False

        recall_scores.append(recall)
        precision_scores.append(precision)
        mrr_scores.append(mrr)
        if ndcg is not None:
            ndcg_scores.append(ndcg)
        details.append({
            "query_id": case["query_id"],
            "domain": case["domain"],
            "recall_at_k": recall,
            "precision_at_k": round(precision, 4),
            "mrr": round(mrr, 4),
            "ndcg": round(ndcg, 4) if ndcg is not None else None,
            "latency_ms": round(elapsed_ms, 2),
            "returned_sources": hit_sources,
            "passage_ids": passage_ids,
            "support_state": support_state,
            "active_index": active_index,
            "degraded": degraded,
            "fallback_used": fallback_used,
            "fallback_reason": fallback_reason,
            "metric_error": metric_error,
        })

    n = max(len(cases), 1)
    metrics = {
        "mode": mode,
        "top_k": top_k,
        "sample_size": len(cases),
        "recall_at_k": round(sum(recall_scores) / n, 4),
        "precision_at_k": round(sum(precision_scores) / n, 4),
        "mrr": round(sum(mrr_scores) / n, 4),
        "ndcg": round(sum(ndcg_scores) / n, 4) if evaluation_valid else None,
        "avg_latency_ms": round(sum(latencies_ms) / n, 2),
        "surface": "cli_benchmark",
        "active_indices": sorted(observed_active_indices),
        "degraded_queries": degraded_queries,
    }

    active = store.get_active_index_version()
    regression_detected = False
    regression_reason = ""
    if active and not override_regression:
        prev_recall = float(active["metrics"].get("recall_at_k", 0.0))
        if metrics["recall_at_k"] < (prev_recall - max_allowed_recall_drop):
            regression_detected = True
            regression_reason = (
                f"Candidate recall@{top_k} ({metrics['recall_at_k']}) regressed below active baseline "
                f"({prev_recall}) beyond allowed tolerance ({max_allowed_recall_drop})."
            )

    return {
        "status": HonestStatus.FAILED.value if regression_detected or not evaluation_valid else HonestStatus.PASSED.value,
        "evaluation_valid": evaluation_valid,
        "regression_detected": regression_detected,
        "regression_reason": regression_reason,
        "metrics": metrics,
        "baseline_active_version": active["index_version_id"] if active else None,
        "details": details,
    }
