"""Checkpointed, resumable multi-format book acquisition, verification, and full extraction executor."""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import sqlite3
import subprocess
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import pymupdf  # type: ignore
import requests
from bs4 import BeautifulSoup

from aekb.acquisition.catalog_parser import normalize_url, write_manifest
from aekb.acquisition.rights import evaluate_item_rights
from aekb.config import AEKBSettings
from aekb.domain.models import CorpusScopeClass, utc_now_iso

USER_AGENT = "AEKB-Corpus-Builder/0.1 (+https://github.com/aekb-local; authorized-open-acquisition)"
MAX_DOWNLOAD_BYTES = 180 * 1024 * 1024  # 180 MB safety cap per archive/PDF


def _slugify(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s[:max_len].strip("-") or "book")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _count_markdown_features(md_text: str) -> dict[str, int]:
    code_blocks = len(re.findall(r"```[\s\S]*?```", md_text))
    equations = len(re.findall(r"\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]", md_text))
    tables = len(re.findall(r"(?m)^\|[^\n]+\|\s*\n\|[\s:|-]+\|", md_text))
    figures = len(re.findall(r"!\[[^\]]*\]\([^)]+\)", md_text))
    prose_only = re.sub(r"```[\s\S]*?```", " ", md_text)
    narrative_words = len(re.findall(r"\b[A-Za-z]{2,}\b", prose_only))
    total_words = len(re.findall(r"\b\w+\b", md_text))
    return {
        "total_words": total_words,
        "narrative_words": narrative_words,
        "code_blocks": code_blocks,
        "equations": equations,
        "tables": tables,
        "figures": figures,
    }


def _html_to_markdown(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "lxml")
    for tag in soup(["script", "style", "nav", "footer", "aside", "noscript"]):
        tag.decompose()
    lines: list[str] = []
    for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "pre", "li", "blockquote"]):
        name = el.name or ""
        txt = el.get_text(" ", strip=True)
        if not txt:
            continue
        if name == "h1":
            lines.append(f"# {txt}")
        elif name == "h2":
            lines.append(f"## {txt}")
        elif name == "h3":
            lines.append(f"### {txt}")
        elif name == "h4":
            lines.append(f"#### {txt}")
        elif name == "pre":
            code = el.get_text("\n", strip=False).strip("\n")
            if code:
                lines.append(f"```\n{code}\n```")
        elif name == "li":
            lines.append(f"- {txt}")
        elif name == "blockquote":
            lines.append(f"> {txt}")
        else:
            lines.append(txt)
    return "\n\n".join(lines)


def _rst_or_adoc_to_markdown(raw_text: str) -> str:
    # Normalize RST / AsciiDoc headings and code blocks cleanly into Markdown
    lines_out: list[str] = []
    in_code = False
    raw_lines = raw_text.replace("\r\n", "\n").splitlines()
    i = 0
    while i < len(raw_lines):
        ln = raw_lines[i]
        # AsciiDoc heading: = Title, == Section
        m_adoc = re.match(r"^(=+)\s+(.+)$", ln)
        if m_adoc and not in_code:
            lvl = min(len(m_adoc.group(1)), 4)
            lines_out.append(f"{'#' * lvl} {m_adoc.group(2).strip()}")
            i += 1
            continue
        # RST underline heading
        if i + 1 < len(raw_lines) and re.match(r"^[=\-~^`#]{3,}\s*$", raw_lines[i + 1]) and ln.strip() and not in_code:
            ch = raw_lines[i + 1].strip()[0]
            lvl = 1 if ch == "=" else (2 if ch == "-" else 3)
            lines_out.append(f"{'#' * lvl} {ln.strip()}")
            i += 2
            continue
        if ln.strip() in ("----", "```") or ln.strip().startswith("```"):
            lines_out.append("```")
            in_code = not in_code
            i += 1
            continue
        if ln.strip().startswith("[source"):
            i += 1
            continue
        lines_out.append(ln)
        i += 1
    return "\n".join(lines_out)


def _latex_to_markdown(raw_tex: str) -> str:
    txt = raw_tex.replace("\r\n", "\n")
    txt = re.sub(r"(?m)^%.*$", "", txt)
    txt = re.sub(r"\\chapter\*?\{([^}]+)\}", r"\n# \1\n", txt)
    txt = re.sub(r"\\section\*?\{([^}]+)\}", r"\n## \1\n", txt)
    txt = re.sub(r"\\subsection\*?\{([^}]+)\}", r"\n### \1\n", txt)
    txt = re.sub(r"\\begin\{(?:lstlisting|verbatim|minted)(?:\[[^\]]*\])?\}", "\n```\n", txt)
    txt = re.sub(r"\\end\{(?:lstlisting|verbatim|minted)\}", "\n```\n", txt)
    txt = re.sub(r"\\(?:textbf|emph|texttt|textit)\{([^}]+)\}", r"\1", txt)
    txt = re.sub(r"\\label\{[^}]+\}", "", txt)
    return txt


def _ipynb_to_markdown(raw_bytes: bytes, fallback_title: str) -> str:
    try:
        nb = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except Exception:
        return ""
    out: list[str] = []
    for cell in nb.get("cells") or []:
        ctype = cell.get("cell_type")
        src = "".join(cell.get("source") or [])
        if not src.strip():
            continue
        if ctype == "markdown":
            out.append(src)
        elif ctype == "code":
            out.append(f"```python\n{src}\n```")
    txt = "\n\n".join(out)
    if txt and not re.search(r"(?m)^#\s+", txt):
        txt = f"# {fallback_title}\n\n{txt}"
    return txt


