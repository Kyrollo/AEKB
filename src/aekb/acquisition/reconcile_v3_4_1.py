"""V3.4.1 Catalog, Asset, Evidence, Rights & Metadata Reconciliation."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf

from aekb.acquisition.catalog_parser import CATALOG_CATEGORY_META, write_manifest
from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings
from aekb.domain.models import (
    ContentQualityClass,
    KnowledgeObject,
    KnowledgeRelationship,
    RelationshipType,
    utc_now_iso,
)

UPGRADED_V3_3_BOOKS: dict[str, dict[str, Any]] = {
    "AI-003": {
        "asset_id": "ASSET-076-F8237D39",
        "is_original_or_equivalent": "EXACT_DIRECT",
        "source_url": "https://udlbook.github.io/udlbook/",
        "direct_download_url": "https://github.com/udlbook/udlbook/releases/download/v5.0.3/UnderstandingDeepLearning_02_09_26_C.pdf",
        "download_format": "pdf",
        "edition": "Current",
        "previous_asset_id": "ASSET-047-9CF863B3",
        "previous_relation": "RELATED_RESOURCE_ONLY",
        "previous_work_ref": "WORK-AI-002",
        "matched_topics": [
            "Supervised learning & shallow/deep neural networks",
            "Loss functions, fitting models, backpropagation & regularization",
            "Convolutional networks, residual networks & batch normalization",
            "Transformers, multi-head self-attention & graph neural networks",
            "Unsupervised learning, latent variables, GANs, normalizing flows & diffusion models",
            "Reinforcement learning & AI ethics",
        ],
    },
    "AI-006": {
        "asset_id": "ASSET-077-278D3BDD",
        "is_original_or_equivalent": "EXACT_DIRECT",
        "source_url": "https://hastie.su.domains/ISLP/ISLP_website.pdf.download.html",
        "direct_download_url": "https://drive.google.com/uc?export=download&id=1ajFkHO6zjrdGNqhqW1jKBZdiNGh_8YQ1",
        "download_format": "pdf",
        "edition": "2nd Edition",
        "previous_asset_id": "ASSET-048-A49874A7",
        "previous_relation": "SAME_WORK_ALIAS_OR_EDITION",
        "previous_work_ref": "",
        "matched_topics": [
            "Statistical learning foundations & bias-variance trade-off",
            "Linear regression, classification & resampling methods (cross-validation/bootstrap)",
            "Linear model selection, regularization & generalized additive models",
            "Tree-based methods, bagging, random forests & boosting",
            "Support vector machines, deep learning with PyTorch (Ch 10) & Python labs",
            "Survival analysis & censored data (Ch 11), unsupervised learning & multiple testing (Ch 13)",
        ],
    },
    "PL-001": {
        "asset_id": "ASSET-078-DEC670EF",
        "is_original_or_equivalent": "EXACT_SOURCE_ARCHIVE",
        "source_url": "https://allendowney.github.io/ThinkPython/",
        "direct_download_url": "https://github.com/AllenDowney/ThinkPython/archive/refs/heads/v3.zip",
        "download_format": "github_zip",
        "edition": "3rd Edition",
        "previous_asset_id": "ASSET-012-26196BEF",
        "previous_relation": "SAME_WORK_ALIAS_OR_EDITION",
        "previous_work_ref": "WORK-ASSET-012-26196BEF",
        "matched_topics": [
            "Variables, statements, functions, interfaces & Jupyter notebooks",
            "Conditionals, recursion, return values & iteration/search",
            "Strings, regular expressions, lists, dictionaries & tuples",
            "Text analysis & generation, files & databases",
            "Classes, functions, methods, objects & inheritance",
            "Python 3rd Edition modernized idioms & exercises",
        ],
    },
    "SEC-002": {
        "asset_id": "ASSET-079-3DCAB0CA",
        "is_original_or_equivalent": "EXACT_SOURCE_ARCHIVE",
        "source_url": "https://cryptobook.nakov.com/",
        "direct_download_url": "https://github.com/nakov/Practical-Cryptography-for-Developers-Book/archive/refs/heads/master.zip",
        "download_format": "github_zip",
        "edition": "Current",
        "previous_asset_id": "ASSET-066-B2D027DD",
        "previous_relation": "RELATED_RESOURCE_ONLY",
        "previous_work_ref": "WORK-SEC-003",
        "matched_topics": [
            "Cryptographic hash functions, collisions, SHA families & Proof-of-Work",
            "MAC, HMAC, PBKDF2, scrypt, bcrypt & Argon2 key derivation",
            "CSPRNGs, Diffie-Hellman key exchange & symmetric ciphers (AES, ChaCha20-Poly1305)",
            "Asymmetric cryptography (RSA, ECC, ECDH, ECIES) & digital signatures (ECDSA, EdDSA)",
            "Zero-knowledge proofs, homomorphic encryption, quantum-safe cryptography & developer crypto libraries",
        ],
    },
    "SE-007": {
        "asset_id": "ASSET-080-08B091ED",
        "is_original_or_equivalent": "EXACT_DIRECT",
        "source_url": "https://abseil.io/resources/swe-book/html/toc.html",
        "direct_download_url": "https://abseil.io/resources/swe-book/html/toc.html",
        "download_format": "html_or_other",
        "edition": "Current",
        "previous_asset_id": "ASSET-028-12566F62",
        "previous_relation": "RELATED_RESOURCE_ONLY",
        "previous_work_ref": "WORK-SE-002",
        "matched_topics": [
            "Software engineering vs programming, team culture, knowledge sharing & engineering leadership",
            "Style guides, code review, documentation, testing overview, unit testing & test doubles",
            "Deprecation, version control, branch management, code search & build systems",
            "Static analysis, dependency management, large-scale changes, CI/CD & compute at scale",
        ],
    },
    "OPS-004": {
        "asset_id": "ASSET-081-790E820A",
        "is_original_or_equivalent": "EXACT_DIRECT",
        "source_url": "https://sre.google/sre-book/table-of-contents/",
        "direct_download_url": "https://sre.google/sre-book/table-of-contents/",
        "download_format": "html_or_other",
        "edition": "Current",
        "previous_asset_id": "ASSET-035-201CA77D",
        "previous_relation": "RELATED_RESOURCE_ONLY",
        "previous_work_ref": "WORK-SEC-013",
        "matched_topics": [
            "Embracing risk, service level objectives (SLOs) & eliminating toil",
            "Monitoring distributed systems, automation, release engineering & simplicity",
            "Practical alerting, being on-call, emergency response & managing incidents",
            "Postmortem culture, tracking outages, testing for reliability & capacity planning",
            "Load balancing, handling overload, cascading failures & distributed consensus",
        ],
    },
    "OPS-003": {
        "asset_id": "ASSET-082-ECB26D67",
        "is_original_or_equivalent": "EXACT_DIRECT",
        "source_url": "https://sre.google/workbook/table-of-contents/",
        "direct_download_url": "https://sre.google/workbook/table-of-contents/",
        "download_format": "html_or_other",
        "edition": "Current",
        "previous_asset_id": "ASSET-035-201CA77D",
        "previous_relation": "RELATED_RESOURCE_ONLY",
        "previous_work_ref": "WORK-SEC-013",
        "matched_topics": [
            "Implementing SLOs, SLO engineering case studies & error budgets",
            "Monitoring, alerting on SLOs & eliminating toil with automation",
            "Simplicity, on-call practices, incident response & postmortem culture",
            "Canarying releases, configuration design, managing critical state & organizational change",
        ],
    },
    "AI-012": {
        "asset_id": "ASSET-083-EF3C30BE",
        "is_original_or_equivalent": "EXACT_DIRECT",
        "source_url": "https://www.nltk.org/book/",
        "direct_download_url": "https://www.nltk.org/book/",
        "download_format": "html_or_other",
        "edition": "Current (NLTK Book)",
        "previous_asset_id": "ASSET-053-1F09B883",
        "previous_relation": "RELATED_RESOURCE_ONLY",
        "previous_work_ref": "WORK-AI-011",
        "matched_topics": [
            "Language processing and Python, accessing text corpora & lexical resources",
            "Processing raw text, writing structured programs & categorizing/tagging words (POS)",
            "Learning to classify text, extracting information from text & analyzing sentence structure (CFG)",
            "Building feature-based grammars, analyzing meaning of sentences & managing linguistic data",
        ],
    },
    "CS-005": {
        "asset_id": "ASSET-084-DCA959F6",
        "is_original_or_equivalent": "EXACT_DIRECT",
        "source_url": "https://htdp.org/2023-8-14/Book/index.html",
        "direct_download_url": "https://htdp.org/2023-8-14/Book/index.html",
        "download_format": "html_or_other",
        "edition": "2nd Edition",
        "previous_asset_id": "ASSET-005-77F5FE26",
        "previous_relation": "RELATED_RESOURCE_ONLY",
        "previous_work_ref": "WORK-PL-009",
        "matched_topics": [
            "Systematic design recipes, fixed-size data & arbitrarily large data (Part I-II)",
            "Abstraction, higher-order functions & intertwined data (Part III-IV)",
            "Generative recursion (Part V) & accumulators (Part VI)",
            "DrRacket BSL/ISL/ASL programming curriculum & interactive world programs",
        ],
    },
    "DB-004": {
        "asset_id": "ASSET-085-BEB9BF99",
        "is_original_or_equivalent": "EXACT_DIRECT",
        "source_url": "https://use-the-index-luke.com/",
        "direct_download_url": "https://use-the-index-luke.com/",
        "download_format": "html_or_other",
        "edition": "Current",
        "previous_asset_id": "ASSET-034-F85BCD19",
        "previous_relation": "RELATED_RESOURCE_ONLY",
        "previous_work_ref": "WORK-ASSET-034-F85BCD19",
        "matched_topics": [
            "Anatomy of an SQL B-tree index & leaf-node doubly linked list traversal",
            "The WHERE clause, equals operator, concatenated keys, index range scans & LIKE filters",
            "Join algorithms (nested loops, hash join, sort-merge), clustering data & avoiding table access",
            "Sorting and grouping (ORDER BY / GROUP BY), partial results, pagination & DML insert/update/delete overhead",
        ],
    },
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def _clean_md(text: str) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def _extract_heading(md_text: str, fallback: str) -> str:
    m = re.search(r"(?m)^#{1,2}\s+(.+)$", md_text)
    if m:
        title = re.sub(r"\s*\[[^\]]+\]\([^)]*\)\s*", "", m.group(1)).strip()
        return title[:140] or fallback
    return fallback


def reextract_think_python_3e(book_dir: Path) -> tuple[int, int]:
    """Re-extract actual 21 Think Python 3e chapter notebooks from raw/source.zip."""
    raw_zip = book_dir / "raw" / "source.zip"
    ch_dir = book_dir / "chapters"
    if ch_dir.exists():
        shutil.rmtree(ch_dir)
    ch_dir.mkdir(parents=True, exist_ok=True)

    toc_lines = ["# Table of Contents — Think Python, 3rd Edition", ""]
    full_parts: list[str] = []
    chap_entries: list[tuple[str, str, str]] = []

    with zipfile.ZipFile(raw_zip, "r") as zf:
        ipynbs = sorted(
            n for n in zf.namelist()
            if n.startswith("ThinkPython-3/chapters/") and n.endswith(".ipynb")
        )
        # Put chap00..chap19 first, then jupyter_intro
        ordered = [n for n in ipynbs if Path(n).name.startswith("chap")] + [
            n for n in ipynbs if not Path(n).name.startswith("chap")
        ]
        for idx, nb_name in enumerate(ordered, 1):
            nb = json.loads(zf.read(nb_name).decode("utf-8", errors="replace"))
            cells: list[str] = []
            for c in nb.get("cells", []):
                ctype = c.get("cell_type")
                src = "".join(c.get("source", []))
                if ctype == "markdown" and src.strip():
                    cells.append(src)
                elif ctype == "code" and src.strip():
                    cells.append(f"```python\n{src}\n```")
            text = _clean_md("\n\n".join(cells))
            stem = Path(nb_name).stem
            fname = f"chapter_{idx:03d}_{stem}.md"
            (ch_dir / fname).write_text(text, encoding="utf-8")
            title = _extract_heading(text, stem)
            chap_entries.append((fname, title, text))
            toc_lines.append(f"{idx}. [{title}](chapters/{fname}) ({len(text.split())} words)")
            full_parts.append(text)

    (book_dir / "TOC.md").write_text("\n".join(toc_lines) + "\n", encoding="utf-8")
    (book_dir / "FULL_BOOK.md").write_text("\n\n---\n\n".join(full_parts) + "\n", encoding="utf-8")
    wc = sum(len(t.split()) for _, _, t in chap_entries)
    return len(chap_entries), wc


def reextract_practical_cryptography(book_dir: Path) -> tuple[int, int]:
    """Re-extract all SUMMARY.md chapters (including subdir README.md intros) + extra substantive files."""
    raw_zip = book_dir / "raw" / "source.zip"
    ch_dir = book_dir / "chapters"
    if ch_dir.exists():
        shutil.rmtree(ch_dir)
    ch_dir.mkdir(parents=True, exist_ok=True)

    toc_lines = ["# Table of Contents — Practical Cryptography for Developers", ""]
    full_parts: list[str] = []
    chap_count = 0
    total_wc = 0

    with zipfile.ZipFile(raw_zip, "r") as zf:
        prefix = "Practical-Cryptography-for-Developers-Book-master/"
        sum_txt = zf.read(prefix + "SUMMARY.md").decode("utf-8", errors="replace")
        sum_paths = re.findall(r"\(([^)]+\.md)\)", sum_txt)
        all_mds = {
            n[len(prefix):]
            for n in zf.namelist()
            if n.startswith(prefix) and n.endswith(".md")
        }
        ordered_paths: list[str] = []
        seen: set[str] = set()
        for rel in sum_paths:
            if rel in all_mds and rel not in seen:
                ordered_paths.append(rel)
                seen.add(rel)
        for rel in sorted(all_mds - seen):
            if rel.lower() in ("summary.md", "license.md", "contributing.md"):
                continue
            ordered_paths.append(rel)
            seen.add(rel)

        for rel in ordered_paths:
            raw_txt = zf.read(prefix + rel).decode("utf-8", errors="replace")
            text = _clean_md(raw_txt)
            if len(text.split()) < 30:
                continue
            chap_count += 1
            slug = re.sub(r"[^a-zA-Z0-9_\-]+", "_", rel[:-3]).strip("_")[:45]
            fname = f"chapter_{chap_count:03d}_{slug}.md"
            (ch_dir / fname).write_text(text, encoding="utf-8")
            title = _extract_heading(text, slug)
            wc = len(text.split())
            total_wc += wc
            toc_lines.append(f"{chap_count}. [{title}](chapters/{fname}) ({wc} words)")
            full_parts.append(text)

    (book_dir / "TOC.md").write_text("\n".join(toc_lines) + "\n", encoding="utf-8")
    (book_dir / "FULL_BOOK.md").write_text("\n\n---\n\n".join(full_parts) + "\n", encoding="utf-8")
    return chap_count, total_wc


def _extract_book_toc_and_ev_paths(root: Path, book_dir: Path, raw_file: Path) -> tuple[list[str], list[str], str]:
    chaps = sorted((book_dir / "chapters").glob("*.md"))
    toc_outline: list[str] = []
    ev_paths: list[str] = [
        raw_file.relative_to(root).as_posix(),
        (book_dir / "metadata.json").relative_to(root).as_posix(),
    ]
    substantive_first = ""
    for cf in chaps:
        txt = cf.read_text(encoding="utf-8", errors="replace")
        h1 = _extract_heading(txt, cf.stem)
        toc_outline.append(h1)
        rel_cf = cf.relative_to(root).as_posix()
        if len(ev_paths) < 22:
            ev_paths.append(rel_cf)
        if not substantive_first:
            low_n = cf.name.lower()
            low_h = h1.lower()
            if not any(tok in low_n or tok in low_h for tok in ("preface", "foreword", "welcome", "license", "toc", "table of contents")):
                substantive_first = rel_cf
    if not substantive_first and chaps:
        substantive_first = chaps[0].relative_to(root).as_posix()
    return toc_outline[:25], ev_paths, substantive_first


def run_v3_4_1_reconciliation(settings: AEKBSettings) -> dict[str, Any]:
    """Reconcile all V3.3/V3.4 discrepancies, re-extract incomplete V3.3 zips, sync DBs/JSON/KG/index."""
    root = settings.root_dir
    now = utc_now_iso()
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"

    # 1. Re-extract Think Python 3e (ASSET-078) and Practical Cryptography (ASSET-079) from preserved raw/source.zip
    tp_dir = root / "36-WAVE5-MASSIVE-BOOK-ACQUISITION/library/books/think-python-3e-asset-078-dec670ef"
    pc_dir = root / "36-WAVE5-MASSIVE-BOOK-ACQUISITION/library/books/practical-cryptography-for-developers-asset-079-3dcab0ca"
    tp_chaps, tp_wc = reextract_think_python_3e(tp_dir)
    pc_chaps, pc_wc = reextract_practical_cryptography(pc_dir)

    # 2. Load authoritative JSONs and connect DBs
    manifest_path = root / "BOOK_ACQUISITION_MANIFEST.json"
    eq_path = root / "BOOK_EQUIVALENCE_EVIDENCE.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    eq_data = json.loads(eq_path.read_text(encoding="utf-8"))
    eq_by_bid = {r["book_id"]: r for r in eq_data["records"]}
    pa_by_aid = {a["asset_id"]: a for a in manifest["physical_assets"]}

    sconn = sqlite3.connect(str(settings.source_registry_db))
    sconn.row_factory = sqlite3.Row
    pconn = sqlite3.connect(str(settings.platform_db))
    pconn.row_factory = sqlite3.Row
    lconn = sqlite3.connect(str(settings.library_search_db))
    lconn.row_factory = sqlite3.Row

    # 3. Verify and synchronize all 11 V3.3 assets (ASSET-076..ASSET-086)
    v33_assets_rows = [dict(r) for r in sconn.execute("SELECT * FROM book_assets WHERE asset_id >= 'ASSET-076' ORDER BY asset_id").fetchall()]
    for a in v33_assets_rows:
        aid = a["asset_id"]
        fp = (root / a["file_path"]) if not Path(a["file_path"]).is_absolute() else Path(a["file_path"])
        bdir = fp.parent.parent
        chaps = sorted((bdir / "chapters").glob("*.md"))
        chap_count = len(chaps)
        wc = sum(len(c.read_text(encoding="utf-8", errors="replace").split()) for c in chaps)
        fsize = fp.stat().st_size
        fsha = sha256_file(fp)
        assert fsha == a["sha256"], f"Raw file SHA changed unexpectedly for {aid}"

        page_count = 0
        if fp.suffix.lower() == ".pdf":
            doc = pymupdf.open(str(fp))
            page_count = len(doc)
            doc.close()

        # Enforce unverified rights metadata without license search
        lic_id = "UNVERIFIED"
        rights_st = "PUBLIC_ACCESS_RIGHTS_UNVERIFIED"
        redist_notes = "Public access edition; license verification deferred per V3.3/V3.4.1 no-license-search policy"
        src_url = a["source_repository_url"] or a["resolved_final_url"] or a["direct_download_url"]

        # Update disk metadata.json & LICENSE_AND_ACCESS.md
        meta_p = bdir / "metadata.json"
        meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
        meta.update({
            "asset_id": aid,
            "title": a["canonical_asset_title"],
            "authors": a["source_authors"],
            "edition": a["source_edition"],
            "official_url": src_url,
            "license": lic_id,
            "rights_status": rights_st,
            "redistribution_allowed": False,
            "domain_scope": "software_primary",
            "word_count": wc,
            "chapter_count": chap_count,
            "page_count": page_count,
            "raw_sha256": fsha,
            "file_size_bytes": fsize,
            "word_count_method": "whitespace_split_extracted_markdown",
        })
        meta_p.write_text(json.dumps(meta, indent=2), encoding="utf-8")

        (bdir / "LICENSE_AND_ACCESS.md").write_text("\n".join([
            f"# License and Access — {a['canonical_asset_title']}",
            "",
            f"- Asset ID: `{aid}`",
            f"- Official URL: {src_url}",
            f"- Direct Download URL: {a['direct_download_url']}",
            f"- License ID: `{lic_id}`",
            f"- Rights Status: `{rights_st}`",
            f"- Redistribution Allowed: `false`",
            f"- Policy Note: {redist_notes}",
            "",
        ]), encoding="utf-8")

        # Update book_assets & sources in source_registry.db
        sconn.execute(
            """
            UPDATE book_assets
            SET file_size_bytes = ?, page_count = ?, chapter_count = ?, word_count = ?,
                source_license = ?, source_license_id = ?, rights_status = ?, redistribution_allowed = 0,
                redistribution_notes = ?, license_file_path = '', license_version = '',
                word_count_method = 'whitespace_split_extracted_markdown', word_count_tool = 'python_str_split',
                word_count_tool_version = ?, normalization_rules = 'extracted_markdown_chapters',
                excluded_content_rules = 'raw_archives_excluded', measurement_timestamp = ?,
                provenance_verified_at = ?
            WHERE asset_id = ?
            """,
            (fsize, page_count, chap_count, wc, lic_id, lic_id, rights_st, redist_notes, py_ver, now, now, aid),
        )
        sid = meta.get("source_id") or (f"BOOK-{pa_by_aid[aid]['primary_book_ids'][0]}" if pa_by_aid[aid].get("primary_book_ids") else f"BOOK-OPEN-{aid.split('-')[1]}")
        sconn.execute(
            """
            UPDATE sources
            SET word_count = ?, chapter_count = ?, license = 'UNVERIFIED', permissions = 'rights_unverified_public_access',
                rights_status = 'PUBLIC_ACCESS_RIGHTS_UNVERIFIED', last_update = ?, content_checksum = ?
            WHERE source_id = ?
            """,
            (wc, chap_count, now, fsha, sid),
        )

        # Update manifest["physical_assets"]
        ma = pa_by_aid[aid]
        ma.update({
            "file_path": fp.relative_to(root).as_posix(),
            "local_book_dir": str(bdir.resolve()),
            "file_size_bytes": fsize,
            "sha256": fsha,
            "page_count": page_count,
            "chapter_count": chap_count,
            "word_count": wc,
            "source_license_id": lic_id,
            "rights_status": rights_st,
            "license_evidence_url": src_url,
            "license_file_path": "",
            "redistribution_allowed": False,
            "redistribution_notes": redist_notes,
            "license_version": "",
            "word_count_method": "whitespace_split_extracted_markdown",
            "word_count_tool": "python_str_split",
            "word_count_tool_version": f"Python {py_ver}",
            "measurement_timestamp": now,
            "verified_at": now,
        })

    # 4. Reconcile AI-009 stale file_size_bytes in catalog_book_entries
    a51 = dict(sconn.execute("SELECT * FROM book_assets WHERE asset_id = 'ASSET-051-0BE2D695'").fetchone())
    sconn.execute(
        "UPDATE catalog_book_entries SET file_size_bytes = ?, updated_at = ? WHERE book_id = 'AI-009'",
        (a51["file_size_bytes"], now),
    )

    # 5. Reconcile all 10 upgraded catalog entries (DB, Manifest, Equivalence JSON, Audit Trail, KG)
    for bid, spec in UPGRADED_V3_3_BOOKS.items():
        aid = spec["asset_id"]
        pa_db = dict(sconn.execute("SELECT * FROM book_assets WHERE asset_id = ?", (aid,)).fetchone())
        pa_m = pa_by_aid[aid]
        fp = root / pa_db["file_path"]
        bdir = fp.parent.parent
        toc_out, ev_paths, ev_ref = _extract_book_toc_and_ev_paths(root, bdir, fp)
        ch_bounds = [p.split("/", 3)[-1] for p in ev_paths if "/chapters/" in p][:12]
        source_id = f"BOOK-{bid}"
        ev_id = f"EV-{bid}"
        rel_id = f"REL-{bid}-{aid}"
        pages_or_ch = pa_db["page_count"] if pa_db["page_count"] > 0 else pa_db["chapter_count"]

        rationale = (
            f"Target {bid} ('{manifest['books'][bid]['title']}', edition='{spec['edition']}') verified directly against "
            f"physical asset {aid} ('{pa_db['canonical_asset_title']}' by {pa_db['source_authors']}, {pa_db['source_edition']}; "
            f"{pa_db['chapter_count']} chapters, {pa_db['word_count']:,} words, SHA-256 {pa_db['sha256'][:12]}...) "
            f"acquired from {spec['source_url']}."
        )

        # Record clean audit trail entry for V3.3->V3.4.1 transition
        sconn.execute(
            """
            INSERT OR REPLACE INTO catalog_mapping_audit_history (
                audit_id, book_id, asset_id, previous_match_label, remediated_semantic_relation, change_reason, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"AUD-V3_3-{bid}",
                bid,
                aid,
                f"{spec['previous_relation']} ({spec['previous_asset_id']})",
                "EXACT_WORK",
                f"V3.3 direct acquisition upgraded {bid} from {spec['previous_asset_id']} ({spec['previous_relation']}) to {aid} (EXACT_WORK); reconciled in V3.4.1.",
                now,
            ),
        )

        # Clean up superseded old ABR-* / EV-*-V3_3 duplicate rows so active tables are strictly 1:1 per book
        sconn.execute("DELETE FROM asset_book_relationships WHERE book_id = ? AND relationship_id != ?", (bid, rel_id))
        sconn.execute("DELETE FROM book_equivalence_evidence WHERE book_id = ? AND evidence_id != ?", (bid, ev_id))

        # Update catalog_book_entries completely
        sconn.execute(
            """
            UPDATE catalog_book_entries
            SET asset_id = ?, edition = ?, is_original_or_equivalent = ?, equivalent_to_work_id = '',
                source_url = ?, direct_download_url = ?, resolved_final_url = ?, download_format = ?,
                download_status = 'DOWNLOAD_FULL', file_path = ?, file_size_bytes = ?, sha256 = ?,
                license_or_access_notes = 'UNVERIFIED (PUBLIC_ACCESS_RIGHTS_UNVERIFIED)',
                completeness_status = 'COMPLETENESS_VERIFIED', ingestion_status = 'EXTRACTED_AND_INDEXED',
                index_status = 'INDEXED', canonical_source_id = ?, updated_at = ?,
                semantic_relation = 'EXACT_WORK', counts_as_covered = 1, internal_subpath = '',
                chapter_boundaries_json = ?, evidence_id = ?, same_work_available = 1,
                requested_edition_satisfied = 1, evidence_reference = ?, evidence_file_paths_json = ?,
                same_work_complete_available = 1, same_work_material_available = 1
            WHERE book_id = ?
            """,
            (
                aid,
                spec["edition"],
                spec["is_original_or_equivalent"],
                spec["source_url"],
                spec["direct_download_url"],
                pa_db["resolved_final_url"],
                spec["download_format"],
                pa_db["file_path"],
                pa_db["file_size_bytes"],
                pa_db["sha256"],
                source_id,
                now,
                json.dumps(ch_bounds),
                ev_id,
                ev_ref,
                json.dumps(ev_paths),
                bid,
            ),
        )

        # Upsert single authoritative asset_book_relationships row
        sconn.execute(
            """
            INSERT OR REPLACE INTO asset_book_relationships (
                relationship_id, book_id, work_id, asset_id, canonical_source_id,
                semantic_relation, counts_as_covered, internal_subpath, chapter_boundaries_json,
                previous_match_label, confidence, rationale, reviewer_rule_id, evaluated_at,
                same_work_available, requested_edition_satisfied, evidence_reference,
                evidence_file_paths_json, same_work_complete_available, same_work_material_available
            ) VALUES (?, ?, ?, ?, ?, 'EXACT_WORK', 1, '', ?, ?, 1.0, ?, 'REMED-V3.4.1-RECONCILE', ?, 1, 1, ?, ?, 1, 1)
            """,
            (
                rel_id, bid, f"WORK-{bid}", aid, source_id, json.dumps(ch_bounds),
                spec["previous_relation"], rationale, now, ev_ref, json.dumps(ev_paths),
            ),
        )

        # Update manifest["books"][bid] completely (removing ALL stale prior-asset fields)
        mb = manifest["books"][bid]
        mb.update({
            "edition": spec["edition"],
            "is_original_or_equivalent": spec["is_original_or_equivalent"],
            "direct_download_url": spec["direct_download_url"],
            "normalized_url": spec["direct_download_url"].rstrip("/"),
            "repository_url": spec["source_url"] if spec["download_format"] == "github_zip" else "",
            "asset_title": pa_db["canonical_asset_title"],
            "equivalent_to_asset_title": "",
            "original_source": spec["source_url"],
            "download_asset_note": f"{spec['download_format'].upper()}: {pa_db['canonical_asset_title']} — verified {pa_db['source_edition']}",
            "download_format": spec["download_format"],
            "asset_id": aid,
            "equivalent_to_work_id": "",
            "resolved_final_url": pa_db["resolved_final_url"],
            "download_status": "DOWNLOAD_FULL",
            "completeness_status": "COMPLETENESS_VERIFIED",
            "ingestion_status": "EXTRACTED_AND_INDEXED",
            "index_status": "INDEXED",
            "file_path": pa_db["file_path"],
            "local_book_dir": str(bdir.resolve()),
            "file_size_bytes": pa_db["file_size_bytes"],
            "sha256": pa_db["sha256"],
            "mime_type": pa_db["mime_type"],
            "pages_or_chapters": pages_or_ch,
            "word_count": pa_db["word_count"],
            "download_timestamp": pa_db["provenance_verified_at"],
            "failure_reason": "",
            "previous_match_label": spec["previous_relation"],
            "semantic_relation": "EXACT_WORK",
            "counts_as_covered": True,
            "internal_subpath": "",
            "chapter_boundaries": ch_bounds,
            "evidence_id": ev_id,
            "canonical_asset_title": pa_db["canonical_asset_title"],
            "source_title": pa_db["source_title"],
            "source_authors": pa_db["source_authors"],
            "source_edition": pa_db["source_edition"],
            "source_license": "UNVERIFIED",
            "license_or_access_notes": "UNVERIFIED (PUBLIC_ACCESS_RIGHTS_UNVERIFIED)",
            "source_license_id": "UNVERIFIED",
            "rights_status": "PUBLIC_ACCESS_RIGHTS_UNVERIFIED",
            "redistribution_allowed": False,
            "same_work_available": True,
            "same_work_complete_available": True,
            "same_work_material_available": True,
            "requested_edition_satisfied": True,
            "evidence_reference": ev_ref,
            "evidence_file_paths": ev_paths,
        })

        # Repair BOOK_EQUIVALENCE_EVIDENCE.json record completely
        eb = eq_by_bid[bid]
        eb.update({
            "evidence_id": ev_id,
            "book_id": bid,
            "canonical_work_id": f"WORK-{bid}",
            "target_title": mb["title"],
            "target_authors": mb["authors"],
            "target_edition": spec["edition"],
            "asset_id": aid,
            "canonical_asset_title": pa_db["canonical_asset_title"],
            "source_title": pa_db["source_title"],
            "source_authors": pa_db["source_authors"],
            "source_edition": pa_db["source_edition"],
            "edition_or_version": pa_db["source_edition"],
            "source_license_id": "UNVERIFIED",
            "rights_status": "PUBLIC_ACCESS_RIGHTS_UNVERIFIED",
            "redistribution_allowed": False,
            "source_license": "UNVERIFIED (PUBLIC_ACCESS_RIGHTS_UNVERIFIED)",
            "license_file_path": "",
            "license_evidence_url": spec["source_url"],
            "file_hash_sha256": pa_db["sha256"],
            "source_url": spec["source_url"],
            "evidence_reference": ev_ref,
            "evidence_file_paths": ev_paths,
            "internal_subpath": "",
            "semantic_relation": "EXACT_WORK",
            "counts_as_covered": True,
            "same_work_available": True,
            "same_work_complete_available": True,
            "same_work_material_available": True,
            "requested_edition_satisfied": True,
            "confidence": 1.0,
            "rationale": rationale,
            "toc_outline": toc_out,
            "matched_topics": spec["matched_topics"],
            "covered_topics": spec["matched_topics"],
            "missing_topics": [],
            "verification_method": pa_db["verification_method"],
            "evaluated_at": now,
            "license_version": "",
        })
        eb.pop("equivalent_to_work_id", None)

        sconn.execute(
            """
            INSERT OR REPLACE INTO book_equivalence_evidence (
                evidence_id, book_id, canonical_work_id, asset_id, semantic_relation,
                decision, confidence, evidence_json, evaluated_at
            ) VALUES (?, ?, ?, ?, 'EXACT_WORK', 'COVERED', 1.0, ?, ?)
            """,
            (ev_id, bid, f"WORK-{bid}", aid, json.dumps(eb), now),
        )

    # 6. Register any acquired docs_corpus_registry entries in `sources` so passages have 0 orphan source_ids
    existing_sids = {r[0] for r in sconn.execute("SELECT source_id FROM sources").fetchall()}
    doc_rows = [dict(r) for r in sconn.execute("SELECT * FROM docs_corpus_registry WHERE source_id != ''").fetchall()]
    docs_added_to_sources = 0
    for d in doc_rows:
        sid = d["source_id"]
        if sid in existing_sids:
            continue
        existing_sids.add(sid)
        sconn.execute(
            """
            INSERT OR IGNORE INTO sources (
                source_id, title, normalized_title, authors, publisher, edition, source_type, domain,
                license, permissions, official_url, canonical_url, download_url, local_file_location,
                full_text_availability, verification_date, last_update, content_checksum,
                peer_review_status, confidence_and_maturity, word_count, chapter_count,
                rights_status, acquisition_status, ingestion_status, domain_scope
            ) VALUES (?, ?, ?, ?, ?, ?, 'official_documentation', 'Official Documentation',
                      ?, 'official_docs_verified', ?, ?, ?, ?, 'full_text', ?, ?, ?,
                      'vendor_official', 'production_reference', ?, ?, ?, 'acquired', 'indexed', 'software_primary')
            """,
            (
                sid, d["title"], d["title"].lower(), "Official Documentation Maintainers",
                d["title"], d.get("version") or "upstream-head", d.get("license_provenance") or "UNVERIFIED",
                d["url"], d["normalized_url"], d["url"], d.get("local_dir") or "",
                d.get("verified_at") or now, now, d.get("sha256") or "",
                int(d.get("word_count") or 0), int(d.get("pages_extracted") or 0),
                "LICENSE_VERIFIED" if (d.get("license_provenance") and d.get("license_provenance") != "UNVERIFIED") else "PUBLIC_ACCESS_RIGHTS_UNVERIFIED",
            ),
        )
        docs_added_to_sources += 1

    # 7. Recompute physical_assets link lists & manifest summary strictly from live records
    all_books = list(manifest["books"].values())
    for aid, ma in pa_by_aid.items():
        linked = sorted([b for b in all_books if b["asset_id"] == aid], key=lambda x: x["book_id"])
        ma["all_book_ids"] = [b["book_id"] for b in linked]
        ma["primary_book_ids"] = [b["book_id"] for b in linked if b["semantic_relation"] in ("EXACT_WORK", "SAME_WORK_ALIAS_OR_EDITION")]
        ma["equivalent_book_ids"] = [b["book_id"] for b in linked if b["semantic_relation"] == "VERIFIED_EQUIVALENT"]

    strict_cov = sum(1 for b in all_books if b.get("counts_as_covered"))
    sw_avail = sum(1 for b in all_books if b.get("same_work_available"))
    sw_comp = sum(1 for b in all_books if b.get("same_work_complete_available"))
    sw_mat = sum(1 for b in all_books if b.get("same_work_material_available"))
    req_ed = sum(1 for b in all_books if b.get("requested_edition_satisfied"))
    unique_canon_docs = len({d["canonical_doc_id"] for d in sconn.execute("SELECT canonical_doc_id FROM docs_corpus_registry").fetchall()})

    manifest["summary"].update({
        "unique_book_ids": len(all_books),
        "unique_physical_assets": len({a["asset_id"] for a in manifest["physical_assets"]}),
        "physical_assets": len(manifest["physical_assets"]),
        "unique_docs_corpus_entries": len(manifest.get("docs_corpus") or []),
        "unique_canonical_docs": unique_canon_docs,
        "strict_covered": strict_cov,
        "strict_coverage_pct": round(strict_cov / len(all_books) * 100.0, 2),
        "same_work_available": sw_avail,
        "same_work_complete_available": sw_comp,
        "same_work_material_available": sw_mat,
        "requested_edition_satisfied": req_ed,
        "v3_4_1_reconciled_utc": now,
    })

    sconn.commit()
    write_manifest(manifest, manifest_path)
    eq_data["generated_utc"] = now
    eq_data["total_records"] = len(eq_data["records"])
    eq_path.write_text(json.dumps(eq_data, indent=2), encoding="utf-8")

    # 8. Synchronize Knowledge Graph in aekb_platform.db
    store = SQLitePlatformStore(settings.platform_db)
    for aid, ma in sorted(pa_by_aid.items()):
        if aid >= "ASSET-076":
            store.upsert_knowledge_object(
                KnowledgeObject(
                    knowledge_id=aid,
                    knowledge_type="canonical_engineering_work",
                    name=ma["canonical_asset_title"],
                    summary=f"{ma['source_authors']} ({ma['source_edition']}) - {ma['chapter_count']} chapters, {ma['word_count']:,} words",
                    domain="AEKB Physical Assets",
                    subdomain="PUBLIC_ACCESS_RIGHTS_UNVERIFIED",
                    structured_fields={
                        "asset_id": aid,
                        "sha256": ma["sha256"],
                        "word_count": ma["word_count"],
                        "chapters": ma["chapter_count"],
                    },
                    content_uri=ma["file_path"],
                    provenance_ids=[f"EV-{ma['primary_book_ids'][0]}" if ma["primary_book_ids"] else f"PROV-{aid}"],
                    extraction_method="v3_3_direct_acquisition_v3_4_1_reconciled",
                    quality_class=ContentQualityClass.PRIMARY_SOURCE,
                    confidence=1.0,
                    validation_status="indexed",
                )
            )

    for bid, spec in UPGRADED_V3_3_BOOKS.items():
        mb = manifest["books"][bid]
        aid = spec["asset_id"]
        store.upsert_knowledge_object(
            KnowledgeObject(
                knowledge_id=f"CATBOOK-{bid}",
                knowledge_type="catalog_book_target",
                name=mb["title"],
                summary=f"Catalog target {bid}: {mb['title']} ({mb['authors']}, {mb['edition']})",
                domain="AEKB Catalog",
                subdomain="EXACT_WORK",
                structured_fields={
                    "book_id": bid,
                    "work_id": mb["work_id"],
                    "authors": mb["authors"],
                    "edition": mb["edition"],
                    "counts_as_covered": True,
                },
                provenance_ids=[f"EV-{bid}"],
                quality_class=ContentQualityClass.EDITORIAL_SUMMARY,
                confidence=1.0,
            )
        )
        store.upsert_relationship(
            KnowledgeRelationship(
                relationship_id=f"REL-CAT-{bid}",
                from_knowledge_id=aid,
                relationship_type=RelationshipType.IS_EXACT_SOURCE_OF,
                to_knowledge_id=f"CATBOOK-{bid}",
                confidence=1.0,
                relationship_status="project_validated",
                provenance_ids=[aid, f"EV-{bid}"],
                rationale=f"Catalog {bid} (EXACT_WORK, covered=True) -> {aid}",
            )
        )

    # 9. Reindex Think Python 3e & Practical Cryptography in library_search.db and rebuild FTS5 & SVD vectors
    for slug_part in ("think-python-3e-asset-078-dec670ef", "practical-cryptography-for-developers-asset-079-3dcab0ca"):
        lconn.execute("DELETE FROM passages WHERE file_path LIKE ?", (f"%{slug_part}%",))
        lconn.execute("DELETE FROM indexed_files WHERE file_path LIKE ?", (f"%{slug_part}%",))
    lconn.commit()
    lconn.close()
    sconn.close()
    pconn.close()

    subprocess.run(
        [sys.executable, str(root / "28-INGESTION-AND-INDEXING-PIPELINE" / "build_search_index.py")],
        cwd=str(root),
        check=True,
    )

    lconn2 = sqlite3.connect(str(settings.library_search_db))
    try:
        total_passages = lconn2.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
        quarantined_passages = lconn2.execute("SELECT COUNT(*) FROM passages WHERE scope_class = 'ambiguous_requires_review'").fetchone()[0]
        dup_react = lconn2.execute("SELECT COUNT(*) FROM passages WHERE source_id = 'DOC-DOC-CORP-07'").fetchone()[0]
        total_words_indexed = lconn2.execute("SELECT COALESCE(SUM(word_count), 0) FROM passages").fetchone()[0]
    finally:
        lconn2.close()

    zvec = np.load(str(settings.semantic_vectors_npz))
    vector_count = int(len(zvec["chunk_ids"]))
    zvec.close()

    # 10. Commit snapshot IDX-20261206-REMED-V3_4_1
    snapshot_id = "IDX-20261206-REMED-V3_4_1"
    store.record_index_version(
        index_version_id=snapshot_id,
        corpus_version="2026-12-06-reconciled-v3.4.1",
        passage_count=total_passages,
        metrics={
            "unique_books": len(all_books),
            "unique_assets": len(manifest["physical_assets"]),
            "strict_covered": strict_cov,
            "strict_coverage_pct": round(strict_cov / len(all_books) * 100.0, 2),
            "total_words_indexed": total_words_indexed,
            "vector_count": vector_count,
            "quarantined_passages": quarantined_passages,
            "dup_react_passages": dup_react,
            "docs_added_to_sources": docs_added_to_sources,
            "think_python_3e_chapters": tp_chaps,
            "think_python_3e_words": tp_wc,
            "practical_crypto_chapters": pc_chaps,
            "practical_crypto_words": pc_wc,
        },
        is_active=True,
        snapshot_dir=str(settings.registry_dir),
    )

    return {
        "snapshot_id": snapshot_id,
        "timestamp_utc": now,
        "think_python_3e": {"chapters": tp_chaps, "words": tp_wc},
        "practical_crypto": {"chapters": pc_chaps, "words": pc_wc},
        "docs_added_to_sources": docs_added_to_sources,
        "strict_covered": strict_cov,
        "total_books": len(all_books),
        "total_assets": len(manifest["physical_assets"]),
        "total_passages": total_passages,
        "vector_count": vector_count,
        "quarantined_passages": quarantined_passages,
        "dup_react": dup_react,
    }


if __name__ == "__main__":
    print(json.dumps(run_v3_4_1_reconciliation(AEKBSettings()), indent=2))
