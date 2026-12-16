"""Deterministic engineering query classification and policy router (WP-2.1 / WP-2.2B)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from aekb.retrieval.query_normalizer import NormalizedQuery

QUERY_CLASS_EXACT_SYMBOL = "exact_symbol"
QUERY_CLASS_EDITION_COMPARISON = "edition_comparison"
QUERY_CLASS_MULTI_HOP_DIAGNOSTIC = "multi_hop_diagnostic"
QUERY_CLASS_CONCEPTUAL_GENERAL = "conceptual_general"

VALID_QUERY_CLASSES: frozenset[str] = frozenset(
    {
        QUERY_CLASS_EXACT_SYMBOL,
        QUERY_CLASS_EDITION_COMPARISON,
        QUERY_CLASS_MULTI_HOP_DIAGNOSTIC,
        QUERY_CLASS_CONCEPTUAL_GENERAL,
    }
)

_EDITION_COMPARISON_RE = re.compile(
    r"\b(?:\d+(?:st|nd|rd|th)\s+(?:internet\s+)?edition|(?:19|20)\d{2}\s+edition|"
    r"edition\s+\d+|volume\s+\d+|v\d+(?:\.\d+)?|es20\d{2}|postgresql\s*\d+|python\s*\d+(?:\.\d+)?|"
    r"vs\.?|versus|compare|comparison|differences?\s+between|older|newer|"
    r"superseded|deprecated\s+in)\b",
    re.IGNORECASE,
)

# Standalone lexical words like "cascade" and "tradeoff" are excluded to prevent
# false multi-hop triggers pending validated multi-hop development ground truth.
_MULTI_HOP_DIAGNOSTIC_RE = re.compile(
    r"\b(?:troubleshoot|diagnos(?:e|is|tic)|root\s+cause|debug|why\s+does|why\s+is|"
    r"failure\s+mode|how\s+does\s+.+\s+affect|interact(?:ion|s)?\s+between|"
    r"end-to-end|when\s+both|reconcile)\b",
    re.IGNORECASE,
)

# Unambiguous code/syntax expressions only: excludes pure math function notation
# such as T(n), f(n), or P(A|B) unless a dotted/snake_case/camelCase call or operator exists.
_QUOTED_OR_CODE_SYNTAX_RE = re.compile(
    r'(?:"[^"\n]{2,}"|`[^`\n]{2,}`|::|->|=>|'
    r'[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*\([^)\n]{0,40}\)|'
    r'(?:[a-z]{2,}_[a-z0-9_]+|[a-z]{2,}[A-Z][a-z][A-Za-z0-9]*)\([^)\n]{0,40}\))'
)

_QUOTED_SPAN_RE = re.compile(r'"([^"\n]{3,80})"|`([^`\n]{3,80})`')
_BIG_O_RE = re.compile(r"^O\([^)\n]{1,30}\)$")
_STRUCTURED_OP_RE = re.compile(r"(?:::|->|=>|\+\+|#|_)")
_INTERNAL_CAMEL_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9]*(?:[a-z0-9][A-Z]|[A-Z][a-z])[A-Za-z0-9]*$"
)
_CVE_RE = re.compile(r"^CVE-\d{4}-\d+$", re.IGNORECASE)

# Generic technology, product, framework, and concept proper nouns that cause
# broad candidate pollution when matched verbatim without structured syntax.
GENERIC_EXACT_MATCH_EXCLUSIONS: frozenset[str] = frozenset(
    {
        "api", "asyncio", "css", "dataframe", "docker", "fastapi", "github", "gitlab",
        "graphql", "grpc", "html", "http", "https", "javascript", "json", "kubernetes",
        "langchain", "nosql", "openapi", "owasp", "pandas", "polars", "postgres",
        "postgresql", "pydantic", "python", "pytorch", "react", "redis", "rest",
        "saas", "sql", "sqlalchemy", "sqlite", "tensorflow", "typescript", "yaml",
    }
)


def is_mixed_case_camel_symbol(token: str) -> bool:
    """Return True if token is an unquoted mixed-case CamelCase identifier needing case-sensitive match."""
    val = (token or "").strip()
    if not val or any(ch in val for ch in ('"', "`", " ", ":", "-", ">", "=")):
        return False
    return bool(_INTERNAL_CAMEL_RE.match(val)) and any(c.isupper() for c in val) and any(c.islower() for c in val)


def is_eligible_exact_symbol(token: str) -> bool:
    """Return True iff token is an unambiguous structured code/technical symbol."""
    val = (token or "").strip()
    if len(val) < 3:
        return False
    low = val.lower()
    if low in GENERIC_EXACT_MATCH_EXCLUSIONS:
        return False
    if _BIG_O_RE.match(val) or val.startswith("\\"):
        return False
    if _CVE_RE.match(val):
        return True
    if _STRUCTURED_OP_RE.search(val):
        return True
    if _INTERNAL_CAMEL_RE.match(val):
        return True
    return False


def extract_eligible_exact_symbols(
    nq: NormalizedQuery,
    *,
    max_terms: int = 6,
) -> tuple[str, ...]:
    """Extract qualified structured exact-match terms, excluding generic nouns & math notation."""
    terms: list[str] = []
    seen: set[str] = set()

    for sym in nq.detected_symbols or ():
        val = sym.strip()
        if not is_eligible_exact_symbol(val):
            continue
        if val.lower() not in seen:
            seen.add(val.lower())
            terms.append(val)

    raw = nq.raw_query or nq.normalized_text or ""
    for m in _QUOTED_SPAN_RE.finditer(raw):
        phrase = (m.group(1) or m.group(2) or "").strip()
        if len(phrase) < 3 or phrase.lower() in GENERIC_EXACT_MATCH_EXCLUSIONS:
            continue
        if _BIG_O_RE.match(phrase):
            continue
        if phrase.lower() not in seen:
            seen.add(phrase.lower())
            terms.append(phrase)

    return tuple(terms[: max(1, int(max_terms))])


@dataclass(frozen=True)
class QueryPolicyDecision:
    """Deterministic routing classification and inspectable policy trace."""

    query_class: str
    recommended_channels: tuple[str, ...]
    policy_trace: dict[str, Any] = field(default_factory=dict)


def classify_query(nq: NormalizedQuery) -> QueryPolicyDecision:
    """Deterministically classify a normalized query into one of four policy classes."""
    t0 = time.perf_counter()
    raw = nq.raw_query or nq.normalized_text or ""
    matched_rules: list[str] = []

    try:
        is_edition = bool(nq.edition_hint) or bool(_EDITION_COMPARISON_RE.search(raw))
        if is_edition:
            matched_rules.append(
                "edition_hint" if nq.edition_hint else "edition_comparison_regex"
            )

        eligible_symbols = extract_eligible_exact_symbols(nq)
        has_code_syntax = bool(_QUOTED_OR_CODE_SYNTAX_RE.search(raw))
        has_explicit_symbol = bool(eligible_symbols) or has_code_syntax
        if has_explicit_symbol:
            matched_rules.append(
                "eligible_exact_symbols" if eligible_symbols else "code_syntax_regex"
            )

        is_multi_hop = bool(_MULTI_HOP_DIAGNOSTIC_RE.search(raw))
        if is_multi_hop:
            matched_rules.append("multi_hop_diagnostic_regex")

        if is_edition:
            qclass = QUERY_CLASS_EDITION_COMPARISON
            # Dense-primary without Exact-Match expansion on edition/comparison queries.
            channels: tuple[str, ...] = ("dense",)
            eligible_for_exact: tuple[str, ...] = ()
        elif has_explicit_symbol:
            qclass = QUERY_CLASS_EXACT_SYMBOL
            # Dense-primary with guarded Exact-Match for eligible structured symbols only.
            channels = ("dense", "exact_match")
            eligible_for_exact = eligible_symbols
        elif is_multi_hop:
            qclass = QUERY_CLASS_MULTI_HOP_DIAGNOSTIC
            # Retain B0 hybrid baseline until validated multi-hop ground truth exists.
            channels = ("dense", "bm25")
            eligible_for_exact = ()
        else:
            qclass = QUERY_CLASS_CONCEPTUAL_GENERAL
            channels = ("dense", "bm25")
            matched_rules.append("default_conceptual")
            eligible_for_exact = ()

        routing_ms = round((time.perf_counter() - t0) * 1000.0, 4)
        return QueryPolicyDecision(
            query_class=qclass,
            recommended_channels=channels,
            policy_trace={
                "router_version": "wp2_2b_v1",
                "query_class": qclass,
                "recommended_channels": list(channels),
                "matched_rules": matched_rules,
                "detected_symbols": list(nq.detected_symbols),
                "eligible_exact_symbols": list(eligible_for_exact),
                "has_code_or_math": bool(nq.has_code_or_math),
                "edition_hint": nq.edition_hint,
                "fallback_to_default": False,
                "routing_ms": routing_ms,
            },
        )
    except Exception as exc:
        routing_ms = round((time.perf_counter() - t0) * 1000.0, 4)
        return QueryPolicyDecision(
            query_class=QUERY_CLASS_CONCEPTUAL_GENERAL,
            recommended_channels=("dense", "bm25"),
            policy_trace={
                "router_version": "wp2_2b_v1",
                "query_class": QUERY_CLASS_CONCEPTUAL_GENERAL,
                "recommended_channels": ["dense", "bm25"],
                "matched_rules": ["error_fallback"],
                "detected_symbols": [],
                "eligible_exact_symbols": [],
                "has_code_or_math": False,
                "edition_hint": None,
                "fallback_to_default": True,
                "fallback_reason": f"Router error fallback: {exc}",
                "routing_ms": routing_ms,
            },
        )


__all__ = [
    "GENERIC_EXACT_MATCH_EXCLUSIONS",
    "QUERY_CLASS_CONCEPTUAL_GENERAL",
    "QUERY_CLASS_EDITION_COMPARISON",
    "QUERY_CLASS_EXACT_SYMBOL",
    "QUERY_CLASS_MULTI_HOP_DIAGNOSTIC",
    "QueryPolicyDecision",
    "VALID_QUERY_CLASSES",
    "classify_query",
    "extract_eligible_exact_symbols",
    "is_eligible_exact_symbol",
    "is_mixed_case_camel_symbol",
]
