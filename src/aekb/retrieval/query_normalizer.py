"""Engineering-aware query normalizer preserving code symbols, operators, equations, and edition hints (W2)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("scope_op", re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)+")),
    ("arrow_op", re.compile(r"(?:->|=>)")),
    ("cmp_op", re.compile(r"(?:==|!=|<=|>=)")),
    ("lang_token", re.compile(r"(?:\b[Cc]\+\+|\b[CcFf]#)")),
    ("big_o", re.compile(r"\bO\([^)\n]{1,30}\)")),
    ("latex_cmd", re.compile(r"\\[A-Za-z]+")),
    ("snake_ident", re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")),
    ("camel_ident", re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)+\b")),
    ("std_code", re.compile(r"\b(?:HTTP\s*\d{3}|RFC\s*\d{3,5}|CVE-\d{4}-\d+|OWASP(?:\s+[A-Z0-9-]+)?)\b", re.IGNORECASE)),
)

_EDITION_HINT_RE = re.compile(
    r"\b(\d+(?:st|nd|rd|th)\s+edition|(?:19|20)\d{2}\s+edition|edition\s+\d+|v\d+(?:\.\d+)?|es20\d{2}|postgresql\s*\d+|python\s*\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)

_FTS_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "between", "by", "can", "do",
    "for", "from", "how", "i", "in", "is", "it", "of", "on", "or", "should",
    "that", "the", "this", "to", "use", "using", "vs", "was", "we", "what",
    "when", "where", "which", "who", "why", "with",
})

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_RAW_LANG_NORM = (
    (re.compile(r"(?<![A-Za-z0-9_])[Cc]\+\+(?![A-Za-z0-9_])"), "C++ cpp"),
    (re.compile(r"(?<![A-Za-z0-9_])[Cc]#(?![A-Za-z0-9_])"), "C# csharp"),
    (re.compile(r"(?<![A-Za-z0-9_])[Ff]#(?![A-Za-z0-9_])"), "F# fsharp"),
)


@dataclass(frozen=True)
class NormalizedQuery:
    """Deterministic engineering query normalization output."""

    raw_query: str
    normalized_text: str
    fts_match_query: str
    fts_or_query: str
    dense_query_text: str
    detected_symbols: tuple[str, ...]
    has_code_or_math: bool
    edition_hint: Optional[str]


def _extract_fts_tokens(text: str, *, preserve_repeats: bool = False) -> list[str]:
    expanded = text
    for pat, repl in _RAW_LANG_NORM:
        expanded = pat.sub(repl, expanded)
    # Also decompose ::, ->, =>, / and camelCase subparts gently while retaining full snake/identifier tokens
    raw_tokens = _TOKEN_RE.findall(expanded)
    tokens: list[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        low = tok.lower()
        if len(low) <= 1 and not low.isdigit():
            continue
        if low in _FTS_STOPWORDS:
            continue
        if preserve_repeats or low not in seen:
            seen.add(low)
            tokens.append(low)
        # Split underscores so FTS5 unicode61 (which treats '_' as separator by default) matches all segments cleanly
        if "_" in low:
            for part in low.split("_"):
                if len(part) >= 2 and part not in _FTS_STOPWORDS and (preserve_repeats or part not in seen):
                    seen.add(part)
                    tokens.append(part)
    return tokens


def _quote_fts_token(token: str) -> str:
    escaped = token.replace('"', '""')
    return f'"{escaped}"'


def normalize_engineering_query(query: str, query_prefix: str = "query: ") -> NormalizedQuery:
    """Normalize query preserving symbols, code syntax, equations, and safe FTS5 terms."""
    raw = query or ""
    normalized_text = " ".join(raw.split())

    detected: list[str] = []
    seen_sym: set[str] = set()
    for _, pat in _SYMBOL_PATTERNS:
        for m in pat.finditer(normalized_text):
            val = m.group(0).strip()
            if val and val not in seen_sym:
                seen_sym.add(val)
                detected.append(val)

    has_code_or_math = bool(detected) or any(ch in normalized_text for ch in "{}()[];=<>\\`")
    ed_match = _EDITION_HINT_RE.search(normalized_text)
    edition_hint = ed_match.group(1) if ed_match else None

    tokens = _extract_fts_tokens(normalized_text, preserve_repeats=False)
    repeat_tokens = _extract_fts_tokens(normalized_text, preserve_repeats=True)
    if not tokens:
        # Fallback if all tokens were stopwords (e.g., short query)
        tokens = [t.lower() for t in _TOKEN_RE.findall(normalized_text) if t]
        repeat_tokens = list(tokens)

    quoted_unique = [_quote_fts_token(t) for t in tokens[:16]]
    quoted_or = [_quote_fts_token(t) for t in repeat_tokens[:16]]
    if len(quoted_unique) <= 4:
        fts_match_query = " AND ".join(quoted_unique)
    else:
        fts_match_query = " OR ".join(quoted_or)
    fts_or_query = " OR ".join(quoted_or)

    prefix = query_prefix or ""
    if prefix and normalized_text.startswith(prefix):
        dense_query_text = normalized_text
    else:
        dense_query_text = f"{prefix}{normalized_text}" if normalized_text else prefix

    return NormalizedQuery(
        raw_query=raw,
        normalized_text=normalized_text,
        fts_match_query=fts_match_query,
        fts_or_query=fts_or_query,
        dense_query_text=dense_query_text,
        detected_symbols=tuple(detected),
        has_code_or_math=has_code_or_math,
        edition_hint=edition_hint,
    )


__all__ = ["NormalizedQuery", "normalize_engineering_query"]
