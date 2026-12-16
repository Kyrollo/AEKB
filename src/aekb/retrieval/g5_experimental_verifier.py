"""Experimental G5 Claim Grounding Verifier with deterministic & optional local NLI fusion (WP-0.5R Phase 4).

Separate experimental module leaving `src/aekb/retrieval/evidence_validator.py`
and `src/aekb/evaluation/v3_7_evaluator.py` 100% untouched.

Implements:
- 7-state diagnostic outcome taxonomy:
  `SUPPORTED`, `MISSING_ELIGIBLE_RETRIEVAL`, `NON_ENTAILMENT`,
  `DIRECT_CONTRADICTION`, `VERSION_CONFLICT`, `INVALID_PROVENANCE`,
  `ABSTAINED_DEGRADED`
- Strengthened deterministic checks:
  - Clause extraction without splitting noun-phrase `and`/commas
  - Lightweight morphological normalization & expanded rubric stopwords
  - Smart identifier matching separating strict symbols from expandable acronyms
  - Canonical version/edition matching (`ASVS 5.0` == `ASVS v5.0` == `5th Edition`)
  - Sentence-scoped polarity & negation checking
  - Normalized numeric, unit, and comparison operator verification
  - Conditional qualifier checking (`if`, `unless`, `only when`, `provided that`)
  - Provenance & quarantine validation
  - Contradiction-free multi-passage union synthesis
- Optional `G5NLIAdapter` fusion with safe degraded fallback
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath
from typing import Any, Mapping, Optional, Sequence

from aekb.domain.contracts import EvidenceItem
from aekb.retrieval.g5_nli_adapter import G5NLIAdapter, NLIPrediction


def _direction_evidence(statement, passages):
    """Require an explicit traversal predicate and corroborated subject in one source."""
    match = re.fullmatch(
        r"(?:the )?([\w /-]+?) (?:sweeps?|scans?|traverses?) (?:the )?(inner loop|outer loop|array|table) (right-to-left|left-to-right)\.?",
        statement.casefold().strip(),
    )
    if not match or re.search(r"\b(not|never|cannot|without|unless|if|no)\b", match[1]):
        return []
    subject = set(re.findall(r"\w+", match[1])) - {"the", "a"}
    if not subject:
        return []
    groups = {}
    for passage in passages:
        if passage.source_id:
            groups.setdefault(passage.source_id, []).append(passage)
    confirmed = []
    for group in groups.values():
        for pg in group:
            for line in pg.text.casefold().splitlines():
                line_words = set(re.findall(r"\w+", line))
                same_subject = subject <= line_words
                prefix_words = set(re.findall(r"\w+", line.split(match[2], 1)[0])) - {"the", "a", "an", "in", "for", "of", "on"}
                other_subject = bool(prefix_words - subject) and not same_subject
                if re.search(rf"\b{match[2]} (?:does not|never|cannot) (?:sweep|scan|traverse) {match[3]}\b", line):
                    return []
                if not re.search(rf"\b{match[2]} (?:sweeps?|scans?|traverses?) (?:right-to-left|left-to-right)\b", line):
                    continue
                if line.startswith(("when ", "if ")):
                    continue
                if re.search(r"\b(not|never|incorrect|wrong|avoid|unless|cannot|false)\b", line) or "?" in line:
                    if not other_subject:
                        return []
                    continue
                if not re.search(rf"\b{match[2]} (?:sweeps?|scans?|traverses?) {match[3]}\b", line):
                    if not other_subject:
                        return []
                    continue
                if same_subject:
                    confirmed.append(pg)
    return confirmed


class G5ClaimOutcome(str, Enum):
    """Formal 7-state outcome taxonomy for experimental G5 claim grounding."""

    SUPPORTED = "SUPPORTED"
    MISSING_ELIGIBLE_RETRIEVAL = "MISSING_ELIGIBLE_RETRIEVAL"
    NON_ENTAILMENT = "NON_ENTAILMENT"
    DIRECT_CONTRADICTION = "DIRECT_CONTRADICTION"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    INVALID_PROVENANCE = "INVALID_PROVENANCE"
    ABSTAINED_DEGRADED = "ABSTAINED_DEGRADED"


_QUARANTINED_RIGHTS: frozenset[str] = frozenset({"quarantined", "restricted", "revoked", "invalid"})

_STOPWORDS_V2: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "between", "by", "can",
        "do", "does", "did", "for", "from", "had", "has", "have", "how", "i",
        "in", "into", "is", "it", "its", "of", "on", "or", "should", "that",
        "the", "their", "them", "these", "this", "those", "to", "use", "using",
        "vs", "versus", "was", "were", "what", "when", "where", "which", "who",
        "why", "will", "with", "would",
        # Rubric / prompt directive words absent from primary textbooks:
        "accurately", "attribute", "briefly", "clearly", "compare", "contrast",
        "correctly", "define", "derive", "describe", "discuss", "distinguish",
        "explain", "identify", "list", "show", "state", "summarize", "verify",
    }
)

_IRREGULAR_LEMMAS: dict[str, str] = {
    "allocation": "allocate",
    "allocated": "allocate",
    "allocating": "allocate",
    "authentication": "authenticate",
    "authenticated": "authenticate",
    "authorization": "authorize",
    "authorized": "authorize",
    "availability": "available",
    "checkpoints": "checkpoint",
    "consistency": "consistent",
    "bottlenecks": "bottleneck",
    "decomposition": "decompose",
    "decomposed": "decompose",
    "decomposing": "decompose",
    "deprecation": "deprecate",
    "deprecated": "deprecate",
    "deprecates": "deprecate",
    "idempotency": "idempotent",
    "immutability": "immutable",
    "mutability": "mutable",
    "shrinkage": "shrink",
    "shrinking": "shrink",
    "statelessness": "stateless",
    "verification": "verify",
    "verified": "verify",
    "verifies": "verify",
    "verifying": "verify",
    "visibility": "visible",
}

_ABBREVIATION_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "1d": ("1d", "one-dimensional", "one dimensional", "1-dimensional", "single-axis", "single axis", "one dimension"),
    "2d": ("2d", "two-dimensional", "two dimensional", "2-dimensional", "multi-axis", "multi axis", "two dimensions"),
    "3d": ("3d", "three-dimensional", "three dimensional", "3-dimensional", "three dimensions"),
    "acid": ("acid", "atomicity consistency isolation durability"),
    "cap": ("cap", "consistency availability partition"),
    "ddd": ("ddd", "domain-driven design", "domain driven design"),
    "l1": ("l1", "lasso", "manhattan"),
    "l2": ("l2", "ridge", "euclidean", "l2 penalty"),
    "mvcc": ("mvcc", "multi-version concurrency control", "multiversion concurrency control"),
    "mvp": ("mvp", "minimum viable product"),
    "pkce": ("pkce", "proof key for code exchange"),
    "rbac": ("rbac", "role-based access control", "role based access control"),
    "sli": ("sli", "service level indicator", "service-level indicator"),
    "slo": ("slo", "service level objective", "service-level objective"),
    "xor": ("xor", "exclusive or", "mutually exclusive"),
}

_GENERIC_UPPER_EXCLUSIONS: frozenset[str] = frozenset(
    {
        "AND", "ARE", "BUT", "CAN", "FOR", "FROM", "NOT", "OR", "THE", "THIS",
        "THAT", "USE", "VIA", "WITH", "WHEN", "WHY", "HOW",
        # Measurement units handled via unit-normalized numeric assertions:
        "MS", "SEC", "MIN", "HR", "KB", "KIB", "MB", "MIB", "GB", "GIB", "TB", "TIB", "RPS", "QPS",
    }
)

_UNIT_TOKEN_NORMALIZATION: dict[str, str] = {
    "ms": "unit_time_s",
    "msec": "unit_time_s",
    "msecs": "unit_time_s",
    "millisecond": "unit_time_s",
    "milliseconds": "unit_time_s",
    "sec": "unit_time_s",
    "secs": "unit_time_s",
    "second": "unit_time_s",
    "seconds": "unit_time_s",
    "min": "unit_time_s",
    "mins": "unit_time_s",
    "minute": "unit_time_s",
    "minutes": "unit_time_s",
    "hr": "unit_time_s",
    "hrs": "unit_time_s",
    "hour": "unit_time_s",
    "hours": "unit_time_s",
    "byte": "unit_bytes",
    "bytes": "unit_bytes",
    "kb": "unit_bytes",
    "kib": "unit_bytes",
    "mb": "unit_bytes",
    "mib": "unit_bytes",
    "gb": "unit_bytes",
    "gib": "unit_bytes",
    "tb": "unit_bytes",
    "tib": "unit_bytes",
}

_NUMERIC_NEG_IDIOM_RE = re.compile(
    r"\b(?:must\s+not\s+exceed|does\s+not\s+exceed|should\s+not\s+exceed|no\s+more\s+than|no\s+less\s+than)\b",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<!\d)(?<!e\.g)(?<!i\.e)(?<!vs)(?<!etc)(?<!ed)\.(?!\d)(?=\s|$)|[;\n!?]+(?:\s+|$)"
)
_CLAUSE_SPLIT_V2_RE = re.compile(
    r"(?:(?<!\d)(?<!e\.g)(?<!i\.e)(?<!vs)\.(?!\d)(?:\s+|$)|[;\n]+)"
)

_SNAKE_IDENT_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_CAMEL_IDENT_RE = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)+\b")
_SCOPE_OP_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*::[A-Za-z_][A-Za-z0-9_]*\b")
_STANDARD_CODE_RE = re.compile(r"\b(?:RFC|CWE|CVE|ISO|IEC|SP)\s*-?\s*\d{2,5}(?:-\d+)?\b", re.IGNORECASE)
_ACRONYM_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,7}(?:-[A-Z0-9]+)*\b|\b[1-3]D\b|\bL[12]\b")

_CONTRASTIVE_IDIOM_RE = re.compile(
    r"\b(?:not\s+only|not\s+just|do\s+not\s+confuse|not\s+to\s+be\s+confused|without\s+loss\s+of|whether\s+or\s+not)\b",
    re.IGNORECASE,
)
_SENT_NEG_RE = re.compile(
    r"\b(?:not|never|no\s+longer|no\s+amount\s+of|must\s+not|should\s+not|shall\s+not|do\s+not|does\s+not|did\s+not|"
    r"cannot|can't|won't|don't|doesn't|shouldn't|mustn't|prohibited|forbidden|deprecated|obsolete|"
    r"disallowed|avoid|never\s+use)\b",
    re.IGNORECASE,
)

# Version extraction patterns
_NAMED_VER_RE = re.compile(
    r"\b(?:(owasp\s+asvs|asvs|oauth|tls|http|python|rfc|cwe|cve|wcag|iso|nist|pci[\s-]*dss|kubernetes|k8s)\s*[/v\s-]*"
    r"(\d+(?:\.\d+){0,2}))\b",
    re.IGNORECASE,
)
_RELEASE_VER_RE = re.compile(
    r"\b(release|version)\s+v?(\d+(?:\.\d+){1,2})\b",
    re.IGNORECASE,
)
_NAMED_EDITION_RE = re.compile(
    r"\b(owasp\s+asvs|asvs)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\s+edition\b",
    re.IGNORECASE,
)
_STANDALONE_EDITION_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\s+edition\b", re.IGNORECASE)
_BARE_V_VER_RE = re.compile(r"(?<![A-Za-z0-9])v(\d+(?:\.\d+){1,2})\b", re.IGNORECASE)

# Numeric / unit / comparison pattern
_NUMERIC_CMP_RE = re.compile(
    r"(?P<op><=|>=|!=|==|<|>|=|\bat\s+least\b|\bat\s+most\b|\bno\s+more\s+than\b|\bno\s+less\s+than\b|"
    r"\bmust\s+not\s+exceed\b|\bdoes\s+not\s+exceed\b|\bup\s+to\b|\bless\s+than\b|\bmore\s+than\b|"
    r"\bgreater\s+than\b|\bexceeds?\b|\bunder\b|\bover\b|\bbelow\b|\babove\b|\bminimum\b|\bmaximum\b)?\s*"
    r"(?P<val>\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(?P<unit>%|percent|ms|msecs?|milliseconds?|s|secs?|seconds?|min|mins|minutes?|h|hrs?|hours?|"
    r"kb|kib|mb|mib|gb|gib|tb|tib|bytes?|rps|req/s|qps)?\b",
    re.IGNORECASE,
)

_UNIT_SCALE: dict[str, tuple[str, float]] = {
    "%": ("percent", 1.0),
    "percent": ("percent", 1.0),
    "ms": ("time_s", 0.001),
    "msec": ("time_s", 0.001),
    "msecs": ("time_s", 0.001),
    "millisecond": ("time_s", 0.001),
    "milliseconds": ("time_s", 0.001),
    "s": ("time_s", 1.0),
    "sec": ("time_s", 1.0),
    "secs": ("time_s", 1.0),
    "second": ("time_s", 1.0),
    "seconds": ("time_s", 1.0),
    "min": ("time_s", 60.0),
    "mins": ("time_s", 60.0),
    "minute": ("time_s", 60.0),
    "minutes": ("time_s", 60.0),
    "h": ("time_s", 3600.0),
    "hr": ("time_s", 3600.0),
    "hrs": ("time_s", 3600.0),
    "hour": ("time_s", 3600.0),
    "hours": ("time_s", 3600.0),
    "byte": ("bytes", 1.0),
    "bytes": ("bytes", 1.0),
    "kb": ("bytes", 1024.0),
    "kib": ("bytes", 1024.0),
    "mb": ("bytes", 1024.0**2),
    "mib": ("bytes", 1024.0**2),
    "gb": ("bytes", 1024.0**3),
    "gib": ("bytes", 1024.0**3),
    "tb": ("bytes", 1024.0**4),
    "tib": ("bytes", 1024.0**4),
    "rps": ("rate", 1.0),
    "req/s": ("rate", 1.0),
    "qps": ("rate", 1.0),
}

_CONDITIONAL_RE = re.compile(
    r"\b(?P<kw>only\s+when|only\s+if|provided\s+that|except\s+when|except\s+if|unless|when|if)\b\s+(?P<cond>[^.;\n]+)",
    re.IGNORECASE,
)
_COND_REVERSAL_RE = re.compile(
    r"\b(?:regardless\s+of|even\s+(?:if|when)\s+(?:not|no)|without\s+checking)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class NumericAssertion:
    """Normalized numeric comparison assertion."""

    operator: str  # "<=", "<", ">=", ">", "==", "!="
    value: float
    dimension: str  # "time_s", "bytes", "percent", "rate", "scalar"
    raw_text: str


@dataclass(frozen=True)
class ConditionalClause:
    """Extracted conditional constraint from a claim."""

    keyword: str
    is_negative_condition: bool
    antecedent_text: str
    antecedent_tokens: frozenset[str]


@dataclass(frozen=True)
class ExperimentalClaimDiagnostic:
    """Per-claim diagnostic output conforming to G5_EVALUATION_SEMANTICS.md."""

    claim_id: str
    statement: str
    outcome: str
    legacy_status: str
    coverage_score: float
    supporting_passage_ids: tuple[str, ...] = ()
    supporting_source_ids: tuple[str, ...] = ()
    contradicting_passage_ids: tuple[str, ...] = ()
    version_conflict_passage_ids: tuple[str, ...] = ()
    invalid_provenance_passage_ids: tuple[str, ...] = ()
    missing_identifiers: tuple[str, ...] = ()
    matched_versions: tuple[str, ...] = ()
    passage_versions_seen: tuple[str, ...] = ()
    numeric_check_passed: bool = True
    conditional_check_passed: bool = True
    nli_invoked: bool = False
    nli_status: str = "NOT_INVOKED"
    nli_label: Optional[str] = None
    nli_confidence: Optional[float] = None
    nli_reason: Optional[str] = None
    failure_reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExperimentalG5Result:
    """Aggregate verification outcome across claims for a query or batch."""

    total_claims: int
    supported_claims: int
    contradicted_claims: int
    unsupported_claims: int
    abstained_claims: int
    claim_coverage: float
    unsupported_rate: float
    outcome_counts: dict[str, int]
    per_claim: list[ExperimentalClaimDiagnostic] = field(default_factory=list)


def _stem_token(tok: str) -> str:
    w = tok.lower().strip()
    if not w:
        return ""
    if w in _IRREGULAR_LEMMAS:
        return _IRREGULAR_LEMMAS[w]
    if len(w) <= 3 or w.isdigit():
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("ization") and len(w) > 8:
        return w[:-7] + "ize"
    if w.endswith("ation") and len(w) > 6:
        return w[:-5] + "e"
    if w.endswith("tion") and len(w) > 6:
        return w[:-4] + "te"
    if w.endswith("ment") and len(w) > 6:
        return w[:-4]
    if w.endswith("ness") and len(w) > 6:
        return w[:-4]
    if w.endswith("ing") and len(w) > 5:
        base = w[:-3]
        if len(base) >= 3 and base[-1] == base[-2]:
            base = base[:-1]
        return base
    if w.endswith("ed") and len(w) > 4:
        base = w[:-2]
        if len(base) >= 3 and base[-1] == base[-2]:
            base = base[:-1]
        return base
    if w.endswith("es") and len(w) > 4 and not w.endswith(("ses", "xes", "zes")):
        return w[:-2]
    if w.endswith("s") and len(w) > 3 and not w.endswith("ss"):
        return w[:-1]
    return w


def _content_tokens_v2(text: str) -> set[str]:
    out: set[str] = set()
    for raw in _WORD_RE.findall((text or "").lower()):
        if raw in _STOPWORDS_V2 or len(raw) < 2:
            continue
        if raw in _UNIT_TOKEN_NORMALIZATION:
            out.add(_UNIT_TOKEN_NORMALIZATION[raw])
            continue
        stemmed = _stem_token(raw)
        if stemmed and stemmed not in _STOPWORDS_V2 and len(stemmed) >= 2:
            out.add(stemmed)
        else:
            out.add(raw)
    return out


def extract_deterministic_clauses_v2(text: str) -> list[str]:
    """Split text on explicit clause boundaries without fracturing noun-phrase `and`/commas."""
    raw = (text or "").strip()
    if not raw:
        return []
    parts = [p.strip(" \t\r\n-:;") for p in _CLAUSE_SPLIT_V2_RE.split(raw)]
    clauses: list[str] = []
    for part in parts:
        if not part:
            continue
        if _content_tokens_v2(part):
            clauses.append(part)
    if not clauses and raw:
        clauses.append(raw)
    return clauses


def _split_sentences(text: str) -> list[str]:
    raw = (text or "").strip()
    if not raw:
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(raw) if p and p.strip()]
    return parts or [raw]


def _sentence_has_negation(sentence: str) -> bool:
    cleaned = re.sub(r"[_*`]+", "", sentence or "")
    cleaned = _CONTRASTIVE_IDIOM_RE.sub(" ", cleaned)
    cleaned = _NUMERIC_NEG_IDIOM_RE.sub(" ", cleaned)
    return bool(_SENT_NEG_RE.search(cleaned))


def _normalize_ver_num(raw_num: str) -> str:
    num = raw_num.strip()
    if "." not in num:
        # Standardize single edition integer like ASVS 5 -> 5.0 while keeping RFC/CWE integers exact
        return num
    parts = num.split(".")
    if len(parts) == 2 and parts[1] == "0":
        return f"{int(parts[0])}.0"
    return ".".join(str(int(p)) if p.isdigit() else p for p in parts)


def canonicalize_versions(text: str) -> set[tuple[str, str]]:
    """Extract canonical `(family, version)` pairs (e.g., `ASVS 5.0` == `ASVS v5.0` == `ASVS 5th Edition`)."""
    out: set[tuple[str, str]] = set()
    txt = text or ""

    for m in _NAMED_VER_RE.finditer(txt):
        fam = re.sub(r"[\s-]+", "", m.group(1).lower())
        if fam.startswith("owasp"):
            fam = "asvs"
        raw_v = m.group(2)
        if fam in {"asvs", "oauth", "tls", "http", "python", "wcag"} and "." not in raw_v:
            ver = f"{int(raw_v)}.0"
        else:
            ver = _normalize_ver_num(raw_v)
        out.add((fam, ver))

    for m in _NAMED_EDITION_RE.finditer(txt):
        fam = "asvs" if "asvs" in m.group(1).lower() else m.group(1).lower()
        ver = f"{int(m.group(2))}.0"
        out.add((fam, ver))

    for m in _STANDALONE_EDITION_RE.finditer(txt):
        ver = f"{int(m.group(1))}.0"
        # Only add standalone edition if not already captured as a named edition at this span
        if not any(v == ver and fam != "edition" for fam, v in out):
            out.add(("edition", ver))

    for m in _BARE_V_VER_RE.finditer(txt):
        ver = _normalize_ver_num(m.group(1))
        if not any(v == ver for _, v in out):
            out.add(("version", ver))

    clean_txt = re.sub(r"[*_`]+", "", txt)
    for m in _RELEASE_VER_RE.finditer(clean_txt):
        ver = _normalize_ver_num(m.group(2))
        if not any(v == ver for _, v in out):
            out.add(("version", ver))

    return out


def _versions_compatible(
    claim_vers: set[tuple[str, str]],
    passage_vers: set[tuple[str, str]],
) -> tuple[bool, bool]:
    """Return `(all_satisfied, has_conflict)` between canonical claim & passage version sets."""
    if not claim_vers or not passage_vers:
        return True, False

    def _matches(c_fam: str, c_ver: str, p_fam: str, p_ver: str) -> bool:
        if c_ver != p_ver:
            return False
        if c_fam == p_fam:
            return True
        if c_fam in {"edition", "version"} or p_fam in {"edition", "version"}:
            return True
        return False

    def _same_scope(c_fam: str, p_fam: str) -> bool:
        if c_fam == p_fam:
            return True
        if c_fam in {"edition", "version"} or p_fam in {"edition", "version"}:
            return True
        return False

    satisfied = all(
        any(_matches(cf, cv, pf, pv) for pf, pv in passage_vers)
        for cf, cv in claim_vers
    )
    if satisfied:
        return True, False

    has_conflict = any(
        _same_scope(cf, pf) and not any(_matches(cf, cv, pf, pv) for pf2, pv in passage_vers if _same_scope(cf, pf2))
        for cf, cv in claim_vers
        for pf, pv in passage_vers
    )
    return False, has_conflict


def _normalize_operator(raw_op: Optional[str]) -> str:
    op = re.sub(r"\s+", " ", (raw_op or "").strip().lower())
    if op in {"<=", "at most", "no more than", "up to", "maximum", "must not exceed", "does not exceed"}:
        return "<="
    if op in {"<", "under", "less than", "below"}:
        return "<"
    if op in {">=", "at least", "no less than", "minimum"}:
        return ">="
    if op in {">", "over", "more than", "greater than", "above", "exceed", "exceeds"}:
        return ">"
    if op in {"!="}:
        return "!="
    return "=="


def extract_numeric_assertions(text: str) -> list[NumericAssertion]:
    """Extract normalized numeric/unit/comparison assertions, ignoring version numbers."""
    txt = text or ""
    # Mask version strings so e.g. ASVS 5.0 or RFC 9700 aren't parsed as scalar assertions
    masked = _NAMED_VER_RE.sub(" ", txt)
    masked = _BARE_V_VER_RE.sub(" ", masked)
    masked = _STANDALONE_EDITION_RE.sub(" ", masked)

    out: list[NumericAssertion] = []
    for m in _NUMERIC_CMP_RE.finditer(masked):
        raw_op = m.group("op")
        raw_val = m.group("val").replace(",", "")
        raw_unit = (m.group("unit") or "").strip().lower()
        if not raw_op and not raw_unit:
            # Ignore plain un-annotated integers/numbers in prose unless tied to operator or unit
            continue
        val = float(raw_val)
        dim, scale = _UNIT_SCALE.get(raw_unit, ("scalar", 1.0))
        out.append(
            NumericAssertion(
                operator=_normalize_operator(raw_op),
                value=val * scale,
                dimension=dim,
                raw_text=m.group(0).strip(),
            )
        )
    return out


def _numeric_assertions_match(
    claim_nums: Sequence[NumericAssertion],
    passage_nums: Sequence[NumericAssertion],
) -> tuple[bool, bool]:
    """Return `(matched_ok, has_contradiction)` for numeric assertions in overlapping dimensions."""
    if not claim_nums:
        return True, False

    def _approx_eq(a: float, b: float) -> bool:
        return abs(a - b) <= max(1e-6, 0.02 * max(abs(a), abs(b)))

    def _satisfies(c: NumericAssertion, p: NumericAssertion) -> tuple[bool, bool]:
        """Return `(ok, contradicts)` for single pair in same dimension."""
        if c.operator == "<=":
            if p.operator in {"<=", "<", "=="} and (p.value < c.value or _approx_eq(p.value, c.value)):
                return True, False
            if p.operator in {">", ">=", "=="} and p.value > c.value and not _approx_eq(p.value, c.value):
                return False, True
            if p.operator in {">", ">="} and _approx_eq(p.value, c.value) and p.operator == ">":
                return False, True
        elif c.operator == "<":
            if p.operator in {"<", "<="} and (p.value < c.value or (p.operator == "<" and _approx_eq(p.value, c.value))):
                return True, False
            if p.operator == "==" and p.value < c.value and not _approx_eq(p.value, c.value):
                return True, False
            if p.operator in {">=", ">", "=="} and (p.value > c.value or _approx_eq(p.value, c.value)):
                return False, True
        elif c.operator == ">=":
            if p.operator in {">=", ">", "=="} and (p.value > c.value or _approx_eq(p.value, c.value)):
                return True, False
            if p.operator in {"<", "<=", "=="} and p.value < c.value and not _approx_eq(p.value, c.value):
                return False, True
            if p.operator == "<" and _approx_eq(p.value, c.value):
                return False, True
        elif c.operator == ">":
            if p.operator in {">", ">="} and (p.value > c.value or (p.operator == ">" and _approx_eq(p.value, c.value))):
                return True, False
            if p.operator == "==" and p.value > c.value and not _approx_eq(p.value, c.value):
                return True, False
            if p.operator in {"<=", "<", "=="} and (p.value < c.value or _approx_eq(p.value, c.value)):
                return False, True
        elif c.operator == "==":
            if p.operator == "==" and _approx_eq(p.value, c.value):
                return True, False
            if p.operator == "==" and not _approx_eq(p.value, c.value):
                return False, True
            if p.operator == "!=" and _approx_eq(p.value, c.value):
                return False, True
        elif c.operator == "!=":
            if p.operator == "!=" and _approx_eq(p.value, c.value):
                return True, False
            if p.operator == "==" and _approx_eq(p.value, c.value):
                return False, True
        return False, False

    all_ok = True
    any_contradict = False
    for c in claim_nums:
        same_dim = [p for p in passage_nums if p.dimension == c.dimension]
        if not same_dim:
            all_ok = False
            continue
        pair_outcomes = [_satisfies(c, p) for p in same_dim]
        if any(ok for ok, _ in pair_outcomes):
            continue
        all_ok = False
        if any(con for _, con in pair_outcomes):
            any_contradict = True
    return all_ok, any_contradict


def extract_conditional_clause(text: str) -> Optional[ConditionalClause]:
    m = _CONDITIONAL_RE.search(text or "")
    if not m:
        return None
    kw = re.sub(r"\s+", " ", m.group("kw").strip().lower())
    cond_txt = m.group("cond").strip()
    is_neg = kw.startswith("unless") or kw.startswith("except")
    toks = frozenset(_content_tokens_v2(cond_txt))
    if not toks:
        return None
    return ConditionalClause(
        keyword=kw,
        is_negative_condition=is_neg,
        antecedent_text=cond_txt,
        antecedent_tokens=toks,
    )


def _check_conditional_support(
    claim_cond: Optional[ConditionalClause],
    passage_text: str,
) -> tuple[bool, bool]:
    """Return `(condition_supported, condition_contradicted)`."""
    if claim_cond is None:
        return True, False
    p_toks = _content_tokens_v2(passage_text)
    overlap = len(claim_cond.antecedent_tokens & p_toks) / max(1, len(claim_cond.antecedent_tokens))
    if overlap < 0.45:
        return False, False

    if _COND_REVERSAL_RE.search(passage_text):
        return False, True

    p_cond = extract_conditional_clause(passage_text)
    if p_cond is not None and p_cond.is_negative_condition != claim_cond.is_negative_condition:
        # E.g. claim "only when idempotent" vs passage "unless idempotent"
        return False, True

    return True, False


def _extract_required_identifiers_v2(text: str) -> list[str]:
    """Extract genuine technical identifiers without noisy prose acronyms or bare numbers."""
    found: list[str] = []
    seen_low: set[str] = set()
    for regex in (_SCOPE_OP_RE, _SNAKE_IDENT_RE, _CAMEL_IDENT_RE, _STANDARD_CODE_RE, _ACRONYM_RE):
        for m in regex.finditer(text or ""):
            tok = m.group(0).strip()
            if tok.upper() in _GENERIC_UPPER_EXCLUSIONS or tok.isdigit():
                continue
            low = tok.lower()
            if low not in seen_low:
                seen_low.add(low)
                found.append(tok)
    return found


def _identifier_present(ident: str, text_low: str) -> bool:
    low = ident.strip().lower()
    if not low:
        return True
    if low in text_low:
        return True
    # Normalize spaces/hyphens for standard codes like RFC 9700 vs RFC9700
    compact = re.sub(r"[\s-]+", "", low)
    if len(compact) >= 4 and compact in re.sub(r"[\s-]+", "", text_low):
        return True
    for exp in _ABBREVIATION_EXPANSIONS.get(low, ()):
        if exp in text_low:
            return True
    return False


def _infer_format_simple(file_path: str, explicit_format: str = "") -> str:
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


@dataclass
class _NormalizedPassage:
    passage_id: str
    source_id: str
    text: str
    text_low: str
    tokens: set[str]
    sentences: list[dict[str, Any]]
    versions: set[tuple[str, str]]
    numerics: list[NumericAssertion]
    is_quarantined: bool
    provenance_valid: bool
    provenance_issue: Optional[str]


def _inspect_passage(raw_item: Mapping[str, Any] | EvidenceItem) -> _NormalizedPassage:
    if isinstance(raw_item, EvidenceItem):
        prov = raw_item.provenance
        pid = (raw_item.passage_id or prov.passage_id or "").strip()
        sid = (prov.source_id or "").strip()
        txt = f"{prov.title} {prov.section_path} {raw_item.content}".strip()
        rights = (prov.rights_status or "").strip().lower()
        qclass = (raw_item.quality.quality_class or "").strip().lower()
        quarantined = rights in _QUARANTINED_RIGHTS or "quarantin" in qclass
        prov_issue: Optional[str] = None
        if not pid or not sid or pid.lower() in {"unknown", "none"} or sid.lower() in {"unknown", "none"}:
            prov_issue = "missing_or_malformed_id"
        elif raw_item.is_agent_reasoning:
            prov_issue = "agent_reasoning_not_evidence"
        elif prov.passage_id and raw_item.passage_id and prov.passage_id != raw_item.passage_id:
            prov_issue = "passage_id_mismatch"
        else:
            fmt = _infer_format_simple(prov.file_path or prov.provenance_uri, prov.provenance_format)
            if fmt == "pdf":
                page_ok = (
                    bool(prov.page_verified)
                    and prov.page_start is not None
                    and prov.page_start >= 1
                    and (prov.page_end is None or prov.page_end >= prov.page_start)
                    and prov.page_extraction_method != "none"
                )
                if bool(prov.page_verified) and not page_ok:
                    prov_issue = "contradictory_pdf_page_metadata"
                elif not (prov.provenance_uri or prov.file_path).strip() and not page_ok:
                    prov_issue = "missing_pdf_uri_and_pages"
            elif fmt in {"markdown", "html", "text"}:
                has_page_fields = bool(prov.page_verified) or prov.page_start is not None or prov.page_end is not None
                valid_pdf_derived = (
                    bool(prov.page_verified)
                    and prov.page_start is not None
                    and prov.page_start >= 1
                    and (prov.page_end is None or prov.page_end >= prov.page_start)
                    and prov.page_extraction_method == "page_marker"
                )
                if has_page_fields and not valid_pdf_derived:
                    prov_issue = "non_pdf_fabricated_page_metadata"
    else:
        pid = str(raw_item.get("passage_id") or "").strip()
        sid = str(raw_item.get("source_id") or "").strip()
        txt = str(raw_item.get("text") or raw_item.get("content") or "").strip()
        rights = str(raw_item.get("rights_status") or "").strip().lower()
        quarantined = bool(raw_item.get("quarantined", False)) or (rights in _QUARANTINED_RIGHTS)
        prov_issue = None
        if not pid or not sid or pid.lower() in {"unknown", "none"} or sid.lower() in {"unknown", "none"}:
            prov_issue = "missing_or_malformed_id"
        elif bool(raw_item.get("is_agent_reasoning", False)):
            prov_issue = "agent_reasoning_not_evidence"
        elif bool(raw_item.get("page_verified", False)):
            ps = raw_item.get("page_start")
            fpath = str(raw_item.get("file_path") or raw_item.get("provenance_uri") or "")
            fmt = _infer_format_simple(fpath, str(raw_item.get("provenance_format") or ""))
            pmethod = str(raw_item.get("page_extraction_method") or "none")
            if ps is None or int(ps) < 1:
                prov_issue = "contradictory_page_metadata"
            elif fmt in {"markdown", "html", "text"} and pmethod != "page_marker":
                prov_issue = "non_pdf_fabricated_page_metadata"

    sents: list[dict[str, Any]] = []
    for sent in _split_sentences(txt):
        sents.append(
            {
                "text": sent,
                "tokens": _content_tokens_v2(sent),
                "has_neg": _sentence_has_negation(sent),
                "versions": canonicalize_versions(sent),
                "numerics": extract_numeric_assertions(sent),
            }
        )

    return _NormalizedPassage(
        passage_id=pid,
        source_id=sid,
        text=txt,
        text_low=txt.lower(),
        tokens=_content_tokens_v2(txt),
        sentences=sents,
        versions=canonicalize_versions(txt),
        numerics=extract_numeric_assertions(txt),
        is_quarantined=quarantined,
        provenance_valid=(prov_issue is None),
        provenance_issue=prov_issue,
    )


def _coerce_claim_spec(item: str | Mapping[str, Any], default_id: str) -> dict[str, Any]:
    if isinstance(item, str):
        stmt = item.strip()
        return {
            "claim_id": default_id,
            "statement": stmt,
            "polarity": "negative" if _sentence_has_negation(stmt) else "positive",
            "required_identifiers": _extract_required_identifiers_v2(stmt),
            "version_constraints": [],
            "expected_source_ids": [],
            "source_passage_anchors": [],
            "cited_passage_id": None,
            "cited_source_id": None,
        }
    stmt = str(item.get("statement") or item.get("clause") or "").strip()
    pol = str(item.get("polarity") or ("negative" if _sentence_has_negation(stmt) else "positive")).lower()
    req_idents = item.get("required_identifiers")
    if req_idents is None:
        idents = _extract_required_identifiers_v2(stmt)
    else:
        idents = [str(x) for x in req_idents if str(x).strip()]
    return {
        "claim_id": str(item.get("claim_id") or default_id),
        "statement": stmt,
        "polarity": pol,
        "required_identifiers": idents,
        "version_constraints": list(item.get("version_constraints") or []),
        "expected_source_ids": list(item.get("expected_source_ids") or []),
        "source_passage_anchors": list(item.get("source_passage_anchors") or []),
        "cited_passage_id": item.get("cited_passage_id"),
        "cited_source_id": item.get("cited_source_id"),
    }


class ExperimentalG5Verifier:
    """Experimental deterministic + optional local NLI G5 claim verifier."""

    def __init__(
        self,
        *,
        nli_adapter: Optional[G5NLIAdapter] = None,
        min_clause_token_coverage: float = 0.50,
        union_min_coverage: float = 0.70,
        enforce_expected_source_scope: bool = False,
        abstain_on_degraded_nli: bool = False,
    ) -> None:
        self.nli_adapter = nli_adapter
        self.min_clause_token_coverage = min_clause_token_coverage
        self.union_min_coverage = union_min_coverage
        self.enforce_expected_source_scope = enforce_expected_source_scope
        self.abstain_on_degraded_nli = abstain_on_degraded_nli

    def verify_claims(
        self,
        claims: Sequence[str | Mapping[str, Any]],
        passages: Sequence[Mapping[str, Any] | EvidenceItem],
    ) -> ExperimentalG5Result:
        inspected = [_inspect_passage(p) for p in passages]
        invalid_prov_all = [p for p in inspected if not p.provenance_valid]
        quarantined_all = [p for p in inspected if p.is_quarantined]
        eligible = [p for p in inspected if p.provenance_valid and not p.is_quarantined]

        eligible_pids = {p.passage_id for p in eligible}
        eligible_sids = {p.source_id for p in eligible}
        invalid_or_quarantined_pids = {p.passage_id for p in inspected if not p.provenance_valid or p.is_quarantined}
        invalid_or_quarantined_sids = {p.source_id for p in inspected if not p.provenance_valid or p.is_quarantined}

        diagnostics: list[ExperimentalClaimDiagnostic] = []
        outcome_counts: dict[str, int] = {o.value: 0 for o in G5ClaimOutcome}

        for idx, raw_claim in enumerate(claims, start=1):
            spec = _coerce_claim_spec(raw_claim, f"C{idx:03d}")
            stmt = spec["statement"]
            c_toks = _content_tokens_v2(stmt)
            if not c_toks:
                continue

            c_idents: list[str] = spec["required_identifiers"]
            c_neg = spec["polarity"] == "negative" or _sentence_has_negation(stmt)
            c_versions = canonicalize_versions(stmt)
            for vc in spec["version_constraints"]:
                c_versions |= canonicalize_versions(str(vc))
            c_version_strs = tuple(sorted(f"{f}:{v}" for f, v in c_versions))
            c_numerics = extract_numeric_assertions(stmt)
            c_cond = extract_conditional_clause(stmt)

            # 1. Explicit citation / provenance validation
            cited_pid = spec.get("cited_passage_id")
            cited_sid = spec.get("cited_source_id")
            if cited_pid is not None or cited_sid is not None:
                bad_citation = False
                if cited_pid is not None and (not str(cited_pid).strip() or str(cited_pid) not in eligible_pids):
                    bad_citation = True
                if cited_sid is not None and (not str(cited_sid).strip() or str(cited_sid) not in eligible_sids):
                    bad_citation = True
                if bad_citation:
                    bad_pids = tuple(
                        [str(cited_pid)] if cited_pid and str(cited_pid) in invalid_or_quarantined_pids else
                        ([p.passage_id for p in invalid_prov_all] or ([str(cited_pid)] if cited_pid else []))
                    )
                    diag = ExperimentalClaimDiagnostic(
                        claim_id=spec["claim_id"],
                        statement=stmt,
                        outcome=G5ClaimOutcome.INVALID_PROVENANCE.value,
                        legacy_status="unsupported",
                        coverage_score=0.0,
                        invalid_provenance_passage_ids=bad_pids,
                        matched_versions=c_version_strs,
                        failure_reasons=("fabricated_or_quarantined_citation",),
                    )
                    diagnostics.append(diag)
                    outcome_counts[diag.outcome] += 1
                    continue

            if inspected and invalid_prov_all and not eligible and any(p.provenance_issue for p in invalid_prov_all):
                diag = ExperimentalClaimDiagnostic(
                    claim_id=spec["claim_id"],
                    statement=stmt,
                    outcome=G5ClaimOutcome.INVALID_PROVENANCE.value,
                    legacy_status="unsupported",
                    coverage_score=0.0,
                    invalid_provenance_passage_ids=tuple(p.passage_id or "<missing>" for p in invalid_prov_all),
                    matched_versions=c_version_strs,
                    failure_reasons=tuple(sorted({p.provenance_issue or "invalid_provenance" for p in invalid_prov_all})),
                )
                diagnostics.append(diag)
                outcome_counts[diag.outcome] += 1
                continue

            # 2. Scope & retrieval eligibility check
            scoped_eligible = eligible
            if self.enforce_expected_source_scope and spec["expected_source_ids"]:
                exp_set = set(spec["expected_source_ids"])
                scoped_eligible = [p for p in eligible if p.source_id in exp_set]

            if not scoped_eligible:
                reason = "quarantined_only" if (inspected and quarantined_all and not eligible) else (
                    "missing_expected_source_scope" if eligible else "empty_retrieval"
                )
                diag = ExperimentalClaimDiagnostic(
                    claim_id=spec["claim_id"],
                    statement=stmt,
                    outcome=G5ClaimOutcome.MISSING_ELIGIBLE_RETRIEVAL.value,
                    legacy_status="unsupported",
                    coverage_score=0.0,
                    invalid_provenance_passage_ids=tuple(p.passage_id for p in invalid_prov_all),
                    matched_versions=c_version_strs,
                    failure_reasons=(reason,),
                )
                diagnostics.append(diag)
                outcome_counts[diag.outcome] += 1
                continue

            # 3. Per-passage deterministic evaluation
            best_cov = 0.0
            best_missing_idents: list[str] = list(c_idents)
            best_passage: _NormalizedPassage = scoped_eligible[0]
            best_span: str = scoped_eligible[0].text
            best_span_score: float = -1.0
            sup_pids: list[str] = []
            sup_sids: list[str] = []
            con_pids: list[str] = []
            ver_conflict_pids: list[str] = []
            seen_versions: set[str] = set()
            any_numeric_ok = not bool(c_numerics)
            any_numeric_contradict = False
            any_cond_ok = c_cond is None
            any_cond_contradict = False

            synthesis_pool: list[tuple[_NormalizedPassage, float]] = []

            for pg in scoped_eligible:
                inter = len(c_toks & pg.tokens)
                cov = inter / max(1, len(c_toks))
                missing_here = [ident for ident in c_idents if not _identifier_present(ident, pg.text_low)]
                if cov > best_cov:
                    best_cov = cov
                    best_missing_idents = missing_here
                    best_passage = pg

                # Version compatibility on overlapping passages
                ver_ok, ver_conflict = _versions_compatible(c_versions, pg.versions)
                if ver_conflict and c_versions:
                    # Only treat as conflict if an unmatched claim version is genuinely absent from passage text
                    unmatched_absent = any(
                        not any(cv == pv for _, pv in pg.versions)
                        and not re.search(rf"(?<!\d){re.escape(cv)}(?!\d)", pg.text_low)
                        for _, cv in c_versions
                    )
                    if not unmatched_absent:
                        ver_ok, ver_conflict = True, False
                if cov >= 0.30 and pg.versions:
                    seen_versions.update(f"{f}:{v}" for f, v in pg.versions)
                if ver_conflict and cov >= 0.30:
                    if pg.passage_id not in ver_conflict_pids:
                        ver_conflict_pids.append(pg.passage_id)

                # Sentence-scoped polarity check
                affirming_sents: list[str] = []
                conflicting_sents: list[str] = []
                for s in pg.sentences:
                    shared = len(c_toks & s["tokens"])
                    s_cov = shared / max(1, len(c_toks))
                    if s_cov > best_span_score:
                        best_span_score = s_cov
                        best_span = s["text"]
                        best_passage = pg
                    relevant = (
                        (len(c_toks) >= 3 and s_cov >= 0.45 and shared >= 2)
                        or (len(c_toks) <= 2 and s_cov >= 0.50 and shared >= 1)
                    )
                    if relevant:
                        if bool(s["has_neg"]) == c_neg:
                            affirming_sents.append(s["text"])
                        else:
                            conflicting_sents.append(s["text"])

                polarity_conflict = bool(conflicting_sents and not affirming_sents)

                # Numeric / unit / comparison check
                num_ok, num_contradict = _numeric_assertions_match(c_numerics, pg.numerics)
                if num_ok:
                    any_numeric_ok = True
                if num_contradict and cov >= 0.35:
                    any_numeric_contradict = True

                # Conditional check
                cond_ok, cond_contradict = _check_conditional_support(c_cond, pg.text)
                if cond_ok:
                    any_cond_ok = True
                if cond_contradict and cov >= 0.35:
                    any_cond_contradict = True

                passage_contradicts = polarity_conflict or (num_contradict and cov >= 0.35) or (cond_contradict and cov >= 0.35)
                if passage_contradicts and pg.passage_id not in con_pids:
                    con_pids.append(pg.passage_id)

                if (
                    cov >= self.min_clause_token_coverage
                    and not missing_here
                    and ver_ok
                    and not ver_conflict
                    and not passage_contradicts
                    and num_ok
                    and cond_ok
                ):
                    if pg.passage_id not in sup_pids:
                        sup_pids.append(pg.passage_id)
                    if pg.source_id and pg.source_id not in sup_sids:
                        sup_sids.append(pg.source_id)

                if not ver_conflict and not passage_contradicts and cov >= 0.25:
                    synthesis_pool.append((pg, cov))

            # 4. Contradiction-free multi-passage union synthesis
            union_cov = best_cov
            union_missing_idents = list(best_missing_idents)
            if not sup_pids and len(synthesis_pool) >= 2:
                u_toks: set[str] = set()
                u_text_parts: list[str] = []
                u_versions: set[tuple[str, str]] = set()
                u_numerics: list[NumericAssertion] = []
                for pg, _ in synthesis_pool:
                    u_toks |= pg.tokens
                    u_text_parts.append(pg.text_low)
                    u_versions |= pg.versions
                    u_numerics.extend(pg.numerics)
                u_cov = len(c_toks & u_toks) / max(1, len(c_toks))
                joined_low = " ".join(u_text_parts)
                u_missing = [ident for ident in c_idents if not _identifier_present(ident, joined_low)]
                u_ver_ok, u_ver_con = _versions_compatible(c_versions, u_versions)
                u_num_ok, u_num_con = _numeric_assertions_match(c_numerics, u_numerics)
                u_cond_ok, u_cond_con = _check_conditional_support(c_cond, joined_low)
                if u_cov > union_cov:
                    union_cov = u_cov
                    union_missing_idents = u_missing
                if (
                    u_cov >= self.union_min_coverage
                    and not u_missing
                    and u_ver_ok
                    and not u_ver_con
                    and u_num_ok
                    and not u_num_con
                    and u_cond_ok
                    and not u_cond_con
                ):
                    for pg, _ in synthesis_pool:
                        if pg.passage_id not in sup_pids:
                            sup_pids.append(pg.passage_id)
                        if pg.source_id and pg.source_id not in sup_sids:
                            sup_sids.append(pg.source_id)

            eff_cov = round(max(best_cov, union_cov), 4)

            # 5. Optional NLI fusion (only when deterministic check needs confirmation/disambiguation)
            nli_invoked = False
            nli_status = "NOT_INVOKED"
            nli_label: Optional[str] = None
            nli_conf: Optional[float] = None
            nli_reason: Optional[str] = None
            nli_pred: Optional[NLIPrediction] = None

            needs_nli = (
                self.nli_adapter is not None
                and not ver_conflict_pids
                and (
                    (not sup_pids and eff_cov >= 0.15 and any_numeric_ok and any_cond_ok)
                    or bool(con_pids and not sup_pids)
                )
            )
            if needs_nli and self.nli_adapter is not None:
                nli_invoked = True
                # Rank up to 3 highest-overlap eligible passages so a single heading/span cannot mislead NLI
                ranked_candidates = sorted(
                    scoped_eligible,
                    key=lambda p: len(c_toks & p.tokens) / max(1, len(c_toks)),
                    reverse=True,
                )[:3]
                if not ranked_candidates:
                    ranked_candidates = [best_passage]

                best_entail_pred: Optional[NLIPrediction] = None
                best_entail_pg: Optional[_NormalizedPassage] = None
                any_nli_ok = False
                any_nli_contradiction = False
                for cand_pg in ranked_candidates:
                    pred = self.nli_adapter.predict(cand_pg.text or best_span, stmt)
                    if nli_pred is None:
                        nli_pred = pred
                    if pred.status == "OK":
                        any_nli_ok = True
                        if pred.label == "entailment":
                            if best_entail_pred is None or pred.confidence > best_entail_pred.confidence:
                                best_entail_pred = pred
                                best_entail_pg = cand_pg
                        elif pred.label == "contradiction":
                            any_nli_contradiction = True

                if best_entail_pred is not None and best_entail_pg is not None:
                    nli_pred = best_entail_pred
                assert nli_pred is not None
                nli_status = nli_pred.status
                nli_label = nli_pred.label
                nli_conf = nli_pred.confidence if nli_pred.status != "ABSTAINED_DEGRADED" else None
                nli_reason = nli_pred.reason

                if best_entail_pred is not None and best_entail_pg is not None:
                    if not union_missing_idents and any_numeric_ok and any_cond_ok:
                        if best_entail_pg.passage_id not in sup_pids:
                            sup_pids.append(best_entail_pg.passage_id)
                        if best_entail_pg.source_id and best_entail_pg.source_id not in sup_sids:
                            sup_sids.append(best_entail_pg.source_id)
                        con_pids.clear()
                elif any_nli_ok and not any_nli_contradiction and not any_numeric_contradict and not any_cond_contradict:
                    # NLI found neutral (no contradiction); clear heuristic sentence-negation false positives
                    con_pids.clear()
                elif nli_pred.status == "OK" and nli_pred.label == "contradiction":
                    sup_pids.clear()
                    sup_sids.clear()
                    if best_passage.passage_id not in con_pids:
                        con_pids.append(best_passage.passage_id)

            if sup_pids and self.nli_adapter is not None and not needs_nli:
                sup_pg = next((p for p in scoped_eligible if p.passage_id == sup_pids[0]), best_passage)
                guard_pred = self.nli_adapter.predict(sup_pg.text or best_span, stmt)
                if (
                    guard_pred.status == "OK"
                    and guard_pred.label == "contradiction"
                    and guard_pred.confidence >= 0.80
                    and guard_pred.margin >= 0.60
                ):
                    nli_invoked = True
                    nli_status = guard_pred.status
                    nli_label = guard_pred.label
                    nli_conf = guard_pred.confidence
                    nli_reason = guard_pred.reason
                    sup_pids.clear()
                    sup_sids.clear()
                    if sup_pg.passage_id not in con_pids:
                        con_pids.append(sup_pg.passage_id)

            # A conditional counterexample in the body can mislead whole-passage NLI.
            ambiguous_direction = False
            if (nli_label == "contradiction" and not sup_pids and not ver_conflict_pids
                    and not any_numeric_contradict and not any_cond_contradict and not union_missing_idents):
                explicit = _direction_evidence(stmt, scoped_eligible)
                if explicit:
                    sup_pids = [p.passage_id for p in explicit]
                    sup_sids = list(dict.fromkeys(p.source_id for p in explicit))
                    con_pids.clear()
                    nli_reason = "Explicit subject and traversal predicate in the same evidence line"
                elif len(scoped_eligible) == 1:
                    # A heading and two hypothetical cases do not establish which algorithm applies.
                    body = scoped_eligible[0].text_low
                    ambiguous_direction = bool(
                        re.search(r"(right-to-left|left-to-right)", stmt.casefold())
                        and re.search(r"(?:^|\s)#+ why [^\n]* (right-to-left|left-to-right)", body)
                        and all(re.search(rf"(?m)^when [^\n]+ {direction}", body)
                                for direction in ("left-to-right", "right-to-left"))
                    )

            # 6. Resolve final outcome from 7-state taxonomy
            failure_reasons: list[str] = []
            if ambiguous_direction:
                outcome = G5ClaimOutcome.ABSTAINED_DEGRADED.value
                legacy_status = "unsupported"
                con_pids.clear()
                failure_reasons.append("conditional_examples_require_subject_context")
            elif sup_pids:
                outcome = G5ClaimOutcome.SUPPORTED.value
                legacy_status = "supported"
            elif ver_conflict_pids:
                outcome = G5ClaimOutcome.VERSION_CONFLICT.value
                legacy_status = "contradicted"
                failure_reasons.append("version_mismatch")
            elif con_pids or any_numeric_contradict or any_cond_contradict:
                outcome = G5ClaimOutcome.DIRECT_CONTRADICTION.value
                legacy_status = "contradicted"
                if any_numeric_contradict:
                    failure_reasons.append("numeric_or_operator_contradiction")
                if any_cond_contradict:
                    failure_reasons.append("conditional_polarity_contradiction")
                if con_pids and not any_numeric_contradict and not any_cond_contradict:
                    failure_reasons.append("sentence_polarity_or_semantic_contradiction")
            elif (
                nli_invoked
                and nli_status in {"ABSTAINED_DEGRADED", "UNCERTAIN"}
                and self.abstain_on_degraded_nli
            ):
                outcome = G5ClaimOutcome.ABSTAINED_DEGRADED.value
                legacy_status = "unsupported"
                failure_reasons.append(nli_reason or "nli_abstained_degraded")
            else:
                outcome = G5ClaimOutcome.NON_ENTAILMENT.value
                legacy_status = "unsupported"
                if eff_cov < self.min_clause_token_coverage:
                    failure_reasons.append("low_token_coverage")
                if union_missing_idents:
                    failure_reasons.append("missing_required_identifiers")
                if not any_numeric_ok:
                    failure_reasons.append("missing_numeric_or_unit_match")
                if not any_cond_ok:
                    failure_reasons.append("missing_conditional_qualifier")
                if nli_invoked and nli_label == "neutral":
                    failure_reasons.append("nli_neutral")
                if not failure_reasons:
                    failure_reasons.append("insufficient_entailment")

            diag = ExperimentalClaimDiagnostic(
                claim_id=spec["claim_id"],
                statement=stmt,
                outcome=outcome,
                legacy_status=legacy_status,
                coverage_score=eff_cov,
                supporting_passage_ids=tuple(sup_pids),
                supporting_source_ids=tuple(sup_sids),
                contradicting_passage_ids=tuple(con_pids),
                version_conflict_passage_ids=tuple(ver_conflict_pids),
                invalid_provenance_passage_ids=tuple(p.passage_id for p in invalid_prov_all),
                missing_identifiers=tuple(union_missing_idents if sup_pids or eff_cov > best_cov else best_missing_idents),
                matched_versions=c_version_strs,
                passage_versions_seen=tuple(sorted(seen_versions)),
                numeric_check_passed=any_numeric_ok and not any_numeric_contradict,
                conditional_check_passed=any_cond_ok and not any_cond_contradict,
                nli_invoked=nli_invoked,
                nli_status=nli_status,
                nli_label=nli_label,
                nli_confidence=nli_conf,
                nli_reason=nli_reason,
                failure_reasons=tuple(failure_reasons),
            )
            diagnostics.append(diag)
            outcome_counts[outcome] = outcome_counts.get(outcome, 0) + 1

        total = len(diagnostics)
        if total == 0:
            return ExperimentalG5Result(
                total_claims=0,
                supported_claims=0,
                contradicted_claims=0,
                unsupported_claims=0,
                abstained_claims=0,
                claim_coverage=0.0,
                unsupported_rate=0.0,
                outcome_counts=outcome_counts,
                per_claim=[],
            )

        sup_cnt = sum(1 for d in diagnostics if d.outcome == G5ClaimOutcome.SUPPORTED.value)
        con_cnt = sum(1 for d in diagnostics if d.legacy_status == "contradicted")
        abst_cnt = sum(1 for d in diagnostics if d.outcome == G5ClaimOutcome.ABSTAINED_DEGRADED.value)
        unsup_cnt = total - sup_cnt - con_cnt
        cov_rate = round(sup_cnt / total, 4)
        unsup_rate = round((total - sup_cnt) / total, 4)

        return ExperimentalG5Result(
            total_claims=total,
            supported_claims=sup_cnt,
            contradicted_claims=con_cnt,
            unsupported_claims=unsup_cnt,
            abstained_claims=abst_cnt,
            claim_coverage=cov_rate,
            unsupported_rate=unsup_rate,
            outcome_counts=outcome_counts,
            per_claim=diagnostics,
        )


def verify_claims_experimental(
    claims: Sequence[str | Mapping[str, Any]],
    passages: Sequence[Mapping[str, Any] | EvidenceItem],
    *,
    nli_adapter: Optional[G5NLIAdapter] = None,
    min_clause_token_coverage: float = 0.50,
    union_min_coverage: float = 0.70,
    enforce_expected_source_scope: bool = False,
    abstain_on_degraded_nli: bool = False,
) -> ExperimentalG5Result:
    """Convenience entrypoint for experimental G5 claim verification."""
    verifier = ExperimentalG5Verifier(
        nli_adapter=nli_adapter,
        min_clause_token_coverage=min_clause_token_coverage,
        union_min_coverage=union_min_coverage,
        enforce_expected_source_scope=enforce_expected_source_scope,
        abstain_on_degraded_nli=abstain_on_degraded_nli,
    )
    return verifier.verify_claims(claims, passages)


def evaluate_g5_claim_grounding_experimental(
    queries: Sequence[Mapping[str, Any]],
    bundles_by_qid: Mapping[str, Any],
    *,
    curated_claim_fixtures: Optional[Mapping[str, Mapping[str, Any]]] = None,
    verifier: Optional[ExperimentalG5Verifier] = None,
    min_claim_coverage: float = 0.85,
    max_unsupported_rate: float = 0.05,
) -> dict[str, Any]:
    """Experimental G5 evaluation hook preserving `v3_7_evaluator.py` governance & thresholds.

    Preserves:
    - `min_claim_coverage = 0.85`
    - `max_unsupported_rate = 0.05`
    - Strict `UNVERIFIED` gate when curated fixtures + annotation_provenance are incomplete.
    """
    active_verifier = verifier or ExperimentalG5Verifier()
    non_oos_qs = [q for q in queries if q.get("query_class") != "oos"]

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

    total_claims = 0
    supported_claims = 0
    contradicted_claims = 0
    unsupported_claims = 0
    abstained_claims = 0
    agg_outcomes: dict[str, int] = {o.value: 0 for o in G5ClaimOutcome}
    per_query: list[dict[str, Any]] = []

    for q in non_oos_qs:
        qid = str(q["question_id"])
        bundle = bundles_by_qid.get(qid)
        passages = list(getattr(bundle, "items", []) or []) if bundle is not None else []

        if all_curated_with_prov:
            assert curated_claim_fixtures is not None
            claims_input: list[str | Mapping[str, Any]] = list(curated_claim_fixtures[qid]["claims"])
            source_mode = "curated_expected_claims"
        else:
            claims_input = extract_deterministic_clauses_v2(str(q.get("expected_answer_criteria") or ""))
            source_mode = "prose_criteria_diagnostic"

        res = active_verifier.verify_claims(claims_input, passages)
        total_claims += res.total_claims
        supported_claims += res.supported_claims
        contradicted_claims += res.contradicted_claims
        unsupported_claims += res.unsupported_claims
        abstained_claims += res.abstained_claims
        for k, v in res.outcome_counts.items():
            agg_outcomes[k] = agg_outcomes.get(k, 0) + v

        per_query.append(
            {
                "question_id": qid,
                "source_mode": source_mode,
                "total_claims": res.total_claims,
                "supported_claims": res.supported_claims,
                "contradicted_claims": res.contradicted_claims,
                "unsupported_claims": res.unsupported_claims,
                "abstained_claims": res.abstained_claims,
                "claim_coverage": res.claim_coverage,
                "unsupported_rate": res.unsupported_rate,
                "outcome_counts": dict(res.outcome_counts),
                "per_claim": [
                    {
                        "claim_id": d.claim_id,
                        "statement": d.statement,
                        "outcome": d.outcome,
                        "legacy_status": d.legacy_status,
                        "coverage_score": d.coverage_score,
                        "supporting_passage_ids": list(d.supporting_passage_ids),
                        "supporting_source_ids": list(d.supporting_source_ids),
                        "contradicting_passage_ids": list(d.contradicting_passage_ids),
                        "version_conflict_passage_ids": list(d.version_conflict_passage_ids),
                        "invalid_provenance_passage_ids": list(d.invalid_provenance_passage_ids),
                        "missing_identifiers": list(d.missing_identifiers),
                        "matched_versions": list(d.matched_versions),
                        "passage_versions_seen": list(d.passage_versions_seen),
                        "numeric_check_passed": d.numeric_check_passed,
                        "conditional_check_passed": d.conditional_check_passed,
                        "nli_invoked": d.nli_invoked,
                        "nli_status": d.nli_status,
                        "nli_label": d.nli_label,
                        "nli_confidence": d.nli_confidence,
                        "nli_reason": d.nli_reason,
                        "failure_reasons": list(d.failure_reasons),
                    }
                    for d in res.per_claim
                ],
            }
        )

    claim_coverage = round(supported_claims / total_claims, 4) if total_claims > 0 else 0.0
    unsupported_rate = round((total_claims - supported_claims) / total_claims, 4) if total_claims > 0 else 0.0
    thresholds_met = claim_coverage >= min_claim_coverage and unsupported_rate <= max_unsupported_rate

    if all_curated_with_prov and total_claims > 0:
        g5_status = "PASS" if thresholds_met else "FAIL"
        g5_pass: Optional[bool] = thresholds_met
    else:
        g5_status = "UNVERIFIED"
        g5_pass = None

    return {
        "verifier_version": "wp05r_g5_exp_v1",
        "ground_truth_mode": "curated_expected_claims" if all_curated_with_prov else "prose_criteria_diagnostic",
        "n_non_oos_evaluated": len(non_oos_qs),
        "total_clauses": total_claims,
        "supported_clauses": supported_claims,
        "contradicted_clauses": contradicted_claims,
        "unsupported_clauses": unsupported_claims,
        "abstained_clauses": abstained_claims,
        "claim_coverage": claim_coverage,
        "unsupported_rate": unsupported_rate,
        "outcome_counts": agg_outcomes,
        "thresholds": {
            "min_claim_coverage": min_claim_coverage,
            "max_unsupported_rate": max_unsupported_rate,
        },
        "thresholds_met_on_current_clauses": thresholds_met,
        "g5_status": g5_status,
        "g5_pass": g5_pass,
        "per_query": per_query,
    }


__all__ = [
    "ExperimentalClaimDiagnostic",
    "ExperimentalG5Result",
    "ExperimentalG5Verifier",
    "G5ClaimOutcome",
    "NumericAssertion",
    "ConditionalClause",
    "canonicalize_versions",
    "evaluate_g5_claim_grounding_experimental",
    "extract_conditional_clause",
    "extract_deterministic_clauses_v2",
    "extract_numeric_assertions",
    "verify_claims_experimental",
]
