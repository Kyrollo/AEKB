"""Candidate aggregation contract preserving per-channel provenance before ranking/selection (WP-2.3)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Mapping, Optional


@dataclass(frozen=True)
class CandidateRecord:
    """Immutable per-passage candidate record aggregating channel scores, ranks, and metadata."""

    passage_id: str
    chunk_id: int
    source_id: str
    document_id: str = ""
    edition_id: str = ""
    format: str = ""
    channel_scores: dict[str, float] = field(default_factory=dict)
    channel_ranks: dict[str, int] = field(default_factory=dict)
    exact_matched_terms: tuple[str, ...] = ()
    policy_trace: dict[str, Any] = field(default_factory=dict)
    fused_score: float = 0.0

    @property
    def channels(self) -> tuple[str, ...]:
        """Return deterministically ordered channel names contributing to this candidate."""
        ordered: list[str] = []
        for ch in ("bm25", "dense", "exact_match"):
            if ch in self.channel_scores or ch in self.channel_ranks:
                ordered.append(ch)
        for ch in sorted(set(self.channel_scores) | set(self.channel_ranks)):
            if ch not in ordered:
                ordered.append(ch)
        return tuple(ordered)


def infer_format_from_row(row: Optional[Mapping[str, Any]]) -> str:
    """Return explicit format from DB row or file suffix without fabricating missing values."""
    if not row:
        return ""
    explicit_fmt = str(row.get("format") or "").strip().lower()
    if explicit_fmt:
        return explicit_fmt
    fpath = str(row.get("file_path") or "").strip()
    if not fpath:
        return ""
    suffix = PurePosixPath(fpath.replace("\\", "/")).suffix.lstrip(".").lower()
    return suffix


def aggregate_candidates(
    *,
    chunk_ids_in_order: list[int],
    rows_by_cid: Mapping[int, Mapping[str, Any]],
    bm25_scores: Mapping[int, float],
    bm25_ranks: Mapping[int, int],
    dense_scores: Mapping[int, float],
    dense_ranks: Mapping[int, int],
    exact_scores: Mapping[int, float],
    exact_ranks: Mapping[int, int],
    exact_terms_by_cid: Mapping[int, list[str]],
    exact_sources_by_cid: Mapping[int, str],
    fused_scores_by_cid: Mapping[int, float],
    policy_trace: Mapping[str, Any],
) -> dict[str, CandidateRecord]:
    """Aggregate candidate channels by unique passage_id, preserving multi-passage source_id entries."""
    records: dict[str, CandidateRecord] = {}
    base_trace = {
        "router_version": policy_trace.get("router_version", ""),
        "query_class": policy_trace.get("query_class", ""),
        "effective_mode": policy_trace.get("effective_mode", ""),
    }

    for cid in chunk_ids_in_order:
        row = rows_by_cid.get(cid)
        sid = (
            str(row.get("source_id") or "")
            if row
            else str(exact_sources_by_cid.get(cid) or "")
        )
        pid = f"{sid}::chunk_{cid}" if sid else f"::chunk_{cid}"
        if pid in records:
            continue

        doc_id = str(row.get("document_id") or "") if row else ""
        ed_id = str((row.get("edition_id") or row.get("edition") or "")) if row else ""
        fmt = infer_format_from_row(row)

        ch_scores: dict[str, float] = {}
        ch_ranks: dict[str, int] = {}
        if cid in bm25_ranks or cid in bm25_scores:
            if cid in bm25_scores:
                ch_scores["bm25"] = float(bm25_scores[cid])
            if cid in bm25_ranks:
                ch_ranks["bm25"] = int(bm25_ranks[cid])
        if cid in dense_ranks or cid in dense_scores:
            if cid in dense_scores:
                ch_scores["dense"] = float(dense_scores[cid])
            if cid in dense_ranks:
                ch_ranks["dense"] = int(dense_ranks[cid])
        if cid in exact_ranks or cid in exact_scores:
            if cid in exact_scores:
                ch_scores["exact_match"] = float(exact_scores[cid])
            if cid in exact_ranks:
                ch_ranks["exact_match"] = int(exact_ranks[cid])

        records[pid] = CandidateRecord(
            passage_id=pid,
            chunk_id=int(cid),
            source_id=sid,
            document_id=doc_id,
            edition_id=ed_id,
            format=fmt,
            channel_scores=ch_scores,
            channel_ranks=ch_ranks,
            exact_matched_terms=tuple(exact_terms_by_cid.get(cid, ())),
            policy_trace=dict(base_trace),
            fused_score=float(fused_scores_by_cid.get(cid, 0.0)),
        )

    return records


__all__ = [
    "CandidateRecord",
    "aggregate_candidates",
    "infer_format_from_row",
]