def _split_markdown_by_headings(txt: str, title: str, chunk_words: int = 4500) -> list[tuple[str, str]]:
    chapters: list[tuple[str, str]] = []
    parts = re.split(r"(?m)^(?=#\s+)", txt.strip())
    for p in parts:
        p = p.strip()
        if not p:
            continue
        lines = p.splitlines()
        hdr = lines[0].lstrip("#").strip() if lines[0].startswith("#") else title
        body = "\n".join(lines[1:]).strip() if lines[0].startswith("#") else p
        if len(body.split()) >= 25:
            chapters.append((hdr[:120], f"# {hdr[:120]}\n\n{body}"))
    if not chapters and len(txt.split()) >= 100:
        words = txt.split()
        for idx, start in enumerate(range(0, len(words), chunk_words), 1):
            chunk = " ".join(words[start : start + chunk_words])
            if len(chunk.split()) >= 25:
                chapters.append((f"{title} — Part {idx}", f"# {title} — Part {idx}\n\n{chunk}"))
    return chapters


def verify_and_extract_pdf(raw_path: Path, title: str) -> tuple[list[tuple[str, str]], dict[str, Any]]:
    raw_head = raw_path.read_bytes()[:16]
    if not raw_head.startswith(b"%PDF-"):
        raise RuntimeError(f"invalid_pdf_signature ({raw_head!r})")
    doc = pymupdf.open(str(raw_path))
    try:
        page_count = doc.page_count
        if page_count <= 0:
            raise RuntimeError("empty_pdf_zero_pages")
        toc = doc.get_toc() or []
        pages_txt: list[str] = []
        non_empty_pages = 0
        for p_idx in range(page_count):
            t = (doc[p_idx].get_text("text") or "").strip()
            if t:
                non_empty_pages += 1
                pages_txt.append((p_idx + 1, t))
        total_words = sum(len(t.split()) for _, t in pages_txt)
        if total_words < 800 or non_empty_pages < max(3, min(page_count, 5)):
            raise RuntimeError(
                f"insufficient_pdf_text_or_ocr_needed (pages={page_count}, non_empty={non_empty_pages}, words={total_words})"
            )

        # Build chapters using Level-1 TOC headings when reliable, else 15-page blocks preserving page provenance
        top_toc = [(t[1].strip(), max(1, int(t[2]))) for t in toc if len(t) >= 3 and int(t[0]) == 1 and int(t[2]) >= 1]
        chapters: list[tuple[str, str]] = []
        page_map = {p_no: txt for p_no, txt in pages_txt}

        if len(top_toc) >= 4:
            for idx, (ch_title, start_pg) in enumerate(top_toc):
                end_pg = (top_toc[idx + 1][1] - 1) if idx + 1 < len(top_toc) else page_count
                if end_pg < start_pg:
                    end_pg = start_pg
                chunks = [f"<!-- page {p} -->\n{page_map[p]}" for p in range(start_pg, min(end_pg, page_count) + 1) if p in page_map]
                body = "\n\n".join(chunks)
                if len(body.split()) >= 25:
                    clean_t = re.sub(r"\s+", " ", ch_title)[:120]
                    chapters.append((clean_t, f"# {clean_t}\n\n{body}"))

        if not chapters:
            batch = 15
            for i in range(0, len(pages_txt), batch):
                slice_p = pages_txt[i : i + batch]
                p_start, p_end = slice_p[0][0], slice_p[-1][0]
                body = "\n\n".join(f"<!-- page {p} -->\n{t}" for p, t in slice_p)
                m_ch = re.search(r"(?m)^(?:Chapter\s+\d+[:.\s]+[^\n]{3,80})", body, re.I)
                ch_t = re.sub(r"\s+", " ", m_ch.group(0)).strip() if m_ch else f"{title} (Pages {p_start}-{p_end})"
                chapters.append((ch_t[:120], f"# {ch_t[:120]}\n\n{body}"))

        verif = {
            "valid": True,
            "format": "pdf",
            "page_count": page_count,
            "non_empty_pages": non_empty_pages,
            "toc_entries_count": len(toc),
            "chapter_count": len(chapters),
            "total_words": total_words,
        }
        return chapters, verif
    finally:
        doc.close()


def verify_and_extract_epub(raw_path: Path, title: str) -> tuple[list[tuple[str, str]], dict[str, Any]]:
    if not zipfile.is_zipfile(raw_path):
        raise RuntimeError("invalid_epub_zip_structure")
    chapters: list[tuple[str, str]] = []
    with zipfile.ZipFile(raw_path, "r") as zf:
        names = zf.namelist()
        if "META-INF/container.xml" not in names:
            raise RuntimeError("invalid_epub_missing_container_xml")
        html_names = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")) and "nav" not in n.lower())
        for name in html_names:
            raw_html = zf.read(name).decode("utf-8", errors="replace")
            md = _html_to_markdown(raw_html)
            if len(md.split()) >= 40:
                m_h = re.search(r"(?m)^#\s+(.+)$", md)
                ch_t = m_h.group(1).strip() if m_h else Path(name).stem
                chapters.append((ch_t[:120], md))
    total_words = sum(len(t.split()) for _, t in chapters)
    if not chapters or total_words < 800:
        raise RuntimeError(f"incomplete_epub_content (chapters={len(chapters)}, words={total_words})")
    return chapters, {
        "valid": True,
        "format": "epub",
        "page_count": 0,
        "chapter_count": len(chapters),
        "total_words": total_words,
    }


