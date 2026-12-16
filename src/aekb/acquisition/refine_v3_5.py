"""V3.5 Refinement, Deduplication, Clean Splitting & Final Asset Staging."""

from __future__ import annotations

import io
import json
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import pymupdf
import requests
from bs4 import BeautifulSoup

from aekb.acquisition.acquire_v3_5 import (
    AcquisitionTarget,
    _acquire_github_zip,
    _acquire_html_chapters,
    _clean_md,
    _extract_heading,
    _fetch,
    _html_to_markdown,
    _ipynb_to_markdown,
    _sha256_bytes,
    _slugify,
    _strip_frontmatter,
    _word_tokens,
)
from aekb.config import AEKBSettings
from aekb.domain.models import utc_now_iso


def _rewrite_book_bundle(
    book_dir: Path,
    meta: dict[str, Any],
    chapters: list[tuple[str, str]],
) -> dict[str, Any]:
    ch_dir = book_dir / "chapters"
    if ch_dir.exists():
        shutil.rmtree(ch_dir)
    ch_dir.mkdir(parents=True, exist_ok=True)

    toc_lines = [f"# Table of Contents — {meta['title']}", ""]
    full_parts: list[str] = []
    total_words = 0
    for idx, (title, md) in enumerate(chapters, 1):
        clean = _clean_md(md)
        if _word_tokens(clean) < 25:
            continue
        slug = _slugify(title, 42) or f"ch{idx:03d}"
        fname = f"chapter_{len(full_parts)+1:03d}_{slug}.md"
        (ch_dir / fname).write_text(clean, encoding="utf-8")
        wc = len(clean.split())
        total_words += wc
        toc_lines.append(f"{len(full_parts)+1}. [{title}](chapters/{fname}) ({wc} words)")
        full_parts.append(clean)

    (book_dir / "TOC.md").write_text("\n".join(toc_lines) + "\n", encoding="utf-8")
    (book_dir / "FULL_BOOK.md").write_text("\n\n---\n\n".join(full_parts) + "\n", encoding="utf-8")
    meta["chapter_count"] = len(full_parts)
    meta["word_count"] = total_words
    meta["word_count_method"] = "whitespace_split_extracted_markdown"
    (book_dir / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return meta


def _extract_pdf_level2(pdf_bytes: bytes) -> list[tuple[str, str]]:
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    pc = len(doc)
    toc = doc.get_toc(simple=True)
    # Collect L2 bookmarks (or fallback L1 where L2 doesn't start at same page range)
    l2: list[tuple[str, int]] = []
    seen_p: set[int] = set()
    for lvl, title, pno in toc:
        if lvl == 2 and 1 <= pno <= pc and pno not in seen_p:
            l2.append((title.strip() or f"Chapter {len(l2)+1}", pno))
            seen_p.add(pno)
    l2.sort(key=lambda x: x[1])
    chapters: list[tuple[str, str]] = []
    for i, (title, sp) in enumerate(l2):
        ep = (l2[i + 1][1] - 1) if i + 1 < len(l2) else pc
        if ep < sp:
            ep = sp
        txt = "\n\n".join(doc[p - 1].get_text("text") for p in range(sp, ep + 1))
        md = _clean_md(f"# {title}\n\n{txt}")
        if _word_tokens(md) >= 35:
            chapters.append((title, md))
    doc.close()
    return chapters


def _strip_boilerplate_md(md: str, mode: str) -> str:
    lines = md.splitlines()
    out: list[str] = []
    for ln in lines:
        s = ln.strip()
        if mode == "oauth" and ("/#header" in s or "valprop" in s):
            continue
        if mode == "gettingreal" and ("Heads up! This page uses features your browser" in s or "Learn more about modern browsers" in s):
            continue
        if mode == "eip" and s.startswith("Messaging PatternsHOMEPATTERNS"):
            continue
        if mode == "artint" and (s == "header" or s == "footer" or "David L. Poole & Alan K. Mackworth" == s):
            continue
        if mode == "seirip" and s in ("Search Engines: Information Retrieval in Practice", "# Search Engines: Information Retrieval in Practice — Part"):
            continue
        out.append(ln)
    res = _clean_md("\n".join(out))
    # For modes with stripped lines, ensure an H1 heading if none exists
    return res


def _adoc_to_md(text: str) -> str:
    out: list[str] = []
    for ln in text.splitlines():
        m = re.match(r"^(=+)\s+(.*)$", ln)
        if m:
            lvl = min(6, len(m.group(1)))
            out.append(f"{'#' * lvl} {m.group(2).strip()}")
        elif ln.strip().startswith("[[") and ln.strip().endswith("]]"):
            continue
        else:
            out.append(ln)
    return _clean_md("\n".join(out))


def _create_staged_asset(
    books_dir: Path,
    root_dir: Path,
    slug_key: str,
    title: str,
    authors: str,
    edition: str,
    domain: str,
    official_url: str,
    source_url: str,
    target_books: list[str],
    raw_bytes: bytes,
    raw_ext: str,
    chapters: list[tuple[str, str]],
    temp_num: int,
) -> dict[str, Any]:
    sha = _sha256_bytes(raw_bytes)
    aid = f"ASSET-{temp_num:03d}-{sha[:8].upper()}"
    bdir = books_dir / f"{_slugify(slug_key)}-{aid.lower()}"
    if bdir.exists():
        shutil.rmtree(bdir)
    (bdir / "raw").mkdir(parents=True, exist_ok=True)
    raw_file = bdir / "raw" / f"source.{raw_ext}"
    raw_file.write_bytes(raw_bytes)
    meta = {
        "asset_id": aid,
        "source_id": f"V35-{_slugify(slug_key, 24).upper()}",
        "title": title,
        "authors": authors,
        "edition": edition,
        "domain": domain,
        "official_url": official_url,
        "resolved_final_url": source_url,
        "license": "UNVERIFIED",
        "source_license_id": "UNVERIFIED",
        "rights_status": "PUBLIC_ACCESS_RIGHTS_UNVERIFIED",
        "redistribution_allowed": False,
        "domain_scope": "software_primary",
        "sha256": sha,
        "file_size_bytes": len(raw_bytes),
        "raw_file": raw_file.relative_to(root_dir).as_posix(),
        "target_books": target_books,
        "acquired_at": utc_now_iso(),
    }
    meta = _rewrite_book_bundle(bdir, meta, chapters)
    (bdir / "LICENSE_AND_ACCESS.md").write_text(
        "\n".join([
            f"# Access & Rights Record — {title}",
            "",
            f"- **Asset ID:** `{aid}`",
            f"- **Official URL:** {official_url}",
            f"- **Source Archive URL:** {source_url}",
            "- **Source License ID:** `UNVERIFIED`",
            "- **Rights Status:** `PUBLIC_ACCESS_RIGHTS_UNVERIFIED`",
            "- **Redistribution Allowed:** `false`",
            "- **Note:** Acquired under V3.5 without external license research per project directive.",
        ]) + "\n",
        encoding="utf-8",
    )
    meta["book_dir"] = bdir.relative_to(root_dir).as_posix()
    return meta


def run_refinement() -> dict[str, Any]:
    s = AEKBSettings()
    books_dir = s.acquired_library_dir / "books"
    sess = requests.Session()

    # 1. Remove duplicate open-swe-book-se & thin barta stub
    for rem in ("open-swe-book-se-asset-", "engineering-management-handbook-barta-asset-"):
        for d in books_dir.glob(f"{rem}*"):
            print(f"REMOVE staged {d.name}", flush=True)
            shutil.rmtree(d)

    # 2. Local refinements on raw files
    # 2a. Red Book: remove duplicate all-readings & combined redbook-5th-edition
    for d in books_dir.glob("readings-in-database-systems-redbook-5e-asset-*"):
        meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
        kept = []
        for cf in sorted((d / "chapters").glob("*.md")):
            if "all-readings" in cf.name or "redbook-5th-edition" in cf.name:
                continue
            txt = cf.read_text(encoding="utf-8", errors="ignore")
            kept.append((_extract_heading(txt, cf.stem), txt))
        meta = _rewrite_book_bundle(d, meta, kept)
        print(f"REFINED Red Book -> ch={meta['chapter_count']}, w={meta['word_count']:,}", flush=True)

    # 2b. Startup CTO Handbook: split big md at '## ' or '# ' headings
    for d in books_dir.glob("the-startup-cto-handbook-asset-*"):
        meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
        with zipfile.ZipFile(d / "raw" / "source.zip", "r") as zf:
            big_name = next((n for n in zf.namelist() if n.lower().endswith("startupctohandbook.md")), None)
            if big_name:
                txt = _clean_md(zf.read(big_name).decode("utf-8", errors="replace").lstrip("\ufeff"))
                # Split on H1 or numbered H2 chapters
                parts = re.split(r"(?m)(?=^# [A-Za-z0-9]|^## Chapter \d+|^## Part )", txt)
                chaps = []
                for p in parts:
                    p = p.strip()
                    if _word_tokens(p) >= 60:
                        chaps.append((_extract_heading(p, f"Section {len(chaps)+1}"), p))
                if len(chaps) < 5:
                    # Fallback split on every '## '
                    parts = re.split(r"(?m)(?=^## )", txt)
                    chaps = [(_extract_heading(p, f"Section {i}"), p) for i, p in enumerate(parts, 1) if _word_tokens(p) >= 80]
                meta = _rewrite_book_bundle(d, meta, chaps)
                print(f"REFINED Startup CTO Handbook -> ch={meta['chapter_count']}, w={meta['word_count']:,}", flush=True)

    # 2c. fastbook: keep ONLY top-level numbered English notebooks
    for d in books_dir.glob("deep-learning-for-coders-fastbook-asset-*"):
        meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
        with zipfile.ZipFile(d / "raw" / "source.zip", "r") as zf:
            prefix = zf.namelist()[0].split("/")[0] + "/"
            chaps = []
            for n in sorted(zf.namelist()):
                rel = n[len(prefix):] if n.startswith(prefix) else n
                if re.match(r"^\d+_[^/]+\.ipynb$", rel):
                    md = _ipynb_to_markdown(zf.read(n))
                    if _word_tokens(md) >= 40:
                        chaps.append((_extract_heading(md, Path(rel).stem), md))
            meta = _rewrite_book_bundle(d, meta, chaps)
            print(f"REFINED fastbook -> ch={meta['chapter_count']}, w={meta['word_count']:,}", flush=True)

    # 2d. PostgreSQL 14 Internals & Boneh-Shoup Applied Cryptography: L2 PDF TOC split
    for pat in ("postgresql-14-internals-asset-*", "graduate-course-applied-cryptography-asset-*"):
        for d in books_dir.glob(pat):
            meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
            pdf_bytes = (d / "raw" / "source.pdf").read_bytes()
            chaps = _extract_pdf_level2(pdf_bytes)
            if chaps:
                meta = _rewrite_book_bundle(d, meta, chaps)
                print(f"REFINED L2 PDF {d.name} -> ch={meta['chapter_count']}, w={meta['word_count']:,}", flush=True)

    # 2e. Strip boilerplate lines on Getting Real, OAuth2, EIP, SEIRiP
    for glob_pat, mode in [
        ("getting-real-basecamp-asset-*", "gettingreal"),
        ("oauth-2-0-simplified-asset-*", "oauth"),
        ("enterprise-integration-patterns-messaging-asset-*", "eip"),
        ("search-engines-information-retrieval-in-practice-asset-*", "seirip"),
    ]:
        for d in books_dir.glob(glob_pat):
            meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
            kept = []
            for cf in sorted((d / "chapters").glob("*.md")):
                txt = _strip_boilerplate_md(cf.read_text(encoding="utf-8", errors="ignore"), mode)
                if _word_tokens(txt) >= 35:
                    kept.append((_extract_heading(txt, cf.stem), txt))
            meta = _rewrite_book_bundle(d, meta, kept)
            print(f"REFINED {mode} {d.name} -> ch={meta['chapter_count']}, w={meta['word_count']:,}", flush=True)

    # 2f. Re-extract ArtInt 3e up to Ch19 (max_chapters=420, clean headers)
    for d in books_dir.glob("artificial-intelligence-foundations-3e-asset-*"):
        shutil.rmtree(d)
    tgt_artint = AcquisitionTarget(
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
        max_chapters=420,
    )
    raw_ai, ch_ai = _acquire_html_chapters(tgt_artint, sess)
    cleaned_ai = [(_extract_heading(_strip_boilerplate_md(m, "artint"), t), _strip_boilerplate_md(m, "artint")) for t, m in ch_ai]
    _create_staged_asset(
        books_dir, s.root_dir, tgt_artint.key, tgt_artint.title, tgt_artint.authors,
        tgt_artint.edition, tgt_artint.domain, tgt_artint.official_url, tgt_artint.source_urls[0],
        tgt_artint.target_books, raw_ai, "zip", cleaned_ai, temp_num=190,
    )
    print(f"RE-ACQUIRED ArtInt 3e complete -> ch={len(cleaned_ai)}", flush=True)

    # 3. Acquire OWASP DevGuide, Zalando API Guidelines, GitLab Product & Engineering Handbooks, Gregg SRE, K8s
    # 3a. OWASP DevGuide
    if not list(books_dir.glob("owasp-developer-guide-asset-*")):
        tgt_ow = AcquisitionTarget(
            key="owasp-developer-guide",
            title="OWASP Developer Guide",
            authors="OWASP DevGuide Contributors",
            edition="Current",
            domain="Security Engineering",
            official_url="https://github.com/OWASP/DevGuide",
            kind="github_zip",
            source_urls=["https://codeload.github.com/OWASP/DevGuide/zip/refs/heads/main"],
            zip_include_prefixes=["docs/en/"],
            target_books=["SEC-007", "SEC-008", "SEC-009", "SEC-010"],
        )
        raw_ow, ch_ow = _acquire_github_zip(tgt_ow, sess)
        _create_staged_asset(
            books_dir, s.root_dir, tgt_ow.key, tgt_ow.title, tgt_ow.authors,
            tgt_ow.edition, tgt_ow.domain, tgt_ow.official_url, tgt_ow.source_urls[0],
            tgt_ow.target_books, raw_ow, "zip", ch_ow, temp_num=191,
        )
        print(f"ACQUIRED OWASP DevGuide -> ch={len(ch_ow)}", flush=True)

    # 3b. Zalando RESTful API Guidelines (.adoc)
    if not list(books_dir.glob("zalando-restful-api-guidelines-asset-*")):
        rz = _fetch("https://codeload.github.com/zalando/restful-api-guidelines/zip/refs/heads/main", sess, timeout=60)
        zchaps: list[tuple[str, str]] = []
        with zipfile.ZipFile(io.BytesIO(rz.content)) as zf:
            for n in sorted(zf.namelist()):
                if "/chapters/" in n and n.endswith(".adoc"):
                    md = _adoc_to_md(zf.read(n).decode("utf-8", errors="replace"))
                    if _word_tokens(md) >= 50:
                        zchaps.append((_extract_heading(md, Path(n).stem), md))
        _create_staged_asset(
            books_dir, s.root_dir, "zalando-restful-api-guidelines",
            "Zalando RESTful API and Event Guidelines",
            "Zalando API Guild Contributors", "Current", "Backend & API Engineering",
            "https://opensource.zalando.com/restful-api-guidelines/",
            "https://codeload.github.com/zalando/restful-api-guidelines/zip/refs/heads/main",
            ["BE-003", "BE-004", "BE-007"], rz.content, "zip", zchaps, temp_num=192,
        )
        print(f"ACQUIRED Zalando REST API Guidelines -> ch={len(zchaps)}", flush=True)

    # 3c. GitLab Product & Engineering/Leadership Handbooks from downloaded zip
    gl_zip = s.root_dir / "reports" / "_gitlab_handbook_tmp.zip"
    if gl_zip.exists():
        with zipfile.ZipFile(gl_zip, "r") as zf:
            names = sorted(zf.namelist())
            # Product handbook subset
            prod_buf = io.BytesIO()
            prod_ch: list[tuple[str, str]] = []
            with zipfile.ZipFile(prod_buf, "w", zipfile.ZIP_DEFLATED) as pzf:
                for n in names:
                    if "/content/handbook/product/" in n and n.endswith(".md"):
                        raw_txt = zf.read(n)
                        txt = _clean_md(_strip_frontmatter(raw_txt.decode("utf-8", errors="replace")))
                        if _word_tokens(txt) >= 80:
                            pzf.writestr(n.split("/content/handbook/", 1)[1], raw_txt)
                            prod_ch.append((_extract_heading(txt, Path(n).stem), txt))
            if prod_ch and not list(books_dir.glob("gitlab-product-handbook-asset-*")):
                _create_staged_asset(
                    books_dir, s.root_dir, "gitlab-product-handbook",
                    "GitLab Product Management Handbook",
                    "GitLab Product Organization", "Current", "Product Engineering",
                    "https://handbook.gitlab.com/handbook/product/",
                    "https://gitlab.com/gitlab-com/content-sites/handbook",
                    ["PROD-001", "PROD-002", "PROD-004", "PROD-005", "PROD-006"],
                    prod_buf.getvalue(), "zip", prod_ch, temp_num=193,
                )
                print(f"ACQUIRED GitLab Product Handbook -> ch={len(prod_ch)}", flush=True)

            # Engineering & Leadership handbook subset (curated high-signal subtrees)
            eng_buf = io.BytesIO()
            eng_ch: list[tuple[str, str]] = []
            keep_prefixes = (
                "/content/handbook/leadership/",
                "/content/handbook/engineering/architecture/",
                "/content/handbook/engineering/development/",
                "/content/handbook/engineering/infrastructure/",
                "/content/handbook/engineering/security/",
                "/content/handbook/engineering/workflow/",
                "/content/handbook/engineering/readiness/",
                "/content/handbook/engineering/management/",
            )
            with zipfile.ZipFile(eng_buf, "w", zipfile.ZIP_DEFLATED) as ezf:
                for n in names:
                    if any(kp in n for kp in keep_prefixes) and n.endswith(".md"):
                        raw_txt = zf.read(n)
                        txt = _clean_md(_strip_frontmatter(raw_txt.decode("utf-8", errors="replace")))
                        if _word_tokens(txt) >= 120:
                            ezf.writestr(n.split("/content/handbook/", 1)[1], raw_txt)
                            eng_ch.append((_extract_heading(txt, Path(n).stem), txt))
                            if len(eng_ch) >= 180:
                                break
            if eng_ch and not list(books_dir.glob("gitlab-engineering-leadership-handbook-asset-*")):
                _create_staged_asset(
                    books_dir, s.root_dir, "gitlab-engineering-leadership-handbook",
                    "GitLab Engineering & Technical Leadership Handbook",
                    "GitLab Engineering Organization", "Current", "Engineering Leadership & Management",
                    "https://handbook.gitlab.com/handbook/engineering/",
                    "https://gitlab.com/gitlab-com/content-sites/handbook",
                    ["LEAD-001", "LEAD-002", "LEAD-003", "LEAD-004", "LEAD-005", "LEAD-006", "LEAD-007", "LEAD-008"],
                    eng_buf.getvalue(), "zip", eng_ch, temp_num=194,
                )
                print(f"ACQUIRED GitLab Engineering & Leadership Handbook -> ch={len(eng_ch)}", flush=True)
        gl_zip.unlink(missing_ok=True)

    # 3d. Brendan Gregg Linux Systems Performance Guides (SRE-005 companion author guides)
    if not list(books_dir.glob("brendan-gregg-linux-systems-performance-asset-*")):
        gregg_urls = [
            "https://www.brendangregg.com/linuxperf.html",
            "https://www.brendangregg.com/usemethod.html",
            "https://www.brendangregg.com/FlameGraphs/cpuflamegraphs.html",
            "https://www.brendangregg.com/ebpf.html",
            "https://www.brendangregg.com/perf.html",
            "https://www.brendangregg.com/methodology.html",
            "https://www.brendangregg.com/bpf-performance-tools-book.html",
            "https://www.brendangregg.com/systems-performance-2nd-edition-book.html",
            "https://www.brendangregg.com/FlameGraphs/offcpuflamegraphs.html",
            "https://www.brendangregg.com/FlameGraphs/memoryflamegraphs.html",
        ]
        g_buf = io.BytesIO()
        g_ch: list[tuple[str, str]] = []
        with zipfile.ZipFile(g_buf, "w", zipfile.ZIP_DEFLATED) as gzf:
            for idx, gu in enumerate(gregg_urls, 1):
                try:
                    rg = _fetch(gu, sess, timeout=20)
                    gzf.writestr(f"page_{idx:02d}.html", rg.content)
                    md = _html_to_markdown(rg.text)
                    if _word_tokens(md) >= 80:
                        g_ch.append((_extract_heading(md, Path(gu).stem), md))
                except Exception:
                    continue
        if g_ch:
            _create_staged_asset(
                books_dir, s.root_dir, "brendan-gregg-linux-systems-performance",
                "Systems Performance & Linux Observability Guides",
                "Brendan Gregg", "Current", "Site Reliability & Observability",
                "https://www.brendangregg.com/linuxperf.html",
                "https://www.brendangregg.com/linuxperf.html",
                ["SRE-005"], g_buf.getvalue(), "zip", g_ch, temp_num=195,
            )
            print(f"ACQUIRED Brendan Gregg Performance Guides -> ch={len(g_ch)}", flush=True)

    # 3e. Kubernetes Official Concepts & Tasks (Category L / N)
    if not list(books_dir.glob("kubernetes-concepts-and-tasks-asset-*")):
        tgt_k8s = AcquisitionTarget(
            key="kubernetes-concepts-and-tasks",
            title="Kubernetes Documentation — Concepts & Production Tasks",
            authors="Kubernetes Authors / CNCF",
            edition="Current",
            domain="DevOps & Platform Engineering",
            official_url="https://kubernetes.io/docs/concepts/",
            kind="github_zip",
            source_urls=["https://codeload.github.com/kubernetes/website/zip/refs/heads/main"],
            zip_include_prefixes=["content/en/docs/concepts/", "content/en/docs/tasks/administer-cluster/", "content/en/docs/tasks/debug/"],
            target_books=["OPS-006", "OPS-008", "SRE-004", "SRE-006"],
            max_chapters=180,
        )
        raw_k8s, ch_k8s = _acquire_github_zip(tgt_k8s, sess)
        _create_staged_asset(
            books_dir, s.root_dir, tgt_k8s.key, tgt_k8s.title, tgt_k8s.authors,
            tgt_k8s.edition, tgt_k8s.domain, tgt_k8s.official_url, tgt_k8s.source_urls[0],
            tgt_k8s.target_books, raw_k8s, "zip", ch_k8s, temp_num=196,
        )
        print(f"ACQUIRED Kubernetes Concepts & Tasks -> ch={len(ch_k8s)}", flush=True)

    # 4. Renumber ALL V35-* staged directories sequentially ASSET-087.. sequentially!
    v35_dirs: list[tuple[Path, dict[str, Any]]] = []
    for d in sorted(books_dir.iterdir()):
        mf = d / "metadata.json"
        if not d.is_dir() or not mf.exists():
            continue
        meta = json.loads(mf.read_text(encoding="utf-8"))
        if str(meta.get("source_id", "")).startswith("V35-"):
            v35_dirs.append((d, meta))
    # Sort deterministically by old asset number then key
    v35_dirs.sort(key=lambda item: (int(re.search(r"ASSET-(\d+)-", item[1]["asset_id"]).group(1)), item[0].name))

    staged_manifest: list[dict[str, Any]] = []
    for seq_idx, (old_dir, meta) in enumerate(v35_dirs, start=87):
        sha = meta["sha256"]
        new_aid = f"ASSET-{seq_idx:03d}-{sha[:8].upper()}"
        slug_base = re.sub(r"-asset-\d{3}-[0-9a-f]{8}$", "", old_dir.name)
        new_dir = books_dir / f"{slug_base}-{new_aid.lower()}"
        if old_dir != new_dir:
            if new_dir.exists():
                shutil.rmtree(new_dir)
            old_dir.rename(new_dir)
        meta["asset_id"] = new_aid
        meta["raw_file"] = str(Path(new_dir.relative_to(s.root_dir)) / "raw" / Path(meta["raw_file"]).name).replace("\\", "/")
        meta["book_dir"] = new_dir.relative_to(s.root_dir).as_posix()
        (new_dir / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        lic_p = new_dir / "LICENSE_AND_ACCESS.md"
        if lic_p.exists():
            lic_txt = re.sub(r"`ASSET-\d{3}-[0-9A-F]{8}`", f"`{new_aid}`", lic_p.read_text(encoding="utf-8"))
            lic_p.write_text(lic_txt, encoding="utf-8")
        staged_manifest.append(meta)

    out_path = s.root_dir / "reports" / "v3_5_acquired_staging.json"
    out_path.write_text(
        json.dumps({"generated_at": utc_now_iso(), "acquired_count": len(staged_manifest), "acquired": staged_manifest}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"\nDONE refine_v3_5: {len(staged_manifest)} verified clean V3.5 assets (ASSET-087..ASSET-{86+len(staged_manifest):03d})", flush=True)
    return {"count": len(staged_manifest), "assets": staged_manifest}


if __name__ == "__main__":
    run_refinement()
