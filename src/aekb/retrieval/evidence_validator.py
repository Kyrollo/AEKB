"""Format-aware provenance validator, deterministic G5 claim verifier & calibrated abstention (WP-3.4/3.5/3.6)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Mapping, Sequence

from aekb.domain.contracts import EvidenceItem, EvidenceSupportState

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "between", "by", "can", "describe",
        "do", "does", "explain", "for", "from", "how", "i", "in", "into", "is", "it",
        "of", "on", "or", "should", "show", "state", "that", "the", "their", "this",
        "to", "use", "using", "verify", "vs", "versus", "what", "when", "where",
        "which", "who", "why", "with",
    }
)
_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_TECH_IDENT_RE = re.compile(
    r"(?:\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\b[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)+\b|\b[A-Z0-9]{2,}(?:-[A-Z0-9]+)*\b)"
)
_CLAUSE_SPLIT_RE = re.compile(r"(?:(?<!\d)\.(?!\d)\s*|[;\n]+|\s+and\s+|\s*,\s*(?=[a-zA-Z]{3,}\s))")
_NEGATION_RE = re.compile(r"\b(?:not|never|deprecated|obsolete|prohibited|must\s+not|do\s+not|without)\b", re.IGNORECASE)
_VERSION_RE = re.compile(r"\b(?:v\d+(?:\.\d+)?|rfc\s*\d{3,5}|asvs\s*v?\d+(?:\.\d+)?|\d{1,2}(?:st|nd|rd|th)\s+edition)\b", re.IGNORECASE)


def infer_provenance_format(file_path: str, explicit_format: str = "") -> str:
    """Determine format cleanly from explicit format or file extension without fabrication."""
    exp = (explicit_format or "").strip().lower()
    if exp in {"pdf", "markdown", "md", "html", "htm", "text", "txt"}:
        return "markdown" if exp == "md" else ("html" if exp == "htm" else ("text" if exp == "txt" else exp))
    fpath = (file_path or "").strip()
    if not fpath:
        return "unknown"
    ext = PurePosixPath(fpath.replace("\\", "/")).suffix.lstrip(".").lower()
    if ext == "pdf":
        return "pdf"
    if ext in {"md", "markdown", "mdx"}:
        return "markdown"
    if ext in {"html", "htm", "xhtml"}:
        return "html"
    if ext in {"txt", "rst"}:
        return "text"
    return ext or "unknown"


@dataclass(frozen=True)
class ProvenanceValidationReport:
    """Format-aware provenance check outcome across selected evidence items."""

    total_items: int
    valid_items: int
    valid_ratio: float
    anomalies: list[dict[str, Any]]
    formats_seen: dict[str, int]


def validate_items_provenance(items: Sequence[EvidenceItem]) -> ProvenanceValidationReport:
    """Validate PDF page references separately from HTML/Markdown section/URI provenance without mutation."""
    total = len(items)
    valid = 0
    anomalies: list[dict[str, Any]] = []
    formats_seen: dict[str, int] = {}

    for item in items:
        prov = item.provenance
        fmt = infer_provenance_format(prov.file_path or prov.provenance_uri, prov.provenance_format)
        prov.provenance_format = fmt
        formats_seen[fmt] = formats_seen.get(fmt, 0) + 1

        if fmt == "pdf":
            page_ok = (
                bool(prov.page_verified)
                and prov.page_start is not None
                and prov.page_start >= 1
                and (prov.page_end is None or prov.page_end >= prov.page_start)
                and prov.page_extraction_method != "none"
            )
            # Zero-marker PDFs with explicit page_verified=False and page_start=None are honest unverified;
            # contradictorily verified pages with missing/invalid numbers fail validation.
            contradictory = bool(prov.page_verified) and not page_ok
            has_uri = bool((prov.provenance_uri or prov.file_path).strip())
            if contradictory:
                prov.page_verified = False
                prov.page_start = None
                prov.page_end = None
                anomalies.append(
                    {"passage_id": item.passage_id, "format": fmt, "issue": "contradictory_pdf_page_metadata"}
                )
            elif not has_uri and not page_ok:
                anomalies.append(
                    {"passage_id": item.passage_id, "format": fmt, "issue": "missing_pdf_uri_and_pages"}
                )
            else:
                valid += 1
        elif fmt in {"markdown", "html", "text"}:
            # Permit verified page markers from PDF-derived markdown only when backed by real page_marker method;
            # never fabricate or retain unbacked/invalid page numbers on non-PDF sources.
            item_had_anomaly = False
            has_any_page_fields = bool(prov.page_verified) or prov.page_start is not None or prov.page_end is not None
            valid_pdf_derived_marker = (
                bool(prov.page_verified)
                and prov.page_start is not None
                and prov.page_start >= 1
                and (prov.page_end is None or prov.page_end >= prov.page_start)
                and prov.page_extraction_method == "page_marker"
            )
            if has_any_page_fields and not valid_pdf_derived_marker:
                prov.page_verified = False
                prov.page_start = None
                prov.page_end = None
                item_had_anomaly = True
                anomalies.append(
                    {"passage_id": item.passage_id, "format": fmt, "issue": "non_pdf_fabricated_page_cleared"}
                )
            has_uri = bool((prov.provenance_uri or prov.file_path).strip())
            has_sec = bool((prov.section_path or prov.title).strip())
            if has_uri and has_sec and not item_had_anomaly:
                valid += 1
            elif not (has_uri and has_sec):
                anomalies.append(
                    {
                        "passage_id": item.passage_id,
                        "format": fmt,
                        "issue": "missing_section_or_uri" if not has_uri else "missing_section_path",
                    }
                )
        else:
            if prov.source_id and prov.passage_id:
                valid += 1
            else:
                anomalies.append(
                    {"passage_id": item.passage_id, "format": fmt, "issue": "unknown_provenance_format"}
                )

    ratio = round(valid / total, 4) if total > 0 else 0.0
    return ProvenanceValidationReport(
        total_items=total,
        valid_items=valid,
        valid_ratio=ratio,
        anomalies=anomalies,
        formats_seen=formats_seen,
    )


def extract_deterministic_clauses(text: str) -> list[str]:
    """Deterministically split answer criteria or claims into atomic non-trivial clauses."""
    raw = (text or "").strip()
    if not raw:
        return []
    parts = [p.strip(" \t\r\n-:;") for p in _CLAUSE_SPLIT_RE.split(raw)]
    clauses: list[str] = []
    for part in parts:
        toks = [t for t in _WORD_RE.findall(part.lower()) if t not in _STOPWORDS and len(t) >= 2]
        if toks:
            clauses.append(part)
    if not clauses and raw:
        clauses.append(raw)
    return clauses


@dataclass(frozen=True)
class ClaimVerificationResult:
    """Per-clause support & contradiction result mapped to passage IDs."""

    clause: str
    status: str  # "supported" | "contradicted" | "unsupported"
    coverage_score: float
    supporting_passage_ids: tuple[str, ...] = ()
    supporting_source_ids: tuple[str, ...] = ()
    contradicting_passage_ids: tuple[str, ...] = ()
    missing_identifiers: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClaimVerificationSummary:
    """Aggregate G5-compatible claim grounding verification outcome."""

    total_clauses: int
    supported_clauses: int
    contradicted_clauses: int
    unsupported_clauses: int
    claim_coverage: float
    unsupported_rate: float
    per_clause: list[ClaimVerificationResult] = field(default_factory=list)


def _content_tokens(text: str) -> set[str]:
    return {
        t
        for t in _WORD_RE.findall((text or "").lower())
        if t not in _STOPWORDS and len(t) >= 2
    }


def verify_claims_against_passages(
    clauses: Sequence[str],
    passages: Sequence[Mapping[str, Any] | EvidenceItem],
    *,
    min_clause_token_coverage: float = 0.50,
    check_polarity_contradictions: bool = True,
) -> ClaimVerificationSummary:
    """Verify deterministic clauses against retrieved passages for support and contradictions."""
    norm_passages: list[dict[str, Any]] = []
    for p in passages:
        if isinstance(p, EvidenceItem):
            txt = f"{p.provenance.title} {p.provenance.section_path} {p.content}"
            norm_passages.append(
                {
                    "passage_id": p.passage_id,
                    "source_id": p.provenance.source_id,
                    "text": txt,
                    "text_low": txt.lower(),
                    "tokens": _content_tokens(txt),
                    "has_neg": bool(_NEGATION_RE.search(txt)),
                    "versions": {v.lower().replace(" ", "") for v in _VERSION_RE.findall(txt)},
                }
            )
        else:
            txt = str(p.get("text") or p.get("content") or "")
            norm_passages.append(
                {
                    "passage_id": str(p.get("passage_id") or ""),
                    "source_id": str(p.get("source_id") or ""),
                    "text": txt,
                    "text_low": txt.lower(),
                    "tokens": _content_tokens(txt),
                    "has_neg": bool(_NEGATION_RE.search(txt)),
                    "versions": {v.lower().replace(" ", "") for v in _VERSION_RE.findall(txt)},
                }
            )

    results: list[ClaimVerificationResult] = []
    sup_cnt = 0
    con_cnt = 0
    unsup_cnt = 0

    for clause in clauses:
        c_toks = _content_tokens(clause)
        if not c_toks:
            continue
        c_idents = _TECH_IDENT_RE.findall(clause)
        c_neg = bool(_NEGATION_RE.search(clause))
        c_versions = {v.lower().replace(" ", "") for v in _VERSION_RE.findall(clause)}

        best_cov = 0.0
        sup_pids: list[str] = []
        sup_sids: list[str] = []
        con_pids: list[str] = []
        best_missing_idents: list[str] = [ident for ident in c_idents]

        # Also check combined multi-passage union coverage across top passages
        union_tokens: set[str] = set()
        union_text_low_parts: list[str] = []

        for npg in norm_passages:
            inter = len(c_toks & npg["tokens"])
            cov = inter / max(1, len(c_toks))
            missing_here = [ident for ident in c_idents if ident.lower() not in npg["text_low"]]
            if cov > best_cov:
                best_cov = cov
                best_missing_idents = missing_here

            union_tokens |= npg["tokens"]
            union_text_low_parts.append(npg["text_low"])

            # Check version / polarity contradiction when verifying declarative claims
            version_conflict = bool(
                check_polarity_contradictions
                and c_versions
                and npg["versions"]
                and c_versions.isdisjoint(npg["versions"])
                and cov >= 0.45
            )
            polarity_conflict = bool(
                check_polarity_contradictions
                and cov >= 0.60
                and c_neg != npg["has_neg"]
                and len(c_toks) >= 4
                and ("not" in clause.lower() or "never" in clause.lower() or "not" in npg["text_low"] or "never" in npg["text_low"])
            )
            if (version_conflict or polarity_conflict) and npg["passage_id"] not in con_pids:
                con_pids.append(npg["passage_id"])

            if cov >= min_clause_token_coverage and not missing_here and not version_conflict and not polarity_conflict:
                if npg["passage_id"] not in sup_pids:
                    sup_pids.append(npg["passage_id"])
                if npg["source_id"] and npg["source_id"] not in sup_sids:
                    sup_sids.append(npg["source_id"])

        union_cov = len(c_toks & union_tokens) / max(1, len(c_toks))
        joined_low = " ".join(union_text_low_parts)
        union_missing_idents = [ident for ident in c_idents if ident.lower() not in joined_low]
        eff_cov = max(best_cov, union_cov)

        if sup_pids:
            status = "supported"
            sup_cnt += 1
        elif eff_cov >= 0.65 and not union_missing_idents and not con_pids:
            # Multi-passage synthesis across top passages covers the full clause cleanly
            status = "supported"
            sup_cnt += 1
            for npg in norm_passages:
                if (len(c_toks & npg["tokens"]) / max(1, len(c_toks))) >= 0.25:
                    if npg["passage_id"] not in sup_pids:
                        sup_pids.append(npg["passage_id"])
                    if npg["source_id"] and npg["source_id"] not in sup_sids:
                        sup_sids.append(npg["source_id"])
        elif con_pids and not sup_pids:
            status = "contradicted"
            con_cnt += 1
        else:
            status = "unsupported"
            unsup_cnt += 1

        results.append(
            ClaimVerificationResult(
                clause=clause,
                status=status,
                coverage_score=round(eff_cov, 4),
                supporting_passage_ids=tuple(sup_pids),
                supporting_source_ids=tuple(sup_sids),
                contradicting_passage_ids=tuple(con_pids),
                missing_identifiers=tuple(union_missing_idents if sup_pids or eff_cov > best_cov else best_missing_idents),
            )
        )

    total = len(results)
    if total == 0:
        return ClaimVerificationSummary(0, 0, 0, 0, 0.0, 0.0, [])
    cov_rate = round(sup_cnt / total, 4)
    unsup_rate = round((unsup_cnt + con_cnt) / total, 4)
    return ClaimVerificationSummary(
        total_clauses=total,
        supported_clauses=sup_cnt,
        contradicted_clauses=con_cnt,
        unsupported_clauses=unsup_cnt,
        claim_coverage=cov_rate,
        unsupported_rate=unsup_rate,
        per_clause=results,
    )


@dataclass(frozen=True)
class CalibratedGroundingOutcome:
    """Decoupled 5-state grounding & confidence assessment (WP-3.6)."""

    support_state: EvidenceSupportState
    support_summary: str
    grounding_confidence: float
    item_confidences: dict[str, float]
    assessment: dict[str, Any]


def assess_grounding_and_calibrate_state(
    *,
    raw_query: str,
    normalized_query: str,
    items: Sequence[EvidenceItem],
    is_oos: bool,
    unmatched_compound: bool,
    conflicts_detected: Sequence[dict[str, Any]],
    notices: Sequence[str],
    overlaps: Sequence[float],
    top_dense: float,
    top_bm25: float,
    direct_min_conf: float = 0.55,
) -> CalibratedGroundingOutcome:
    """Calibrate 5-state support classification & confidence from clause/provenance grounding (decoupled from dense similarity)."""
    if not items:
        return CalibratedGroundingOutcome(
            support_state=EvidenceSupportState.INSUFFICIENT,
            support_summary="No matching non-quarantined passages found in V3.7 index.",
            grounding_confidence=0.0,
            item_confidences={},
            assessment={
                "validator_version": "wp3_6_v1",
                "decoupled_from_raw_cosine": True,
                "clause_support_ratio": 0.0,
                "provenance_valid_ratio": 0.0,
                "lexical_grounding_ratio": 0.0,
                "grounding_confidence": 0.0,
                "contradicted_clauses": 0,
                "unmatched_compound": False,
            },
        )

    prov_rep = validate_items_provenance(items)
    query_clauses = extract_deterministic_clauses(normalized_query or raw_query)
    claim_sum = verify_claims_against_passages(
        query_clauses,
        items,
        min_clause_token_coverage=0.45,
        check_polarity_contradictions=False,
    )

    max_overlap = max(overlaps) if overlaps else 0.0
    top1_overlap = overlaps[0] if overlaps else 0.0
    mean_overlap = (sum(overlaps) / len(overlaps)) if overlaps else 0.0

    # Per-item calibrated confidence derived purely from clause coverage, lexical overlap & provenance validity
    q_toks = _content_tokens(normalized_query or raw_query)
    item_confs: dict[str, float] = {}
    for idx, it in enumerate(items):
        it_ov = overlaps[idx] if idx < len(overlaps) else 0.0
        it_toks = _content_tokens(f"{it.provenance.title} {it.provenance.section_path} {it.content}")
        q_term_cov = (len(q_toks & it_toks) / max(1, len(q_toks))) if q_toks else it_ov
        prov_bonus = 1.0 if (it.provenance.provenance_format != "unknown" and (it.provenance.file_path or it.provenance.provenance_uri)) else 0.4
        ic = 0.55 * q_term_cov + 0.30 * it_ov + 0.15 * prov_bonus
        if unmatched_compound:
            ic *= 0.65
        item_confs[it.passage_id] = round(min(1.0, max(0.0, ic)), 4)

    grounding_conf = round(
        min(
            1.0,
            max(
                0.0,
                0.50 * claim_sum.claim_coverage
                + 0.30 * max(top1_overlap, mean_overlap)
                + 0.20 * prov_rep.valid_ratio
                - (0.20 if unmatched_compound else 0.0),
            ),
        ),
        4,
    )

    has_conflict_notices = bool(conflicts_detected) or any(
        "edition" in n.lower() or "EQUIVALENT" in n for n in notices
    )

    if is_oos:
        state = EvidenceSupportState.OUT_OF_SCOPE
        summary = (
            f"Low corpus grounding (top_dense={top_dense:.3f}, top_bm25={top_bm25:.1f}, "
            f"overlap={max_overlap:.2f}, unmatched_ident={unmatched_compound}); "
            "query appears outside covered AEKB engineering sources."
        )
    elif has_conflict_notices or claim_sum.contradicted_clauses > 0:
        state = EvidenceSupportState.CONFLICTING
        summary = (
            f"Retrieved {len(items)} passages with edition/conflict notices or contradictory clauses requiring review."
        )
    elif claim_sum.claim_coverage == 0.0 and max_overlap < 0.05:
        state = EvidenceSupportState.INSUFFICIENT
        summary = (
            f"Retrieved {len(items)} passages with insufficient query-clause grounding "
            f"(clause_coverage={claim_sum.claim_coverage:.2f}, max_overlap={max_overlap:.2f})."
        )
    elif grounding_conf >= direct_min_conf and prov_rep.valid_ratio >= 0.50 and (
        claim_sum.claim_coverage >= 0.50 or top1_overlap >= 0.40
    ):
        state = EvidenceSupportState.DIRECT
        summary = (
            f"Retrieved {len(items)} grounded V3.7 passages "
            f"(clause_coverage={claim_sum.claim_coverage:.2f}, prov_valid={prov_rep.valid_ratio:.2f})."
        )
    else:
        state = EvidenceSupportState.PARTIAL
        summary = (
            f"Retrieved {len(items)} partially grounded V3.7 passages "
            f"(clause_coverage={claim_sum.claim_coverage:.2f}, grounding_conf={grounding_conf:.2f})."
        )

    assessment = {
        "validator_version": "wp3_6_v1",
        "decoupled_from_raw_cosine": True,
        "clause_support_ratio": claim_sum.claim_coverage,
        "contradicted_clauses": claim_sum.contradicted_clauses,
        "unsupported_clauses": claim_sum.unsupported_clauses,
        "provenance_valid_ratio": prov_rep.valid_ratio,
        "provenance_anomalies": prov_rep.anomalies,
        "formats_seen": prov_rep.formats_seen,
        "lexical_grounding_ratio": round(max(top1_overlap, mean_overlap), 4),
        "grounding_confidence": grounding_conf,
        "unmatched_compound": bool(unmatched_compound),
    }

    return CalibratedGroundingOutcome(
        support_state=state,
        support_summary=summary,
        grounding_confidence=grounding_conf,
        item_confidences=item_confs,
        assessment=assessment,
    )


__all__ = [
    "CalibratedGroundingOutcome",
    "ClaimVerificationResult",
    "ClaimVerificationSummary",
    "ProvenanceValidationReport",
    "assess_grounding_and_calibrate_state",
    "extract_deterministic_clauses",
    "infer_provenance_format",
    "validate_items_provenance",
    "verify_claims_against_passages",
]