def verify_and_extract_zip_book(raw_path: Path, title: str) -> tuple[list[tuple[str, str]], dict[str, Any]]:
    if not zipfile.is_zipfile(raw_path):
        raise RuntimeError("invalid_zip_archive")

    SKIP_PATH_PARTS = (
        "/test/", "/tests/", "/__tests__/", "/node_modules/", "/_build/", "/_site/",
        "/.github/", "/.git/", "/locale/", "/translations/", "/i18n/", "/es/", "/zh/", "/fr/", "/de/", "/ja/", "/ko/", "/pt/", "/ru/",
    )
    SKIP_FILENAMES = ("license", "changelog", "code_of_conduct", "contributing", "pull_request_template", "issue_template", "authors", "credits")

    chapters: list[tuple[str, str]] = []
    readme_fallbacks: list[tuple[str, str]] = []
    prose_file_count = 0

    with zipfile.ZipFile(raw_path, "r") as zf:
        names = sorted(zf.namelist())
        for name in names:
            if name.endswith("/"):
                continue
            parts = name.split("/", 1)
            rel = parts[1] if len(parts) > 1 else name
            low = "/" + rel.lower()
            stem_low = Path(rel).stem.lower()
            if any(sp in low for sp in SKIP_PATH_PARTS):
                continue
            if stem_low in SKIP_FILENAMES:
                continue

            ext = Path(rel).suffix.lower()
            if ext not in (".md", ".markdown", ".mdx", ".rst", ".adoc", ".asciidoc", ".asc", ".tex", ".rmd", ".qmd", ".html", ".xhtml", ".htm", ".ipynb"):
                continue

            # Guard single compressed member size against zip bombs
            info = zf.getinfo(name)
            if info.file_size > 12 * 1024 * 1024:
                continue
            raw_bytes = zf.read(name)
            md = ""
            if ext in (".md", ".markdown", ".mdx", ".rmd", ".qmd"):
                md = raw_bytes.decode("utf-8", errors="replace")
            elif ext in (".rst", ".adoc", ".asciidoc", ".asc"):
                md = _rst_or_adoc_to_markdown(raw_bytes.decode("utf-8", errors="replace"))
            elif ext == ".tex":
                md = _latex_to_markdown(raw_bytes.decode("utf-8", errors="replace"))
            elif ext in (".html", ".xhtml", ".htm"):
                md = _html_to_markdown(raw_bytes.decode("utf-8", errors="replace"))
            elif ext == ".ipynb":
                md = _ipynb_to_markdown(raw_bytes, Path(rel).stem)

            if not md.strip():
                continue
            feats = _count_markdown_features(md)
            if feats["total_words"] < 40:
                continue
            m_h = re.search(r"(?m)^#\s+(.+)$", md)
            parent_hint = Path(rel).parent.name if "/" in rel else ""
            raw_title = m_h.group(1).strip() if m_h else (parent_hint or Path(rel).stem)
            if stem_low == "readme" and parent_hint and (m_h is None or len(raw_title) < 4):
                raw_title = f"{parent_hint}: {raw_title}"
            ch_t = raw_title[:120]
            if not m_h:
                md = f"# {ch_t}\n\n{md}"

            # Only relegate top-level repo README.md; keep nested chapter/unit README.md files as chapters
            if stem_low == "readme" and "/" not in rel:
                readme_fallbacks.append((ch_t, md))
            else:
                prose_file_count += 1
                chapters.append((ch_t, md))

    # If repo organizes its entire book in main README (or one giant README + short stubs)
    if not chapters and readme_fallbacks:
        combined_rm = "\n\n---\n\n".join(m for _, m in readme_fallbacks)
        chapters = _split_markdown_by_headings(combined_rm, title)
    elif len(chapters) < 2 and readme_fallbacks:
        # Merge large README chapters cleanly
        for t, m in readme_fallbacks:
            if len(m.split()) >= 250:
                chapters.extend(_split_markdown_by_headings(m, t))

    total_words = sum(len(t.split()) for _, t in chapters)
    narrative_words = sum(_count_markdown_features(t)["narrative_words"] for _, t in chapters)
    if not chapters or total_words < 1000 or narrative_words < 700:
        raise RuntimeError(
            f"code_only_or_insufficient_book_prose (chapters={len(chapters)}, total_words={total_words}, narrative_words={narrative_words})"
        )

    return chapters, {
        "valid": True,
        "format": "github_zip",
        "page_count": 0,
        "chapter_count": len(chapters),
        "prose_files": prose_file_count,
        "total_words": total_words,
        "narrative_words": narrative_words,
    }


