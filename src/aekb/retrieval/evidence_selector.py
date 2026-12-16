"""Decoupled query-aware Evidence Selector with exclusion audit ledger (WP-3.3)."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

_WORD_RE = re.compile(r"[a-z0-9_]{2,}")


@dataclass(frozen=True)
class SelectableCandidate:
    """Candidate payload decoupled from retrieval scoring weights."""

    chunk_id: int
    passage_id: str
    source_id: str
    edition: str
    chapter_title: str
    cleaned_text: str
    selection_score: float
    pure_relevance_score: float
    ranking_reasons: tuple[str, ...] = ()
    row: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SelectionResult:
    """Selected candidates plus explicit inclusion/exclusion reasons and diagnostics."""

    selected: list[SelectableCandidate]
    inclusion_reasons: dict[int, list[str]]
    excluded: list[dict[str, Any]]
    deduplicated_count: int
    selection_trace: dict[str, Any]


def _jaccard_tokens(text: str) -> frozenset[str]:
    return frozenset(_WORD_RE.findall((text or "").lower()))


def select_evidence_candidates(
    candidates: list[SelectableCandidate],
    *,
    top_k: int,
    max_tokens: int,
    max_per_chapter: int,
    max_per_source: int,
    edition_query_max_per_source: int,
    is_comparison_or_edition: bool,
    source_id_filter: str | None = None,
    near_dup_jaccard_threshold: float = 0.90,
    sanitize_fn: Optional[Callable[[str], tuple[str, Any]]] = None,
) -> SelectionResult:
    """Select diverse, deduplicated evidence passages within caps & token budget."""
    eff_max_src = (
        min(max_per_source, edition_query_max_per_source)
        if is_comparison_or_edition
        else max_per_source
    )
    token_budget_words = int(max(1, int(max_tokens)) * 0.75)

    selected: list[SelectableCandidate] = []
    inclusion_reasons: dict[int, list[str]] = {}
    excluded: list[dict[str, Any]] = []
    seen_hashes: set[tuple[str, str, str]] = set()
    selected_token_sets: list[tuple[str, frozenset[str]]] = []
    chapter_counts: Counter[tuple[str, str]] = Counter()
    source_counts: Counter[str] = Counter()
    words_used = 0
    dedup_count = 0

    for cand in candidates:
        if len(selected) >= top_k:
            excluded.append(
                {
                    "passage_id": cand.passage_id,
                    "source_id": cand.source_id,
                    "excluded_reason": "top_k_limit_reached",
                }
            )
            continue

        # Fast-path cheap metadata cap checks before sanitization/hashing/Jaccard
        chap_key = (cand.source_id, cand.chapter_title)
        if chapter_counts[chap_key] >= max_per_chapter:
            excluded.append(
                {
                    "passage_id": cand.passage_id,
                    "source_id": cand.source_id,
                    "excluded_reason": "chapter_cap_reached",
                }
            )
            continue

        if not source_id_filter and source_counts[cand.source_id] >= eff_max_src:
            excluded.append(
                {
                    "passage_id": cand.passage_id,
                    "source_id": cand.source_id,
                    "excluded_reason": "source_cap_reached",
                }
            )
            continue

        cleaned = sanitize_fn(cand.cleaned_text)[0] if sanitize_fn is not None else cand.cleaned_text

        norm_hash = hashlib.sha256(
            " ".join(cleaned.lower().split()).encode("utf-8")
        ).hexdigest()
        dedup_key = (cand.source_id, cand.edition, norm_hash)
        if dedup_key in seen_hashes:
            dedup_count += 1
            excluded.append(
                {
                    "passage_id": cand.passage_id,
                    "source_id": cand.source_id,
                    "excluded_reason": "duplicate_content_hash",
                }
            )
            continue

        toks = _jaccard_tokens(cleaned)
        is_near_dup = False
        if len(toks) >= 20:
            for prev_sid, prev_toks in selected_token_sets:
                if len(prev_toks) < 20:
                    continue
                inter = len(toks & prev_toks)
                union = len(toks | prev_toks)
                if union > 0 and (inter / union) >= near_dup_jaccard_threshold and (
                    prev_sid == cand.source_id or inter >= 25
                ):
                    is_near_dup = True
                    break
        if is_near_dup:
            dedup_count += 1
            excluded.append(
                {
                    "passage_id": cand.passage_id,
                    "source_id": cand.source_id,
                    "excluded_reason": "near_duplicate_passage",
                }
            )
            continue

        wc = len(cleaned.split())
        if selected and (words_used + wc) > token_budget_words:
            excluded.append(
                {
                    "passage_id": cand.passage_id,
                    "source_id": cand.source_id,
                    "excluded_reason": "token_budget_exceeded",
                }
            )
            continue

        seen_hashes.add(dedup_key)
        selected_token_sets.append((cand.source_id, toks))
        chapter_counts[chap_key] += 1
        source_counts[cand.source_id] += 1
        words_used += wc
        rank_num = len(selected) + 1
        reasons = [
            f"selected_rank_{rank_num}",
            f"within_source_cap:{source_counts[cand.source_id]}/{eff_max_src}",
            f"within_chapter_cap:{chapter_counts[chap_key]}/{max_per_chapter}",
            "within_token_budget",
        ]
        if is_comparison_or_edition:
            reasons.append("edition_comparison_diversity_cap")
        out_cand = (
            SelectableCandidate(
                chunk_id=cand.chunk_id,
                passage_id=cand.passage_id,
                source_id=cand.source_id,
                edition=cand.edition,
                chapter_title=cand.chapter_title,
                cleaned_text=cleaned,
                selection_score=cand.selection_score,
                pure_relevance_score=cand.pure_relevance_score,
                ranking_reasons=cand.ranking_reasons,
                row=cand.row,
            )
            if sanitize_fn is not None
            else cand
        )
        selected.append(out_cand)
        inclusion_reasons[cand.chunk_id] = reasons

    # Diagnostic multi-passage vs diversity telemetry (non-blocking per WP-0.4 DEFER Case A)
    distinct_sources = len(source_counts)
    max_src_observed = max(source_counts.values()) if source_counts else 0
    secondary_margin_ratio = 0.0
    if selected and distinct_sources > 1:
        top_src = selected[0].source_id
        top_score = max(selected[0].pure_relevance_score, 1e-6)
        sec_scores = [c.pure_relevance_score for c in selected if c.source_id != top_src]
        if sec_scores:
            secondary_margin_ratio = round(max(sec_scores) / top_score, 4)

    trace = {
        "selector_version": "wp3_3_v1",
        "policy": "edition_diverse" if is_comparison_or_edition else "standard_capped",
        "effective_max_per_source": eff_max_src,
        "max_per_chapter": max_per_chapter,
        "selected_count": len(selected),
        "excluded_count": len(excluded),
        "deduplicated_count": dedup_count,
        "distinct_sources_selected": distinct_sources,
        "max_passages_per_source_selected": max_src_observed,
        "secondary_source_relevance_ratio": secondary_margin_ratio,
        "words_used": words_used,
        "token_budget_words": token_budget_words,
        "excluded_sample": excluded[:20],
    }

    return SelectionResult(
        selected=selected,
        inclusion_reasons=inclusion_reasons,
        excluded=excluded,
        deduplicated_count=dedup_count,
        selection_trace=trace,
    )


__all__ = [
    "SelectableCandidate",
    "SelectionResult",
    "select_evidence_candidates",
]
