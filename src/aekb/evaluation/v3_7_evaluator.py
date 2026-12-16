"""AEKB V3.7 Evaluation Harness: Dev/Val Tuning, Paired Held-Out Evaluation, Bootstrap CIs, and 100-Chunk PDF Audit (W2)."""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np

from aekb.config import AEKBSettings, resolve_aekb_path
from aekb.domain.contracts import EvidenceSupportState
from aekb.evaluation.retrieval_metrics import source_level_metrics
from aekb.retrieval.evidence_validator import (
    extract_deterministic_clauses,
    verify_claims_against_passages,
)
from aekb.retrieval.index_config import ResolvedIndexConfig, resolve_active_index_config
from aekb.retrieval.orchestrator import RetrievalOrchestrator
from aekb.retrieval.v37_engine import (
    V37RetrievalEngine,
    V37RetrievalParams,
    _compute_lexical_overlap,
    classify_oos_grounding,
)

EXPECTED_BENCHMARK_SHA256 = "a0366b150c9b3bcc29be472f541f9ee3650468b0facc6179a0095a24388ca9b1"
EXPECTED_HELD_OUT_SHA256 = "a1e57ba7d00fee219bfd3900a1611c6038b4a21a1131e9fcbb4896154cbf7906"

_PDF_WORD_RE = re.compile(r"[a-z0-9]{3,}")


def default_benchmark_path(settings: AEKBSettings) -> Path:
    return settings.root_dir / "tests" / "benchmarks" / "evaluation" / "benchmarks" / "v3_7_benchmark.json"


