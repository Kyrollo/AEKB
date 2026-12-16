"""Stage an updated V3.7 candidate index directory (`data/indexes/v3_7_candidate`) without mutating protected `v3_7/`."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from aekb.config import AEKBSettings
from aekb.ingestion.page_attribution import (
    attribute_pages_for_ordered_chunks,
    has_unreliable_restarting_page_markers,
)
from aekb.retrieval.index_config import verify_index_cryptographic_integrity


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for blk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(blk)
    return h.hexdigest()


def stage_v37_candidate_index(
    settings: Optional[AEKBSettings] = None,
    *,
    target_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Safely stage `v3_7_candidate/` via SQLite backup + `.BUILDING` sentinel + atomic manifest swap.

    Strictly preserves `data/indexes/v3_7/*` and never touches `ACTIVE_INDEX.json`.
    """
    cfg = settings or AEKBSettings()
    base_v37 = (cfg.indexes_dir / "v3_7").resolve()
    cand_dir = (target_dir or (cfg.indexes_dir / "v3_7_candidate")).resolve()

    if cand_dir == base_v37:
        raise PermissionError(f"Refusing to mutate protected v3_7 baseline: {base_v37}")

    base_db = base_v37 / "library_search_v3_7.db"
    base_manifest_path = base_v37 / "MANIFEST_V3_7.json"
    if not base_db.exists() or not base_manifest_path.exists():
        raise FileNotFoundError(f"Base V3.7 artifacts missing under {base_v37}")

    base_manifest = json.loads(base_manifest_path.read_text(encoding="utf-8"))
    cand_dir.mkdir(parents=True, exist_ok=True)
    building_sentinel = cand_dir / ".BUILDING"
    building_sentinel.write_text(
        f"staging_started={datetime.now(timezone.utc).isoformat()}\n",
        encoding="utf-8",
    )

    tmp_db = cand_dir / "library_search_v3_7.db.tmp"
    final_db = cand_dir / "library_search_v3_7.db"
    if tmp_db.exists():
        tmp_db.unlink()

    # Step 1: Clone protected base search DB cleanly via read-only SQLite online backup
    src_conn = sqlite3.connect(f"file:{base_db.as_posix()}?mode=ro", uri=True, timeout=30.0)
    try:
        dst_conn = sqlite3.connect(str(tmp_db), timeout=60.0)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
    finally:
        src_conn.close()

    # Step 2: Recompute accurate start-of-content page provenance on the staged DB copy
    conn = sqlite3.connect(str(tmp_db), timeout=60.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT chunk_id, source_id, file_path, passage_text, page_start, page_end "
            "FROM passages ORDER BY source_id ASC, file_path ASC, chunk_id ASC"
        ).fetchall()

        by_source: dict[str, dict[str, list[sqlite3.Row]]] = {}
        for r in rows:
            by_source.setdefault(str(r["source_id"]), {}).setdefault(str(r["file_path"]), []).append(r)

        updates: list[tuple[Optional[int], Optional[int], int]] = []
        unreliable_sources: list[str] = []
        populated_rows = 0
        null_rows = 0

        for sid, file_map in by_source.items():
            texts_by_file = {
                fp: [str(r["passage_text"]) for r in flist] for fp, flist in file_map.items()
            }
            if has_unreliable_restarting_page_markers(texts_by_file):
                unreliable_sources.append(sid)
                for flist in file_map.values():
                    for r in flist:
                        null_rows += 1
                        if r["page_start"] is not None or r["page_end"] is not None:
                            updates.append((None, None, int(r["chunk_id"])))
                continue

            for flist in file_map.values():
                spans = attribute_pages_for_ordered_chunks([str(r["passage_text"]) for r in flist])
                for r, (new_ps, new_pe) in zip(flist, spans):
                    if new_ps is not None:
                        populated_rows += 1
                    else:
                        null_rows += 1
                    old_ps = int(r["page_start"]) if r["page_start"] is not None else None
                    old_pe = int(r["page_end"]) if r["page_end"] is not None else None
                    if new_ps != old_ps or new_pe != old_pe:
                        updates.append((new_ps, new_pe, int(r["chunk_id"])))

        if updates:
            conn.executemany(
                "UPDATE passages SET page_start = ?, page_end = ? WHERE chunk_id = ?",
                updates,
            )
            conn.commit()

        # Verify SQLite integrity & row-count invariants on staged DB
        integrity_res = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_res = conn.execute("PRAGMA foreign_key_check").fetchall()
        total_cnt = int(conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0])
        elig_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM passages WHERE scope_class != 'ambiguous_requires_review'"
            ).fetchone()[0]
        )
        quar_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM passages WHERE scope_class = 'ambiguous_requires_review'"
            ).fetchone()[0]
        )
        if integrity_res != "ok" or fk_res:
            raise RuntimeError(f"Staged DB integrity failed: integrity={integrity_res}, fk={fk_res}")
        if total_cnt != 334597 or elig_cnt != 332970 or quar_cnt != 1627:
            raise RuntimeError(
                f"Unexpected staged counts: total={total_cnt}, eligible={elig_cnt}, quarantined={quar_cnt}"
            )
    finally:
        conn.close()

    os.replace(tmp_db, final_db)

    # Step 3: Build atomic MANIFEST_V3_7.json linking immutable vectors/platform DB from ../v3_7/
    base_arts = base_manifest["artifacts"]
    rel_prefix = os.path.relpath(base_v37, cand_dir).replace("\\", "/")

    cand_artifacts = {
        "library_search_db": {
            "rel_path": "library_search_v3_7.db",
            "size_bytes": final_db.stat().st_size,
            "sha256": _sha256_file(final_db),
            "integrity_check": "ok",
            "foreign_key_check": "ok",
        }
    }
    for key in ("aekb_platform_db", "doc_vecs", "chunk_ids", "valid_mask"):
        meta = dict(base_arts[key])
        meta["rel_path"] = f"{rel_prefix}/{base_arts[key]['rel_path']}"
        cand_artifacts[key] = meta

    snap = dict(base_manifest.get("corpus_snapshot", {}))
    snap["page_provenance_populated_rows"] = populated_rows
    snap["page_provenance_null_rows"] = null_rows
    snap["unreliable_restarting_sources_cleared"] = sorted(unreliable_sources)

    cand_manifest = {
        "manifest_version": base_manifest.get("manifest_version", "1.0"),
        "manifest_id": "IDX-20261210-V3_7-CANDIDATE",
        "index_version": "V3_7",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "corpus_snapshot": snap,
        "embedding_model": base_manifest["embedding_model"],
        "reranker": base_manifest["reranker"],
        "artifacts": cand_artifacts,
    }
    tmp_manifest = cand_dir / "MANIFEST_V3_7.json.tmp"
    final_manifest = cand_dir / "MANIFEST_V3_7.json"
    tmp_manifest.write_text(json.dumps(cand_manifest, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_manifest, final_manifest)

    if building_sentinel.exists():
        building_sentinel.unlink()

    ok_hash, hash_reasons = verify_index_cryptographic_integrity(cand_dir, final_manifest)
    if not ok_hash:
        raise RuntimeError(f"Staged candidate hash verification failed: {hash_reasons}")

    return {
        "candidate_dir": str(cand_dir),
        "manifest_id": cand_manifest["manifest_id"],
        "total_passages": total_cnt,
        "eligible_passages": elig_cnt,
        "quarantined_passages": quar_cnt,
        "updated_rows": len(updates),
        "page_provenance_populated_rows": populated_rows,
        "page_provenance_null_rows": null_rows,
        "unreliable_restarting_sources_cleared": sorted(unreliable_sources),
        "cryptographic_integrity_ok": ok_hash,
        "search_db_sha256": cand_artifacts["library_search_db"]["sha256"],
    }


if __name__ == "__main__":
    print(json.dumps(stage_v37_candidate_index(), indent=2))
