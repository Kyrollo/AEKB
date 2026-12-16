"""Generate all v2 AEKB catalog, provenance, equivalence, docs, KG, and test reports strictly from live DB state."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Any

from aekb.acquisition.catalog_parser import CATALOG_CATEGORY_META
from aekb.config import AEKBSettings
from aekb.domain.models import utc_now_iso


def generate_all_reports_v2(
    settings: AEKBSettings,
    test_results: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate all required markdown and CSV reports strictly from live SQLite + JSON state."""
    root = settings.root_dir
    now = utc_now_iso()

    reg = sqlite3.connect(str(settings.source_registry_db))
    reg.row_factory = sqlite3.Row
    plat = sqlite3.connect(str(settings.platform_db))
    plat.row_factory = sqlite3.Row
    ls = sqlite3.connect(str(settings.library_search_db))
    ls.row_factory = sqlite3.Row

    try:
        books = [dict(r) for r in reg.execute("SELECT * FROM catalog_book_entries ORDER BY book_id").fetchall()]
        assets = [dict(r) for r in reg.execute("SELECT * FROM book_assets ORDER BY asset_id").fetchall()]
        rels = [dict(r) for r in reg.execute("SELECT * FROM asset_book_relationships ORDER BY book_id").fetchall()]
        docs = [dict(r) for r in reg.execute("SELECT * FROM docs_corpus_registry ORDER BY doc_id").fetchall()]
        evs = {
            r["book_id"]: json.loads(r["evidence_json"])
            for r in reg.execute("SELECT book_id, evidence_json FROM book_equivalence_evidence").fetchall()
        }
        audits = [dict(r) for r in reg.execute("SELECT * FROM catalog_mapping_audit_history ORDER BY recorded_at DESC, book_id").fetchall()]

        kg_edges = [dict(r) for r in plat.execute("SELECT * FROM knowledge_relationships").fetchall()]
        cat_edges = [e for e in kg_edges if e["relationship_id"].startswith("REL-CAT-")]
        idx_row = plat.execute("SELECT * FROM index_versions WHERE is_active = 1 ORDER BY created_at DESC LIMIT 1").fetchone()

        total_passages = ls.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
        quarantined_passages = ls.execute("SELECT COUNT(*) FROM passages WHERE scope_class = 'ambiguous_requires_review'").fetchone()[0]
    finally:
        reg.close()
        plat.close()
        ls.close()

    total_books = len(books)
    total_assets = len(assets)
    sem_counts: dict[str, int] = {}
    for b in books:
        sr = b["semantic_relation"]
        sem_counts[sr] = sem_counts.get(sr, 0) + 1

    covered_books = sum(1 for b in books if int(b["counts_as_covered"] or 0) == 1)
    cov_pct = (covered_books / total_books * 100.0) if total_books else 0.0

    # 1. BOOK_METADATA_PROVENANCE_AUDIT.md
    prov_lines = [
        "# AEKB Book Metadata Provenance Audit (v2)",
        "",
        f"- **Generated (UTC):** {now}",
        f"- **Total Physical Assets Audited:** {total_assets}",
        f"- **Total Catalog Book Entries:** {total_books}",
        "- **Rule Enforced:** `source_title`, `source_authors`, `source_edition`, and `source_license` are derived strictly from the physical PDF/ZIP artifact, never copied from target catalog entries.",
        "",
        "## Physical Asset Ground-Truth Table",
        "",
        "| Asset ID | Actual Source Title | Actual Authors | Actual Edition/Version | Verified License | Linked Catalog IDs |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    asset_to_bids: dict[str, list[str]] = {}
    for b in books:
        asset_to_bids.setdefault(b["asset_id"], []).append(b["book_id"])
    for a in assets:
        bids = ", ".join(asset_to_bids.get(a["asset_id"], []))
        prov_lines.append(
            f"| `{a['asset_id']}` | {a['canonical_asset_title']} | {a['source_authors']} | {a['source_edition']} | `{a['source_license']}` | {bids} |"
        )
    (root / "BOOK_METADATA_PROVENANCE_AUDIT.md").write_text("\n".join(prov_lines) + "\n", encoding="utf-8")

    # 2. BOOK_EQUIVALENCE_REVIEW_REPORT.md
    eq_lines = [
        "# AEKB Book Equivalence Review Report (v2)",
        "",
        f"- **Generated (UTC):** {now}",
        f"- **EXACT_WORK:** {sem_counts.get('EXACT_WORK', 0)}",
        f"- **SAME_WORK_ALIAS_OR_EDITION:** {sem_counts.get('SAME_WORK_ALIAS_OR_EDITION', 0)}",
        f"- **VERIFIED_EQUIVALENT:** {sem_counts.get('VERIFIED_EQUIVALENT', 0)}",
        f"- **PARTIAL_SOURCE:** {sem_counts.get('PARTIAL_SOURCE', 0)}",
        f"- **RELATED_RESOURCE_ONLY:** {sem_counts.get('RELATED_RESOURCE_ONLY', 0)}",
        f"- **Total Covered (`counts_as_covered = 1`):** {covered_books} / {total_books} ({cov_pct:.2f}%)",
        "",
        "## Verified Equivalent Entries (`VERIFIED_EQUIVALENT`)",
        "",
        "| Book ID | Target Catalog Work | Actual Acquired Source | Actual Author(s) | Confidence | Rationale |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for b in books:
        if b["semantic_relation"] == "VERIFIED_EQUIVALENT":
            ev = evs.get(b["book_id"], {})
            eq_lines.append(
                f"| `{b['book_id']}` | {b['title']} | {ev.get('source_title', '')} | {ev.get('source_authors', '')} | {ev.get('confidence', '')} | {ev.get('rationale', '')} |"
            )
    eq_lines.extend([
        "",
        "## Same Work / Different Edition or Volume (`SAME_WORK_ALIAS_OR_EDITION`)",
        "",
        "| Book ID | Target Catalog Work | Actual Acquired Edition/Volume | Rationale |",
        "| :--- | :--- | :--- | :--- |",
    ])
    for b in books:
        if b["semantic_relation"] == "SAME_WORK_ALIAS_OR_EDITION":
            ev = evs.get(b["book_id"], {})
            eq_lines.append(f"| `{b['book_id']}` | {b['title']} | {ev.get('edition_or_version', '')} | {ev.get('rationale', '')} |")

    eq_lines.extend([
        "",
        "## Downgraded / Excluded Entries (`PARTIAL_SOURCE` & `RELATED_RESOURCE_ONLY` Sample of Audit Changes)",
        "",
        "| Book ID | Target Title | Actual Asset Title | Previous Class | Remediated Class | Reason |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ])
    for aud in audits:
        ev = evs.get(aud["book_id"], {})
        eq_lines.append(
            f"| `{aud['book_id']}` | {ev.get('target_title', '')} | {ev.get('source_title', '')} | `{aud['previous_match_label']}` | `{aud['remediated_semantic_relation']}` | {aud['change_reason']} |"
        )
    (root / "BOOK_EQUIVALENCE_REVIEW_REPORT.md").write_text("\n".join(eq_lines) + "\n", encoding="utf-8")

    # 3. BOOK_MAPPING_REMEDIATION_REPORT.md
    map_lines = [
        "# AEKB Book Mapping Remediation Report (v2)",
        "",
        f"- **Generated (UTC):** {now}",
        f"- **Catalog Entries:** {total_books} | **Physical Assets:** {total_assets}",
        f"- **Covered Books:** {covered_books} / {total_books} ({cov_pct:.2f}%)",
        "",
        "## Relation Breakdown",
        "",
    ]
    for k in ("EXACT_WORK", "SAME_WORK_ALIAS_OR_EDITION", "VERIFIED_EQUIVALENT", "PARTIAL_SOURCE", "RELATED_RESOURCE_ONLY"):
        map_lines.append(f"- `{k}`: **{sem_counts.get(k, 0)}**")
    map_lines.extend(["", "## Audit History Recorded", ""])
    for aud in audits[:40]:
        map_lines.append(f"- `{aud['book_id']}` (`{aud['asset_id']}`): `{aud['previous_match_label']}` -> `{aud['remediated_semantic_relation']}` — {aud['change_reason']}")
    (root / "BOOK_MAPPING_REMEDIATION_REPORT.md").write_text("\n".join(map_lines) + "\n", encoding="utf-8")

    # 4. BOOK_COVERAGE_BY_CATEGORY.csv & CATEGORY_COVERAGE_REPORT.md
    cat_rows: list[dict[str, Any]] = []
    for code, cname in CATALOG_CATEGORY_META.items():
        in_cat = [b for b in books if code in json.loads(b["categories_json"] or "[]")]
        cov_c = sum(1 for b in in_cat if int(b["counts_as_covered"] or 0) == 1)
        exact_c = sum(1 for b in in_cat if b["semantic_relation"] == "EXACT_WORK")
        ed_c = sum(1 for b in in_cat if b["semantic_relation"] == "SAME_WORK_ALIAS_OR_EDITION")
        eq_c = sum(1 for b in in_cat if b["semantic_relation"] == "VERIFIED_EQUIVALENT")
        part_c = sum(1 for b in in_cat if b["semantic_relation"] == "PARTIAL_SOURCE")
        rel_c = sum(1 for b in in_cat if b["semantic_relation"] == "RELATED_RESOURCE_ONLY")
        pct = round((cov_c / len(in_cat) * 100.0), 2) if in_cat else 0.0
        cat_rows.append({
            "category_code": code,
            "category_name": cname,
            "total_books": len(in_cat),
            "covered_books": cov_c,
            "exact_work": exact_c,
            "same_work_edition": ed_c,
            "verified_equivalent": eq_c,
            "partial_source": part_c,
            "related_resource_only": rel_c,
            "coverage_pct": pct,
        })
    with (root / "BOOK_COVERAGE_BY_CATEGORY.csv").open("w", newline="", encoding="utf-8") as cf:
        writer = csv.DictWriter(cf, fieldnames=list(cat_rows[0].keys()))
        writer.writeheader()
        writer.writerows(cat_rows)

    cat_md = [
        "# AEKB Category Coverage Report (v2)",
        "",
        f"- **Generated (UTC):** {now}",
        f"- **Overall Catalog Coverage:** {covered_books} / {total_books} ({cov_pct:.2f}%)",
        "",
        "| Code | Category | Total | Covered | Exact | Edition | Equivalent | Partial | Related Only | Coverage % |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in cat_rows:
        cat_md.append(
            f"| `{r['category_code']}` | {r['category_name']} | {r['total_books']} | {r['covered_books']} | {r['exact_work']} | {r['same_work_edition']} | {r['verified_equivalent']} | {r['partial_source']} | {r['related_resource_only']} | {r['coverage_pct']:.2f}% |"
        )
    (root / "CATEGORY_COVERAGE_REPORT.md").write_text("\n".join(cat_md) + "\n", encoding="utf-8")

    # 5. DOCS_CORPUS_REMEDIATION_REPORT.md
    doc_counts: dict[str, int] = {}
    unique_canon: set[str] = set()
    for d in docs:
        doc_counts[d["completeness_status"]] = doc_counts.get(d["completeness_status"], 0) + 1
        unique_canon.add(d["canonical_doc_id"])
    doc_lines = [
        "# AEKB Documentation Corpus Remediation Report (v2)",
        "",
        f"- **Generated (UTC):** {now}",
        f"- **Total Catalog Doc Rows:** {len(docs)} | **Unique Canonical Doc Corpora:** {len(unique_canon)}",
    ]
    for k, v in sorted(doc_counts.items()):
        doc_lines.append(f"- `{k}`: **{v}**")
    doc_lines.extend([
        "",
        "## Per-Corpus Page-Level Accounting",
        "",
        "| Doc ID | Canonical ID | Title | Status | Discovered | Extracted | Excluded Stubs | Excluded License/Log | Excluded Oversized | Failed | Words |",
        "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for d in docs:
        doc_lines.append(
            f"| `{d['doc_id']}` | `{d['canonical_doc_id']}` | {d['title']} | `{d['completeness_status']}` | "
            f"{d['pages_discovered']} | {d['pages_extracted']} | {d.get('excluded_boilerplate_stubs', 0)} | "
            f"{d.get('excluded_license_changelog', 0)} | {d.get('excluded_oversized', 0)} | {d.get('failed_pages', 0)} | {d['word_count']:,} |"
        )
    (root / "DOCS_CORPUS_REMEDIATION_REPORT.md").write_text("\n".join(doc_lines) + "\n", encoding="utf-8")

    # 6. KNOWLEDGE_GRAPH_INTEGRITY_REPORT.md
    kg_by_type: dict[str, int] = {}
    for e in cat_edges:
        kg_by_type[e["relationship_type"]] = kg_by_type.get(e["relationship_type"], 0) + 1
    kg_lines = [
        "# AEKB Knowledge Graph Integrity Report (v2)",
        "",
        f"- **Generated (UTC):** {now}",
        f"- **Total KG Edges in `aekb_platform.db`:** {len(kg_edges)}",
        f"- **Catalog-to-Asset Edges (`REL-CAT-*`):** {len(cat_edges)}",
        "",
        "## Edge Type Distribution (Catalog-to-Asset)",
        "",
    ]
    for k, v in sorted(kg_by_type.items()):
        kg_lines.append(f"- `{k}`: **{v}**")
    (root / "KNOWLEDGE_GRAPH_INTEGRITY_REPORT.md").write_text("\n".join(kg_lines) + "\n", encoding="utf-8")

    # 7. CATALOG_DATA_INTEGRITY_REPORT.md
    idx_id = idx_row["index_version_id"] if idx_row else "NONE"
    int_lines = [
        "# AEKB Catalog Data Integrity Report (v2)",
        "",
        f"- **Generated (UTC):** {now}",
        f"- **Catalog Book Entries:** {total_books}",
        f"- **Physical Assets:** {total_assets}",
        f"- **Docs Corpus Rows:** {len(docs)} (Unique Canonical: {len(unique_canon)})",
        f"- **Active Search Index Version:** `{idx_id}`",
        f"- **Total Indexed Passages (FTS5):** {total_passages:,}",
        f"- **Out-of-Scope Quarantined Passages Preserved:** {quarantined_passages:,}",
        f"- **Catalog-to-Asset KG Edges:** {len(cat_edges)}",
    ]
    (root / "CATALOG_DATA_INTEGRITY_REPORT.md").write_text("\n".join(int_lines) + "\n", encoding="utf-8")

    # 8. BOOK_ACQUISITION_PROGRESS.md, BOOK_ACQUISITION_FINAL_REPORT.md, BOOK_ACQUISITION_FAILURES.md
    prog_lines = [
        "# AEKB Book Acquisition & Remediation Progress (v2)",
        "",
        f"- **Updated (UTC):** {now}",
        f"- **Total Catalog Targets:** {total_books}",
        f"- **Physical Assets Verified on Disk:** {total_assets}",
        f"- **Covered Targets (`EXACT_WORK` + `SAME_WORK_ALIAS_OR_EDITION` + `VERIFIED_EQUIVALENT`):** {covered_books} ({cov_pct:.2f}%)",
        f"- **Documentation Corpora Complete:** {doc_counts.get('COMPLETE', 0)} / {len(docs)}",
    ]
    (root / "BOOK_ACQUISITION_PROGRESS.md").write_text("\n".join(prog_lines) + "\n", encoding="utf-8")
    (root / "BOOK_ACQUISITION_FINAL_REPORT.md").write_text("\n".join(prog_lines + ["", "See `BOOK_MAPPING_REMEDIATION_REPORT.md` and `BOOK_EQUIVALENCE_REVIEW_REPORT.md` for full breakdown."]) + "\n", encoding="utf-8")

    fail_lines = [
        "# AEKB Non-Covered & Online-Only Entries (v2)",
        "",
        f"- **Updated (UTC):** {now}",
        f"- **Partial / Related-Only Catalog Books:** {sem_counts.get('PARTIAL_SOURCE', 0) + sem_counts.get('RELATED_RESOURCE_ONLY', 0)}",
        f"- **Online-Only / Partial / Unavailable Docs:** {doc_counts.get('ONLINE_ONLY_VERIFIED', 0) + doc_counts.get('PARTIAL', 0) + doc_counts.get('UNAVAILABLE', 0)}",
        "",
        "## Docs Not Offline-Complete",
        "",
    ]
    for d in docs:
        if d["completeness_status"] != "COMPLETE":
            fail_lines.append(f"- `{d['doc_id']}` ({d['title']}): `{d['completeness_status']}` — {d['notes']}")
    (root / "BOOK_ACQUISITION_FAILURES.md").write_text("\n".join(fail_lines) + "\n", encoding="utf-8")

    # 9. CATALOG_REMEDIATION_TEST_REPORT.md
    tr = test_results or {}
    t_lines = [
        "# AEKB Catalog Remediation Test Report (v2)",
        "",
        f"- **Generated (UTC):** {now}",
        f"- **Focused Suite:** `{tr.get('suite', 'tests/unit/test_catalog_remediation_invariants.py')}`",
        f"- **Status:** `{tr.get('status', 'PENDING_EXECUTION')}`",
        f"- **Passed:** {tr.get('passed', 0)} | **Failed:** {tr.get('failed', 0)} | **Skipped:** {tr.get('skipped', 0)}",
        "- **Broad Suites (`run_book_acceptance_tests`, legacy wave suites, TaskTune integration, full benchmark):** `DEFERRED_BY_USER`",
    ]
    (root / "CATALOG_REMEDIATION_TEST_REPORT.md").write_text("\n".join(t_lines) + "\n", encoding="utf-8")

    return {
        "total_books": total_books,
        "total_assets": total_assets,
        "covered_books": covered_books,
        "coverage_pct": round(cov_pct, 2),
        "total_passages": total_passages,
        "quarantined_passages": quarantined_passages,
        "kg_cat_edges": len(cat_edges),
    }