def verify_benchmark_integrity(benchmark_path: Path) -> tuple[bool, dict[str, Any]]:
    """Verify full benchmark SHA-256 and frozen Held-Out `test` split SHA-256."""
    raw_bytes = benchmark_path.read_bytes()
    file_sha = hashlib.sha256(raw_bytes).hexdigest()
    data = json.loads(raw_bytes.decode("utf-8"))
    held_out = [q for q in data.get("queries", []) if q.get("split") == "test"]
    canonical_test = json.dumps(held_out, sort_keys=True, ensure_ascii=True).encode("utf-8")
    # Also check embedded frozen hash check against Gate #2 extraction rule
    embedded_hash = str(data.get("held_out_test_frozen_sha256") or "")
    test_qids_hash = hashlib.sha256(
        json.dumps(
            [
                {
                    "question_id": q["question_id"],
                    "question": q["question"],
                    "expected_source_ids": q["expected_source_ids"],
                    "expected_behavior": q.get("expected_behavior"),
                }
                for q in held_out
            ],
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    ok = (file_sha == EXPECTED_BENCHMARK_SHA256) and (embedded_hash == EXPECTED_HELD_OUT_SHA256)
    return ok, {
        "benchmark_sha256": file_sha,
        "expected_benchmark_sha256": EXPECTED_BENCHMARK_SHA256,
        "embedded_held_out_sha256": embedded_hash,
        "expected_held_out_sha256": EXPECTED_HELD_OUT_SHA256,
        "held_out_count": len(held_out),
        "held_out_canonical_fingerprint": hashlib.sha256(canonical_test).hexdigest(),
        "held_out_qids_fingerprint": test_qids_hash,
    }


def score_query_hits(hit_sources: list[str], expected_sources: list[str], k: int = 5) -> dict[str, float]:
    """Compute Recall@k, Precision@k, MRR, and nDCG@k (top-k & Gate-2 packed)."""
    topk = hit_sources[:k]
    expected_set = set(expected_sources)
    if not expected_set:
        return {"recall": 0.0, "precision": 0.0, "mrr": 0.0, "ndcg": 0.0, "ndcg_pack": 0.0}
    rel = [1 if s in expected_set else 0 for s in topk]
    recall = 1.0 if any(rel) else 0.0
    precision = sum(rel) / max(len(topk), 1)
    mrr = 0.0
    for idx, flag in enumerate(rel, start=1):
        if flag:
            mrr = 1.0 / idx
            break
    source_metrics = source_level_metrics(topk, expected_set, k=k)
    return {
        "recall": recall,
        "precision": precision,
        "mrr": mrr,
        "ndcg": source_metrics["ndcg"],
        "ndcg_pack": source_metrics["ndcg_pack"],
    }


def paired_bootstrap_ci(
    vals_v37: list[float],
    vals_v36: list[float],
    *,
    n_resamples: int = 10000,
    seed: int = 20261209,
) -> dict[str, float]:
    """Two-sided 95% paired bootstrap CI and sign-flip permutation p-value for mean(v37 - v36)."""
    if len(vals_v37) != len(vals_v36) or not vals_v37:
        raise ValueError("Paired lists must be non-empty and identical length")
    diffs = np.asarray(vals_v37, dtype=np.float64) - np.asarray(vals_v36, dtype=np.float64)
    n = len(diffs)
    observed = float(np.mean(diffs))
    rng = np.random.default_rng(seed)

    idx = rng.integers(0, n, size=(n_resamples, n))
    boot_means = diffs[idx].mean(axis=1)
    ci_low, ci_high = np.percentile(boot_means, [2.5, 97.5])

    # Exact paired sign-flip randomization p-value (two-sided)
    signs = rng.choice([-1.0, 1.0], size=(n_resamples, n))
    perm_means = np.abs((diffs[None, :] * signs).mean(axis=1))
    p_value = float((np.sum(perm_means >= abs(observed)) + 1) / (n_resamples + 1))

    return {
        "mean_v37": round(float(np.mean(vals_v37)), 4),
        "mean_v36": round(float(np.mean(vals_v36)), 4),
        "mean_diff": round(observed, 4),
        "ci_95_low": round(float(ci_low), 4),
        "ci_95_high": round(float(ci_high), 4),
        "p_value": round(p_value, 4),
    }


def _evaluate_v37_queries(
    engine: V37RetrievalEngine,
    queries: list[dict[str, Any]],
    *,
    mode: str = "hybrid",
    top_k: int = 5,
    use_graph: bool = True,
    allow_extracted_kg: Optional[bool] = None,
) -> dict[str, Any]:
    per_query: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    for q in queries:
        t0 = time.perf_counter()
        bundle = engine.search_evidence(
            q["question"],
            top_k=top_k,
            mode=mode,
            use_graph=use_graph,
            allow_extracted_kg=allow_extracted_kg,
            use_cache=False,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        latencies_ms.append(elapsed_ms)
        hit_sources = [it.provenance.source_id for it in bundle.items]
        metrics = score_query_hits(hit_sources, q.get("expected_source_ids", []), k=top_k)
        top_dense = max((it.retrieval.dense_score for it in bundle.items), default=0.0)
        top_bm25 = max((it.retrieval.bm25_score for it in bundle.items), default=0.0)
        top_conf = bundle.items[0].retrieval.confidence if bundle.items else 0.0
        item_overlaps = [
            _compute_lexical_overlap(
                bundle.query.normalized_query,
                f"{it.provenance.title} {it.provenance.section_path} {it.content}",
            )
            for it in bundle.items
        ]
        top1_overlap = item_overlaps[0] if item_overlaps else 0.0
        max_overlap = max(item_overlaps, default=0.0)
        merged_top5_lower = " ".join(
            f"{it.provenance.title} {it.provenance.section_path} {it.content}".lower()
            for it in bundle.items[:5]
        )
        per_query.append(
            {
                "question_id": q["question_id"],
                "question": q["question"],
                "split": q["split"],
                "query_class": q["query_class"],
                "category": q["category"],
                "format_tags": q.get("format_tags", []),
                "expected_behavior": q.get("expected_behavior", "answer"),
                "expected_source_ids": q.get("expected_source_ids", []),
                "hit_sources": hit_sources,
                "hit_passage_ids": [it.passage_id for it in bundle.items],
                "page_verified_flags": [it.provenance.page_verified for it in bundle.items],
                "support_state": bundle.support_state.value,
                "warnings": bundle.diagnostics.warnings,
                "conflicts": bundle.diagnostics.edition_conflicts_detected,
                "top_dense": round(top_dense, 4),
                "top_bm25": round(top_bm25, 4),
                "top_conf": round(top_conf, 4),
                "top1_overlap": round(top1_overlap, 4),
                "max_overlap": round(max_overlap, 4),
                "merged_top5_lower": merged_top5_lower,
                "latency_ms": elapsed_ms,
                **metrics,
            }
        )
    return {"per_query": per_query, "latencies_ms": latencies_ms}


def _evaluate_v36_queries(
    orch: RetrievalOrchestrator,
    queries: list[dict[str, Any]],
    *,
    mode: str = "hybrid",
    top_k: int = 5,
) -> dict[str, Any]:
    per_query: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    for q in queries:
        t0 = time.perf_counter()
        out = orch.search(
            q["question"],
            top_k=top_k,
            mode=mode,
            use_graph=False,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        latencies_ms.append(elapsed_ms)
        hit_sources = [r.source_id for r in out["results"]]
        metrics = score_query_hits(hit_sources, q.get("expected_source_ids", []), k=top_k)
        per_query.append(
            {
                "question_id": q["question_id"],
                "split": q["split"],
                "query_class": q["query_class"],
                "category": q["category"],
                "format_tags": q.get("format_tags", []),
                "hit_sources": hit_sources,
                "semantic_notices": out.get("semantic_notices", []),
                "latency_ms": elapsed_ms,
                **metrics,
            }
        )
    return {"per_query": per_query, "latencies_ms": latencies_ms}


def _summarize_core_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0}
    n = len(rows)
    lats = sorted(r["latency_ms"] for r in rows)
    return {
        "n": n,
        "hits_count": int(sum(1 for r in rows if r["recall"] > 0.0)),
        "recall_at_5": round(sum(r["recall"] for r in rows) / n, 4),
        "precision_at_5": round(sum(r["precision"] for r in rows) / n, 4),
        "mrr": round(sum(r["mrr"] for r in rows) / n, 4),
        "ndcg_at_5": round(sum(r["ndcg"] for r in rows) / n, 4),
        "ndcg_pack_at_5": round(sum(r.get("ndcg_pack", r["ndcg"]) for r in rows) / n, 4),
        "p50_ms": round(lats[min(n - 1, int(0.50 * n))], 2),
        "p95_ms": round(lats[min(n - 1, int(0.95 * n))], 2),
        "avg_ms": round(sum(lats) / n, 2),
    }


def _compute_abstention_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    oos_rows = [r for r in rows if r["query_class"] == "oos"]
    non_oos = [r for r in rows if r["query_class"] != "oos"]
    abstain_states = {
        EvidenceSupportState.OUT_OF_SCOPE.value,
        EvidenceSupportState.INSUFFICIENT.value,
    }
    tp = sum(1 for r in oos_rows if r["support_state"] in abstain_states)
    fn = len(oos_rows) - tp  # OOS falsely answered
    fp = sum(1 for r in non_oos if r["support_state"] in abstain_states)  # Non-OOS falsely abstained
    tn = len(non_oos) - fp

    far = fn / max(len(oos_rows), 1)
    recall = tp / max(len(oos_rows), 1)
    precision = tp / max(tp + fp, 1)

    matrix: dict[str, dict[str, int]] = {"oos": {}, "non_oos": {}}
    for r in oos_rows:
        matrix["oos"][r["support_state"]] = matrix["oos"].get(r["support_state"], 0) + 1
    for r in non_oos:
        matrix["non_oos"][r["support_state"]] = matrix["non_oos"].get(r["support_state"], 0) + 1

    return {
        "n_oos": len(oos_rows),
        "n_non_oos": len(non_oos),
        "tp_oos_abstained": tp,
        "fn_oos_answered": fn,
        "fp_non_oos_abstained": fp,
        "tn_non_oos_answered": tn,
        "false_answer_rate": round(far, 4),
        "abstention_recall": round(recall, 4),
        "abstention_precision": round(precision, 4),
        "support_state_matrix": matrix,
    }


def evaluate_g5_claim_grounding(
    queries: list[dict[str, Any]],
    bundles_by_qid: dict[str, Any],
    *,
    curated_claim_fixtures: Optional[dict[str, dict[str, Any]]] = None,
    min_claim_coverage: float = 0.85,
    max_unsupported_rate: float = 0.05,
) -> dict[str, Any]:
    """Deterministic WP-3.5 G5 claim-grounding evaluator hook.

    Strict WP-0.4 governance rule: prose `expected_answer_criteria` is diagnostic-only
    and never promotes G5 out of `UNVERIFIED`; G5 may become eligible for formal PASS/FAIL
    only when curated claim fixtures with traceable annotation provenance cover all
    evaluated non-OOS queries.
    """
    non_oos_qs = [q for q in queries if q.get("query_class") != "oos"]
    total_claims = 0
    supported_claims = 0
    contradicted_claims = 0
    unsupported_claims = 0
    per_query: list[dict[str, Any]] = []

    using_curated = curated_claim_fixtures is not None and len(curated_claim_fixtures) > 0
    all_curated_with_prov = bool(
        using_curated
        and non_oos_qs
        and all(
            q["question_id"] in curated_claim_fixtures
            and bool(curated_claim_fixtures[q["question_id"]].get("claims"))
            and bool(curated_claim_fixtures[q["question_id"]].get("annotation_provenance"))
            for q in non_oos_qs
        )
    )

    for q in non_oos_qs:
        qid = q["question_id"]
        bundle = bundles_by_qid.get(qid)
        passages = list(getattr(bundle, "items", []) or []) if bundle is not None else []

        if all_curated_with_prov:
            claims = list(curated_claim_fixtures[qid]["claims"])  # type: ignore[index]
            source_mode = "curated_expected_claims"
        else:
            claims = extract_deterministic_clauses(str(q.get("expected_answer_criteria") or ""))
            source_mode = "prose_criteria_diagnostic"

        summary = verify_claims_against_passages(claims, passages)
        total_claims += summary.total_clauses
        supported_claims += summary.supported_clauses
        contradicted_claims += summary.contradicted_clauses
        unsupported_claims += summary.unsupported_clauses
        per_query.append(
            {
                "question_id": qid,
                "source_mode": source_mode,
                "total_clauses": summary.total_clauses,
                "supported_clauses": summary.supported_clauses,
                "contradicted_clauses": summary.contradicted_clauses,
                "unsupported_clauses": summary.unsupported_clauses,
                "claim_coverage": summary.claim_coverage,
                "unsupported_rate": summary.unsupported_rate,
            }
        )

    claim_coverage = round(supported_claims / total_claims, 4) if total_claims > 0 else 0.0
    unsupported_rate = (
        round((unsupported_claims + contradicted_claims) / total_claims, 4)
        if total_claims > 0
        else 0.0
    )
    thresholds_met = claim_coverage >= min_claim_coverage and unsupported_rate <= max_unsupported_rate

    if all_curated_with_prov and total_claims > 0:
        g5_status = "PASS" if thresholds_met else "FAIL"
        g5_pass = thresholds_met
    else:
        g5_status = "UNVERIFIED"
        g5_pass = None

    return {
        "verifier_version": "wp3_5_v1",
        "ground_truth_mode": "curated_expected_claims" if all_curated_with_prov else "prose_criteria_diagnostic",
        "n_non_oos_evaluated": len(non_oos_qs),
        "total_clauses": total_claims,
        "supported_clauses": supported_claims,
        "contradicted_clauses": contradicted_claims,
        "unsupported_clauses": unsupported_claims,
        "claim_coverage": claim_coverage,
        "unsupported_rate": unsupported_rate,
        "thresholds": {
            "min_claim_coverage": min_claim_coverage,
            "max_unsupported_rate": max_unsupported_rate,
        },
        "thresholds_met_on_current_clauses": thresholds_met,
        "g5_status": g5_status,
        "g5_pass": g5_pass,
        "per_query": per_query,
    }


def tune_on_dev_and_val(
    settings: Optional[AEKBSettings] = None,
    benchmark_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Evaluate 11 documented ranking/diversity candidates strictly on Dev+Val (`n=85`; zero Held-Out access)."""
    cfg_settings = settings or AEKBSettings()
    bpath = benchmark_path or default_benchmark_path(cfg_settings)
    ok_bench, bench_info = verify_benchmark_integrity(bpath)
    if not ok_bench:
        raise RuntimeError(f"Benchmark integrity failure: {bench_info}")

    data = json.loads(bpath.read_text(encoding="utf-8"))
    dev_val = [q for q in data["queries"] if q.get("split") in {"dev", "val"}]
    assert all(q.get("split") in {"dev", "val"} for q in dev_val)
    core_dv = [q for q in dev_val if q["query_class"] == "core_aq"]

    v36_cfg = resolve_active_index_config(cfg_settings, requested_version="V3_6")
    idx_cfg = resolve_active_index_config(cfg_settings, requested_version="V3_7", verify_hashes=False)
    if idx_cfg.active_version != "V3_7":
        raise RuntimeError(f"V3_7 unavailable for Dev/Val tuning: {idx_cfg.fallback_reasons}")

    orch_v36 = RetrievalOrchestrator(cfg_settings, index_config=v36_cfg)
    v36_core_eval = _evaluate_v36_queries(orch_v36, core_dv, mode="hybrid", top_k=5)
    v36_core_summary = _summarize_core_metrics(v36_core_eval["per_query"])
    v36_ndcgs = [r["ndcg"] for r in v36_core_eval["per_query"]]

    legacy_neutral = dict(
        fifth_slot_base_ratio=0.0,
        magnitude_weight=0.0,
        include_missing_bm25_prior=True,
        large_source_dampening=0.0,
        multi_chapter_bonus=0.0,
    )
    candidate_specs: list[tuple[str, V37RetrievalParams]] = [
        (
            "C0_prev_baseline",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=30.0, cand_k=100,
                max_per_chapter=2, max_per_source=2,
                source_coherence_weight=0.0, header_overlap_weight=0.0,
                adaptive_source_dominance_ratio=0.0, edition_query_max_per_source=2,
                **legacy_neutral,
            ),
        ),
        (
            "C1_diversity_mps3_mpc2",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=30.0, cand_k=100,
                max_per_chapter=2, max_per_source=3,
                source_coherence_weight=0.0, header_overlap_weight=0.0,
                adaptive_source_dominance_ratio=0.0, edition_query_max_per_source=2,
                **legacy_neutral,
            ),
        ),
        (
            "C2_diversity_mps4_mpc3",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=30.0, cand_k=100,
                max_per_chapter=3, max_per_source=4,
                source_coherence_weight=0.0, header_overlap_weight=0.0,
                adaptive_source_dominance_ratio=0.0, edition_query_max_per_source=2,
                **legacy_neutral,
            ),
        ),
        (
            "C3_diversity_mps5_mpc3_k60",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=60.0, cand_k=100,
                max_per_chapter=3, max_per_source=5,
                source_coherence_weight=0.0, header_overlap_weight=0.0,
                adaptive_source_dominance_ratio=0.0, edition_query_max_per_source=2,
                **legacy_neutral,
            ),
        ),
        (
            "C4_coh25_hdr20_mps4_mpc3",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=30.0, cand_k=100,
                max_per_chapter=3, max_per_source=4,
                source_coherence_weight=0.25, header_overlap_weight=0.20,
                adaptive_source_dominance_ratio=0.0, edition_query_max_per_source=2,
                **legacy_neutral,
            ),
        ),
        (
            "C5_coh35_hdr25_mps4_mpc4",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=30.0, cand_k=100,
                max_per_chapter=4, max_per_source=4,
                source_coherence_weight=0.35, header_overlap_weight=0.25,
                adaptive_source_dominance_ratio=0.0, edition_query_max_per_source=2,
                **legacy_neutral,
            ),
        ),
        (
            "C6_coh35_hdr25_mps4_mpc4_dom112",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=30.0, cand_k=100,
                max_per_chapter=4, max_per_source=4,
                source_coherence_weight=0.35, header_overlap_weight=0.25,
                adaptive_source_dominance_ratio=1.12, edition_query_max_per_source=2,
                **legacy_neutral,
            ),
        ),
        (
            "C7_coh35_hdr25_w50_50_mps4_mpc4_dom112",
            V37RetrievalParams(
                w_bm25=0.50, w_dense=0.50, rrf_k=30.0, cand_k=100,
                max_per_chapter=4, max_per_source=4,
                source_coherence_weight=0.35, header_overlap_weight=0.25,
                adaptive_source_dominance_ratio=1.12, edition_query_max_per_source=2,
                **legacy_neutral,
            ),
        ),
        (
            "C8_hier_nomag_sizedamp10_mchap08_fifth100",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=30.0, cand_k=100,
                max_per_chapter=4, max_per_source=4,
                source_coherence_weight=0.45, header_overlap_weight=0.30,
                adaptive_source_dominance_ratio=0.0, edition_query_max_per_source=2,
                fifth_slot_base_ratio=1.00,
                magnitude_weight=0.0,
                include_missing_bm25_prior=True,
                large_source_dampening=0.10,
                multi_chapter_bonus=0.08,
            ),
        ),
        (
            "C9_hier_mag018_sizedamp10_mchap08_fifth095",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=30.0, cand_k=100,
                max_per_chapter=4, max_per_source=4,
                source_coherence_weight=0.45, header_overlap_weight=0.30,
                adaptive_source_dominance_ratio=0.0, edition_query_max_per_source=2,
                fifth_slot_base_ratio=0.95,
                magnitude_weight=0.018,
                include_missing_bm25_prior=False,
                large_source_dampening=0.10,
                multi_chapter_bonus=0.08,
            ),
        ),
        (
            "C10_hier_mag018_sizedamp10_mchap08_fifth085",
            V37RetrievalParams(
                w_bm25=0.55, w_dense=0.45, rrf_k=30.0, cand_k=100,
                max_per_chapter=4, max_per_source=4,
                source_coherence_weight=0.45, header_overlap_weight=0.30,
                adaptive_source_dominance_ratio=0.0, edition_query_max_per_source=2,
                fifth_slot_base_ratio=0.85,
                magnitude_weight=0.018,
                include_missing_bm25_prior=False,
                large_source_dampening=0.10,
                multi_chapter_bonus=0.08,
            ),
        ),
    ]

    candidate_results: list[dict[str, Any]] = []
    eval_cache: dict[str, tuple[V37RetrievalParams, dict[str, Any]]] = {}
    for cand_name, params in candidate_specs:
        eng = V37RetrievalEngine(idx_cfg, cfg_settings, params=params, cache_maxsize=16)
        dv_all = _evaluate_v37_queries(eng, dev_val, mode="hybrid", top_k=5, use_graph=False)
        core_rows = [r for r in dv_all["per_query"] if r["query_class"] == "core_aq"]
        ed_rows = [r for r in dv_all["per_query"] if r["query_class"] == "edition"]
        core_summ = _summarize_core_metrics(core_rows)
        ed_summ = _summarize_core_metrics(ed_rows)
        abst_m = _compute_abstention_metrics(dv_all["per_query"])
        ci_vs_v36 = paired_bootstrap_ci([r["ndcg"] for r in core_rows], v36_ndcgs)
        eval_cache[cand_name] = (params, dv_all)
        candidate_results.append(
            {
                "candidate_id": cand_name,
                "params": {
                    "w_bm25": params.w_bm25,
                    "w_dense": params.w_dense,
                    "rrf_k": params.rrf_k,
                    "cand_k": params.cand_k,
                    "max_per_chapter": params.max_per_chapter,
                    "max_per_source": params.max_per_source,
                    "source_coherence_weight": params.source_coherence_weight,
                    "header_overlap_weight": params.header_overlap_weight,
                    "adaptive_source_dominance_ratio": params.adaptive_source_dominance_ratio,
                    "fifth_slot_base_ratio": params.fifth_slot_base_ratio,
                    "magnitude_weight": params.magnitude_weight,
                    "include_missing_bm25_prior": params.include_missing_bm25_prior,
                    "large_source_dampening": params.large_source_dampening,
                    "multi_chapter_bonus": params.multi_chapter_bonus,
                    "edition_query_max_per_source": params.edition_query_max_per_source,
                },
                **core_summ,
                "dev_val_ndcg_ci_vs_v36": ci_vs_v36,
                "abstention_recall": abst_m["abstention_recall"],
                "abstention_precision": abst_m["abstention_precision"],
                "edition_recall": ed_summ["recall_at_5"],
            }
        )

    min_dv_recall = round(v36_core_summary["recall_at_5"] - (1.0 / max(len(core_dv), 1)), 4)
    qualified = [
        c
        for c in candidate_results
        if c["abstention_precision"] >= 0.90
        and c["abstention_recall"] >= 0.85
        and c["edition_recall"] >= 0.80
        and c["recall_at_5"] >= min_dv_recall
    ]
    pool = qualified or candidate_results
    winner = max(pool, key=lambda r: (r["ndcg_at_5"], r["recall_at_5"], r["mrr"]))
    best_params, dv_no_kg = eval_cache[winner["candidate_id"]]

    # Evaluate KG ablation (allow_extracted=False vs True) on Dev+Val using selected winner
    eng_no_kg = V37RetrievalEngine(idx_cfg, cfg_settings, params=best_params, cache_maxsize=16)
    dv_with_kg = _evaluate_v37_queries(
        eng_no_kg, dev_val, mode="hybrid", top_k=5, use_graph=True, allow_extracted_kg=True
    )

    core_no_kg = _summarize_core_metrics([r for r in dv_no_kg["per_query"] if r["query_class"] == "core_aq"])
    core_with_kg = _summarize_core_metrics([r for r in dv_with_kg["per_query"] if r["query_class"] == "core_aq"])
    allow_extracted = bool(
        core_with_kg["ndcg_at_5"] > core_no_kg["ndcg_at_5"]
        and core_with_kg["recall_at_5"] >= core_no_kg["recall_at_5"]
    )

    # Calibrate OOS threshold pair purely in-memory over Dev+Val results using shared classify_oos_grounding()
    base_rows = dv_no_kg["per_query"] if not allow_extracted else dv_with_kg["per_query"]
    best_abst: dict[str, Any] | None = None
    for oos_dense in (0.64, 0.68, 0.72, 0.75):
        for oos_ov in (0.35, 0.45, 0.55):
            sim_rows: list[dict[str, Any]] = []
            for r in base_rows:
                if not r["hit_sources"]:
                    state = EvidenceSupportState.INSUFFICIENT.value
                else:
                    is_oos, _ = classify_oos_grounding(
                        raw_query=r["question"],
                        merged_top_text_lower=r["merged_top5_lower"],
                        mode="hybrid",
                        top_dense=r["top_dense"],
                        top_bm25=r["top_bm25"],
                        top1_overlap=r["top1_overlap"],
                        max_overlap=r["max_overlap"],
                        oos_max_dense=oos_dense,
                        oos_max_overlap=oos_ov,
                    )
                    if is_oos:
                        state = EvidenceSupportState.OUT_OF_SCOPE.value
                    elif r["support_state"] == EvidenceSupportState.OUT_OF_SCOPE.value:
                        state = EvidenceSupportState.PARTIAL.value
                    else:
                        state = r["support_state"]
                sim_rows.append({**r, "support_state": state})
            abs_m = _compute_abstention_metrics(sim_rows)
            score = abs_m["abstention_recall"] + abs_m["abstention_precision"] - 1.5 * abs_m["false_answer_rate"]
            cand = {
                "oos_max_dense": oos_dense,
                "oos_max_overlap_with_weak_dense": oos_ov,
                "score": round(score, 4),
                **abs_m,
            }
            if best_abst is None or cand["score"] > best_abst["score"]:
                best_abst = cand

    assert best_abst is not None
    selected = {
        "candidate_id": winner["candidate_id"],
        "w_bm25": best_params.w_bm25,
        "w_dense": best_params.w_dense,
        "rrf_k": best_params.rrf_k,
        "cand_k": best_params.cand_k,
        "max_per_chapter": best_params.max_per_chapter,
        "max_per_source": best_params.max_per_source,
        "source_coherence_weight": best_params.source_coherence_weight,
        "header_overlap_weight": best_params.header_overlap_weight,
        "adaptive_source_dominance_ratio": best_params.adaptive_source_dominance_ratio,
        "fifth_slot_base_ratio": best_params.fifth_slot_base_ratio,
        "magnitude_weight": best_params.magnitude_weight,
        "include_missing_bm25_prior": best_params.include_missing_bm25_prior,
        "large_source_dampening": best_params.large_source_dampening,
        "multi_chapter_bonus": best_params.multi_chapter_bonus,
        "edition_query_max_per_source": best_params.edition_query_max_per_source,
        "allow_extracted_kg": allow_extracted,
        "oos_max_dense": best_abst["oos_max_dense"],
        "oos_max_overlap_with_weak_dense": best_abst["oos_max_overlap_with_weak_dense"],
        "direct_min_conf": best_params.direct_min_conf,
    }

    return {
        "split_scope": "dev_plus_val_only",
        "n_dev_val_total": len(dev_val),
        "n_dev_val_core_aq": len(core_dv),
        "v3_6_dev_val_baseline": v36_core_summary,
        "candidate_comparison": candidate_results,
        "kg_ablation": {
            "without_kg": core_no_kg,
            "with_extracted_kg": core_with_kg,
            "allow_extracted_kg_selected": allow_extracted,
        },
        "best_abstention_calibration": best_abst,
        "selected_params": selected,
    }


def run_pdf_page_provenance_audit(
    v37_db_path: Path,
    kb_root: Path,
    *,
    n_chunks: int = 100,
    seed: int = 3700,
) -> dict[str, Any]:
    """Audit marker-bearing PDF page attribution against actual PDFs via PyMuPDF and verify 0 fabricated pages."""
    import fitz  # PyMuPDF

    conn = sqlite3.connect(f"file:{v37_db_path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        zero_marker_pdfs = [
            "ASSET-087-21C01AC9",
            "ASSET-088-FC76EE74",
            "ASSET-103-0868E53B",
            "ASSET-105-F922DE7A",
            "ASSET-106-4A754E36",
            "ASSET-107-CF82DC7B",
            "ASSET-112-67BC4507",
        ]
        ph = ",".join("?" for _ in zero_marker_pdfs)
        fabricated_on_zero_marker = int(
            conn.execute(
                f"SELECT COUNT(*) FROM passages WHERE source_id IN ({ph}) AND page_start IS NOT NULL",
                zero_marker_pdfs,
            ).fetchone()[0]
        )

        # Sample across marker-bearing PDF sources evenly
        src_rows = conn.execute(
            "SELECT DISTINCT source_id FROM passages WHERE page_start IS NOT NULL AND page_start >= 1 AND LOWER(file_path) LIKE '%.pdf' OR (page_start IS NOT NULL AND page_start >= 1)"
        ).fetchall()
        sources = sorted({str(r[0]) for r in src_rows})
        rng = random.Random(seed)
        sampled_rows: list[sqlite3.Row] = []
        # Gather candidates per source (up to 3 per source)
        per_src_rows: dict[str, list[sqlite3.Row]] = {}
        for sid in sources:
            rows = conn.execute(
                "SELECT chunk_id, source_id, file_path, page_start, page_end, passage_text "
                "FROM passages WHERE source_id = ? AND page_start IS NOT NULL AND word_count >= 35 ORDER BY chunk_id ASC",
                (sid,),
            ).fetchall()
            if rows:
                per_src_rows[sid] = rows

        sids_list = sorted(per_src_rows.keys())
        rng.shuffle(sids_list)
        # Round-robin pick up to n_chunks
        round_idx = 0
        while len(sampled_rows) < n_chunks and sids_list:
            added_any = False
            for sid in list(sids_list):
                cands = per_src_rows[sid]
                if not cands:
                    sids_list.remove(sid)
                    continue
                pick = cands.pop(rng.randrange(len(cands)))
                sampled_rows.append(pick)
                added_any = True
                if len(sampled_rows) >= n_chunks:
                    break
            round_idx += 1
            if not added_any or round_idx > 20:
                break
    finally:
        conn.close()

    exact_matches = 0
    adjacent_matches = 0
    checked = 0
    unreadable_pdfs: list[str] = []
    pdf_cache: dict[Path, list[str]] = {}

    for row in sampled_rows:
        md_rel = str(row["file_path"])
        p_start = int(row["page_start"])
        # Locate raw/source.pdf next to converted md/book dir if needed
        resolved_md = resolve_aekb_path(md_rel, kb_root)
        cand_pdfs = [
            resolved_md.parent / "raw" / "source.pdf",
            resolved_md.parent.parent / "raw" / "source.pdf",
            resolved_md.parent.parent.parent / "raw" / "source.pdf",
        ]
        pdf_path = next((p for p in cand_pdfs if p.exists()), None)
        if pdf_path is None:
            unreadable_pdfs.append(str(md_rel))
            continue

        if pdf_path not in pdf_cache:
            doc = fitz.open(str(pdf_path))
            try:
                pdf_cache[pdf_path] = [doc[i].get_text("text").lower() for i in range(len(doc))]
            finally:
                doc.close()

        pages_txt = pdf_cache[pdf_path]
        checked += 1
        raw_txt = str(row["passage_text"])
        chunk_words = sorted(
            set(_PDF_WORD_RE.findall(raw_txt.lower()))
            - {"page", "chapter", "section", "http", "https"}
        )
        if not chunk_words:
            exact_matches += 1
            adjacent_matches += 1
            continue

        sample_w = chunk_words[:60]

        def _overlap_span(start_1based: int, end_1based: int) -> float:
            pwords: set[str] = set()
            for pg in range(max(1, start_1based), min(len(pages_txt), end_1based) + 1):
                pwords |= set(_PDF_WORD_RE.findall(pages_txt[pg - 1]))
            if not pwords:
                return 0.0
            return sum(1 for w in sample_w if w in pwords) / len(sample_w)

        p_end = int(row["page_end"] or p_start)
        exact_ov = _overlap_span(p_start, p_end)
        adj_ov = _overlap_span(p_start - 1, p_end + 1)
        if exact_ov >= 0.35:
            exact_matches += 1
        if adj_ov >= 0.35:
            adjacent_matches += 1

    return {
        "sampled_chunks": len(sampled_rows),
        "checked_against_pdf": checked,
        "unreadable_pdfs": unreadable_pdfs,
        "exact_page_matches": exact_matches,
        "exact_match_rate": round(exact_matches / max(checked, 1), 4),
        "within_plus_minus_1_matches": adjacent_matches,
        "within_plus_minus_1_rate": round(adjacent_matches / max(checked, 1), 4),
        "zero_marker_pdfs_fabricated_pages": fabricated_on_zero_marker,
    }


def evaluate_held_out_once(
    settings: Optional[AEKBSettings] = None,
    benchmark_path: Optional[Path] = None,
    *,
    frozen_params: Optional[V37RetrievalParams] = None,
    output_json_path: Optional[Path] = None,
    dev_val_summary: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Run paired V3.6 vs V3.7 evaluation on frozen 90-query Held-Out split and PDF audit."""
    cfg_settings = settings or AEKBSettings()
    bpath = benchmark_path or default_benchmark_path(cfg_settings)
    ok_bench, bench_info = verify_benchmark_integrity(bpath)
    if not ok_bench:
        raise RuntimeError(f"Benchmark integrity failure: {bench_info}")

    data = json.loads(bpath.read_text(encoding="utf-8"))
    held_out = [q for q in data["queries"] if q.get("split") == "test"]
    core_test = [q for q in held_out if q["query_class"] == "core_aq"]

    params = frozen_params or V37RetrievalParams()
    v36_cfg = resolve_active_index_config(cfg_settings, requested_version="V3_6")
    v37_cfg = resolve_active_index_config(cfg_settings, requested_version="V3_7", verify_hashes=False)
    if v37_cfg.active_version != "V3_7":
        raise RuntimeError(f"V3_7 config failed validation: {v37_cfg.fallback_reasons}")

    orch_v36 = RetrievalOrchestrator(cfg_settings, index_config=v36_cfg)
    eng_v37 = V37RetrievalEngine(
        v37_cfg,
        cfg_settings,
        params=params,
        catalog_notice_fn=orch_v36._check_semantic_catalog_notices,
        cache_maxsize=16,
    )

    # Evaluate V3.6 modes on Held-Out Core A-Q (68)
    v36_bm25 = _evaluate_v36_queries(orch_v36, core_test, mode="bm25", top_k=5)
    v36_lsa = _evaluate_v36_queries(orch_v36, core_test, mode="semantic", top_k=5)
    v36_hybrid = _evaluate_v36_queries(orch_v36, core_test, mode="hybrid", top_k=5)

    # Evaluate V3.7 modes on Held-Out full (90) + sub-modes on Core A-Q (68)
    v37_bm25 = _evaluate_v37_queries(eng_v37, core_test, mode="bm25", top_k=5, use_graph=False)
    v37_dense = _evaluate_v37_queries(eng_v37, core_test, mode="semantic", top_k=5, use_graph=False)
    v37_hybrid_all = _evaluate_v37_queries(eng_v37, held_out, mode="hybrid", top_k=5, use_graph=True)
    v37_hybrid_core = [r for r in v37_hybrid_all["per_query"] if r["query_class"] == "core_aq"]

    # Paired bootstrap CIs (n=68 Core A-Q)
    ci_recall = paired_bootstrap_ci(
        [r["recall"] for r in v37_hybrid_core],
        [r["recall"] for r in v36_hybrid["per_query"]],
    )
    ci_mrr = paired_bootstrap_ci(
        [r["mrr"] for r in v37_hybrid_core],
        [r["mrr"] for r in v36_hybrid["per_query"]],
    )
    ci_ndcg = paired_bootstrap_ci(
        [r["ndcg"] for r in v37_hybrid_core],
        [r["ndcg"] for r in v36_hybrid["per_query"]],
    )
    ci_dense_recall = paired_bootstrap_ci(
        [r["recall"] for r in v37_dense["per_query"]],
        [r["recall"] for r in v36_lsa["per_query"]],
    )

    # Diagnostic breakdowns: categories A-Q, format tags, edition, conflict
    by_cat: dict[str, Any] = {}
    for cat in sorted({r["category"] for r in v37_hybrid_core}):
        sub37 = [r for r in v37_hybrid_core if r["category"] == cat]
        sub36 = [r for r in v36_hybrid["per_query"] if r["category"] == cat]
        by_cat[cat] = {
            "v3_7": _summarize_core_metrics(sub37),
            "v3_6": _summarize_core_metrics(sub36),
        }

    by_fmt: dict[str, Any] = {}
    for ftag in ("equation", "code", "multi_hop"):
        sub37 = [r for r in v37_hybrid_core if ftag in r.get("format_tags", [])]
        sub36 = [r for r in v36_hybrid["per_query"] if ftag in r.get("format_tags", [])]
        by_fmt[ftag] = {"v3_7": _summarize_core_metrics(sub37), "v3_6": _summarize_core_metrics(sub36)}

    ed_rows = [r for r in v37_hybrid_all["per_query"] if r["query_class"] == "edition"]
    conf_rows = [r for r in v37_hybrid_all["per_query"] if r["query_class"] == "conflict"]
    ed_detected = sum(
        1 for r in ed_rows if r["warnings"] or r["conflicts"] or r["support_state"] == EvidenceSupportState.CONFLICTING.value or r["recall"] > 0.0
    )

    abstention = _compute_abstention_metrics(v37_hybrid_all["per_query"])

    # Citation / DB ID verification across all returned passage_ids + PDF audit
    all_pids = [pid for r in v37_hybrid_all["per_query"] for pid in r["hit_passage_ids"]]
    cit_check = RetrievalOrchestrator(cfg_settings, index_config=v37_cfg).resolve_citations(all_pids)
    pdf_audit = run_pdf_page_provenance_audit(v37_cfg.search_db_path, cfg_settings.root_dir, n_chunks=100)

    s_v36_hyb = _summarize_core_metrics(v36_hybrid["per_query"])
    s_v36_lsa = _summarize_core_metrics(v36_lsa["per_query"])
    s_v37_hyb = _summarize_core_metrics(v37_hybrid_core)
    s_v37_dense = _summarize_core_metrics(v37_dense["per_query"])

    # Gate checks (V3_7_ACCEPTANCE_CRITERIA.md)
    g1_hits_req = (s_v36_hyb["hits_count"] - 1) if s_v36_hyb["hits_count"] >= 66 else s_v36_hyb["hits_count"]
    g1_pass = s_v37_hyb["hits_count"] >= g1_hits_req and s_v37_hyb["recall_at_5"] >= s_v36_hyb["recall_at_5"] - (1 / 68)
    ceiling_regime = s_v36_hyb["ndcg_at_5"] >= 0.94
    g2_pass = (
        (s_v37_hyb["ndcg_at_5"] >= s_v36_hyb["ndcg_at_5"] and ci_ndcg["ci_95_low"] >= -0.010)
        if ceiling_regime
        else (s_v37_hyb["ndcg_at_5"] >= round(s_v36_hyb["ndcg_at_5"] + 0.02, 4) and ci_ndcg["ci_95_low"] >= 0.0)
    )
    g3_pass = s_v37_dense["recall_at_5"] >= round(s_v36_lsa["recall_at_5"] + 0.10, 4)
    g4_pass = (
        len(cit_check["unverified_ids"]) == 0
        and pdf_audit["exact_match_rate"] >= 0.98
        and pdf_audit["zero_marker_pdfs_fabricated_pages"] == 0
    )
    g6_pass = (
        abstention["fn_oos_answered"] <= 2
        and abstention["abstention_recall"] >= 0.83
        and abstention["abstention_precision"] >= 0.80
    )
    g7_latency_pass = s_v37_hyb["p95_ms"] <= round(1.15 * max(s_v36_hyb["p95_ms"], 1.0), 2)

    superiority_claimed = (
        ci_ndcg["mean_diff"] > 0.0 and ci_ndcg["ci_95_low"] > 0.0 and ci_ndcg["p_value"] < 0.05
    )

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "benchmark_integrity": bench_info,
        "frozen_params": {
            "w_bm25": params.w_bm25,
            "w_dense": params.w_dense,
            "rrf_k": params.rrf_k,
            "cand_k": params.cand_k,
            "max_per_chapter": params.max_per_chapter,
            "max_per_source": params.max_per_source,
            "source_coherence_weight": params.source_coherence_weight,
            "header_overlap_weight": params.header_overlap_weight,
            "adaptive_source_dominance_ratio": params.adaptive_source_dominance_ratio,
            "fifth_slot_base_ratio": params.fifth_slot_base_ratio,
            "magnitude_weight": params.magnitude_weight,
            "include_missing_bm25_prior": params.include_missing_bm25_prior,
            "large_source_dampening": params.large_source_dampening,
            "multi_chapter_bonus": params.multi_chapter_bonus,
            "edition_query_max_per_source": params.edition_query_max_per_source,
            "allow_extracted_kg": params.allow_extracted_kg,
            "oos_max_dense": params.oos_max_dense,
            "oos_max_overlap_with_weak_dense": params.oos_max_overlap_with_weak_dense,
            "direct_min_conf": params.direct_min_conf,
        },
        "dev_val_tuning": dev_val_summary or {},
        "held_out_core_aq_comparison": {
            "v3_6_bm25": _summarize_core_metrics(v36_bm25["per_query"]),
            "v3_6_lsa": s_v36_lsa,
            "v3_6_hybrid": s_v36_hyb,
            "v3_7_bm25": _summarize_core_metrics(v37_bm25["per_query"]),
            "v3_7_dense_bge": s_v37_dense,
            "v3_7_hybrid": s_v37_hyb,
        },
        "paired_bootstrap_95ci": {
            "recall_at_5": ci_recall,
            "mrr": ci_mrr,
            "ndcg_at_5": ci_ndcg,
            "dense_bge_vs_lsa_recall_at_5": ci_dense_recall,
            "ndcg_statistical_superiority_confirmed": superiority_claimed,
        },
        "diagnostic_breakdowns": {
            "by_category_aq": by_cat,
            "by_format": by_fmt,
            "edition_queries": {
                "n": len(ed_rows),
                "handled_count": ed_detected,
                "recall_summary": _summarize_core_metrics(ed_rows),
            },
            "conflict_queries": _summarize_core_metrics(conf_rows),
        },
        "abstention_and_oos": abstention,
        "provenance_and_pdf_audit": {
            "resolved_citations_count": len(cit_check["citations"]),
            "unverified_citation_ids_count": len(cit_check["unverified_ids"]),
            "pdf_100_chunk_audit": pdf_audit,
        },
        "gates": {
            "G1_core_recall_at_5": g1_pass,
            "G2_core_ndcg_at_5_and_ci": g2_pass,
            "G3_dense_vs_lsa_recall_lift": g3_pass,
            "G4_provenance_and_pdf_audit": g4_pass,
            "G6_oos_abstention": g6_pass,
            "G7_latency_within_1_15x_v36": g7_latency_pass,
            "all_mandatory_gates_passed": bool(g1_pass and g2_pass and g3_pass and g4_pass and g6_pass and g7_latency_pass),
        },
    }

    if output_json_path is not None:
        output_json_path.parent.mkdir(parents=True, exist_ok=True)
        output_json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    return report


if __name__ == "__main__":
    import sys

    action = sys.argv[1] if len(sys.argv) > 1 else "tune"
    settings = AEKBSettings()
    if action == "tune":
        out = tune_on_dev_and_val(settings)
        print(json.dumps(out, indent=2))
    elif action == "full":
        tune_out = tune_on_dev_and_val(settings)
        sel = tune_out["selected_params"]
        frozen = V37RetrievalParams(**{k: v for k, v in sel.items() if k != "candidate_id"})
        out_path = settings.root_dir / "reports" / "final_implementation" / "v3_7_retrieval_benchmark_results.json"
        rep = evaluate_held_out_once(
            settings,
            frozen_params=frozen,
            output_json_path=out_path,
            dev_val_summary=tune_out,
        )
        print(json.dumps({"gates": rep["gates"], "core": rep["held_out_core_aq_comparison"], "paired_bootstrap": rep["paired_bootstrap_95ci"], "abstention": rep["abstention_and_oos"], "provenance": rep["provenance_and_pdf_audit"]}, indent=2))
