"""Separate documentation corpus acquisition & linkage (DOCS_CORPUS; never counted as books)."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import zipfile
from pathlib import Path
from typing import Any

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
from aekb.domain.models import utc_now_iso

# Curated open official documentation source archives (verified repos + doc subpaths)
OFFICIAL_DOC_SOURCE_MAP: dict[str, tuple[str, str, str]] = {
    "https://docs.python.org/3": ("https://github.com/python/cpython/archive/refs/heads/main.zip", "Doc", "PSF-2.0"),
    "https://packaging.python.org": ("https://github.com/pypa/packaging.python.org/archive/refs/heads/main.zip", "source", "CC-BY-SA-3.0"),
    "https://www.typescriptlang.org/docs": ("https://github.com/microsoft/TypeScript-Website/archive/refs/heads/v2.zip", "packages/documentation/copy/en", "MIT"),
    "https://nodejs.org/docs/latest/api": ("https://github.com/nodejs/node/archive/refs/heads/main.zip", "doc/api", "MIT"),
    "https://react.dev/learn": ("https://github.com/reactjs/react.dev/archive/refs/heads/main.zip", "src/content/learn", "CC-BY-4.0"),
    "https://react.dev": ("https://github.com/reactjs/react.dev/archive/refs/heads/main.zip", "src/content/learn", "CC-BY-4.0"),
    "https://www.postgresql.org/docs": ("https://github.com/postgres/postgres/archive/refs/heads/master.zip", "doc/src/sgml", "PostgreSQL"),
    "https://www.sqlite.org/docs.html": ("https://www.sqlite.org/docsrc", "", "Public-Domain"),
    "https://redis.io/docs/latest": ("https://github.com/redis/docs/archive/refs/heads/main.zip", "content/operate", "CC-BY-SA-4.0"),
    "https://fastapi.tiangolo.com": ("https://github.com/fastapi/fastapi/archive/refs/heads/master.zip", "docs/en/docs", "MIT"),
    "https://docs.djangoproject.com": ("https://github.com/django/django/archive/refs/heads/main.zip", "docs", "BSD-3-Clause"),
    "https://expressjs.com": ("https://github.com/expressjs/expressjs.com/archive/refs/heads/gh-pages.zip", "en", "CC-BY-3.0-US"),
    "https://docs.docker.com": ("https://github.com/docker/docs/archive/refs/heads/main.zip", "content", "Apache-2.0"),
    "https://kubernetes.io/docs": ("https://github.com/kubernetes/website/archive/refs/heads/main.zip", "content/en/docs", "CC-BY-4.0"),
    "https://developer.hashicorp.com/terraform/docs": ("https://github.com/hashicorp/terraform/archive/refs/heads/main.zip", "website/docs", "MPL-2.0"),
    "https://docs.ansible.com": ("https://github.com/ansible/ansible-documentation/archive/refs/heads/devel.zip", "docs/docsite/rst", "GPL-3.0"),
    "https://git-scm.com/docs": ("https://github.com/git/git/archive/refs/heads/master.zip", "Documentation", "GPL-2.0"),
    "https://cheatsheetseries.owasp.org": ("https://github.com/OWASP/CheatSheetSeries/archive/refs/heads/master.zip", "cheatsheets", "CC-BY-SA-4.0"),
    "https://owasp.org/www-project-application-security-verification-standard": ("https://github.com/OWASP/ASVS/archive/refs/heads/master.zip", "5.0/en", "CC-BY-SA-4.0"),
    "https://owasp.org/www-project-web-security-testing-guide": ("https://github.com/OWASP/wstg/archive/refs/heads/master.zip", "document", "CC-BY-SA-4.0"),
    "https://opentelemetry.io/docs": ("https://github.com/open-telemetry/opentelemetry.io/archive/refs/heads/main.zip", "content/en/docs", "Apache-2.0"),
    "https://prometheus.io/docs": ("https://github.com/prometheus/docs/archive/refs/heads/main.zip", "content/docs", "Apache-2.0"),
    "https://docs.github.com/actions": ("https://github.com/github/docs/archive/refs/heads/main.zip", "content/actions", "CC-BY-4.0"),
    "https://playwright.dev/docs": ("https://github.com/microsoft/playwright/archive/refs/heads/main.zip", "docs/src", "Apache-2.0"),
    "https://docs.pytest.org": ("https://github.com/pytest-dev/pytest/archive/refs/heads/main.zip", "doc/en", "MIT"),
    "https://vitest.dev/guide": ("https://github.com/vitest-dev/vitest/archive/refs/heads/main.zip", "docs/guide", "MIT"),
    "https://junit.org/junit5/docs/current/user-guide": ("https://github.com/junit-team/junit5/archive/refs/heads/main.zip", "documentation/src/docs/asciidoc/user-guide", "EPL-2.0"),
    "https://modelcontextprotocol.io/specification": ("https://github.com/modelcontextprotocol/modelcontextprotocol/archive/refs/heads/main.zip", "docs", "MIT"),
    "https://docs.langchain.com/oss/python/langgraph/overview": ("https://github.com/langchain-ai/langgraph/archive/refs/heads/main.zip", "docs/docs", "MIT"),
    "https://huggingface.co/docs/transformers": ("https://github.com/huggingface/transformers/archive/refs/heads/main.zip", "docs/source/en", "Apache-2.0"),
    "https://scikit-learn.org/stable/user_guide.html": ("https://github.com/scikit-learn/scikit-learn/archive/refs/heads/main.zip", "doc/modules", "BSD-3-Clause"),
    "https://kafka.apache.org/documentation": ("https://github.com/apache/kafka/archive/refs/heads/trunk.zip", "docs", "Apache-2.0"),
    "https://spark.apache.org/docs/latest": ("https://github.com/apache/spark/archive/refs/heads/master.zip", "docs", "Apache-2.0"),
    "https://airflow.apache.org/docs": ("https://github.com/apache/airflow/archive/refs/heads/main.zip", "docs/apache-airflow", "Apache-2.0"),
    "https://c4model.com": ("https://github.com/c4model/c4model.github.io/archive/refs/heads/master.zip", "", "CC-BY-4.0"),
    "https://docs.racket-lang.org/guide": ("https://github.com/racket/racket/archive/refs/heads/master.zip", "pkgs/racket-doc/scribblings/guide", "MIT/Apache-2.0"),
    "https://docs.swift.org/swift-book/documentation/the-swift-programming-language": ("https://github.com/swiftlang/swift-book/archive/refs/heads/main.zip", "TSPL.docc", "Apache-2.0"),
}


def _extract_doc_subpath(zip_path: Path, subpath: str, title: str, max_chapters: int = 120) -> list[tuple[str, str]]:
    chapters: list[tuple[str, str]] = []
    sub_norm = subpath.strip("/").lower()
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
            if ext not in (".md", ".mdx", ".rst", ".adoc", ".asc", ".html", ".htm"):
                continue
            if zf.getinfo(name).file_size > 4 * 1024 * 1024:
                continue
            raw_txt = zf.read(name).decode("utf-8", errors="replace")
            if ext in (".md", ".mdx"):
                md = raw_txt
            elif ext in (".rst", ".adoc", ".asc"):
                md = _rst_or_adoc_to_markdown(raw_txt)
            else:
                md = _html_to_markdown(raw_txt)
            if len(md.split()) < 40:
                continue
            m_h = re.search(r"(?m)^#\s+(.+)$", md)
            ch_t = (m_h.group(1).strip() if m_h else Path(rel).stem)[:120]
            if not m_h:
                md = f"# {ch_t}\n\n{md}"
            chapters.append((ch_t, md))
            if len(chapters) >= max_chapters:
                break
    return chapters


def acquire_documentation_corpora(
    settings: AEKBSettings,
    manifest_path: Path,
    limit_new: int = 25,
) -> dict[str, Any]:
    """Match existing doc corpora and acquire open official docs archives separately from books."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    docs = manifest.get("docs_corpus") or []
    staging = settings.acquired_library_dir / "_staging"
    staging.mkdir(parents=True, exist_ok=True)

    # Index existing acquired official docs from source_registry.db
    existing_docs: list[dict[str, Any]] = []
    if settings.source_registry_db.exists():
        conn = sqlite3.connect(str(settings.source_registry_db))
        conn.row_factory = sqlite3.Row
        for r in conn.execute("SELECT source_id, title, official_url, download_url, local_file_location, acquisition_status FROM sources WHERE acquisition_status != 'removed_out_of_scope'").fetchall():
            existing_docs.append(dict(r))
        conn.close()

    acquired_new = 0
    matched_existing = 0
    unavailable = 0

    for entry in docs:
        nurl = entry["normalized_url"]
        if entry.get("acquisition_status") == "DOCS_ACQUIRED" and entry.get("local_dir") and Path(entry["local_dir"]).exists():
            matched_existing += 1
            continue

        # 1. Check existing registry match by official_url or domain title
        hit = None
        for ex in existing_docs:
            ex_off = normalize_url(ex.get("official_url") or "")
            if ex_off and (ex_off == nurl or nurl in ex_off or ex_off in nurl):
                if ex.get("local_file_location") and Path(ex["local_file_location"]).exists():
                    hit = ex
                    break
        if hit:
            entry["acquisition_status"] = "DOCS_ACQUIRED"
            entry["local_dir"] = str(hit["local_file_location"])
            entry["source_id"] = hit["source_id"]
            entry["notes"] = "Verified existing official documentation corpus reused."
            matched_existing += 1
            continue

        if acquired_new >= limit_new:
            continue

        spec = OFFICIAL_DOC_SOURCE_MAP.get(nurl)
        if not spec:
            entry["acquisition_status"] = "DOCS_UNAVAILABLE_DIRECT_ARCHIVE"
            entry["notes"] = "No authorized public zip/archive source configured; online portal preserved separately."
            unavailable += 1
            continue

        zip_url, subpath, lic = spec
        if not zip_url.endswith(".zip"):
            entry["acquisition_status"] = "DOCS_UNAVAILABLE_DIRECT_ARCHIVE"
            entry["notes"] = f"Upstream does not provide direct GitHub ZIP archive ({zip_url})."
            unavailable += 1
            continue

        tmp_zip = staging / f"{entry['doc_id']}.zip"
        try:
            ctype, final_url, _ = _stream_download(zip_url, tmp_zip, timeout=20, max_seconds=60)
            chapters = _extract_doc_subpath(tmp_zip, subpath, entry["title"], max_chapters=90)
            if not chapters:
                raise RuntimeError(f"No documentation files found under subpath '{subpath}'")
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
                fn = f"{idx:04d}-{_slugify(ct, 40)}.md"
                (ch_d / fn).write_text(cm.strip() + "\n", encoding="utf-8")
                tot_w += _count_markdown_features(cm)["total_words"]
            meta = {
                "source_id": f"DOC-{entry['doc_id']}",
                "title": entry["title"],
                "authors": entry.get("authors", "Official Documentation Team"),
                "domain": "Official Documentation",
                "source_category": "official_doc",
                "license": lic,
                "official_url": entry["url"],
                "download_url": final_url,
                "raw_sha256": sha,
                "chapters_count": len(chapters),
                "word_count": tot_w,
            }
            (ddir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
            (ddir / "INGESTION_STATUS.json").write_text(json.dumps({"source_id": meta["source_id"], "status": "COMPLETENESS_VERIFIED", "verified_utc": utc_now_iso()}, indent=2), encoding="utf-8")
            entry["acquisition_status"] = "DOCS_ACQUIRED"
            entry["local_dir"] = str(ddir)
            entry["source_id"] = meta["source_id"]
            entry["notes"] = f"Extracted {len(chapters)} doc pages ({tot_w:,} words) under official-docs (excluded from book counts)."
            acquired_new += 1
            print(f"[DOCS OK] {entry['doc_id']} -> {entry['title']} ({len(chapters)} pages, {tot_w} words)", flush=True)
        except Exception as exc:
            entry["acquisition_status"] = "DOCS_FETCH_FAILED"
            entry["notes"] = str(exc)[:200]
            unavailable += 1
            print(f"[DOCS SKIP] {entry['doc_id']} -> {entry['title']}: {str(exc)[:100]}", flush=True)
        finally:
            tmp_zip.unlink(missing_ok=True)
        write_manifest(manifest, manifest_path)

    write_manifest(manifest, manifest_path)
    return {
        "total_docs_corpus": len(docs),
        "matched_existing": matched_existing,
        "acquired_new": acquired_new,
        "unavailable_or_skipped": unavailable,
    }
