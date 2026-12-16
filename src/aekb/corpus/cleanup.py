"""Corpus classification, quarantine, and safe scoped cleanup for AEKB."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from aekb.config import AEKBSettings
from aekb.domain.models import CorpusScopeClass, utc_now_iso
from aekb.taxonomy.software_taxonomy import classify_text_scope


@dataclass
class BookClassificationEntry:
    source_id: str
    work_id: str
    location_type: str  # full_text_books | wave5_library
    book_dir: str
    title: str
    domain: str
    authors: str
    scope_class: CorpusScopeClass
    reason: str
    categories: list[str]
    checksum_sha256: str
    chapter_count: int
    word_count: int
    passage_count: int


def _sha256_file(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_sample_content(book_dir: Path) -> str:
    parts: list[str] = []
    toc = book_dir / "TOC.md"
    if toc.exists():
        parts.append(toc.read_text(encoding="utf-8", errors="replace")[:2500])
    ch_dir = book_dir / "chapters"
    if ch_dir.exists():
        for cf in sorted(ch_dir.glob("*.md"))[:3]:
            parts.append(cf.read_text(encoding="utf-8", errors="replace")[:1500])
    return "\n".join(parts)


def classify_book_corpus(settings: AEKBSettings) -> list[BookClassificationEntry]:
    """Inspect metadata, TOC, and chapter content of every book directory."""
    entries: list[BookClassificationEntry] = []

    search_counts: dict[str, int] = {}
    if settings.library_search_db.exists():
        sconn = sqlite3.connect(str(settings.library_search_db))
        for sid, cnt in sconn.execute("SELECT source_id, COUNT(*) FROM passages GROUP BY source_id"):
            search_counts[sid] = cnt
        sconn.close()

    candidate_dirs: list[tuple[str, Path]] = []
    if settings.books_dir.exists():
        for d in sorted(settings.books_dir.iterdir()):
            if d.is_dir() and (d / "metadata.json").exists():
                candidate_dirs.append(("full_text_books", d))
    if settings.acquired_library_dir.exists():
        for sub in sorted(settings.acquired_library_dir.iterdir()):
            if not sub.is_dir():
                continue
            for d in sorted(sub.iterdir()):
                if d.is_dir() and (d / "metadata.json").exists():
                    candidate_dirs.append(("wave5_library", d))

    for loc_type, bdir in candidate_dirs:
        meta = json.loads((bdir / "metadata.json").read_text(encoding="utf-8"))
        source_id = meta.get("source_id", meta.get("book_id", bdir.name))
        work_id = meta.get("work_id", f"WORK-{source_id}")
        title = meta.get("title", bdir.name)
        domain = meta.get("domain", meta.get("domain_metadata", {}).get("primary_domain", ""))
        authors = str(meta.get("authors", ""))
        sample = _read_sample_content(bdir)
        scope_cls, reason, cats = classify_text_scope(title, domain, sample)

        full_md = bdir / "FULL_BOOK.md"
        checksum = _sha256_file(full_md)
        chaps = list((bdir / "chapters").glob("*.md")) if (bdir / "chapters").exists() else []
        wc = len(full_md.read_text(encoding="utf-8", errors="replace").split()) if full_md.exists() else 0

        entries.append(
            BookClassificationEntry(
                source_id=source_id,
                work_id=work_id,
                location_type=loc_type,
                book_dir=str(bdir),
                title=title,
                domain=domain,
                authors=authors,
                scope_class=scope_cls,
                reason=reason,
                categories=cats,
                checksum_sha256=checksum,
                chapter_count=len(chaps),
                word_count=wc,
                passage_count=search_counts.get(source_id, 0),
            )
        )
    return entries


def verify_backup_integrity(backup_dir: Path, source_files: list[Path]) -> dict[str, str]:
    """Verify backup directory files match SHA-256 of live files prior to cleanup."""
    hashes: dict[str, str] = {}
    for src in source_files:
        if not src.exists():
            continue
        bfile = backup_dir / src.name
        if not bfile.exists():
            raise FileNotFoundError(f"Missing backup file: {bfile}")
        h_src = _sha256_file(src)
        h_bak = _sha256_file(bfile)
        if h_src != h_bak:
            raise ValueError(f"Backup SHA-256 mismatch for {src.name}: {h_src} != {h_bak}")
        hashes[src.name] = h_bak
    return hashes


def execute_scoped_cleanup(
    settings: AEKBSettings,
    backup_dir: Path,
    dry_run: bool = True,
    override_classes: Optional[dict[str, CorpusScopeClass]] = None,
) -> dict[str, Any]:
    """Execute the 10-step safe deletion procedure for out_of_scope books."""
    overrides = override_classes or {}
    entries = classify_book_corpus(settings)
    for e in entries:
        if e.source_id in overrides:
            e.scope_class = overrides[e.source_id]

    out_of_scope = [e for e in entries if e.scope_class == CorpusScopeClass.OUT_OF_SCOPE]
    ambiguous = [e for e in entries if e.scope_class == CorpusScopeClass.AMBIGUOUS_REQUIRES_REVIEW]
    preserved = [
        e for e in entries
        if e.scope_class in (CorpusScopeClass.SOFTWARE_PRIMARY, CorpusScopeClass.COMPUTING_ADJACENT)
    ]

    # Step 2: Verify backup integrity before any mutation
    verified_backups = verify_backup_integrity(
        backup_dir,
        [
            settings.library_search_db,
            settings.source_registry_db,
            settings.semantic_vectors_npz,
            settings.legacy_acquisition_db,
        ],
    )

    manifest = {
        "generated_at": utc_now_iso(),
        "dry_run": dry_run,
        "backup_dir": str(backup_dir),
        "verified_backup_sha256": verified_backups,
        "counts": {
            "total_inspected": len(entries),
            "preserved_software_or_adjacent": len(preserved),
            "out_of_scope_to_remove": len(out_of_scope),
            "ambiguous_quarantined": len(ambiguous),
        },
        "out_of_scope_removals": [
            {
                "source_id": e.source_id,
                "work_id": e.work_id,
                "former_title": e.title,
                "former_domain": e.domain,
                "classification_reason": e.reason,
                "checksum_sha256": e.checksum_sha256,
                "passage_count": e.passage_count,
                "book_dir": e.book_dir,
                "removed_at": utc_now_iso(),
            }
            for e in out_of_scope
        ],
        "ambiguous_quarantined": [
            {
                "source_id": e.source_id,
                "title": e.title,
                "domain": e.domain,
                "reason": e.reason,
                "book_dir": e.book_dir,
            }
            for e in ambiguous
        ],
        "preserved_books": [
            {
                "source_id": e.source_id,
                "title": e.title,
                "domain": e.domain,
                "scope_class": e.scope_class.value,
                "categories": e.categories,
                "passage_count": e.passage_count,
            }
            for e in preserved
        ],
    }

    if dry_run:
        return manifest

    remove_ids = {e.source_id for e in out_of_scope}
    quarantine_ids = {e.source_id for e in ambiguous}
    preserved_ids = {e.source_id for e in preserved}
    assert not (remove_ids & preserved_ids), "Safety violation: preserved book in removal set"

    # Step 6a: Delete out-of-scope book directories
    dirs_removed = 0
    for e in out_of_scope:
        bdir = Path(e.book_dir)
        if bdir.exists() and bdir.is_dir():
            shutil.rmtree(bdir)
            dirs_removed += 1

    # Step 6b: Clean library_search.db (passages, indexed_files, FTS rebuild)
    removed_passages = 0
    if settings.library_search_db.exists() and remove_ids:
        sconn = sqlite3.connect(str(settings.library_search_db))
        placeholders = ",".join("?" for _ in remove_ids)
        id_list = sorted(remove_ids)
        removed_passages = sconn.execute(
            f"SELECT COUNT(*) FROM passages WHERE source_id IN ({placeholders})", id_list
        ).fetchone()[0]
        sconn.execute(f"DELETE FROM passages WHERE source_id IN ({placeholders})", id_list)
        sconn.execute(f"DELETE FROM indexed_files WHERE source_id IN ({placeholders})", id_list)
        pcols = {r[1] for r in sconn.execute("PRAGMA table_info(passages)").fetchall()}
        if "scope_class" not in pcols:
            sconn.execute("ALTER TABLE passages ADD COLUMN scope_class TEXT NOT NULL DEFAULT 'software_primary'")
        for p in preserved:
            sconn.execute("UPDATE passages SET scope_class = ? WHERE source_id = ?", (p.scope_class.value, p.source_id))
        for qid in quarantine_ids:
            sconn.execute("UPDATE passages SET scope_class = 'ambiguous_requires_review' WHERE source_id = ?", (qid,))
        sconn.execute("INSERT INTO passages_fts(passages_fts) VALUES('rebuild')")
        sconn.commit()
        sconn.close()

    # Step 6c: Update source_registry.db (create minimal audit table, remove active full-text location, mark status)
    if settings.source_registry_db.exists():
        rconn = sqlite3.connect(str(settings.source_registry_db))
        rconn.execute(
            """
            CREATE TABLE IF NOT EXISTS removed_books_audit (
                source_id TEXT PRIMARY KEY,
                former_title TEXT NOT NULL,
                former_domain TEXT NOT NULL,
                classification_reason TEXT NOT NULL,
                checksum_sha256 TEXT NOT NULL,
                removed_at TEXT NOT NULL
            )
            """
        )
        for item in manifest["out_of_scope_removals"]:
            rconn.execute(
                """
                INSERT OR REPLACE INTO removed_books_audit
                    (source_id, former_title, former_domain, classification_reason, checksum_sha256, removed_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    item["source_id"],
                    item["former_title"],
                    item["former_domain"],
                    item["classification_reason"],
                    item["checksum_sha256"],
                    item["removed_at"],
                ),
            )
            rconn.execute(
                """
                UPDATE sources
                SET acquisition_status = 'removed_out_of_scope',
                    conversion_status = 'removed_out_of_scope',
                    ingestion_status = 'removed_out_of_scope',
                    full_text_availability = 'removed_out_of_scope',
                    local_file_location = ''
                WHERE source_id = ?
                """,
                (item["source_id"],),
            )
        for qid in quarantine_ids:
            rconn.execute(
                """
                UPDATE sources
                SET ingestion_status = 'quarantined_ambiguous'
                WHERE source_id = ?
                """,
                (qid,),
            )
        rconn.commit()
        rconn.close()

    # Step 6d: Clean wave5_registry.db (exclusive KG nodes/edges + candidate status)
    kg_nodes_removed = 0
    kg_edges_removed = 0
    if settings.legacy_acquisition_db.exists() and remove_ids:
        wconn = sqlite3.connect(str(settings.legacy_acquisition_db))
        placeholders = ",".join("?" for _ in remove_ids)
        id_list = sorted(remove_ids)
        kg_edges_removed = wconn.execute(
            f"SELECT COUNT(*) FROM kg_edges WHERE source_id IN ({placeholders}) OR src_id IN ({placeholders}) OR dst_id IN ({placeholders})",
            id_list * 3,
        ).fetchone()[0]
        wconn.execute(
            f"DELETE FROM kg_edges WHERE source_id IN ({placeholders}) OR src_id IN ({placeholders}) OR dst_id IN ({placeholders})",
            id_list * 3,
        )
        kg_nodes_removed = wconn.execute(
            f"SELECT COUNT(*) FROM kg_nodes WHERE node_id IN ({placeholders})", id_list
        ).fetchone()[0]
        wconn.execute(f"DELETE FROM kg_nodes WHERE node_id IN ({placeholders})", id_list)
        wconn.execute(
            f"""
            UPDATE candidates
            SET acquisition_status = 'REMOVED_OUT_OF_SCOPE',
                ai_ingestion_eligible = 0,
                local_storage_eligible = 0,
                conversion_eligible = 0
            WHERE candidate_id IN ({placeholders})
            """,
            id_list,
        )
        wconn.commit()
        wconn.close()

    manifest["execution_stats"] = {
        "book_dirs_removed": dirs_removed,
        "passages_removed": removed_passages,
        "kg_nodes_removed": kg_nodes_removed,
        "kg_edges_removed": kg_edges_removed,
    }

    # Step 6e: Reconcile BOOK_CONTENT_LOCATION_INDEX.json, BOOK_CHAPTER_COMPLETENESS_REPORT.csv, KNOWLEDGE_UPDATE_STATE.json
    import csv as _csv
    import sys as _sys

    loc_path = settings.root_dir / "BOOK_CONTENT_LOCATION_INDEX.json"
    if loc_path.exists() and remove_ids:
        loc_data = json.loads(loc_path.read_text(encoding="utf-8"))
        before_loc = len(loc_data.get("locations", []))
        loc_data["locations"] = [
            x for x in loc_data.get("locations", [])
            if x.get("book_id") not in remove_ids
        ]
        loc_path.write_text(json.dumps(loc_data, indent=2), encoding="utf-8")
        manifest["execution_stats"]["location_index_removed"] = before_loc - len(loc_data["locations"])

    chap_csv = settings.root_dir / "BOOK_CHAPTER_COMPLETENESS_REPORT.csv"
    if chap_csv.exists() and remove_ids:
        with chap_csv.open("r", encoding="utf-8") as f:
            reader = _csv.DictReader(f)
            fieldnames = list(reader.fieldnames or [])
            kept_rows = [r for r in reader if r.get("source_id") not in remove_ids]
        with chap_csv.open("w", encoding="utf-8", newline="") as f:
            writer = _csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(kept_rows)
        new_words = sum(int(r["words"]) for r in kept_rows)
        state_path = settings.root_dir / "KNOWLEDGE_UPDATE_STATE.json"
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state.setdefault("metrics", {})["full_text_book_words"] = new_words
            state["metrics"]["cleanup_removed_out_of_scope_books"] = len(out_of_scope)
            state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        manifest["execution_stats"]["reconciled_full_text_words"] = new_words

    # Step 7: Rebuild semantic_vectors.npz cleanly so removed books have zero vectors left
    pipeline_dir = str(settings.root_dir / "scripts" / "pipeline")
    if pipeline_dir not in _sys.path:
        _sys.path.insert(0, pipeline_dir)
    from build_search_index import build_semantic_svd_vectors  # type: ignore

    sconn = sqlite3.connect(str(settings.library_search_db))
    sconn.row_factory = sqlite3.Row
    vec_info = build_semantic_svd_vectors(sconn)
    sconn.close()
    manifest["execution_stats"]["semantic_vectors_rebuilt"] = vec_info

    # Step 10: Write manifest & reports
    (settings.root_dir / "OUT_OF_SCOPE_DELETION_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    amb_lines = [
        "# Ambiguous Corpus Items Quarantined for Human Review",
        "",
        f"Generated: {manifest['generated_at']}",
        "",
        "| Source ID | Title | Domain | Reason |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for a in manifest["ambiguous_quarantined"]:
        amb_lines.append(f"| `{a['source_id']}` | {a['title']} | {a['domain']} | {a['reason']} |")
    (settings.root_dir / "AMBIGUOUS_CORPUS_REVIEW.md").write_text("\n".join(amb_lines) + "\n", encoding="utf-8")

    rep_lines = [
        "# AEKB Scoped Corpus Cleanup and Preservation Report",
        "",
        f"- **Executed At:** `{manifest['generated_at']}`",
        f"- **Verified Backup Directory:** `{manifest['backup_dir']}`",
        f"- **Total Books Inspected:** {manifest['counts']['total_inspected']}",
        f"- **Preserved (`software_primary` + `computing_adjacent`):** {manifest['counts']['preserved_software_or_adjacent']}",
        f"- **Removed (`out_of_scope`):** {manifest['counts']['out_of_scope_to_remove']}",
        f"- **Quarantined (`ambiguous_requires_review`):** {manifest['counts']['ambiguous_quarantined']}",
        f"- **Passages Removed from `library_search.db`:** {removed_passages}",
        f"- **KG Nodes / Edges Removed:** {kg_nodes_removed} / {kg_edges_removed}",
        f"- **Semantic Vectors Rebuilt:** `{vec_info}`",
        "",
        "## Preserved Software & Computing Books",
        "",
    ]
    for p in manifest["preserved_books"]:
        rep_lines.append(f"- `{p['source_id']}` ({p['scope_class']}): {p['title']} [{p['passage_count']} passages]")
    (settings.root_dir / "CORPUS_CLEANUP_AND_PRESERVATION_REPORT.md").write_text(
        "\n".join(rep_lines) + "\n", encoding="utf-8"
    )

    return manifest


def write_post_cleanup_reports(settings: AEKBSettings) -> dict[str, Any]:
    """Generate deletion manifest, ambiguous review queue, and preservation report from live DBs."""
    rconn = sqlite3.connect(str(settings.source_registry_db))
    rconn.row_factory = sqlite3.Row
    removed = [dict(r) for r in rconn.execute("SELECT * FROM removed_books_audit ORDER BY source_id").fetchall()]
    rconn.close()

    sconn = sqlite3.connect(str(settings.library_search_db))
    p_total = sconn.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
    q_total = sconn.execute("SELECT COUNT(*) FROM passages WHERE scope_class='ambiguous_requires_review'").fetchone()[0]
    sconn.close()

    cur = classify_book_corpus(settings)
    amb = [e for e in cur if e.scope_class == CorpusScopeClass.AMBIGUOUS_REQUIRES_REVIEW]
    pres = [e for e in cur if e.scope_class in (CorpusScopeClass.SOFTWARE_PRIMARY, CorpusScopeClass.COMPUTING_ADJACENT)]

    manifest = {
        "generated_at": utc_now_iso(),
        "counts": {
            "removed_out_of_scope": len(removed),
            "preserved_software_or_adjacent": len(pres),
            "ambiguous_quarantined": len(amb),
            "active_passages_total": p_total,
            "quarantined_passages": q_total,
        },
        "out_of_scope_removals": removed,
        "preserved_books": [
            {
                "source_id": e.source_id,
                "title": e.title,
                "domain": e.domain,
                "scope_class": e.scope_class.value,
                "categories": e.categories,
                "passage_count": e.passage_count,
            }
            for e in pres
        ],
        "ambiguous_quarantined": [
            {
                "source_id": e.source_id,
                "title": e.title,
                "domain": e.domain,
                "reason": e.reason,
                "book_dir": e.book_dir,
            }
            for e in amb
        ],
    }

    (settings.root_dir / "OUT_OF_SCOPE_DELETION_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    amb_lines = [
        "# Ambiguous Corpus Items Quarantined for Human Review",
        "",
        f"Generated: {manifest['generated_at']}",
        "",
        "| Source ID | Title | Domain | Reason |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for a in manifest["ambiguous_quarantined"]:
        amb_lines.append(f"| `{a['source_id']}` | {a['title']} | {a['domain']} | {a['reason']} |")
    (settings.root_dir / "AMBIGUOUS_CORPUS_REVIEW.md").write_text("\n".join(amb_lines) + "\n", encoding="utf-8")

    rep_lines = [
        "# AEKB Scoped Corpus Cleanup and Preservation Report",
        "",
        f"- **Generated:** `{manifest['generated_at']}`",
        f"- **Removed (`out_of_scope`):** {len(removed)}",
        f"- **Preserved (`software_primary` + `computing_adjacent`):** {len(pres)}",
        f"- **Quarantined (`ambiguous_requires_review`):** {len(amb)}",
        f"- **Active Passages (`library_search.db`):** {p_total} (quarantined: {q_total})",
        "",
        "## Preserved Software & Computing Books",
        "",
    ]
    for p in manifest["preserved_books"]:
        rep_lines.append(f"- `{p['source_id']}` ({p['scope_class']}): {p['title']} [{p['passage_count']} passages]")
    (settings.root_dir / "CORPUS_CLEANUP_AND_PRESERVATION_REPORT.md").write_text(
        "\n".join(rep_lines) + "\n", encoding="utf-8"
    )
    return manifest
