"""Shared metrics for benchmarks whose relevance judgments identify sources."""

from __future__ import annotations

import math
from collections.abc import Iterable


def source_level_ranking(hit_sources: Iterable[str], k: int) -> list[str]:
    """Project passage-ranked results onto first-occurrence source-ranked units."""
    cutoff = max(0, int(k))
    if cutoff == 0:
        return []
    ranked: list[str] = []
    seen: set[str] = set()
    for source_id in hit_sources:
        if source_id in seen:
            continue
        seen.add(source_id)
        ranked.append(source_id)
        if len(ranked) >= cutoff:
            break
    return ranked


def _dcg(relevances: list[int]) -> float:
    return sum(relevance / math.log2(rank + 1) for rank, relevance in enumerate(relevances, start=1))


def _validate_score(name: str, value: float) -> float:
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError(f"{name} must be finite and within [0, 1], got {value!r}")
    return value


def source_level_metrics(
    hit_sources: Iterable[str], expected_sources: Iterable[str], *, k: int = 5
) -> dict[str, float]:
    """Calculate source-unit nDCG and packed nDCG without counting repeat passages twice."""
    cutoff = max(0, int(k))
    expected = set(expected_sources)
    ranking = source_level_ranking(hit_sources, cutoff)
    relevances = [int(source_id in expected) for source_id in ranking]

    ideal_len = min(cutoff, len(expected))
    ideal_relevances = [1] * ideal_len
    idcg = _dcg(ideal_relevances)
    dcg = _dcg(relevances)
    ndcg = (dcg / idcg) if idcg else 0.0

    packed_len = sum(relevances)
    packed_idcg = _dcg([1] * packed_len)
    ndcg_pack = (dcg / packed_idcg) if packed_idcg else 0.0

    return {
        "ndcg": _validate_score("nDCG", ndcg),
        "ndcg_pack": _validate_score("packed nDCG", ndcg_pack),
    }
