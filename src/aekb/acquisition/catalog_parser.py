"""Parser and canonical reconciler for AEKB_ALL_BOOKS_DOWNLOAD_FULL_DIRECT_LINKS.md."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_CATALOG_PATH = Path("data/manifests/AEKB_ALL_BOOKS_DOWNLOAD_FULL_DIRECT_LINKS.md")

# Normalized category taxonomy A..Q aligned with AEKB taxonomy
CATALOG_CATEGORY_META: dict[str, tuple[str, str]] = {
    "A": ("Computer Science Foundations", "Computer Science Foundations, Algorithms & Discrete Mathematics"),
    "B": ("Programming Languages", "Programming Languages, Language Theory & Compilers"),
    "C": ("Software Engineering", "Software Engineering, Clean Code & Code Quality"),
    "D": ("Software Architecture", "System Design, Software Architecture & Distributed Systems"),
    "E": ("Database Engineering", "Database Engineering & Storage Systems"),
    "F": ("Backend Engineering", "Backend, API & Application Engineering"),
    "G": ("Frontend Engineering", "Frontend, Web Platform & Full-Stack Engineering"),
    "H": ("AI and Machine Learning", "Artificial Intelligence, Machine Learning & Deep Learning"),
    "I": ("Agentic AI", "LLM Engineering, Agentic AI & MCP"),
    "J": ("RAG and Knowledge Systems", "Information Retrieval, Search, RAG & Knowledge Graphs"),
    "K": ("Cybersecurity", "Cybersecurity, Application Security & Privacy"),
    "L": ("Cloud and DevOps", "Cloud, Linux, DevOps & Infrastructure Engineering"),
    "M": ("Software Testing", "Software Testing, Verification & Quality Assurance"),
    "N": ("SRE and Observability", "SRE, Observability, Reliability & Production Operations"),
    "O": ("Data Engineering", "Data Engineering, Analytics & Streaming Systems"),
    "P": ("Product Engineering", "Product Engineering, SaaS & Product Management"),
    "Q": ("Engineering Leadership", "Engineering Leadership, Team Practices & Technical Strategy"),
}


def normalize_url(url: str) -> str:
    u = url.strip()
    if u.endswith("/"):
        u = u[:-1]
    return u


def _infer_asset_format(url: str, note: str) -> str:
    low_u = url.lower()
    low_n = note.lower()
    if low_u.endswith(".pdf") or low_u.endswith("/download") and ".pdf/" in low_u or "type=pdf" in low_u or low_n.startswith("pdf:"):
        return "pdf"
    if low_u.endswith(".epub") or low_n.startswith("epub:"):
        return "epub"
    if low_u.endswith(".zip") or "/archive/" in low_u or low_n.startswith("zip:"):
        return "github_zip"
    return "html_or_other"


def _extract_asset_title(note: str, fallback: str) -> str:
    m = re.match(r"^(?:PDF|EPUB|ZIP)\s*:\s*([^—]+?)(?:\s+—|\s*$)", note.strip())
    if m:
        return m.group(1).strip()
    return fallback.strip()


def _extract_github_repo(url: str) -> str:
    m = re.match(r"^https?://github\.com/([^/]+/[^/]+)", url.strip(), re.I)
    return m.group(1) if m else ""


def _infer_edition_year(title: str, note: str) -> tuple[str, str]:
    ed_m = re.search(r"\b(\d+(?:st|nd|rd|th)\s+(?:Internet\s+)?Edition(?:\s+draft)?)\b", f"{title} {note}", re.I)
    yr_m = re.search(r"\b(20\d{2}|19\d{2})\b", f"{title} {note}")
    return (ed_m.group(1) if ed_m else "Current", yr_m.group(1) if yr_m else "")


def parse_explicit_catalog(catalog_path: Path = DEFAULT_CATALOG_PATH) -> dict[str, Any]:
    """Parse all table rows, unique books, physical assets, and documentation corpora."""
    raw_text = Path(catalog_path).read_text(encoding="utf-8")
    current_cat_code = ""
    current_cat_heading = ""
    in_bottom_docs = False

    category_rows: list[dict[str, Any]] = []
    bottom_docs: list[dict[str, Any]] = []

    for line_no, raw_line in enumerate(raw_text.splitlines(), 1):
        line = raw_line.strip()
        if line.startswith("# Required Technical Documentation Corpora"):
            in_bottom_docs = True
            continue
        if line.startswith("# Final Work Instructions"):
            in_bottom_docs = False
            continue

        if not in_bottom_docs:
            m_cat = re.match(r"^#\s+([A-Q])\.\s+(.+)$", line)
            if m_cat:
                current_cat_code = m_cat.group(1)
                current_cat_heading = m_cat.group(2).strip()
                continue

            if line.startswith("|") and not line.startswith("| ID ") and not line.startswith("|---"):
                parts = [p.strip() for p in line.strip("|").split("|")]
                if len(parts) == 8:
                    cid, title, authors, mode, dl_url, match_cls, note, orig_src = parts
                    norm_domain, _ = CATALOG_CATEGORY_META.get(
                        current_cat_code, ("Software Engineering", current_cat_heading)
                    )
                    category_rows.append(
                        {
                            "line_no": line_no,
                            "category_code": current_cat_code,
                            "category_heading": current_cat_heading,
                            "domain": norm_domain,
                            "catalog_id": cid,
                            "title": title,
                            "authors": authors,
                            "mode": mode,
                            "direct_download_url": dl_url,
                            "normalized_url": normalize_url(dl_url),
                            "match_type": match_cls,
                            "download_asset_note": note,
                            "asset_title": _extract_asset_title(note, title),
                            "original_source": orig_src,
                        }
                    )
        else:
            m_doc = re.match(r"^(\d+)\.\s+(.+?)\s+[—-]\s+(https?://\S+.*)$", line)
            if m_doc:
                idx_num = int(m_doc.group(1))
                doc_title = m_doc.group(2).strip()
                doc_url_raw = m_doc.group(3).strip()
                urls_found = re.findall(r"https?://[^\s,]+", doc_url_raw)
                bottom_docs.append(
                    {
                        "list_index": idx_num,
                        "title": doc_title,
                        "urls": urls_found,
                        "primary_url": urls_found[0] if urls_found else doc_url_raw,
                        "normalized_url": normalize_url(urls_found[0] if urls_found else doc_url_raw),
                    }
                )

    book_rows = [r for r in category_rows if r["mode"] == "DOWNLOAD_FULL"]
    table_doc_rows = [r for r in category_rows if r["mode"] == "DOCS_CORPUS"]

    # Consolidate unique books by canonical catalog_id (preserving all category memberships)
    books_by_id: dict[str, dict[str, Any]] = {}
    for row in book_rows:
        bid = row["catalog_id"]
        edition, pub_year = _infer_edition_year(row["title"], row["download_asset_note"])
        if bid not in books_by_id:
            books_by_id[bid] = {
                "book_id": bid,
                "work_id": f"WORK-{bid}",
                "title": row["title"],
                "authors": row["authors"],
                "edition": edition,
                "publication_year": pub_year,
                "categories": [row["category_code"]],
                "category_names": [row["domain"]],
                "subcategories": [row["category_heading"]],
                "mode": row["mode"],
                "is_original_or_equivalent": row["match_type"],
                "direct_download_url": row["direct_download_url"],
                "normalized_url": row["normalized_url"],
                "repository_url": f"https://github.com/{_extract_github_repo(row['direct_download_url'])}"
                if _extract_github_repo(row["direct_download_url"])
                else "",
                "asset_title": row["asset_title"],
                "equivalent_to_asset_title": row["asset_title"]
                if row["match_type"] == "OPEN_EQUIVALENT"
                else "",
                "original_source": row["original_source"],
                "download_asset_note": row["download_asset_note"],
                "download_format": _infer_asset_format(row["direct_download_url"], row["download_asset_note"]),
                "category_row_count": 1,
                # Populated during execution
                "asset_id": "",
                "equivalent_to_work_id": "",
                "resolved_final_url": "",
                "download_status": "PENDING",
                "completeness_status": "PENDING",
                "ingestion_status": "PENDING",
                "index_status": "PENDING",
                "file_path": "",
                "local_book_dir": "",
                "file_size_bytes": 0,
                "sha256": "",
                "mime_type": "",
                "pages_or_chapters": 0,
                "word_count": 0,
                "download_timestamp": "",
                "attempted_urls": [],
                "failure_reason": "",
            }
        else:
            ent = books_by_id[bid]
            ent["category_row_count"] += 1
            if row["category_code"] not in ent["categories"]:
                ent["categories"].append(row["category_code"])
            if row["domain"] not in ent["category_names"]:
                ent["category_names"].append(row["domain"])
            if row["category_heading"] not in ent["subcategories"]:
                ent["subcategories"].append(row["category_heading"])

    # Consolidate unique physical assets keyed by normalized_url so each file/repo is downloaded ONCE
    assets_by_url: dict[str, dict[str, Any]] = {}
    asset_seq = 0
    for bid, book in books_by_id.items():
        nurl = book["normalized_url"]
        if nurl not in assets_by_url:
            asset_seq += 1
            url_hash = hashlib.sha256(nurl.encode("utf-8")).hexdigest()[:8].upper()
            aid = f"ASSET-{asset_seq:03d}-{url_hash}"
            assets_by_url[nurl] = {
                "asset_id": aid,
                "normalized_url": nurl,
                "direct_download_url": book["direct_download_url"],
                "expected_format": book["download_format"],
                "primary_book_ids": [],
                "equivalent_book_ids": [],
                "all_book_ids": [],
                "all_categories": [],
                "canonical_asset_title": book["asset_title"],
                "repository_url": book["repository_url"],
                "download_status": "PENDING",
                "completeness_status": "PENDING",
                "file_path": "",
                "local_book_dir": "",
                "resolved_final_url": "",
                "file_size_bytes": 0,
                "sha256": "",
                "mime_type": "",
                "page_count": 0,
                "chapter_count": 0,
                "word_count": 0,
                "download_timestamp": "",
                "attempted_urls": [],
                "failure_reason": "",
                "verification": {},
            }
        asset = assets_by_url[nurl]
        book["asset_id"] = asset["asset_id"]
        asset["all_book_ids"].append(bid)
        if book["is_original_or_equivalent"] in ("EXACT_DIRECT", "EXACT_SOURCE_ARCHIVE", "EXACT_WORK_PACKAGE"):
            asset["primary_book_ids"].append(bid)
            asset["canonical_asset_title"] = book["title"]
        else:
            asset["equivalent_book_ids"].append(bid)
        for c in book["categories"]:
            if c not in asset["all_categories"]:
                asset["all_categories"].append(c)

    # Link equivalent_to_work_id when an OPEN_EQUIVALENT points to an exact primary canonical work
    for nurl, asset in assets_by_url.items():
        primary_work = f"WORK-{asset['primary_book_ids'][0]}" if asset["primary_book_ids"] else f"WORK-{asset['asset_id']}"
        for eq_id in asset["equivalent_book_ids"]:
            books_by_id[eq_id]["equivalent_to_work_id"] = primary_work

    # Consolidate DOCS_CORPUS entries from both table rows and bottom numbered list
    docs_by_url: dict[str, dict[str, Any]] = {}
    doc_seq = 0
    for r in table_doc_rows:
        nurl = r["normalized_url"]
        if nurl not in docs_by_url:
            doc_seq += 1
            docs_by_url[nurl] = {
                "doc_id": r["catalog_id"],
                "title": r["title"],
                "authors": r["authors"],
                "categories": [r["category_code"]],
                "category_names": [r["domain"]],
                "url": r["direct_download_url"],
                "normalized_url": nurl,
                "acquisition_status": "PENDING",
                "local_dir": "",
                "source_id": "",
                "notes": "",
            }
    for bd in bottom_docs:
        nurl = bd["normalized_url"]
        if nurl not in docs_by_url:
            doc_seq += 1
            docs_by_url[nurl] = {
                "doc_id": f"DOC-CORP-{bd['list_index']:02d}",
                "title": bd["title"],
                "authors": "Official Project Documentation",
                "categories": [],
                "category_names": ["Official Technical Documentation"],
                "url": bd["primary_url"],
                "normalized_url": nurl,
                "acquisition_status": "PENDING",
                "local_dir": "",
                "source_id": "",
                "notes": "",
            }

    return {
        "catalog_file": str(catalog_path),
        "summary": {
            "total_table_rows": len(category_rows),
            "book_category_rows": len(book_rows),
            "unique_book_ids": len(books_by_id),
            "unique_physical_assets": len(assets_by_url),
            "table_docs_corpus_rows": len(table_doc_rows),
            "bottom_docs_corpus_rows": len(bottom_docs),
            "unique_docs_corpus_entries": len(docs_by_url),
        },
        "books": books_by_id,
        "physical_assets": list(assets_by_url.values()),
        "docs_corpus": list(docs_by_url.values()),
    }


def write_manifest(manifest: dict[str, Any], out_path: Path) -> None:
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out_path)