def _stream_download(url: str, dest_path: Path, timeout: int = 25, max_seconds: int = 360) -> tuple[str, str, int]:
    """Download URL with TLS verification, retries, and active-speed stall guard."""
    hard_cap = max_seconds
    last_exc: Optional[Exception] = None
    for attempt in range(2):
        t0 = time.monotonic()
        last_check_t = t0
        last_check_bytes = 0
        try:
            with requests.get(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/pdf,application/epub+zip,application/zip,application/octet-stream,*/*"},
                stream=True,
                timeout=(10, timeout),
                allow_redirects=True,
            ) as resp:
                if resp.status_code == 429:
                    time.sleep(2 ** (attempt + 1))
                    raise RuntimeError(f"HTTP 429 rate limited: {url}")
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code}: {url}")
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                final_url = resp.url
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest_path.with_suffix(dest_path.suffix + ".part")
                total = 0
                with tmp.open("wb") as f:
                    for chunk in resp.iter_content(chunk_size=131072):
                        now = time.monotonic()
                        if now - t0 > hard_cap:
                            raise RuntimeError(f"Download exceeded {hard_cap}s time budget ({total} bytes)")
                        if now - last_check_t >= 25.0:
                            if total - last_check_bytes < 120_000:
                                raise RuntimeError(f"Download stalled (<5 KB/s over 25s at {total} bytes)")
                            last_check_t = now
                            last_check_bytes = total
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_BYTES:
                            raise RuntimeError(f"Download exceeds {MAX_DOWNLOAD_BYTES} byte limit")
                        f.write(chunk)
                if total == 0:
                    tmp.unlink(missing_ok=True)
                    raise RuntimeError("Zero-byte download response")
                # Detect HTML landing/login/error page masquerading as PDF/ZIP
                head = tmp.open("rb").read(256).lstrip().lower()
                if (url.lower().endswith((".pdf", ".epub", ".zip")) or "/archive/" in url.lower()) and (
                    head.startswith(b"<!doctype html") or head.startswith(b"<html")
                ):
                    tmp.unlink(missing_ok=True)
                    raise RuntimeError(f"HTML landing/error page returned instead of binary file ({ctype})")
                tmp.replace(dest_path)
                return ctype, final_url, total
        except Exception as exc:
            last_exc = exc
            tmp_part = dest_path.with_suffix(dest_path.suffix + ".part")
            tmp_part.unlink(missing_ok=True)
            msg = str(exc)
            if any(k in msg for k in ("HTTP 404", "HTTP 403", "HTML landing", "SSLError", "time budget", "stalled", "exceeds", "ReadTimeout")):
                break
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(str(last_exc) if last_exc else "download_failed")


def _git_shallow_zip_fallback(repo_url: str, branch_hint: str, dest_zip: Path) -> Optional[str]:
    """Shallow-clone oversized GitHub repos (--filter=blob:limit=1m) and zip source book content."""
    m = re.match(r"^https?://github\.com/([^/]+)/([^/#?]+)", repo_url.strip(), re.I)
    if not m:
        return None
    owner, repo = m.group(1), m.group(2).removesuffix(".git")
    clone_url = f"https://github.com/{owner}/{repo}.git"
    clone_dir = dest_zip.parent / f"{dest_zip.stem}_git"
    if clone_dir.exists():
        shutil.rmtree(clone_dir, ignore_errors=True)
    try:
        cmd = ["git", "clone", "--depth", "1", "--filter=blob:limit=1m"]
        if branch_hint:
            cmd.extend(["--branch", branch_hint])
        cmd.extend([clone_url, str(clone_dir)])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        if proc.returncode != 0 and branch_hint:
            shutil.rmtree(clone_dir, ignore_errors=True)
            proc = subprocess.run(["git", "clone", "--depth", "1", "--filter=blob:limit=1m", clone_url, str(clone_dir)], capture_output=True, text=True, timeout=240)
        if proc.returncode != 0 or not clone_dir.exists():
            return None
        with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in clone_dir.rglob("*"):
                if not p.is_file():
                    continue
                rel = p.relative_to(clone_dir).as_posix()
                if rel.startswith(".git/"):
                    continue
                if p.stat().st_size > 8 * 1024 * 1024:
                    continue
                zf.write(p, f"{repo}/{rel}")
        return clone_url
    except Exception:
        return None
    finally:
        shutil.rmtree(clone_dir, ignore_errors=True)


def _discover_github_fallbacks(repo_url: str) -> list[str]:
    """Inspect GitHub repo default branch and latest releases for direct PDF/EPUB/ZIP links."""
    m = re.match(r"^https?://github\.com/([^/]+)/([^/#?]+)", repo_url.strip(), re.I)
    if not m:
        return []
    owner, repo = m.group(1), m.group(2).removesuffix(".git")
    candidates: list[str] = []
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    try:
        r = requests.get(f"https://api.github.com/repos/{owner}/{repo}", headers=headers, timeout=15)
        if r.status_code == 200:
            def_br = r.json().get("default_branch")
            if def_br:
                candidates.append(f"https://github.com/{owner}/{repo}/archive/refs/heads/{def_br}.zip")
    except Exception:
        pass
    try:
        rel = requests.get(f"https://api.github.com/repos/{owner}/{repo}/releases", headers=headers, timeout=15)
        if rel.status_code == 200:
            for item in rel.json()[:3]:
                for a in item.get("assets") or []:
                    dl = a.get("browser_download_url", "")
                    if dl.lower().endswith((".pdf", ".epub", ".zip")):
                        candidates.append(dl)
    except Exception:
        pass
    # Common branch fallbacks if API rate-limited
    for br in ("main", "master"):
        u = f"https://github.com/{owner}/{repo}/archive/refs/heads/{br}.zip"
        if u not in candidates:
            candidates.append(u)
    return candidates


def _discover_landing_page_links(source_url: str) -> list[str]:
    if not source_url.startswith("http"):
        return []
    found: list[str] = []
    try:
        r = requests.get(source_url, headers={"User-Agent": USER_AGENT}, timeout=15, allow_redirects=True)
        if r.status_code != 200 or "html" not in (r.headers.get("Content-Type") or "").lower():
            return []
        soup = BeautifulSoup(r.text, "lxml")
        for a in soup.find_all("a", href=True):
            full = urljoin(r.url, a["href"]).split("#")[0]
            low = full.lower()
            if low.endswith((".pdf", ".epub")) or "/archive/refs/heads/" in low:
                if full not in found:
                    found.append(full)
    except Exception:
        pass
    return found[:8]


def _detect_format_from_file(path: Path, ctype: str, final_url: str) -> str:
    head = path.read_bytes()[:16]
    if head.startswith(b"%PDF-"):
        return "pdf"
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as zf:
            if "META-INF/container.xml" in zf.namelist():
                return "epub"
        return "github_zip"
    if "pdf" in ctype or final_url.lower().endswith(".pdf"):
        return "pdf"
    if "epub" in ctype or final_url.lower().endswith(".epub"):
        return "epub"
    return "unknown"


def _materialize_book_dir(
    settings: AEKBSettings,
    asset: dict[str, Any],
    manifest: dict[str, Any],
    raw_tmp_path: Path,
    chapters: list[tuple[str, str]],
    verif: dict[str, Any],
    resolved_final_url: str,
    mime_type: str,
) -> Path:
    """Persist preserved raw asset, extracted chapters, TOC, BOOK_MAP, LICENSE, and metadata."""
    primary_id = asset["primary_book_ids"][0] if asset["primary_book_ids"] else asset["asset_id"]
    book_meta = manifest["books"].get(primary_id) or manifest["books"][asset["all_book_ids"][0]]
    title = asset["canonical_asset_title"]
    slug = f"{_slugify(title)}-{primary_id.lower()}"
    bdir = settings.acquired_library_dir / "books" / slug
    raw_dir = bdir / "raw"
    ch_dir = bdir / "chapters"
    for d in (raw_dir, ch_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    fmt = verif["format"]
    ext = "pdf" if fmt == "pdf" else ("epub" if fmt == "epub" else "zip")
    raw_dest = raw_dir / f"source.{ext}"
    if raw_tmp_path.resolve() != raw_dest.resolve():
        shutil.copy2(raw_tmp_path, raw_dest)

    sha = _sha256_file(raw_dest)
    fsize = raw_dest.stat().st_size

    tot_eq, tot_tbl, tot_fig, tot_code, tot_words = 0, 0, 0, 0, 0
    ch_records: list[tuple[str, str, int]] = []
    for idx, (ch_t, ch_md) in enumerate(chapters, 1):
        fn = f"{idx:04d}-{_slugify(ch_t, 44)}.md"
        (ch_dir / fn).write_text(ch_md.strip() + "\n", encoding="utf-8")
        feats = _count_markdown_features(ch_md)
        tot_eq += feats["equations"]
        tot_tbl += feats["tables"]
        tot_fig += feats["figures"]
        tot_code += feats["code_blocks"]
        tot_words += feats["total_words"]
        ch_records.append((fn, ch_t, feats["total_words"]))

    cats_str = ", ".join(asset["all_categories"])
    header = (
        f"# {title}\n\n"
        f"- **Asset ID:** `{asset['asset_id']}`\n"
        f"- **Canonical Book ID:** `{primary_id}`\n"
        f"- **Categories:** `{cats_str}`\n"
        f"- **Authors:** {book_meta['authors']}\n"
        f"- **Edition:** {book_meta['edition']}\n"
        f"- **Direct Download URL:** <{asset['direct_download_url']}>\n"
        f"- **Resolved URL:** <{resolved_final_url}>\n"
        f"- **Raw SHA-256:** `{sha}`\n\n---\n\n"
    )
    (bdir / "FULL_BOOK.md").write_text(
        header + "\n\n---\n\n".join(t for _, t in chapters),
        encoding="utf-8",
    )

    toc_lines = [f"# Table of Contents — {title}", "", f"- **Format:** `{fmt}`", "", "## Chapters", ""]
    for i, (fn, ct, wc) in enumerate(ch_records, 1):
        toc_lines.append(f"{i}. [{ct}](chapters/{fn}) ({wc:,} words)")
    (bdir / "TOC.md").write_text("\n".join(toc_lines) + "\n", encoding="utf-8")

    (bdir / "BOOK_MAP.md").write_text(
        f"# Book Map — {title}\n\n"
        f"- **Categories:** `{cats_str}`\n"
        f"- **Chapters:** {len(ch_records)}\n"
        f"- **Pages (PDF):** {verif.get('page_count', 0)}\n"
        f"- **Words:** {tot_words:,}\n"
        f"- **Equations:** {tot_eq} | **Tables:** {tot_tbl} | **Figures:** {tot_fig} | **Code Blocks:** {tot_code}\n",
        encoding="utf-8",
    )

    (bdir / "LICENSE_AND_ACCESS.md").write_text(
        f"# License & Access Provenance — {title}\n\n"
        f"- **Asset ID:** `{asset['asset_id']}`\n"
        f"- **Catalog IDs Linked:** `{', '.join(asset['all_book_ids'])}`\n"
        f"- **Exact Canonical IDs:** `{', '.join(asset['primary_book_ids']) or 'None (Open Equivalent)'}`\n"
        f"- **Open Equivalent IDs:** `{', '.join(asset['equivalent_book_ids']) or 'None'}`\n"
        f"- **Original Source:** {book_meta['original_source']}\n"
        f"- **Download URL:** <{asset['direct_download_url']}>\n"
        f"- **Resolved URL:** <{resolved_final_url}>\n"
        f"- **MIME Type:** `{mime_type}`\n"
        f"- **Size (Bytes):** `{fsize}`\n"
        f"- **Raw SHA-256:** `{sha}`\n"
        f"- **Note:** Public download availability does not automatically grant redistribution or external training rights.\n",
        encoding="utf-8",
    )

    meta = {
        "source_id": f"CAT-{primary_id}",
        "asset_id": asset["asset_id"],
        "catalog_book_ids": asset["all_book_ids"],
        "primary_catalog_ids": asset["primary_book_ids"],
        "equivalent_catalog_ids": asset["equivalent_book_ids"],
        "title": title,
        "authors": book_meta["authors"],
        "edition": book_meta["edition"],
        "publication_year": book_meta["publication_year"],
        "domain": book_meta["category_names"][0],
        "categories": asset["all_categories"],
        "source_category": "open_book",
        "license": "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS",
        "official_url": book_meta["original_source"],
        "download_url": resolved_final_url,
        "raw_file": str(raw_dest),
        "raw_sha256": sha,
        "file_size_bytes": fsize,
        "mime_type": mime_type,
        "format": fmt,
        "page_count": verif.get("page_count", 0),
        "chapters_count": len(ch_records),
        "word_count": tot_words,
        "equations": tot_eq,
        "tables": tot_tbl,
        "figures": tot_fig,
        "code_blocks": tot_code,
    }
    (bdir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    (bdir / "metadata.yaml").write_text("\n".join(f"{k}: {json.dumps(v)}" for k, v in meta.items()) + "\n", encoding="utf-8")
    (bdir / "INGESTION_STATUS.json").write_text(
        json.dumps(
            {
                "source_id": meta["source_id"],
                "asset_id": asset["asset_id"],
                "status": "COMPLETENESS_VERIFIED",
                "verification": verif,
                "verified_utc": utc_now_iso(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return bdir


def _process_single_asset(
    settings: AEKBSettings,
    asset: dict[str, Any],
    manifest: dict[str, Any],
    staging_dir: Path,
    existing_by_url: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Process one unique physical asset (reusing verified local copy if identical & untruncated)."""
    nurl = asset["normalized_url"]
    primary_id = asset["primary_book_ids"][0] if asset["primary_book_ids"] else asset["asset_id"]
    book_meta = manifest["books"].get(primary_id) or manifest["books"][asset["all_book_ids"][0]]

    # 1. Check if asset directory already completed on disk from prior checkpoint
    if asset.get("download_status") == "DOWNLOAD_FULL" and asset.get("local_book_dir"):
        ldir = Path(asset["local_book_dir"])
        if (ldir / "INGESTION_STATUS.json").exists() and (ldir / "metadata.json").exists() and any((ldir / "chapters").glob("*.md")):
            return asset

    # 2. Check existing source_registry match with matching download URL & preserved raw file
    existing = existing_by_url.get(nurl)
    if existing and existing.get("local_file_location"):
        edir = Path(existing["local_file_location"])
        raw_files = list((edir / "raw").glob("source.*")) if (edir / "raw").exists() else []
        if raw_files and (edir / "metadata.json").exists():
            raw_f = raw_files[0]
            fmt = _detect_format_from_file(raw_f, "", asset["direct_download_url"])
            try:
                old_meta = json.loads((edir / "metadata.json").read_text(encoding="utf-8"))
                # Re-extract cleanly if previous pipeline truncated PDF at 350 pages or ZIP at 85 chapters
                if fmt == "pdf":
                    doc_test = pymupdf.open(str(raw_f))
                    pc = doc_test.page_count
                    doc_test.close()
                    if pc <= 350 and (edir / "chapters").exists() and len(list((edir / "chapters").glob("*.md"))) >= 1:
                        verif = {"valid": True, "format": "pdf", "page_count": pc, "chapter_count": old_meta.get("chapters_count", 1), "total_words": old_meta.get("word_count", 0)}
                        asset.update({
                            "download_status": "DOWNLOAD_FULL",
                            "completeness_status": "COMPLETENESS_VERIFIED",
                            "file_path": str(raw_f),
                            "local_book_dir": str(edir),
                            "resolved_final_url": existing.get("download_url") or asset["direct_download_url"],
                            "file_size_bytes": raw_f.stat().st_size,
                            "sha256": _sha256_file(raw_f),
                            "mime_type": "application/pdf",
                            "page_count": pc,
                            "chapter_count": int(old_meta.get("chapters_count", 0)),
                            "word_count": int(old_meta.get("word_count", 0)),
                            "download_timestamp": existing.get("verification_date") or utc_now_iso(),
                            "verification": verif,
                            "failure_reason": "",
                        })
                        return asset
                elif fmt == "github_zip" and (edir / "chapters").exists():
                    ch_n = len(list((edir / "chapters").glob("*.md")))
                    if 3 <= ch_n < 85:
                        verif = {"valid": True, "format": "github_zip", "page_count": 0, "chapter_count": ch_n, "total_words": old_meta.get("word_count", 0)}
                        asset.update({
                            "download_status": "DOWNLOAD_FULL",
                            "completeness_status": "COMPLETENESS_VERIFIED",
                            "file_path": str(raw_f),
                            "local_book_dir": str(edir),
                            "resolved_final_url": existing.get("download_url") or asset["direct_download_url"],
                            "file_size_bytes": raw_f.stat().st_size,
                            "sha256": _sha256_file(raw_f),
                            "mime_type": "application/zip",
                            "page_count": 0,
                            "chapter_count": ch_n,
                            "word_count": int(old_meta.get("word_count", 0)),
                            "download_timestamp": existing.get("verification_date") or utc_now_iso(),
                            "verification": verif,
                            "failure_reason": "",
                        })
                        return asset
                # Otherwise re-extract full un-truncated content from existing raw file!
                chapters, verif = (
                    verify_and_extract_pdf(raw_f, asset["canonical_asset_title"])
                    if fmt == "pdf"
                    else (verify_and_extract_epub(raw_f, asset["canonical_asset_title"]) if fmt == "epub" else verify_and_extract_zip_book(raw_f, asset["canonical_asset_title"]))
                )
                bdir = _materialize_book_dir(settings, asset, manifest, raw_f, chapters, verif, asset["direct_download_url"], f"application/{fmt}")
                asset.update({
                    "download_status": "DOWNLOAD_FULL",
                    "completeness_status": "COMPLETENESS_VERIFIED",
                    "file_path": str(bdir / "raw" / f"source.{'pdf' if fmt=='pdf' else ('epub' if fmt=='epub' else 'zip')}"),
                    "local_book_dir": str(bdir),
                    "resolved_final_url": asset["direct_download_url"],
                    "file_size_bytes": Path(bdir / "raw" / f"source.{'pdf' if fmt=='pdf' else ('epub' if fmt=='epub' else 'zip')}").stat().st_size,
                    "sha256": _sha256_file(raw_f),
                    "mime_type": f"application/{fmt}",
                    "page_count": verif.get("page_count", 0),
                    "chapter_count": verif.get("chapter_count", 0),
                    "word_count": verif.get("total_words", 0),
                    "download_timestamp": utc_now_iso(),
                    "verification": verif,
                    "failure_reason": "",
                })
                return asset
            except Exception:
                pass  # Fall through to clean fresh download

    # 3. Build candidate download URL list (direct URL first, then verified fallbacks)
    urls_to_try: list[str] = [asset["direct_download_url"]]
    attempted: list[dict[str, str]] = list(asset.get("attempted_urls") or [])
    tried_set = {u for u in []}

    def _try_url(cand_url: str) -> Optional[tuple[Path, str, str, list[tuple[str, str]], dict[str, Any]]]:
        if cand_url in tried_set:
            return None
        tried_set.add(cand_url)
        tmp_dl = staging_dir / f"{asset['asset_id']}.bin"
        try:
            ctype, final_url, size = _stream_download(cand_url, tmp_dl)
            fmt = _detect_format_from_file(tmp_dl, ctype, final_url)
            if fmt == "pdf":
                chapters, verif = verify_and_extract_pdf(tmp_dl, asset["canonical_asset_title"])
            elif fmt == "epub":
                chapters, verif = verify_and_extract_epub(tmp_dl, asset["canonical_asset_title"])
            elif fmt == "github_zip":
                chapters, verif = verify_and_extract_zip_book(tmp_dl, asset["canonical_asset_title"])
            else:
                raise RuntimeError(f"unsupported_or_non_book_format ({ctype})")
            attempted.append({"url": cand_url, "status": "VERIFIED", "detail": f"{fmt}: {verif['chapter_count']} ch, {verif['total_words']} words"})
            return tmp_dl, ctype or f"application/{fmt}", final_url, chapters, verif
        except Exception as exc:
            tmp_dl.unlink(missing_ok=True)
            attempted.append({"url": cand_url, "status": "FAILED", "detail": str(exc)[:220]})
            return None

    result = _try_url(urls_to_try[0])

    # Fallback discovery on failure (Section 2)
    if result is None:
        last_err = attempted[-1]["detail"] if attempted else ""
        repo_u = asset.get("repository_url") or (asset["direct_download_url"] if "github.com/" in asset["direct_download_url"] else "")
        if repo_u and asset.get("expected_format") == "github_zip" and any(k in last_err for k in ("time budget", "exceeds", "stalled", "ReadTimeout", "incomplete", "code_only")):
            m_br = re.search(r"/refs/heads/([^/.]+)\.zip", asset["direct_download_url"])
            br_hint = m_br.group(1) if m_br else ""
            tmp_git = staging_dir / f"{asset['asset_id']}.bin"
            cloned = _git_shallow_zip_fallback(repo_u, br_hint, tmp_git)
            if cloned and tmp_git.exists():
                try:
                    chapters, verif = verify_and_extract_zip_book(tmp_git, asset["canonical_asset_title"])
                    attempted.append({"url": cloned, "status": "VERIFIED", "detail": f"shallow_git_zip: {verif['chapter_count']} ch, {verif['total_words']} words"})
                    result = (tmp_git, "application/zip", cloned, chapters, verif)
                except Exception as exc:
                    tmp_git.unlink(missing_ok=True)
                    attempted.append({"url": cloned, "status": "FAILED", "detail": f"shallow_git_zip: {str(exc)[:180]}"})
        if result is None:
            fallbacks: list[str] = []
            if repo_u and not any(k in last_err for k in ("time budget", "exceeds")):
                fallbacks.extend(_discover_github_fallbacks(repo_u))
            if book_meta.get("original_source", "").startswith("http"):
                fallbacks.extend(_discover_landing_page_links(book_meta["original_source"]))
            for fu in fallbacks[:5]:
                result = _try_url(fu)
                if result is not None:
                    break

    asset["attempted_urls"] = attempted
    if result is None:
        asset["download_status"] = "FAILED_UNRESOLVED"
        asset["completeness_status"] = "INCOMPLETE_OR_UNAVAILABLE"
        asset["failure_reason"] = attempted[-1]["detail"] if attempted else "unknown_failure"
        return asset

    tmp_dl, mime_type, final_url, chapters, verif = result
    bdir = _materialize_book_dir(settings, asset, manifest, tmp_dl, chapters, verif, final_url, mime_type)
    tmp_dl.unlink(missing_ok=True)
    ext = "pdf" if verif["format"] == "pdf" else ("epub" if verif["format"] == "epub" else "zip")
    raw_file = bdir / "raw" / f"source.{ext}"

    asset.update(
        {
            "download_status": "DOWNLOAD_FULL",
            "completeness_status": "COMPLETENESS_VERIFIED",
            "file_path": str(raw_file),
            "local_book_dir": str(bdir),
            "resolved_final_url": final_url,
            "file_size_bytes": raw_file.stat().st_size,
            "sha256": _sha256_file(raw_file),
            "mime_type": mime_type,
            "page_count": verif.get("page_count", 0),
            "chapter_count": verif.get("chapter_count", 0),
            "word_count": verif.get("total_words", 0),
            "download_timestamp": utc_now_iso(),
            "verification": verif,
            "failure_reason": "",
        }
    )
    return asset


def sync_manifest_books_from_assets(manifest: dict[str, Any]) -> None:
    asset_map = {a["asset_id"]: a for a in manifest["physical_assets"]}
    for bid, book in manifest["books"].items():
        asset = asset_map.get(book["asset_id"])
        if not asset:
            continue
        book["download_status"] = asset["download_status"]
        book["completeness_status"] = asset["completeness_status"]
        book["resolved_final_url"] = asset.get("resolved_final_url", "")
        book["file_path"] = asset.get("file_path", "")
        book["local_book_dir"] = asset.get("local_book_dir", "")
        book["file_size_bytes"] = asset.get("file_size_bytes", 0)
        book["sha256"] = asset.get("sha256", "")
        book["mime_type"] = asset.get("mime_type", "")
        book["pages_or_chapters"] = asset.get("page_count") or asset.get("chapter_count") or 0
        book["word_count"] = asset.get("word_count", 0)
        book["download_timestamp"] = asset.get("download_timestamp", "")
        book["attempted_urls"] = asset.get("attempted_urls", [])
        book["failure_reason"] = asset.get("failure_reason", "")
        book["ingestion_status"] = "EXTRACTED_AND_INDEXED" if asset["download_status"] == "DOWNLOAD_FULL" else "FAILED"
        book["index_status"] = "PENDING_INDEX" if asset["download_status"] == "DOWNLOAD_FULL" else "NOT_INDEXED"


def run_catalog_book_acquisition(
    settings: AEKBSettings,
    manifest_path: Path,
    max_workers: int = 2,
    only_failed: bool = False,
    only_pending: bool = False,
) -> dict[str, Any]:
    """Execute checkpointed acquisition over all unique physical book assets in manifest."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    staging_dir = settings.acquired_library_dir / "_staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    for part in staging_dir.glob("*.part"):
        part.unlink(missing_ok=True)

    # Load existing active sources keyed by normalized download_url for safe deduplication
    existing_by_url: dict[str, dict[str, Any]] = {}
    if settings.source_registry_db.exists():
        conn = sqlite3.connect(str(settings.source_registry_db))
        conn.row_factory = sqlite3.Row
        for row in conn.execute("SELECT * FROM sources WHERE acquisition_status != 'removed_out_of_scope'").fetchall():
            durl = row["download_url"] or ""
            if durl:
                existing_by_url[normalize_url(durl)] = dict(row)
        conn.close()

    if only_pending:
        targets = [a for a in manifest["physical_assets"] if a.get("download_status") == "PENDING"]
    elif only_failed:
        targets = [a for a in manifest["physical_assets"] if a.get("download_status") == "FAILED_UNRESOLVED"]
    else:
        targets = [a for a in manifest["physical_assets"] if a.get("download_status") != "DOWNLOAD_FULL"]
    targets.sort(key=lambda a: 0 if a.get("expected_format") == "pdf" else 1)
    print(f"[CATALOG] Total physical assets: {len(manifest['physical_assets'])}, pending this run: {len(targets)}", flush=True)

    completed = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {
            pool.submit(_process_single_asset, settings, asset, manifest, staging_dir, existing_by_url): idx
            for idx, asset in enumerate(targets)
        }
        for fut in as_completed(futs):
            res_asset = fut.result()
            completed += 1
            sync_manifest_books_from_assets(manifest)
            write_manifest(manifest, manifest_path)
            status = res_asset["download_status"]
            print(
                f"[{completed}/{len(targets)}] {res_asset['asset_id']} ({status}) -> {res_asset['canonical_asset_title'][:55]} "
                f"[ch={res_asset.get('chapter_count', 0)}, words={res_asset.get('word_count', 0)}, err={res_asset.get('failure_reason', '')[:70]}]",
                flush=True,
            )

    sync_manifest_books_from_assets(manifest)
    write_manifest(manifest, manifest_path)
    ok_assets = sum(1 for a in manifest["physical_assets"] if a["download_status"] == "DOWNLOAD_FULL")
    fail_assets = [a for a in manifest["physical_assets"] if a["download_status"] != "DOWNLOAD_FULL"]
    return {
        "total_assets": len(manifest["physical_assets"]),
        "verified_assets": ok_assets,
        "failed_assets_count": len(fail_assets),
        "failed_assets": [{"asset_id": a["asset_id"], "url": a["direct_download_url"], "reason": a["failure_reason"]} for a in fail_assets],
    }
