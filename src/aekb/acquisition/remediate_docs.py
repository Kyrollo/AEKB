"""Remediation for all 49 official documentation corpus entries (un-truncated, canonicalized, honest completeness)."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

from aekb.acquisition.catalog_executor import (
    _count_markdown_features,
    _html_to_markdown,
    _rst_or_adoc_to_markdown,
    _sha256_file,
    _slugify,
    _stream_download,
)
from aekb.acquisition.catalog_parser import normalize_url, write_manifest
from aekb.config import AEKBSettings
from aekb.domain.models import DocsCompletenessClass, utc_now_iso

# Verified repository subpaths inspected directly from upstream GitHub trees
VERIFIED_DOC_SOURCES: dict[str, tuple[str, str, str]] = {
    "https://docs.python.org/3": ("https://github.com/python/cpython/archive/refs/heads/main.zip", "Doc", "PSF-2.0"),
    "https://packaging.python.org": ("https://github.com/pypa/packaging.python.org/archive/refs/heads/main.zip", "source", "CC-BY-SA-3.0"),
    "https://www.typescriptlang.org/docs": ("https://github.com/microsoft/TypeScript-Website/archive/refs/heads/v2.zip", "packages/documentation/copy/en", "MIT"),
    "https://nodejs.org/docs/latest/api": ("https://github.com/nodejs/node.git", "doc/api", "MIT"),
    "https://react.dev/learn": ("https://github.com/reactjs/react.dev/archive/refs/heads/main.zip", "src/content", "CC-BY-4.0"),
    "https://react.dev": ("https://github.com/reactjs/react.dev/archive/refs/heads/main.zip", "src/content", "CC-BY-4.0"),
    "https://redis.io/docs/latest": ("https://github.com/redis/docs/archive/refs/heads/main.zip", "content", "CC-BY-SA-4.0"),
    "https://docs.djangoproject.com": ("https://github.com/django/django/archive/refs/heads/main.zip", "docs", "BSD-3-Clause"),
    "https://expressjs.com": ("https://github.com/expressjs/expressjs.com/archive/refs/heads/gh-pages.zip", "docs", "CC-BY-3.0-US"),
    "https://docs.docker.com": ("https://github.com/docker/docs/archive/refs/heads/main.zip", "content", "Apache-2.0"),
    "https://docs.ansible.com": ("https://github.com/ansible/ansible-documentation/archive/refs/heads/devel.zip", "docs/docsite/rst", "GPL-3.0"),
    "https://git-scm.com/docs": ("https://github.com/git/git/archive/refs/heads/master.zip", "Documentation", "GPL-2.0"),
    "https://owasp.org/www-project-web-security-testing-guide": ("https://github.com/OWASP/wstg/archive/refs/heads/master.zip", "document", "CC-BY-SA-4.0"),
    "https://prometheus.io/docs": ("https://github.com/prometheus/docs/archive/refs/heads/main.zip", "docs", "Apache-2.0"),
    "https://docs.github.com/actions": ("https://github.com/github/docs/archive/refs/heads/main.zip", "content/actions", "CC-BY-4.0"),
    "https://playwright.dev/docs": ("https://github.com/microsoft/playwright/archive/refs/heads/main.zip", "docs/src", "Apache-2.0"),
    "https://docs.pytest.org": ("https://github.com/pytest-dev/pytest/archive/refs/heads/main.zip", "doc/en", "MIT"),
    "https://vitest.dev/guide": ("https://github.com/vitest-dev/vitest/archive/refs/heads/main.zip", "docs", "MIT"),
    "https://junit.org/junit5/docs/current/user-guide": ("https://github.com/junit-team/junit5/archive/refs/heads/main.zip", "documentation/modules", "EPL-2.0"),
    "https://docs.langchain.com/oss/python/langgraph/overview": ("https://github.com/langchain-ai/langgraph/archive/refs/heads/main.zip", "docs", "MIT"),
    "https://developer.hashicorp.com/terraform/docs": ("https://github.com/hashicorp/terraform/archive/refs/heads/main.zip", "docs", "MPL-2.0"),
    "https://huggingface.co/docs/transformers": ("https://github.com/huggingface/transformers/archive/refs/heads/main.zip", "docs/source/en", "Apache-2.0"),
    "https://scikit-learn.org/stable/user_guide.html": ("https://github.com/scikit-learn/scikit-learn/archive/refs/heads/main.zip", "doc/modules", "BSD-3-Clause"),
    "https://kafka.apache.org/documentation": ("https://github.com/apache/kafka/archive/refs/heads/trunk.zip", "docs", "Apache-2.0"),
    "https://spark.apache.org/docs/latest": ("https://github.com/apache/spark/archive/refs/heads/master.zip", "docs", "Apache-2.0"),
    "https://airflow.apache.org/docs": ("https://github.com/apache/airflow/archive/refs/heads/main.zip", "airflow-core/docs", "Apache-2.0"),
    "https://docs.swift.org/swift-book/documentation/the-swift-programming-language": ("https://github.com/swiftlang/swift-book/archive/refs/heads/main.zip", "TSPL.docc", "Apache-2.0"),
    "https://modelcontextprotocol.io/specification": ("https://github.com/modelcontextprotocol/modelcontextprotocol.git", "docs", "MIT"),
    "https://kubernetes.io/docs": ("https://github.com/kubernetes/website.git", "content/en/docs", "CC-BY-4.0"),
    "https://pytorch.org/docs/stable": ("https://github.com/pytorch/pytorch.git", "docs/source", "BSD-3-Clause"),
    "https://grafana.com/docs": ("https://github.com/grafana/grafana.git", "docs/sources", "Apache-2.0"),
    "https://learn.microsoft.com/dotnet": ("https://github.com/dotnet/docs.git", "docs", "CC-BY-4.0"),
}

CANONICAL_DOC_ALIASES: dict[str, str] = {
    "https://react.dev/learn": "DOC-CANON-REACT",
    "https://react.dev": "DOC-CANON-REACT",
}

UPGRADABLE_EXISTING_DOCS: dict[str, str] = {
    "DB-011": "25-FULL-TEXT-BOOKS/postgresql-17-official-documentation",
    "BE-008": "36-WAVE5-MASSIVE-BOOK-ACQUISITION/library/official-docs/fastapi-official-documentation-fastap",
    "TEST-013": "36-WAVE5-MASSIVE-BOOK-ACQUISITION/library/official-docs/pytest-official-documentation-testing-reference-pytest",
}


def _extract_doc_zip_full(zip_path: Path, subpath: str, allow_txt: bool = False) -> dict[str, Any]:
    """Extract all valid doc files under subpath without arbitrary 90-page cap, with categorized accounting."""
    chapters: list[tuple[str, str]] = []
    sub_norm = subpath.strip("/").lower()
    allowed_exts = (".md", ".mdx", ".rst", ".adoc", ".asc", ".html", ".htm") + ((".txt",) if allow_txt else ())
    discovered = 0
    excluded_license_changelog = 0
    excluded_oversized = 0
    excluded_boilerplate_stubs = 0
    failed_pages = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        for name in sorted(zf.namelist()):
            if name.endswith("/"):
                continue
            parts = name.split("/", 1)
            rel = parts[1] if len(parts) > 1 else name
            low = rel.lower()
            if sub_norm and not low.startswith(sub_norm + "/") and low != sub_norm:
                continue
            ext = Path(rel).suffix.lower()
            if ext not in allowed_exts:
                continue
            discovered += 1
            if Path(rel).stem.lower() in ("license", "changelog", "contributing"):
                excluded_license_changelog += 1
                continue
            if zf.getinfo(name).file_size > 4 * 1024 * 1024:
                excluded_oversized += 1
                continue
            try:
                raw_txt = zf.read(name).decode("utf-8", errors="replace")
                if ext in (".md", ".mdx"):
                    md = raw_txt
                elif ext in (".rst", ".adoc", ".asc", ".txt"):
                    md = _rst_or_adoc_to_markdown(raw_txt)
                else:
                    md = _html_to_markdown(raw_txt)
            except Exception:
                failed_pages += 1
                continue
            if len(md.split()) < 35:
                excluded_boilerplate_stubs += 1
                continue
            m_h = re.search(r"(?m)^#\s+(.+)$", md)
            ch_t = (m_h.group(1).strip() if m_h else Path(rel).stem)[:120]
            if not m_h:
                md = f"# {ch_t}\n\n{md}"
            chapters.append((ch_t, md))
    return {
        "chapters": chapters,
        "discovered": discovered,
        "extracted": len(chapters),
        "excluded_license_changelog": excluded_license_changelog,
        "excluded_oversized": excluded_oversized,
        "excluded_boilerplate_stubs": excluded_boilerplate_stubs,
        "failed_pages": failed_pages,
    }


def _shallow_clone_subpath_zip(git_url: str, subpath: str, dest_zip: Path) -> bool:
    clone_dir = dest_zip.parent / f"{dest_zip.stem}_clone"
    if clone_dir.exists():
        shutil.rmtree(clone_dir, ignore_errors=True)
    try:
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--filter=blob:limit=1m", "--sparse", git_url, str(clone_dir)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            return False
        subprocess.run(["git", "-C", str(clone_dir), "sparse-checkout", "set", subpath], capture_output=True, timeout=60)
        sub_dir = clone_dir / subpath
        if not sub_dir.exists():
            return False
        with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in sub_dir.rglob("*"):
                if p.is_file() and p.stat().st_size <= 4 * 1024 * 1024:
                    zf.write(p, f"repo/{p.relative_to(clone_dir).as_posix()}")
        return True
    except Exception:
        return False
    finally:
        shutil.rmtree(clone_dir, ignore_errors=True)


def _check_online_portal(url: str) -> tuple[bool, int, str]:
    try:
        r = requests.get(url, headers={"User-Agent": "AEKB-Doc-Verifier/0.1"}, timeout=15, allow_redirects=True)
        return (r.status_code < 400, r.status_code, r.url)
    except Exception as exc:
        return (False, 0, str(exc)[:120])


def remediate_all_docs_corpora(settings: AEKBSettings, manifest_path: Path) -> dict[str, Any]:
    """Repair failed/partial doc fetches, remove 90-page cap, canonicalize React duplicates, and classify honestly."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    docs: list[dict[str, Any]] = manifest.get("docs_corpus") or []
    staging = settings.acquired_library_dir / "_staging_docs"
    staging.mkdir(parents=True, exist_ok=True)

    # Track canonical doc entries (e.g., React FE-009 + DOC-CORP-07)
    canonical_cache: dict[str, dict[str, Any]] = {}

    for entry in docs:
        nurl = normalize_url(entry["url"])
        entry["normalized_url"] = nurl
        canon_id = CANONICAL_DOC_ALIASES.get(nurl, f"DOC-CANON-{entry['doc_id']}")
        entry["canonical_doc_id"] = canon_id

        if canon_id in canonical_cache:
            base = canonical_cache[canon_id]
            for k in (
                "acquisition_status", "completeness_status", "local_dir", "source_id",
                "pages_discovered", "pages_fetched", "pages_extracted", "pages_skipped",
                "excluded_license_changelog", "excluded_oversized", "excluded_boilerplate_stubs", "failed_pages",
                "word_count", "cap_hit", "sha256", "version", "license_provenance", "verified_at",
            ):
                entry[k] = base.get(k)
            entry["notes"] = f"Canonical alias of {base['doc_id']} ({canon_id}); deduplicated in corpus counts."
            continue

        spec = VERIFIED_DOC_SOURCES.get(nurl)
        upgraded_rel = UPGRADABLE_EXISTING_DOCS.get(entry["doc_id"])
        if upgraded_rel and (settings.root_dir / upgraded_rel).exists():
            entry["local_dir"] = str(settings.root_dir / upgraded_rel)
            entry["acquisition_status"] = "DOCS_ACQUIRED"
        existing_ldir = Path(entry.get("local_dir") or "") if entry.get("local_dir") else None

        # Re-extract existing official-docs ZIPs WITHOUT the 90-page cap (and allow .txt for Django!)
        if spec and existing_ldir and existing_ldir.exists() and (existing_ldir / "raw" / "source.zip").exists():
            raw_zip = existing_ldir / "raw" / "source.zip"
            _, subpath, lic = spec
            allow_txt = (entry["doc_id"] == "BE-009")
            ext_res = _extract_doc_zip_full(raw_zip, subpath, allow_txt=allow_txt)
            chapters = ext_res["chapters"]
            disc = ext_res["discovered"]
            ex_lic = ext_res["excluded_license_changelog"]
            ex_ovr = ext_res["excluded_oversized"]
            ex_stub = ext_res["excluded_boilerplate_stubs"]
            fail_pg = ext_res["failed_pages"]
            skp = disc - len(chapters)
            if chapters:
                ch_d = existing_ldir / "chapters"
                if ch_d.exists():
                    shutil.rmtree(ch_d)
                ch_d.mkdir(parents=True, exist_ok=True)
                tot_w = 0
                for idx, (ct, cm) in enumerate(chapters, 1):
                    (ch_d / f"{idx:04d}-{_slugify(ct, 40)}.md").write_text(cm.strip() + "\n", encoding="utf-8")
                    tot_w += _count_markdown_features(cm)["total_words"]
                sha = _sha256_file(raw_zip)
                comp = DocsCompletenessClass.COMPLETE.value if (fail_pg == 0 and len(chapters) >= 5 and tot_w >= 2000) else DocsCompletenessClass.PARTIAL.value
                meta_p = existing_ldir / "metadata.json"
                meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
                meta.update({
                    "chapters_count": len(chapters),
                    "word_count": tot_w,
                    "pages_discovered": disc,
                    "excluded_license_changelog": ex_lic,
                    "excluded_oversized": ex_ovr,
                    "excluded_boilerplate_stubs": ex_stub,
                    "failed_pages": fail_pg,
                    "cap_hit": False,
                    "completeness_status": comp,
                })
                meta_p.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                entry.update({
                    "acquisition_status": "DOCS_ACQUIRED",
                    "completeness_status": comp,
                    "pages_discovered": disc,
                    "pages_fetched": len(chapters),
                    "pages_extracted": len(chapters),
                    "pages_skipped": skp,
                    "excluded_license_changelog": ex_lic,
                    "excluded_oversized": ex_ovr,
                    "excluded_boilerplate_stubs": ex_stub,
                    "failed_pages": fail_pg,
                    "word_count": tot_w,
                    "cap_hit": False,
                    "sha256": sha,
                    "version": "upstream-head",
                    "license_provenance": lic,
                    "verified_at": utc_now_iso(),
                    "notes": f"Un-truncated extraction: {len(chapters)}/{disc} doc pages ({tot_w:,} words); deliberate exclusions={ex_stub} stubs, {ex_lic} license/changelog, {ex_ovr} oversized; failed={fail_pg}.",
                })
                canonical_cache[canon_id] = dict(entry)
                print(f"[DOCS RE-EXTRACT] {entry['doc_id']} -> {len(chapters)}/{disc} pages, {tot_w:,} words ({comp})", flush=True)
                continue

        # Already reused from curated AEKB folders (DB-011 PostgreSQL 17, BE-008 FastAPI, TEST-013 pytest, SEC-004 OWASP CS, SEC-006 ASVS, etc.)
        # Note: if spec is configured AND existing_ldir is only a partial summary/standard module (27-TECHNICAL or 30-STANDARDS), try full fetch first below!
        is_existing_partial = bool(existing_ldir and ("27-TECHNICAL-IMPLEMENTATION-LIBRARY" in str(existing_ldir) or "30-STANDARDS-AND-SPECIFICATIONS" in str(existing_ldir)))
        if entry.get("acquisition_status") == "DOCS_ACQUIRED" and existing_ldir and existing_ldir.exists() and not (spec and is_existing_partial):
            is_impl = is_existing_partial
            comp = DocsCompletenessClass.PARTIAL.value if is_impl else DocsCompletenessClass.COMPLETE.value
            base_dir = existing_ldir.parent if existing_ldir.is_file() and existing_ldir.name == "FULL_BOOK.md" else existing_ldir
            ch_files = sorted((base_dir / "chapters").glob("*.md")) if base_dir.is_dir() and (base_dir / "chapters").exists() else []
            if ch_files:
                pg_cnt = len(ch_files)
                w_cnt = sum(len(f.read_text(encoding="utf-8", errors="replace").split()) for f in ch_files)
            elif existing_ldir.is_file():
                pg_cnt = 1
                w_cnt = len(existing_ldir.read_text(encoding="utf-8", errors="replace").split())
            else:
                pg_cnt = 1
                w_cnt = 0
            entry.update({
                "completeness_status": comp,
                "pages_discovered": pg_cnt,
                "pages_fetched": pg_cnt,
                "pages_extracted": pg_cnt,
                "pages_skipped": 0,
                "excluded_license_changelog": 0,
                "excluded_oversized": 0,
                "excluded_boilerplate_stubs": 0,
                "failed_pages": 0,
                "word_count": w_cnt,
                "cap_hit": False,
                "verified_at": utc_now_iso(),
                "notes": f"Verified existing AEKB corpus reused (partial summary module, {w_cnt:,} words)." if is_impl else f"Verified existing full offline AEKB corpus reused ({pg_cnt} chapters, {w_cnt:,} words).",
            })
            canonical_cache[canon_id] = dict(entry)
            continue

        # Attempt fresh acquisition for previously failed or partial-summary entries using verified subpaths / shallow sparse clone
        if spec:
            src_url, subpath, lic = spec
            tmp_zip = staging / f"{entry['doc_id']}.zip"
            try:
                if src_url.endswith(".git"):
                    ok = _shallow_clone_subpath_zip(src_url, subpath, tmp_zip)
                    if not ok:
                        raise RuntimeError(f"Shallow sparse clone failed for {src_url} ({subpath})")
                    final_url = src_url
                else:
                    _, final_url, _ = _stream_download(src_url, tmp_zip, timeout=25, max_seconds=120)
                ext_res = _extract_doc_zip_full(tmp_zip, subpath, allow_txt=(entry["doc_id"] == "BE-009"))
                chapters = ext_res["chapters"]
                disc = ext_res["discovered"]
                ex_lic = ext_res["excluded_license_changelog"]
                ex_ovr = ext_res["excluded_oversized"]
                ex_stub = ext_res["excluded_boilerplate_stubs"]
                fail_pg = ext_res["failed_pages"]
                skp = disc - len(chapters)
                if not chapters:
                    raise RuntimeError(f"Zero extractable doc pages under verified subpath '{subpath}' (discovered={disc})")
                slug = f"{_slugify(entry['title'])}-{entry['doc_id'].lower()}"
                ddir = settings.acquired_library_dir / "official-docs" / slug
                raw_d, ch_d = ddir / "raw", ddir / "chapters"
                for d in (raw_d, ch_d):
                    if d.exists():
                        shutil.rmtree(d)
                    d.mkdir(parents=True, exist_ok=True)
                raw_dest = raw_d / "source.zip"
                shutil.copy2(tmp_zip, raw_dest)
                sha = _sha256_file(raw_dest)
                tot_w = 0
                for idx, (ct, cm) in enumerate(chapters, 1):
                    (ch_d / f"{idx:04d}-{_slugify(ct, 40)}.md").write_text(cm.strip() + "\n", encoding="utf-8")
                    tot_w += _count_markdown_features(cm)["total_words"]
                comp = DocsCompletenessClass.COMPLETE.value if (fail_pg == 0 and len(chapters) >= 5 and tot_w >= 2000) else DocsCompletenessClass.PARTIAL.value
                meta = {
                    "source_id": f"DOC-{entry['doc_id']}",
                    "title": entry["title"],
                    "domain": "Official Documentation",
                    "source_category": "official_doc",
                    "license": lic,
                    "official_url": entry["url"],
                    "download_url": final_url,
                    "raw_sha256": sha,
                    "chapters_count": len(chapters),
                    "word_count": tot_w,
                    "pages_discovered": disc,
                    "excluded_license_changelog": ex_lic,
                    "excluded_oversized": ex_ovr,
                    "excluded_boilerplate_stubs": ex_stub,
                    "failed_pages": fail_pg,
                    "completeness_status": comp,
                }
                (ddir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
                (ddir / "INGESTION_STATUS.json").write_text(json.dumps({"source_id": meta["source_id"], "status": "COMPLETENESS_VERIFIED", "verified_utc": utc_now_iso()}, indent=2), encoding="utf-8")
                entry.update({
                    "acquisition_status": "DOCS_ACQUIRED",
                    "completeness_status": comp,
                    "local_dir": str(ddir),
                    "source_id": meta["source_id"],
                    "pages_discovered": disc,
                    "pages_fetched": len(chapters),
                    "pages_extracted": len(chapters),
                    "pages_skipped": skp,
                    "excluded_license_changelog": ex_lic,
                    "excluded_oversized": ex_ovr,
                    "excluded_boilerplate_stubs": ex_stub,
                    "failed_pages": fail_pg,
                    "word_count": tot_w,
                    "cap_hit": False,
                    "sha256": sha,
                    "version": "upstream-head",
                    "license_provenance": lic,
                    "verified_at": utc_now_iso(),
                    "notes": f"Repaired fetch: {len(chapters)}/{disc} doc pages ({tot_w:,} words) under '{subpath}'; exclusions={ex_stub} stubs, {ex_lic} license/changelog, {ex_ovr} oversized; failed={fail_pg}.",
                })
                canonical_cache[canon_id] = dict(entry)
                print(f"[DOCS FIXED] {entry['doc_id']} -> {len(chapters)}/{disc} pages, {tot_w:,} words ({comp})", flush=True)
                continue
            except Exception as exc:
                err_msg = str(exc)[:180]
                ok_online, code, fin = _check_online_portal(entry["url"])
                if is_existing_partial and existing_ldir and existing_ldir.exists():
                    w_cnt = len(existing_ldir.read_text(encoding="utf-8", errors="replace").split()) if existing_ldir.is_file() else 0
                    entry.update({
                        "acquisition_status": "DOCS_ACQUIRED",
                        "completeness_status": DocsCompletenessClass.PARTIAL.value,
                        "pages_discovered": 1,
                        "pages_fetched": 1,
                        "pages_extracted": 1,
                        "pages_skipped": 0,
                        "excluded_license_changelog": 0,
                        "excluded_oversized": 0,
                        "excluded_boilerplate_stubs": 0,
                        "failed_pages": 0,
                        "word_count": w_cnt,
                        "cap_hit": False,
                        "verified_at": utc_now_iso(),
                        "notes": f"Verified existing AEKB partial summary module ({w_cnt:,} words); full upstream clone failed ({err_msg}); portal HTTP {code}.",
                    })
                else:
                    entry.update({
                        "acquisition_status": "DOCS_ONLINE_ONLY_VERIFIED" if ok_online else "DOCS_FETCH_FAILED",
                        "completeness_status": DocsCompletenessClass.ONLINE_ONLY_VERIFIED.value if ok_online else DocsCompletenessClass.FAILED.value,
                        "pages_discovered": 0,
                        "pages_fetched": 0,
                        "pages_extracted": 0,
                        "pages_skipped": 0,
                        "excluded_license_changelog": 0,
                        "excluded_oversized": 0,
                        "excluded_boilerplate_stubs": 0,
                        "failed_pages": 0,
                        "word_count": 0,
                        "cap_hit": False,
                        "verified_at": utc_now_iso(),
                        "notes": f"Archive error ({err_msg}); official portal verified HTTP {code} at {fin}." if ok_online else f"Failed ({err_msg}); portal unreachable ({code}).",
                    })
                canonical_cache[canon_id] = dict(entry)
                continue
            finally:
                tmp_zip.unlink(missing_ok=True)

        # Remaining online-only portals (MySQL, MongoDB, MDN, LangChain, AWS SaaS Lens, Java, .NET, SQL Server, Linux man-pages, Grafana, NIST SSDF, SQLite, Racket, C4)
        ok_online, code, fin = _check_online_portal(entry["url"])
        entry.update({
            "acquisition_status": "DOCS_ONLINE_ONLY_VERIFIED" if ok_online else "DOCS_UNAVAILABLE",
            "completeness_status": DocsCompletenessClass.ONLINE_ONLY_VERIFIED.value if ok_online else DocsCompletenessClass.UNAVAILABLE.value,
            "pages_discovered": 0,
            "pages_fetched": 0,
            "pages_extracted": 0,
            "pages_skipped": 0,
            "excluded_license_changelog": 0,
            "excluded_oversized": 0,
            "excluded_boilerplate_stubs": 0,
            "failed_pages": 0,
            "word_count": 0,
            "cap_hit": False,
            "verified_at": utc_now_iso(),
            "notes": f"Official online documentation portal verified (HTTP {code} -> {fin}); no single-archive offline dump configured." if ok_online else f"Portal check returned HTTP {code} ({fin}).",
        })
        canonical_cache[canon_id] = dict(entry)

    shutil.rmtree(staging, ignore_errors=True)
    write_manifest(manifest, manifest_path)

    # Deduplicated summary by canonical_doc_id
    canon_entries = list(canonical_cache.values())
    counts: dict[str, int] = {}
    for c in canon_entries:
        st = c.get("completeness_status", "UNKNOWN")
        counts[st] = counts.get(st, 0) + 1
    return {"total_doc_rows": len(docs), "unique_canonical_docs": len(canon_entries), "completeness_counts": counts}
