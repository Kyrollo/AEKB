"""V3 recovery point builder, SHA-256 verifier, and isolated temporary restore validator."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from aekb.config import AEKBSettings
from aekb.domain.models import utc_now_iso


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest in 1 MiB chunks."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def create_v3_recovery_point(settings: AEKBSettings, backup_name: str = "pre_remediation_v3_20261205_2228") -> dict[str, Any]:
    """Create a safe SQLite online backup + file snapshot, verify temp restore, and write RECOVERY_POINT_V3_REPORT.md."""
    root = settings.root_dir
    bdir = settings.backups_dir / backup_name
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / "reports").mkdir(exist_ok=True)
    (bdir / "scripts").mkdir(exist_ok=True)

    manifest: dict[str, dict[str, Any]] = {}

    sqlite_sources = [
        settings.source_registry_db,
        settings.platform_db,
        settings.library_search_db,
        root / "36-WAVE5-MASSIVE-BOOK-ACQUISITION" / "wave5_registry.db",
    ]
    for src in sqlite_sources:
        if not src.exists():
            continue
        dst = bdir / src.name
        sconn = sqlite3.connect(str(src))
        dconn = sqlite3.connect(str(dst))
        try:
            sconn.backup(dconn)
        finally:
            dconn.close()
            sconn.close()
        manifest[src.name] = {
            "kind": "sqlite_online_backup",
            "original_path": str(src.resolve()),
            "backup_path": str(dst.resolve()),
            "size_bytes": dst.stat().st_size,
            "sha256": sha256_file(dst),
        }

    file_sources = [
        (settings.semantic_vectors_npz, bdir / settings.semantic_vectors_npz.name, settings.semantic_vectors_npz.name),
        (root / "BOOK_ACQUISITION_MANIFEST.json", bdir / "BOOK_ACQUISITION_MANIFEST.json", "BOOK_ACQUISITION_MANIFEST.json"),
        (root / "BOOK_EQUIVALENCE_EVIDENCE.json", bdir / "BOOK_EQUIVALENCE_EVIDENCE.json", "BOOK_EQUIVALENCE_EVIDENCE.json"),
    ]
    for src, dst, key in file_sources:
        if not src.exists():
            continue
        shutil.copy2(src, dst)
        manifest[key] = {
            "kind": "file_copy",
            "original_path": str(src.resolve()),
            "backup_path": str(dst.resolve()),
            "size_bytes": dst.stat().st_size,
            "sha256": sha256_file(dst),
        }

    report_names = [
        "BOOK_METADATA_PROVENANCE_AUDIT.md",
        "BOOK_EQUIVALENCE_REVIEW_REPORT.md",
        "BOOK_MAPPING_REMEDIATION_REPORT.md",
        "BOOK_COVERAGE_BY_CATEGORY.csv",
        "DOCS_CORPUS_REMEDIATION_REPORT.md",
        "KNOWLEDGE_GRAPH_INTEGRITY_REPORT.md",
        "CATALOG_DATA_INTEGRITY_REPORT.md",
        "CATALOG_REMEDIATION_TEST_REPORT.md",
        "BOOK_ACQUISITION_PROGRESS.md",
        "BOOK_ACQUISITION_FINAL_REPORT.md",
        "BOOK_ACQUISITION_FAILURES.md",
        "CATEGORY_COVERAGE_REPORT.md",
    ]
    for rname in report_names:
        src = root / rname
        if src.exists():
            dst = bdir / "reports" / rname
            shutil.copy2(src, dst)
            manifest[f"reports/{rname}"] = {
                "kind": "report_snapshot",
                "original_path": str(src.resolve()),
                "backup_path": str(dst.resolve()),
                "size_bytes": dst.stat().st_size,
                "sha256": sha256_file(dst),
            }

    for src in sorted((root / "src" / "aekb" / "acquisition").glob("*.py")):
        dst = bdir / "scripts" / src.name
        shutil.copy2(src, dst)
        manifest[f"scripts/{src.name}"] = {
            "kind": "script_snapshot",
            "original_path": str(src.resolve()),
            "backup_path": str(dst.resolve()),
            "size_bytes": dst.stat().st_size,
            "sha256": sha256_file(dst),
        }

    # Verify isolated temporary restore
    restore_checks: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        tdir = Path(tmp)
        for src in sqlite_sources:
            if src.name not in manifest:
                continue
            tmp_db = tdir / src.name
            shutil.copy2(bdir / src.name, tmp_db)
            actual_sha = sha256_file(tmp_db)
            if actual_sha != manifest[src.name]["sha256"]:
                raise RuntimeError(f"Temp restore SHA mismatch for {src.name}")
            conn = sqlite3.connect(str(tmp_db))
            try:
                chk = conn.execute("PRAGMA integrity_check").fetchone()[0]
                if chk != "ok":
                    raise RuntimeError(f"SQLite integrity check failed for {src.name}: {chk}")
                restore_checks.append(f"{src.name}: integrity_check=ok, sha256={actual_sha[:16]}...")
            finally:
                conn.close()

        for jname in ("BOOK_ACQUISITION_MANIFEST.json", "BOOK_EQUIVALENCE_EVIDENCE.json"):
            tmp_j = tdir / jname
            shutil.copy2(bdir / jname, tmp_j)
            actual_sha = sha256_file(tmp_j)
            if actual_sha != manifest[jname]["sha256"]:
                raise RuntimeError(f"Temp restore SHA mismatch for {jname}")
            parsed = json.loads(tmp_j.read_text(encoding="utf-8"))
            restore_checks.append(f"{jname}: valid JSON ({len(parsed)} top-level keys), sha256={actual_sha[:16]}...")

    (bdir / "backup_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    now = utc_now_iso()
    lines = [
        "# AEKB V3 Pre-Remediation Recovery Point Report",
        "",
        f"- **Created (UTC):** {now}",
        f"- **Backup Location:** `{bdir.resolve()}`",
        f"- **Total Artifacts Backed Up:** {len(manifest)}",
        "- **Isolated Temporary Restore Drill:** `PASSED`",
        "",
        "## Restore Drill Results",
        "",
    ]
    for rc in restore_checks:
        lines.append(f"- `{rc}`")
    lines.extend([
        "",
        "## Artifact Inventory & SHA-256 Hashes",
        "",
        "| Artifact | Kind | Original Path | Size (Bytes) | SHA-256 | Backup Path |",
        "| :--- | :--- | :--- | ---: | :--- | :--- |",
    ])
    for k, v in manifest.items():
        lines.append(
            f"| `{k}` | `{v['kind']}` | `{v['original_path']}` | {v['size_bytes']:,} | `{v['sha256']}` | `{v['backup_path']}` |"
        )
    (root / "RECOVERY_POINT_V3_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "backup_dir": str(bdir.resolve()),
        "artifact_count": len(manifest),
        "restore_checks": restore_checks,
        "report_path": str((root / "RECOVERY_POINT_V3_REPORT.md").resolve()),
    }


if __name__ == "__main__":
    s = AEKBSettings()
    print(json.dumps(create_v3_recovery_point(s), indent=2))
