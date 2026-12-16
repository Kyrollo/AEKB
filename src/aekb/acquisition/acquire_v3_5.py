"""V3.5 Open Textbook, Technical Book & Handbook Acquisition Pipeline.

Downloads genuine full-text resources into standardized book directories under
36-WAVE5-MASSIVE-BOOK-ACQUISITION/library/books/, extracts raw content into clean
Markdown chapters + TOC.md + FULL_BOOK.md + metadata.json + LICENSE_AND_ACCESS.md,
and enforces UNVERIFIED / PUBLIC_ACCESS_RIGHTS_UNVERIFIED without license search.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import io
import json
import re
import shutil
import sqlite3
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import pymupdf
import requests
from bs4 import BeautifulSoup, NavigableString, Tag

from aekb.config import AEKBSettings
from aekb.domain.models import utc_now_iso

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AEKB-V35/1.0"}


def _slugify(text: str, max_len: int = 44) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:max_len].strip("-") or "resource"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _clean_md(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def _word_tokens(text: str) -> int:
    """Count whitespace words plus CJK characters as tokens for validation."""
    ws = len(text.split())
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", text))
    return max(ws, cjk) if cjk > ws else ws


def _extract_heading(text: str, fallback: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            title = s.lstrip("#").strip()
            if title:
                return title[:120]
    return fallback


def _html_to_markdown(html: str, strip_selectors: tuple[str, ...] = ("nav", "header", "footer", "script", "style", "noscript", "aside")) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for sel in strip_selectors:
        for el in soup.find_all(sel):
            el.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    out: list[str] = []

    def walk(node: Tag | NavigableString) -> None:
        if isinstance(node, NavigableString):
            txt = str(node)
            if txt.strip():
                out.append(re.sub(r"[ \t]+", " ", txt))
            return
        if not isinstance(node, Tag):
            return
        name = node.name.lower()
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            lvl = int(name[1])
            txt = " ".join(node.get_text(" ").split())
            if txt:
                out.append(f"\n\n{'#' * lvl} {txt}\n\n")
            return
        if name == "pre":
            code = node.get_text("\n")
            out.append(f"\n\n```\n{code.strip()}\n```\n\n")
            return
        if name == "code":
            txt = node.get_text(" ", strip=True)
            if txt:
                out.append(f"`{txt}`")
            return
        if name in ("p", "blockquote"):
            txt = " ".join(node.get_text(" ").split())
            if txt:
                prefix = "> " if name == "blockquote" else ""
                out.append(f"\n\n{prefix}{txt}\n\n")
            return
        if name == "li":
            txt = " ".join(node.get_text(" ").split())
            if txt:
                out.append(f"\n- {txt}")
            return
        if name in ("ul", "ol"):
            out.append("\n")
            for child in node.children:
                walk(child)
            out.append("\n")
            return
        if name == "table":
            rows = []
            for tr in node.find_all("tr"):
                cells = [" ".join(td.get_text(" ").split()).replace("|", "/") for td in tr.find_all(["th", "td"])]
                if cells:
                    rows.append("| " + " | ".join(cells) + " |")
            if rows:
                out.append("\n\n" + "\n".join(rows) + "\n\n")
            return
        for child in node.children:
            walk(child)

    walk(main)
    return _clean_md("".join(out))


def _ipynb_to_markdown(raw_bytes: bytes) -> str:
    nb = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    parts: list[str] = []
    for cell in nb.get("cells", []):
        ctype = cell.get("cell_type")
        src = "".join(cell.get("source", []))
        if ctype == "markdown" and src.strip():
            parts.append(src.strip())
        elif ctype == "code" and src.strip():
            parts.append(f"```python\n{src.strip()}\n```")
    return _clean_md("\n\n".join(parts))


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            return text[end + 5:].lstrip()
    return text


def _fetch(url: str, session: requests.Session | None = None, timeout: int = 40) -> requests.Response:
    sess = session or requests.Session()
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            r = sess.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
            if r.status_code == 429:
                time.sleep(8.0 * (attempt + 1))
                continue
            r.raise_for_status()
            return r
        except Exception as exc:
            last_err = exc
            time.sleep(2.0 * (attempt + 1))
    raise RuntimeError(f"Failed fetching {url}: {last_err}")


def _extract_pdf_chapters(pdf_bytes: bytes, fallback_title: str) -> tuple[list[tuple[str, str]], int]:
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    page_count = len(doc)
    toc = doc.get_toc(simple=True)
    # Use level-1 TOC entries if there are >= 4 distinct start pages; else chunk by 15 pages
    l1 = []
    seen_p = set()
    for lvl, title, pno in toc:
        if lvl == 1 and 1 <= pno <= page_count and pno not in seen_p:
            l1.append((title.strip() or f"Section {len(l1)+1}", pno))
            seen_p.add(pno)
    l1.sort(key=lambda x: x[1])

    chapters: list[tuple[str, str]] = []
    if len(l1) >= 4:
        for i, (title, start_p) in enumerate(l1):
            end_p = (l1[i + 1][1] - 1) if i + 1 < len(l1) else page_count
            if end_p < start_p:
                end_p = start_p
            pages_txt = [doc[p - 1].get_text("text") for p in range(start_p, end_p + 1)]
            body = _clean_md(f"# {title}\n\n" + "\n\n".join(pages_txt))
            if _word_tokens(body) >= 30:
                chapters.append((title, body))
    else:
        chunk_size = 15 if page_count > 30 else 8
        for idx, start in enumerate(range(0, page_count, chunk_size), 1):
            end = min(start + chunk_size, page_count)
            title = f"{fallback_title} — Part {idx} (pp. {start+1}-{end})" if page_count > chunk_size else fallback_title
            body = _clean_md(f"# {title}\n\n" + "\n\n".join(doc[p].get_text("text") for p in range(start, end)))
            if _word_tokens(body) >= 30:
                chapters.append((title, body))
    doc.close()
    return chapters, page_count


@dataclass
class AcquisitionTarget:
    key: str
    title: str
    authors: str
    edition: str
    domain: str
    official_url: str
    kind: str  # "pdf" | "pdf_bundle" | "html_chapters" | "html_split" | "github_zip"
    source_urls: list[str]
    target_books: list[str] = field(default_factory=list)
    link_filter_regex: str = ""
    zip_include_prefixes: list[str] = field(default_factory=list)
    zip_exclude_substrings: list[str] = field(default_factory=lambda: [
        "/node_modules/", "/.git/", "/__pycache__/", "/tests/", "/test/",
        "license", "contributing", "changelog", "code_of_conduct",
        "/zh/", "/zh-cn/", "/zh-tw/", "/es/", "/fr/", "/de/", "/ja/", "/ko/", "/pt/", "/ru/", "/vi/", "/tr/", "/ar/", "/it/",
    ])
    max_chapters: int = 250
    polite_delay: float = 0.0


TARGETS: list[AcquisitionTarget] = [
    # Direct exact/same-work catalog upgrades
    AcquisitionTarget(
        key="neural-networks-deep-learning-nielsen",
        title="Neural Networks and Deep Learning",
        authors="Michael Nielsen",
        edition="Current",
        domain="AI / Machine Learning",
        official_url="https://neuralnetworksanddeeplearning.com/",
        kind="html_chapters",
        source_urls=[
            "https://web.archive.org/web/20241201000000id_/http://neuralnetworksanddeeplearning.com/about.html",
            "https://web.archive.org/web/20241201000000id_/http://neuralnetworksanddeeplearning.com/chap1.html",
            "https://web.archive.org/web/20241201000000id_/http://neuralnetworksanddeeplearning.com/chap2.html",
            "https://web.archive.org/web/20241201000000id_/http://neuralnetworksanddeeplearning.com/chap3.html",
            "https://web.archive.org/web/20241201000000id_/http://neuralnetworksanddeeplearning.com/chap4.html",
            "https://web.archive.org/web/20241201000000id_/http://neuralnetworksanddeeplearning.com/chap5.html",
            "https://web.archive.org/web/20241201000000id_/http://neuralnetworksanddeeplearning.com/chap6.html",
        ],
        target_books=["AI-004"],
        polite_delay=3.0,
    ),
    AcquisitionTarget(
        key="search-engines-information-retrieval-in-practice",
        title="Search Engines: Information Retrieval in Practice",
        authors="W. Bruce Croft, Donald Metzler, Trevor Strohman",
        edition="Current",
        domain="Knowledge Graphs & Information Retrieval",
        official_url="https://ciir.cs.umass.edu/irbook/",
        kind="pdf",
        source_urls=["https://ciir.cs.umass.edu/downloads/SEIRiP.pdf"],
        target_books=["KG-002"],
    ),
    AcquisitionTarget(
        key="relational-databases-microsoft-access-2e",
        title="Relational Databases and Microsoft Access, 2nd Edition",
        authors="Ron McFadyen",
        edition="2nd Edition",
        domain="Database Engineering",
        official_url="http://www.acs.uwinnipeg.ca/rmcfadyen/CreativeCommons/",
        kind="pdf",
        source_urls=["http://www.acs.uwinnipeg.ca/rmcfadyen/CreativeCommons/Relational%20Databases%20and%20Microsoft%20Access%20V2.0.pdf"],
        target_books=["DB-003"],
    ),
    AcquisitionTarget(
        key="readings-in-database-systems-redbook-5e",
        title="Readings in Database Systems (The Red Book), 5th Edition",
        authors="Peter Bailis, Joseph M. Hellerstein, Michael Stonebraker (editors)",
        edition="5th Edition",
        domain="Database Engineering",
        official_url="http://www.redbook.io/",
        kind="pdf_bundle",
        source_urls=["http://www.redbook.io/"],
        link_filter_regex=r"pdf/.*\.pdf$",
        target_books=["DB-010"],
    ),
    AcquisitionTarget(
        key="the-art-of-unix-programming",
        title="The Art of Unix Programming",
        authors="Eric S. Raymond",
        edition="Current",
        domain="Software Engineering",
        official_url="https://www.catb.org/~esr/writings/taoup/html/",
        kind="html_chapters",
        source_urls=["https://web.archive.org/web/20241226061857id_/http://www.catb.org/~esr/writings/taoup/html/"],
        link_filter_regex=r"/taoup/html/(preface|historychapter|philosophychapter|ch\d+s\d+|apa|apb|apc|apd)\.html$",
        target_books=["SE-006"],
        max_chapters=140,
        polite_delay=2.0,
    ),
    AcquisitionTarget(
        key="programming-in-lua-1e",
        title="Programming in Lua (1st Edition)",
        authors="Roberto Ierusalimschy",
        edition="1st Edition",
        domain="Programming Languages & Foundations",
        official_url="https://www.lua.org/pil/contents.html",
        kind="html_chapters",
        source_urls=["https://www.lua.org/pil/contents.html"],
        link_filter_regex=r"/pil/\d+(\.\d+)?\.html$",
        target_books=["PL-015"],
    ),
    # Priority 0: Category P (Product) & Q (Engineering Leadership)
    AcquisitionTarget(
        key="getting-real-basecamp",
        title="Getting Real: The Smarter, Faster, Easier Way to Build a Successful Web Application",
        authors="Jason Fried, David Heinemeier Hansson, Matthew Linderman (Basecamp)",
        edition="Current",
        domain="Product Engineering",
        official_url="https://basecamp.com/gettingreal",
        kind="html_chapters",
        source_urls=["https://basecamp.com/gettingreal"],
        link_filter_regex=r"/gettingreal/\d+\.\d+-",
        target_books=["PROD-001", "PROD-002", "PROD-003", "PROD-004", "PROD-005", "PROD-006"],
    ),
    AcquisitionTarget(
        key="product-management-handbook-colfer",
        title="Product Management Handbook (White-Label Public Digital Service Guide)",
        authors="Scott Colfer and contributors",
        edition="Current",
        domain="Product Engineering",
        official_url="https://github.com/ScottColfer/product-management-handbook",
        kind="github_zip",
        source_urls=["https://codeload.github.com/ScottColfer/product-management-handbook/zip/refs/heads/master"],
        zip_include_prefixes=[""],
        target_books=["PROD-001", "PROD-004", "PROD-005", "PROD-006"],
    ),
    AcquisitionTarget(
        key="producing-open-source-software-2e",
        title="Producing Open Source Software: How to Run a Successful Free Software Project, 2nd Edition",
        authors="Karl Fogel",
        edition="2nd Edition",
        domain="Engineering Leadership & Management",
        official_url="https://producingoss.com/en/producingoss.html",
        kind="html_split",
        source_urls=["https://producingoss.com/en/producingoss.html"],
        target_books=["LEAD-003", "LEAD-004", "LEAD-006"],
    ),
    AcquisitionTarget(
        key="staff-engineer-guides-and-interviews",
        title="Staff Engineer: Leadership Beyond the Management Track (Guides & Interviews)",
        authors="Will Larson",
        edition="Current",
        domain="Engineering Leadership & Management",
        official_url="https://staffeng.com/guides/",
        kind="github_zip",
        source_urls=["https://codeload.github.com/lethain/staff-eng/zip/refs/heads/main"],
        zip_include_prefixes=["src/", "content/", ""],
        target_books=["LEAD-001", "LEAD-002", "LEAD-008"],
    ),
    AcquisitionTarget(
        key="the-startup-cto-handbook",
        title="The Startup CTO's Handbook",
        authors="Zach Goldberg",
        edition="Current",
        domain="Engineering Leadership & Management",
        official_url="https://github.com/ZachGoldberg/Startup-CTO-Handbook",
        kind="github_zip",
        source_urls=["https://codeload.github.com/ZachGoldberg/Startup-CTO-Handbook/zip/refs/heads/main"],
        zip_include_prefixes=[""],
        target_books=["LEAD-003", "LEAD-005", "LEAD-006", "LEAD-007"],
    ),
    AcquisitionTarget(
        key="engineering-management-handbook-barta",
        title="Engineering Management Handbook",
        authors="bartaxyz / Open Source Contributors",
        edition="Current",
        domain="Engineering Leadership & Management",
        official_url="https://github.com/bartaxyz/engineering-management-handbook",
        kind="github_zip",
        source_urls=["https://codeload.github.com/bartaxyz/engineering-management-handbook/zip/refs/heads/main"],
        zip_include_prefixes=[""],
        target_books=["LEAD-003", "LEAD-005", "LEAD-006"],
    ),
    AcquisitionTarget(
        key="microsoft-code-with-engineering-playbook",
        title="Microsoft Code With Engineering Playbook",
        authors="Microsoft ISE / CSE Contributors",
        edition="Current",
        domain="Software Engineering",
        official_url="https://microsoft.github.io/code-with-engineering-playbook/",
        kind="github_zip",
        source_urls=["https://codeload.github.com/microsoft/code-with-engineering-playbook/zip/refs/heads/main"],
        zip_include_prefixes=["docs/"],
        target_books=["SE-007", "SE-008", "SE-010", "LEAD-007", "TEST-010"],
    ),
    # Priority 1: Testing (M), Backend (F), Databases (E), Architecture (D)
    AcquisitionTarget(
        key="obey-the-testing-goat-3e",
        title="Test-Driven Development with Python (Obey the Testing Goat), 3rd Edition",
        authors="Harry J. W. Percival",
        edition="3rd Edition",
        domain="Software Testing & Quality Assurance",
        official_url="https://www.obeythetestinggoat.com/pages/book.html",
        kind="html_chapters",
        source_urls=["https://www.obeythetestinggoat.com/pages/book.html"],
        link_filter_regex=r"/book/chapter_.*\.html$|/book/appendix_.*\.html$|/book/preface.*\.html$",
        target_books=["TEST-006", "TEST-007", "TEST-008", "BE-001"],
    ),
    AcquisitionTarget(
        key="the-debugging-book",
        title="The Debugging Book: Tools and Techniques for Automated Software Debugging",
        authors="Andreas Zeller et al.",
        edition="Current",
        domain="Software Testing & Quality Assurance",
        official_url="https://www.debuggingbook.org/",
        kind="html_chapters",
        source_urls=["https://www.debuggingbook.org/"],
        link_filter_regex=r"/html/(?!00_)[A-Za-z0-9_]+\.html$",
        target_books=["TEST-001", "TEST-004", "TEST-009", "SE-015"],
    ),
    AcquisitionTarget(
        key="oauth-2-0-simplified",
        title="OAuth 2.0 Simplified",
        authors="Aaron Parecki",
        edition="Current",
        domain="Backend & API Engineering",
        official_url="https://www.oauth.com/",
        kind="html_chapters",
        source_urls=["https://www.oauth.com/"],
        link_filter_regex=r"oauth\.com/oauth2-servers/[^?#]+/$",
        target_books=["BE-005", "BE-006"],
        max_chapters=140,
    ),
    AcquisitionTarget(
        key="microsoft-rest-api-guidelines",
        title="Microsoft REST API Guidelines",
        authors="Microsoft API Working Group",
        edition="vNext",
        domain="Backend & API Engineering",
        official_url="https://github.com/microsoft/api-guidelines",
        kind="github_zip",
        source_urls=["https://codeload.github.com/microsoft/api-guidelines/zip/refs/heads/vNext"],
        zip_include_prefixes=["azure/", ""],
        target_books=["BE-003", "BE-004", "BE-007"],
    ),
    AcquisitionTarget(
        key="postgresql-14-internals",
        title="PostgreSQL 14 Internals",
        authors="Egor Rogov",
        edition="Current",
        domain="Database Engineering",
        official_url="https://postgrespro.com/community/books/internals",
        kind="pdf",
        source_urls=["https://edu.postgrespro.com/postgresql_internals-14_en.pdf"],
        target_books=["DB-005", "DB-006", "DB-008"],
    ),
    AcquisitionTarget(
        key="cmu-15-445-database-systems-notes",
        title="CMU 15-445/645 Database Systems Lecture Notes",
        authors="Andy Pavlo (Carnegie Mellon University)",
        edition="Fall 2024",
        domain="Database Engineering",
        official_url="https://15445.courses.cs.cmu.edu/fall2024/notes/",
        kind="pdf_bundle",
        source_urls=["https://15445.courses.cs.cmu.edu/fall2024/notes/"],
        link_filter_regex=r"/notes/\d+-[^/]+\.pdf$",
        target_books=["DB-005", "DB-006", "DB-008"],
    ),
    AcquisitionTarget(
        key="architecture-of-a-database-system",
        title="Architecture of a Database System",
        authors="Joseph M. Hellerstein, Michael Stonebraker, James Hamilton",
        edition="Current",
        domain="Database Engineering",
        official_url="https://dsf.berkeley.edu/papers/fntdb07-architecture.pdf",
        kind="pdf",
        source_urls=["https://web.archive.org/web/20240615000000id_/https://dsf.berkeley.edu/papers/fntdb07-architecture.pdf"],
        target_books=["DB-005", "DB-006"],
    ),
    AcquisitionTarget(
        key="distributed-systems-notes-kleppmann",
        title="Distributed Systems Lecture Notes (University of Cambridge)",
        authors="Martin Kleppmann",
        edition="2021-2022",
        domain="Software Architecture & Distributed Systems",
        official_url="https://www.cl.cam.ac.uk/teaching/2122/ConcDisSys/",
        kind="pdf",
        source_urls=["https://www.cl.cam.ac.uk/teaching/2122/ConcDisSys/dist-sys-notes.pdf"],
        target_books=["AR-002", "AR-005", "AR-017"],
    ),
    AcquisitionTarget(
        key="domain-driven-design-reference-evans",
        title="Domain-Driven Design Reference: Definitions and Pattern Summaries",
        authors="Eric Evans",
        edition="2015-03",
        domain="Software Architecture & Distributed Systems",
        official_url="https://www.domainlanguage.com/ddd/reference/",
        kind="pdf",
        source_urls=["https://www.domainlanguage.com/wp-content/uploads/2016/05/DDD_Reference_2015-03.pdf"],
        target_books=["AR-010", "AR-011"],
    ),
    AcquisitionTarget(
        key="game-programming-patterns",
        title="Game Programming Patterns",
        authors="Robert Nystrom",
        edition="Current",
        domain="Software Architecture & Distributed Systems",
        official_url="https://gameprogrammingpatterns.com/contents.html",
        kind="html_chapters",
        source_urls=["https://gameprogrammingpatterns.com/contents.html"],
        link_filter_regex=r"gameprogrammingpatterns\.com/[a-z0-9\-]+\.html$",
        target_books=["AR-013", "SE-008"],
    ),
    AcquisitionTarget(
        key="enterprise-integration-patterns-messaging",
        title="Enterprise Integration Patterns — Messaging Patterns Guide",
        authors="Gregor Hohpe, Bobby Woolf",
        edition="Current",
        domain="Software Architecture & Distributed Systems",
        official_url="https://www.enterpriseintegrationpatterns.com/patterns/messaging/",
        kind="html_chapters",
        source_urls=["https://www.enterpriseintegrationpatterns.com/patterns/messaging/"],
        link_filter_regex=r"/patterns/messaging/[A-Za-z0-9]+\.html$",
        target_books=["AR-014"],
        max_chapters=90,
    ),
    # Priority 2: AI, KG, PL, Security, DevOps, Frontend, Data
    AcquisitionTarget(
        key="artificial-intelligence-foundations-3e",
        title="Artificial Intelligence: Foundations of Computational Agents, 3rd Edition",
        authors="David L. Poole, Alan K. Mackworth",
        edition="3rd Edition",
        domain="AI / Machine Learning",
        official_url="https://artint.info/3e/html/ArtInt3e.html",
        kind="html_chapters",
        source_urls=["https://artint.info/3e/html/ArtInt3e.html"],
        link_filter_regex=r"ArtInt3e\.Ch(x?\d+|\d+\.S\d+)\.html$",
        target_books=["AI-015"],
        max_chapters=140,
    ),
    AcquisitionTarget(
        key="deep-learning-for-coders-fastbook",
        title="Deep Learning for Coders with fastai and PyTorch",
        authors="Jeremy Howard, Sylvain Gugger",
        edition="Current",
        domain="AI / Machine Learning",
        official_url="https://github.com/fastai/fastbook",
        kind="github_zip",
        source_urls=["https://codeload.github.com/fastai/fastbook/zip/refs/heads/master"],
        zip_include_prefixes=[""],
        target_books=["AI-017"],
    ),
    AcquisitionTarget(
        key="knowledge-graphs-hogan",
        title="Knowledge Graphs",
        authors="Aidan Hogan, Eva Blomqvist, Michael Cochez, Claudia d'Amato, et al.",
        edition="Current",
        domain="Knowledge Graphs & Information Retrieval",
        official_url="https://kgbook.org/",
        kind="html_split",
        source_urls=["https://kgbook.org/"],
        target_books=["KG-004"],
    ),
    AcquisitionTarget(
        key="graduate-course-applied-cryptography",
        title="A Graduate Course in Applied Cryptography",
        authors="Dan Boneh, Victor Shoup",
        edition="Version 0.6",
        domain="Security Engineering",
        official_url="https://toc.cryptobook.us/",
        kind="pdf",
        source_urls=["https://toc.cryptobook.us/book.pdf"],
        target_books=["SEC-011", "SEC-012"],
    ),
    AcquisitionTarget(
        key="owasp-developer-guide",
        title="OWASP Developer Guide",
        authors="OWASP DevGuide Contributors",
        edition="Current",
        domain="Security Engineering",
        official_url="https://github.com/OWASP/DevGuide",
        kind="github_zip",
        source_urls=["https://codeload.github.com/OWASP/DevGuide/zip/refs/heads/main"],
        zip_include_prefixes=["content/"],
        target_books=["SEC-007", "SEC-008", "SEC-009", "SEC-010"],
    ),
    AcquisitionTarget(
        key="learn-go-with-tests",
        title="Learn Go with Tests",
        authors="Chris James (quii)",
        edition="Current",
        domain="Programming Languages & Foundations",
        official_url="https://quii.gitbook.io/learn-go-with-tests",
        kind="github_zip",
        source_urls=["https://codeload.github.com/quii/learn-go-with-tests/zip/refs/heads/main"],
        zip_include_prefixes=[""],
        target_books=["PL-016"],
    ),
    AcquisitionTarget(
        key="effective-go",
        title="Effective Go",
        authors="The Go Authors",
        edition="Current",
        domain="Programming Languages & Foundations",
        official_url="https://go.dev/doc/effective_go",
        kind="html_split",
        source_urls=["https://go.dev/doc/effective_go"],
        target_books=["PL-016"],
    ),
    AcquisitionTarget(
        key="dora-devops-research-capabilities",
        title="DORA DevOps Research & Engineering Capabilities",
        authors="DORA (DevOps Research and Assessment) Team",
        edition="Current",
        domain="DevOps & Platform Engineering",
        official_url="https://dora.dev/",
        kind="github_zip",
        source_urls=["https://codeload.github.com/dora-team/dora.dev/zip/refs/heads/main"],
        zip_include_prefixes=["hugo/content/"],
        target_books=["OPS-006", "OPS-007", "OPS-008"],
    ),
    AcquisitionTarget(
        key="open-swe-book-se",
        title="Open-SWE Book: Software Engineering Open Textbook",
        authors="Timothy Hastings and Open-SWE Contributors",
        edition="Current",
        domain="Software Engineering",
        official_url="https://github.com/tghastings/open-swe-book",
        kind="github_zip",
        source_urls=["https://codeload.github.com/tghastings/open-swe-book/zip/refs/heads/main"],
        zip_include_prefixes=[""],
        target_books=["SE-008", "SE-010", "SE-016"],
    ),
    AcquisitionTarget(
        key="huggingface-llm-course",
        title="Hugging Face LLM Course",
        authors="Hugging Face Team",
        edition="Current",
        domain="LLM, Agents & Applied AI Systems",
        official_url="https://huggingface.co/learn/llm-course/",
        kind="github_zip",
        source_urls=["https://codeload.github.com/huggingface/course/zip/refs/heads/main"],
        zip_include_prefixes=["chapters/en/"],
        target_books=["AG-009", "AG-011", "AG-012"],
    ),
    AcquisitionTarget(
        key="web-dev-learn-html-css",
        title="web.dev Learn HTML, CSS & Responsive Design",
        authors="Chrome DevRel / web.dev Authors",
        edition="Current",
        domain="Frontend Engineering",
        official_url="https://web.dev/learn",
        kind="github_zip",
        source_urls=["https://codeload.github.com/GoogleChrome/web.dev/zip/refs/heads/main"],
        zip_include_prefixes=["src/site/content/en/learn/"],
        target_books=["FE-007", "FE-008"],
    ),
    AcquisitionTarget(
        key="apache-flink-streaming-concepts",
        title="Apache Flink Streaming Concepts & DataStream Documentation",
        authors="Apache Flink Contributors",
        edition="Current",
        domain="Data Engineering & Streaming",
        official_url="https://flink.apache.org/",
        kind="github_zip",
        source_urls=["https://codeload.github.com/apache/flink/zip/refs/heads/master"],
        zip_include_prefixes=["docs/content/docs/concepts/", "docs/content/docs/learn-datastream/", "docs/content/docs/dev/datastream/"],
        target_books=["DATA-003", "DATA-004"],
    ),
]


def _next_asset_number(sr_db: Path, books_dir: Path | None = None) -> int:
    conn = sqlite3.connect(sr_db)
    rows = conn.execute("SELECT asset_id FROM book_assets").fetchall()
    conn.close()
    mx = 86
    for (aid,) in rows:
        m = re.match(r"ASSET-(\d+)-", aid)
        if m:
            mx = max(mx, int(m.group(1)))
    if books_dir and books_dir.exists():
        for mf in books_dir.glob("*/metadata.json"):
            try:
                aid = str(json.loads(mf.read_text(encoding="utf-8")).get("asset_id") or "")
                m = re.match(r"ASSET-(\d+)-", aid)
                if m:
                    mx = max(mx, int(m.group(1)))
            except Exception:
                pass
    return mx + 1


def _existing_asset_hashes(sr_db: Path) -> dict[str, str]:
    conn = sqlite3.connect(sr_db)
    out = {r[1]: r[0] for r in conn.execute("SELECT asset_id, sha256 FROM book_assets WHERE sha256 IS NOT NULL AND sha256 != ''") if r[1]}
    conn.close()
    return out


def _acquire_html_chapters(target: AcquisitionTarget, sess: requests.Session) -> tuple[bytes, list[tuple[str, str]]]:
    urls: list[str] = []
    if len(target.source_urls) > 1 or not target.link_filter_regex:
        urls = list(target.source_urls)
    else:
        index_url = target.source_urls[0]
        r = _fetch(index_url, sess)
        soup = BeautifulSoup(r.text, "html.parser")
        pat = re.compile(target.link_filter_regex)
        seen = set()
        for a in soup.find_all("a", href=True):
            href = urljoin(r.url, a["href"]).split("#")[0]
            if pat.search(href) and href not in seen:
                seen.add(href)
                urls.append(href)
        urls = urls[: target.max_chapters]

    # Expand one level for ArtInt 3e chapter subsections if chapters contain S* sublinks
    if target.key == "artificial-intelligence-foundations-3e":
        pat = re.compile(target.link_filter_regex)
        expanded: list[str] = []
        seen_e: set[str] = set()
        for u in urls:
            if u not in seen_e:
                seen_e.add(u)
                expanded.append(u)
            try:
                cr = _fetch(u, sess, timeout=20)
                csoup = BeautifulSoup(cr.text, "html.parser")
                for a in csoup.find_all("a", href=True):
                    su = urljoin(cr.url, a["href"]).split("#")[0]
                    if pat.search(su) and su not in seen_e and "Ch" in su:
                        seen_e.add(su)
                        expanded.append(su)
            except Exception:
                pass
        urls = expanded[: target.max_chapters]

    def fetch_one(idx_u: tuple[int, str]) -> tuple[int, str, str, bytes]:
        idx, u = idx_u
        if target.polite_delay > 0:
            time.sleep(target.polite_delay)
        try:
            resp = _fetch(u, sess, timeout=30)
            md = _html_to_markdown(resp.text)
            title = _extract_heading(md, f"Chapter {idx}")
            return idx, title, md, resp.content
        except Exception:
            return idx, f"Chapter {idx}", "", b""

    results: list[tuple[int, str, str, bytes]] = []
    if target.polite_delay > 0:
        results = [fetch_one(pair) for pair in enumerate(urls, 1)]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(fetch_one, enumerate(urls, 1)))

    zip_buf = io.BytesIO()
    chapters: list[tuple[str, str]] = []
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, title, md, raw in sorted(results, key=lambda x: x[0]):
            if raw:
                zf.writestr(f"html/page_{idx:03d}.html", raw)
            if _word_tokens(md) >= 30:
                chapters.append((title, md))
    return zip_buf.getvalue(), chapters


def _acquire_html_split(target: AcquisitionTarget, sess: requests.Session) -> tuple[bytes, list[tuple[str, str]]]:
    r = _fetch(target.source_urls[0], sess, timeout=60)
    raw = r.content
    soup = BeautifulSoup(r.text, "html.parser")
    for sel in ("nav", "header", "footer", "script", "style", "noscript"):
        for el in soup.find_all(sel):
            el.decompose()
    body = soup.find("main") or soup.body or soup
    # Split on h2 or div.chapter
    sections: list[tuple[str, str]] = []
    cur_title = target.title
    cur_chunks: list[str] = []

    def flush() -> None:
        txt = _clean_md(f"# {cur_title}\n\n" + "\n\n".join(cur_chunks))
        if _word_tokens(txt) >= 35:
            sections.append((cur_title, txt))

    for el in body.find_all(["h1", "h2", "h3", "p", "pre", "ul", "ol", "blockquote", "table"]):
        # avoid nested double-emission if parent already processed (like p inside blockquote/li)
        if el.name == "p" and el.parent and el.parent.name in ("blockquote", "li", "td"):
            continue
        if el.name in ("h1", "h2"):
            heading = " ".join(el.get_text(" ").split())
            if heading and sum(_word_tokens(c) for c in cur_chunks) >= 40:
                flush()
                cur_title = heading[:120]
                cur_chunks = []
            elif heading and not cur_chunks:
                cur_title = heading[:120]
        elif el.name == "h3":
            txt = " ".join(el.get_text(" ").split())
            if txt:
                cur_chunks.append(f"### {txt}")
        elif el.name == "pre":
            cur_chunks.append(f"```\n{el.get_text().strip()}\n```")
        elif el.name in ("ul", "ol"):
            items = [f"- {' '.join(li.get_text(' ').split())}" for li in el.find_all("li", recursive=False)]
            if items:
                cur_chunks.append("\n".join(items))
        elif el.name == "table":
            rows = []
            for tr in el.find_all("tr"):
                cells = [" ".join(td.get_text(" ").split()).replace("|", "/") for td in tr.find_all(["th", "td"])]
                if cells:
                    rows.append("| " + " | ".join(cells) + " |")
            if rows:
                cur_chunks.append("\n".join(rows))
        else:
            txt = " ".join(el.get_text(" ").split())
            if txt:
                cur_chunks.append(f"> {txt}" if el.name == "blockquote" else txt)
    flush()
    return raw, sections


def _acquire_pdf_bundle(target: AcquisitionTarget, sess: requests.Session) -> tuple[bytes, list[tuple[str, str]]]:
    r = _fetch(target.source_urls[0], sess)
    soup = BeautifulSoup(r.text, "html.parser")
    pat = re.compile(target.link_filter_regex)
    pdf_urls: list[str] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = urljoin(r.url, a["href"]).split("#")[0]
        if pat.search(href) and href not in seen:
            seen.add(href)
            pdf_urls.append(href)

    zip_buf = io.BytesIO()
    chapters: list[tuple[str, str]] = []
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, pu in enumerate(sorted(pdf_urls), 1):
            try:
                pr = _fetch(pu, sess, timeout=45)
                fname = Path(urlparse(pu).path).name or f"part_{idx:02d}.pdf"
                zf.writestr(fname, pr.content)
                doc = pymupdf.open(stream=pr.content, filetype="pdf")
                text = "\n\n".join(page.get_text("text") for page in doc)
                doc.close()
                stem = Path(fname).stem.replace("-", " ").replace("_", " ").title()
                md = _clean_md(f"# {stem}\n\n{text}")
                if _word_tokens(md) >= 30:
                    chapters.append((stem, md))
            except Exception:
                continue
    return zip_buf.getvalue(), chapters


def _acquire_github_zip(target: AcquisitionTarget, sess: requests.Session) -> tuple[bytes, list[tuple[str, str]]]:
    r = _fetch(target.source_urls[0], sess, timeout=180)
    raw = r.content
    chapters: list[tuple[str, str]] = []
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        names = sorted(zf.namelist())
        top_prefix = names[0].split("/")[0] + "/" if names and "/" in names[0] else ""
        for name in names:
            if name.endswith("/"):
                continue
            rel = name[len(top_prefix):] if top_prefix and name.startswith(top_prefix) else name
            low = "/" + rel.lower()
            if not any(rel.lower().startswith(p.lower()) for p in target.zip_include_prefixes):
                continue
            if any(ex in low for ex in target.zip_exclude_substrings):
                continue
            if rel.lower().endswith((".md", ".mdx")):
                txt = zf.read(name).decode("utf-8", errors="replace")
                txt = _clean_md(_strip_frontmatter(txt))
            elif rel.lower().endswith(".ipynb"):
                txt = _ipynb_to_markdown(zf.read(name))
            else:
                continue
            if _word_tokens(txt) < 40:
                continue
            title = _extract_heading(txt, Path(rel).stem)
            chapters.append((title, txt))
            if len(chapters) >= target.max_chapters:
                break
    return raw, chapters


def save_acquired_asset(
    settings: AEKBSettings,
    target: AcquisitionTarget,
    asset_num: int,
    raw_bytes: bytes,
    raw_ext: str,
    chapters: list[tuple[str, str]],
) -> dict[str, Any]:
    sha = _sha256_bytes(raw_bytes)
    asset_id = f"ASSET-{asset_num:03d}-{sha[:8].upper()}"
    dir_name = f"{_slugify(target.key)}-{asset_id.lower()}"
    book_dir = settings.acquired_library_dir / "books" / dir_name
    raw_dir = book_dir / "raw"
    ch_dir = book_dir / "chapters"
    if book_dir.exists():
        shutil.rmtree(book_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    ch_dir.mkdir(parents=True, exist_ok=True)

    raw_file = raw_dir / f"source.{raw_ext}"
    raw_file.write_bytes(raw_bytes)

    toc_lines = [f"# Table of Contents — {target.title}", ""]
    full_parts: list[str] = []
    total_words = 0
    for idx, (title, md) in enumerate(chapters, 1):
        slug = _slugify(title, 42) or f"ch{idx:03d}"
        fname = f"chapter_{idx:03d}_{slug}.md"
        (ch_dir / fname).write_text(md, encoding="utf-8")
        wc = len(md.split())
        total_words += wc
        toc_lines.append(f"{idx}. [{title}](chapters/{fname}) ({wc} words)")
        full_parts.append(md)

    (book_dir / "TOC.md").write_text("\n".join(toc_lines) + "\n", encoding="utf-8")
    (book_dir / "FULL_BOOK.md").write_text("\n\n---\n\n".join(full_parts) + "\n", encoding="utf-8")
    (book_dir / "LICENSE_AND_ACCESS.md").write_text(
        "\n".join([
            f"# Access & Rights Record — {target.title}",
            "",
            f"- **Asset ID:** `{asset_id}`",
            f"- **Official URL:** {target.official_url}",
            f"- **Source Archive URL:** {target.source_urls[0]}",
            "- **Source License ID:** `UNVERIFIED`",
            "- **Rights Status:** `PUBLIC_ACCESS_RIGHTS_UNVERIFIED`",
            "- **Redistribution Allowed:** `false`",
            "- **Note:** Acquired under V3.5 without external license research per project directive.",
        ]) + "\n",
        encoding="utf-8",
    )
    meta = {
        "asset_id": asset_id,
        "source_id": f"V35-{_slugify(target.key, 24).upper()}",
        "title": target.title,
        "authors": target.authors,
        "edition": target.edition,
        "domain": target.domain,
        "official_url": target.official_url,
        "resolved_final_url": target.source_urls[0],
        "license": "UNVERIFIED",
        "source_license_id": "UNVERIFIED",
        "rights_status": "PUBLIC_ACCESS_RIGHTS_UNVERIFIED",
        "redistribution_allowed": False,
        "domain_scope": "software_primary",
        "chapter_count": len(chapters),
        "word_count": total_words,
        "word_count_method": "whitespace_split_extracted_markdown",
        "sha256": sha,
        "file_size_bytes": len(raw_bytes),
        "raw_file": raw_file.relative_to(settings.root_dir).as_posix(),
        "target_books": target.target_books,
        "acquired_at": utc_now_iso(),
    }
    (book_dir / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    meta["book_dir"] = book_dir.relative_to(settings.root_dir).as_posix()
    return meta


def run_acquisition() -> dict[str, Any]:
    settings = AEKBSettings()
    books_dir = settings.acquired_library_dir / "books"
    next_num = _next_asset_number(settings.source_registry_db, books_dir)
    existing_hashes = _existing_asset_hashes(settings.source_registry_db)
    sess = requests.Session()
    results: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []

    for tgt in TARGETS:
        # Skip if already staged in library/books by V3.5
        existing_staged = []
        for cand in sorted(books_dir.glob(f"{_slugify(tgt.key)}-asset-*")):
            mf = cand / "metadata.json"
            if mf.exists():
                m = json.loads(mf.read_text(encoding="utf-8"))
                if str(m.get("source_id", "")).startswith("V35-"):
                    existing_staged.append((cand, m))
        if existing_staged:
            cand, meta = existing_staged[0]
            meta["book_dir"] = cand.relative_to(settings.root_dir).as_posix()
            ch_c = meta.get("chapter_count") or len(list((cand / "chapters").glob("*.md")))
            print(f"SKIP-STAGED {tgt.key}: {meta['asset_id']} ({ch_c}ch, {meta.get('word_count', 0)}w)", flush=True)
            results.append(meta)
            continue
        try:
            if tgt.kind == "pdf":
                r = _fetch(tgt.source_urls[0], sess, timeout=90)
                raw = r.content
                raw_ext = "pdf"
                chapters, _ = _extract_pdf_chapters(raw, tgt.title)
            elif tgt.kind == "pdf_bundle":
                raw, chapters = _acquire_pdf_bundle(tgt, sess)
                raw_ext = "zip"
            elif tgt.kind == "html_chapters":
                raw, chapters = _acquire_html_chapters(tgt, sess)
                raw_ext = "zip"
            elif tgt.kind == "html_split":
                raw, chapters = _acquire_html_split(tgt, sess)
                raw_ext = "html"
            elif tgt.kind == "github_zip":
                raw, chapters = _acquire_github_zip(tgt, sess)
                raw_ext = "zip"
            else:
                raise ValueError(f"Unsupported kind {tgt.kind}")

            if not chapters:
                raise RuntimeError("Zero substantive chapters extracted")
            sha = _sha256_bytes(raw)
            if sha in existing_hashes:
                failures.append({"key": tgt.key, "error": f"Duplicate SHA-256 of existing {existing_hashes[sha]}"})
                print(f"DUP-HASH {tgt.key} -> {existing_hashes[sha]}", flush=True)
                continue

            meta = save_acquired_asset(settings, tgt, next_num, raw, raw_ext, chapters)
            next_num += 1
            existing_hashes[sha] = meta["asset_id"]
            results.append(meta)
            print(f"ACQUIRED {meta['asset_id']} | {tgt.key} | ch={meta['chapter_count']} | words={meta['word_count']:,}", flush=True)
        except Exception as exc:
            failures.append({"key": tgt.key, "url": tgt.source_urls[0], "error": str(exc)})
            print(f"FAILED   {tgt.key} -> {exc}", flush=True)

    out_path = settings.root_dir / "reports" / "v3_5_acquired_staging.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": utc_now_iso(),
        "acquired_count": len(results),
        "failed_count": len(failures),
        "acquired": results,
        "failures": failures,
    }
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nDONE V3.5 acquisition staging: {len(results)} acquired, {len(failures)} failed -> {out_path}", flush=True)
    return payload


if __name__ == "__main__":
    run_acquisition()
