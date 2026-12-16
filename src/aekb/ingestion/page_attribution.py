"""Shared PDF page-start attribution and unreliable-marker detection for AEKB ingestion and indexing."""

from __future__ import annotations

import re
from typing import Mapping, Optional, Sequence

PAGE_MARKER_RE = re.compile(
    r"(?:<!--\s*page\s*(\d+)\s*-->|^#{1,4}\s*Page\s*(\d+)\b)",
    re.IGNORECASE | re.MULTILINE,
)
PAGE_ONE_MARKER_RE = re.compile(
    r"(?:<!--\s*page\s*1\s*-->|^#{1,4}\s*Page\s*1\b)",
    re.IGNORECASE | re.MULTILINE,
)
LEADING_HEADING_LINE_RE = re.compile(r"^\s*#{1,6}\s+[^\n]*$", re.MULTILINE)
BODY_WORD_RE = re.compile(r"[A-Za-z0-9]{2,}")


def has_unreliable_restarting_page_markers(
    files_to_chunks: Mapping[str, Sequence[str]],
) -> bool:
    """Detect chaptered sources whose markers restart at Page 1 across multiple chapter files."""
    if len(files_to_chunks) < 2:
        return False
    page_one_files = sum(
        1
        for chunks in files_to_chunks.values()
        if any(PAGE_ONE_MARKER_RE.search(txt) for txt in chunks)
    )
    return page_one_files >= 2


def attribute_pages_for_ordered_chunks(
    chunk_texts: Sequence[str],
    *,
    initial_page: Optional[int] = None,
) -> list[tuple[Optional[int], Optional[int]]]:
    """Compute verified (page_start, page_end) per ordered chunk using start-of-content rules.

    Rules enforced:
    1. Chunks in a file with no page markers (and no initial active page) stay `(None, None)`.
    2. Unreliable marker sequences (non-positive numbers or large backward jumps) yield `(None, None)`.
    3. If a chunk begins with substantive body prose (`>= 3` words excluding Markdown headings) before its
       first `<!-- page N -->` marker, `page_start` resolves to the active preceding page (or `N - 1`),
       not `N`.
    4. If a trailing marker has `0` body words after it, it marks the page transition after the chunk's
       final content rather than extending `page_end` onto an unrepresented next page.
    """
    n_chunks = len(chunk_texts)
    if n_chunks == 0:
        return []

    chunk_matches: list[list[re.Match[str]]] = [
        list(PAGE_MARKER_RE.finditer(txt or "")) for txt in chunk_texts
    ]
    has_any_marker = any(chunk_matches)
    if not has_any_marker and initial_page is None:
        return [(None, None)] * n_chunks

    # Validate marker monotonicity across ordered chunks (allow 1-page overlap repetition).
    prev_max: Optional[int] = initial_page
    for matches in chunk_matches:
        if not matches:
            continue
        pages = [int(m.group(1) or m.group(2)) for m in matches]
        if any(p <= 0 for p in pages):
            return [(None, None)] * n_chunks
        if prev_max is not None and min(pages) < (prev_max - 1):
            return [(None, None)] * n_chunks
        # Allow local jitter? Still require non-decreasing progression within a chunk (-1 for overlap edge).
        for i in range(1, len(pages)):
            if pages[i] < pages[i - 1] - 1:
                return [(None, None)] * n_chunks
        prev_max = max(pages) if prev_max is None else max(prev_max, max(pages))

    spans: list[tuple[Optional[int], Optional[int]]] = []
    active_page: Optional[int] = initial_page

    for txt, matches in zip(chunk_texts, chunk_matches):
        if not matches:
            if active_page is not None:
                spans.append((active_page, active_page))
            else:
                spans.append((None, None))
            continue

        pages = [int(m.group(1) or m.group(2)) for m in matches]
        first_m = matches[0]
        last_m = matches[-1]
        prefix = LEADING_HEADING_LINE_RE.sub(" ", (txt or "")[: first_m.start()])
        words_before = len(BODY_WORD_RE.findall(prefix))
        words_after_last = len(BODY_WORD_RE.findall((txt or "")[last_m.end() :]))

        if words_before >= 3:
            if active_page is not None and active_page < pages[0]:
                p_start = active_page
            elif pages[0] > 1:
                p_start = pages[0] - 1
            else:
                p_start = 1
        else:
            p_start = pages[0]

        if words_after_last == 0 and p_start < pages[-1]:
            if len(pages) >= 2:
                p_end = max(p_start, pages[-2])
            else:
                p_end = max(p_start, pages[-1] - 1)
        else:
            p_end = max(p_start, max(pages))

        spans.append((p_start, p_end))
        active_page = pages[-1]

    return spans


__all__ = [
    "PAGE_MARKER_RE",
    "PAGE_ONE_MARKER_RE",
    "attribute_pages_for_ordered_chunks",
    "has_unreliable_restarting_page_markers",
]
