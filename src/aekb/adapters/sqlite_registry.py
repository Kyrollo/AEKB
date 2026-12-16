"""Additive SQLite adapter over existing source_registry.db with 7-field rights and scope metadata."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Optional

from aekb.config import open_sqlite_ro
from aekb.domain.models import CorpusScopeClass, ItemRightsMetadata, utc_now_iso

ADDITIVE_SOURCE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("domain_scope", "TEXT NOT NULL DEFAULT 'software_primary'"),
    ("platform_trust", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("item_host_relationship", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("access_mode", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("download_authorization", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("processing_rights", "TEXT NOT NULL DEFAULT 'unclear'"),
    ("redistribution_rights", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("jurisdiction_notes", "TEXT NOT NULL DEFAULT ''"),
    ("access_evidence", "TEXT NOT NULL DEFAULT ''"),
)


class SQLiteRegistryAdapter:
    """Wraps source_registry.db safely using additive migrations."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._ensure_additive_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _connect_ro(self) -> sqlite3.Connection:
        return open_sqlite_ro(self.db_path, timeout=30.0)

    def _ensure_additive_schema(self) -> None:
        if not self.db_path.exists():
            return
        ro_conn = self._connect_ro()
        try:
            cols = {r[1] for r in ro_conn.execute("PRAGMA table_info(sources)").fetchall()}
            has_audit = (
                ro_conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='removed_books_audit'"
                ).fetchone()
                is not None
            )
        finally:
            ro_conn.close()

        missing_cols = [pair for pair in ADDITIVE_SOURCE_COLUMNS if pair[0] not in cols]
        if not missing_cols and has_audit:
            return

        try:
            conn = self._connect()
        except sqlite3.OperationalError:
            return
        try:
            with conn:
                for col_name, col_def in missing_cols:
                    conn.execute(f"ALTER TABLE sources ADD COLUMN {col_name} {col_def}")
                conn.execute(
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
                conn.commit()
        except sqlite3.OperationalError:
            return
        finally:
            conn.close()

    def get_source(self, source_id: str) -> Optional[dict[str, Any]]:
        conn = self._connect_ro()
        try:
            row = conn.execute("SELECT * FROM sources WHERE source_id = ?", (source_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def list_sources(
        self,
        category_or_domain: Optional[str] = None,
        completeness_only: bool = False,
        include_out_of_scope: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        where = ["1=1"]
        params: list[Any] = []
        if not include_out_of_scope:
            where.append("acquisition_status != 'removed_out_of_scope'")
        if category_or_domain:
            where.append("(lower(domain) LIKE ? OR lower(subdomains) LIKE ?)")
            pat = f"%{category_or_domain.lower()}%"
            params.extend([pat, pat])
        if completeness_only:
            where.append("acquisition_status IN ('acquired', 'legally_acquired') AND full_text_availability != 'removed_out_of_scope'")
        clause = " AND ".join(where)
        conn = self._connect_ro()
        try:
            total = conn.execute(f"SELECT COUNT(*) FROM sources WHERE {clause}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM sources WHERE {clause} ORDER BY source_id LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
            return [dict(r) for r in rows], int(total)
        finally:
            conn.close()

    def update_item_rights(
        self,
        source_id: str,
        rights: ItemRightsMetadata,
        domain_scope: Optional[CorpusScopeClass] = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE sources
                SET platform_trust = ?,
                    item_host_relationship = ?,
                    access_mode = ?,
                    download_authorization = ?,
                    processing_rights = ?,
                    redistribution_rights = ?,
                    jurisdiction_notes = ?,
                    license = ?,
                    rights_status = ?,
                    access_evidence = ?,
                    domain_scope = COALESCE(?, domain_scope),
                    last_update = ?
                WHERE source_id = ?
                """,
                (
                    rights.platform_trust,
                    rights.item_host_relationship,
                    rights.access_mode,
                    rights.download_authorization,
                    rights.processing_rights,
                    rights.redistribution_rights,
                    rights.jurisdiction_notes,
                    rights.license_id,
                    rights.rights_status,
                    rights.access_evidence,
                    domain_scope.value if domain_scope else None,
                    utc_now_iso(),
                    source_id,
                ),
            )
            conn.commit()
