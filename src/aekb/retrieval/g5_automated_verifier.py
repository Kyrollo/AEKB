"""G5 Automated Evidence Verification System (G5-AUTO-V1).

Replaces unavailable human review under governance amendment G5-GOV-AMEND-20261215
with an independently testable, conservative automated verifier that:
1. Extracts atomic claims.
2. Verifies exact evidence anchors (`chunk_id`, verbatim `exact_quote`, token overlap).
3. Validates source & provenance (`source_id`, non-quarantined, `scope_class`).
4. Validates citation & page bounds (`page_start`, `page_end`).
5. Runs independent entailment & contradiction detection (`ExperimentalG5Verifier` + `G5NLIAdapter`).
6. Outputs explicit uncalibrated confidence scores (never claiming probability calibration without a labeled calibration set).
7. Abstains conservatively (`ABSTAINED_DEGRADED` / `NON_ENTAILMENT`) when evidence is missing, contradictory, or ambiguous.
8. Explicitly marks all verdicts `human_reviewed = False` and `verification_provenance = "AUTOMATED_EVIDENCE_VERIFIER_V1"`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from aekb.domain.contracts import EvidenceItem
from aekb.retrieval.g5_experimental_verifier import (
    ExperimentalG5Verifier,
    G5ClaimOutcome,
    _content_tokens_v2,
    extract_deterministic_clauses_v2,
)
from aekb.retrieval.g5_nli_adapter import G5NLIAdapter, NLIConfig


@dataclass(frozen=True)
class AnchorAuditResult:
    """Result of verifying a claim anchor directly against the source database."""

    chunk_id: str
    exists_in_db: bool
    source_matches: bool
    non_quarantined: bool
    scope_valid: bool
    page_valid: bool
    exact_quote_matched: bool
    overlap_token_count: int
    passage_text: str = ""
    db_source_id: str = ""
    rejection_reason: Optional[str] = None

    @property
    def is_valid(self) -> bool:
        return (
            self.exists_in_db
            and self.source_matches
            and self.non_quarantined
            and self.scope_valid
            and self.page_valid
            and self.exact_quote_matched
            and self.overlap_token_count >= 1
        )


@dataclass(frozen=True)
class AutomatedClaimVerdict:
    """Complete automated verification verdict for one atomic claim."""

    claim_id: str
    claim_text: str
    outcome: G5ClaimOutcome
    supported: bool
    abstained: bool
    confidence_score: float  # Heuristic score in [0, 1]; uncalibrated
    calibration_status: str = "UNCALIBRATED_HEURISTIC_SCORE"
    anchor_valid: bool = False
    provenance_valid: bool = False
    nli_mode: str = "deterministic_fallback"
    reason: str = ""
    verification_provenance: str = "AUTOMATED_EVIDENCE_VERIFIER_V1"
    human_reviewed: bool = False


class AutomatedG5Verifier:
    """End-to-end automated G5 evidence verifier backed by read-only SQLite provenance."""

    def __init__(
        self,
        search_db_path: Path,
        registry_db_path: Optional[Path] = None,
        *,
        nli_config: Optional[NLIConfig] = None,
    ) -> None:
        self.search_db_path = Path(search_db_path)
        self.registry_db_path = Path(registry_db_path) if registry_db_path else None
        self.nli_adapter = G5NLIAdapter(nli_config or NLIConfig())
        self.exp_verifier = ExperimentalG5Verifier(nli_adapter=self.nli_adapter)
        self._quarantined_ids = self._load_quarantined_ids()

    def _load_quarantined_ids(self) -> frozenset[str]:
        if not self.registry_db_path or not self.registry_db_path.is_file():
            return frozenset()
        conn = sqlite3.connect(f"file:{self.registry_db_path}?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT source_id FROM quarantine_audit_log").fetchall()
            return frozenset(str(r[0]) for r in rows if r[0])
        except sqlite3.Error:
            return frozenset()
        finally:
            conn.close()

    @staticmethod
    def extract_atomic_claims(text: str) -> list[str]:
        """Extract atomic claims deterministically without splitting noun-phrase lists."""
        return extract_deterministic_clauses_v2(text)

    def verify_anchor_against_db(
        self,
        *,
        chunk_id: str | int,
        claim_text: str,
        expected_source_ids: Optional[Sequence[str]] = None,
        exact_quote: Optional[str] = None,
    ) -> AnchorAuditResult:
        """Verify an evidence anchor directly against the original source passage in SQLite."""
        cid_str = str(chunk_id).strip()
        try:
            cid_int = int(cid_str.split("::")[-1].replace("chunk_", ""))
        except ValueError:
            return AnchorAuditResult(
                chunk_id=cid_str,
                exists_in_db=False,
                source_matches=False,
                non_quarantined=False,
                scope_valid=False,
                page_valid=False,
                exact_quote_matched=False,
                overlap_token_count=0,
                rejection_reason="invalid_chunk_id_format",
            )

        conn = sqlite3.connect(f"file:{self.search_db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT chunk_id, source_id, scope_class, page_start, page_end, passage_text "
                "FROM passages WHERE chunk_id = ?",
                (cid_int,),
            ).fetchone()
        finally:
            conn.close()

        if row is None:
            return AnchorAuditResult(
                chunk_id=cid_str,
                exists_in_db=False,
                source_matches=False,
                non_quarantined=False,
                scope_valid=False,
                page_valid=False,
                exact_quote_matched=False,
                overlap_token_count=0,
                rejection_reason="chunk_id_not_found_in_db",
            )

        db_sid = str(row["source_id"] or "")
        passage_text = str(row["passage_text"] or "")
        scope_class = str(row["scope_class"] or "")
        p_start = row["page_start"]
        p_end = row["page_end"]

        source_matches = True if not expected_source_ids else (db_sid in set(expected_source_ids))
        non_quarantined = db_sid not in self._quarantined_ids
        scope_valid = scope_class != "ambiguous_requires_review"
        page_valid = True
        if p_start is not None and p_end is not None:
            page_valid = int(p_start) >= 0 and int(p_end) >= int(p_start)
        elif p_start is not None:
            page_valid = int(p_start) >= 0

        exact_quote_matched = (
            True
            if not exact_quote
            else (
                exact_quote in passage_text
                or " ".join(exact_quote.split()) in " ".join(passage_text.split())
            )
        )
        claim_toks = _content_tokens_v2(claim_text)
        pass_toks = _content_tokens_v2(passage_text)
        overlap = len(claim_toks & pass_toks)

        reason = None
        if not source_matches:
            reason = f"source_mismatch:{db_sid}"
        elif not non_quarantined:
            reason = f"quarantined_source:{db_sid}"
        elif not scope_valid:
            reason = f"invalid_scope_class:{scope_class}"
        elif not page_valid:
            reason = "invalid_page_bounds"
        elif not exact_quote_matched:
            reason = "exact_quote_not_verbatim_in_passage"
        elif overlap < 1:
            reason = "zero_token_overlap"

        return AnchorAuditResult(
            chunk_id=cid_str,
            exists_in_db=True,
            source_matches=source_matches,
            non_quarantined=non_quarantined,
            scope_valid=scope_valid,
            page_valid=page_valid,
            exact_quote_matched=exact_quote_matched,
            overlap_token_count=overlap,
            passage_text=passage_text,
            db_source_id=db_sid,
            rejection_reason=reason,
        )

    def fetch_passages_as_evidence(self, chunk_ids: Sequence[str | int]) -> list[dict[str, Any]]:
        """Load original source passages from SQLite as passage dicts for verification."""
        int_ids: list[int] = []
        for raw in chunk_ids:
            try:
                int_ids.append(int(str(raw).split("::")[-1].replace("chunk_", "")))
            except ValueError:
                continue
        if not int_ids:
            return []

        conn = sqlite3.connect(f"file:{self.search_db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            ph = ",".join("?" for _ in int_ids)
            rows = conn.execute(
                f"SELECT chunk_id, file_path, source_id, source_type, domain, title, chapter_title, "
                f"section_title, edition, page_start, page_end, scope_class, passage_text "
                f"FROM passages WHERE chunk_id IN ({ph})",
                tuple(int_ids),
            ).fetchall()
        finally:
            conn.close()

        items: list[dict[str, Any]] = []
        for r in rows:
            sid = str(r["source_id"] or "")
            scope = str(r["scope_class"] or "verified")
            quarantined = sid in self._quarantined_ids or scope == "ambiguous_requires_review"
            items.append(
                {
                    "passage_id": str(r["chunk_id"]),
                    "source_id": sid,
                    "title": str(r["title"] or ""),
                    "edition": str(r["edition"] or ""),
                    "file_path": str(r["file_path"] or ""),
                    "text": f"{r['title'] or ''} {r['chapter_title'] or ''} {r['section_title'] or ''} {r['passage_text'] or ''}".strip(),
                    "rights_status": "quarantined" if quarantined else "ok",
                    "quarantined": quarantined,
                }
            )
        return items

    def verify_claim_against_passages(
        self,
        claim_spec: Mapping[str, Any] | str,
        passages: Sequence[Mapping[str, Any] | EvidenceItem],
        *,
        expected_source_ids: Optional[Sequence[str]] = None,
        anchor_chunk_ids: Optional[Sequence[str | int]] = None,
        exact_quote: Optional[str] = None,
    ) -> AutomatedClaimVerdict:
        """Verify a single claim against passages plus optional DB anchor/provenance checks."""
        if isinstance(claim_spec, str):
            cid = "claim_1"
            ctext = claim_spec
            spec: dict[str, Any] = {"claim_id": cid, "statement": ctext}
        else:
            cid = str(claim_spec.get("claim_id") or "claim_1")
            ctext = str(claim_spec.get("statement") or claim_spec.get("text") or claim_spec.get("clause") or "")
            spec = dict(claim_spec)
            spec["statement"] = ctext

        anchor_ok = True
        prov_ok = True
        if anchor_chunk_ids:
            audits = [
                self.verify_anchor_against_db(
                    chunk_id=ach,
                    claim_text=ctext,
                    expected_source_ids=expected_source_ids,
                    exact_quote=exact_quote,
                )
                for ach in anchor_chunk_ids
            ]
            valid_audits = [a for a in audits if a.is_valid]
            if not valid_audits:
                first_err = audits[0].rejection_reason or "invalid_anchor"
                prov_ok = all(a.non_quarantined and a.scope_valid and a.source_matches for a in audits)
                return AutomatedClaimVerdict(
                    claim_id=cid,
                    claim_text=ctext,
                    outcome=G5ClaimOutcome.INVALID_PROVENANCE,
                    supported=False,
                    abstained=True,
                    confidence_score=0.0,
                    anchor_valid=False,
                    provenance_valid=prov_ok,
                    reason=f"anchor_audit_failed:{first_err}",
                )

        if not passages:
            return AutomatedClaimVerdict(
                claim_id=cid,
                claim_text=ctext,
                outcome=G5ClaimOutcome.ABSTAINED_DEGRADED,
                supported=False,
                abstained=True,
                confidence_score=0.0,
                anchor_valid=anchor_ok,
                provenance_valid=prov_ok,
                reason="no_eligible_passages",
            )

        res = self.exp_verifier.verify_claims([spec], passages)
        diag = res.per_claim[0]
        outcome_enum = G5ClaimOutcome(diag.outcome)

        # Guard against unitless numeric operator inversion (e.g. claim '< 0.85' vs passage '>= 0.85')
        if outcome_enum == G5ClaimOutcome.SUPPORTED:
            import re
            op_re = re.compile(r"(<=|>=|<|>)\s*(\d+(?:\.\d+)?)")
            claim_ops = {(op, float(val)) for op, val in op_re.findall(ctext)}
            if claim_ops:
                opposite = {"<": {">=", ">"}, "<=": {">"}, ">": {"<=", "<"}, ">=": {"<"}}
                for p in passages:
                    ptxt = p.content if isinstance(p, EvidenceItem) else str(p.get("text") or p.get("content") or "")
                    pass_ops = {(op, float(val)) for op, val in op_re.findall(ptxt)}
                    for cop, cval in claim_ops:
                        for pop, pval in pass_ops:
                            if abs(cval - pval) <= 1e-6 and pop in opposite.get(cop, set()):
                                outcome_enum = G5ClaimOutcome.DIRECT_CONTRADICTION
                                break

        supported = outcome_enum == G5ClaimOutcome.SUPPORTED
        abstained = outcome_enum in {
            G5ClaimOutcome.ABSTAINED_DEGRADED,
            G5ClaimOutcome.MISSING_ELIGIBLE_RETRIEVAL,
            G5ClaimOutcome.INVALID_PROVENANCE,
        }
        # Heuristic uncalibrated score based on token/lexical coverage & outcome
        score = round(diag.coverage_score, 4) if supported else 0.0
        nli_mode = "local_nli" if diag.nli_invoked else "deterministic_fallback"

        return AutomatedClaimVerdict(
            claim_id=cid,
            claim_text=ctext,
            outcome=outcome_enum,
            supported=supported,
            abstained=abstained,
            confidence_score=score,
            anchor_valid=anchor_ok,
            provenance_valid=outcome_enum != G5ClaimOutcome.INVALID_PROVENANCE,
            nli_mode=nli_mode,
            reason="; ".join(diag.failure_reasons) if diag.failure_reasons else outcome_enum.value,
        )
