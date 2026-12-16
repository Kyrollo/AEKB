"""Phase 5 User books, multi-category management, deduplication, and incremental folder ingestion."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from aekb.config import AEKBSettings
from aekb.domain.models import utc_now_iso
from aekb.runtime.home import resolve_runtime_home
from aekb.runtime.providers import MultiFormatDocumentParser
from aekb.runtime.security import RuntimeAuditLogger, compute_sha256
from aekb.runtime.state_machine import OptionalArtifactSpec, ResumableArtifactDownloader

_LIB_SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    book_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    file_path TEXT NOT NULL,
    content_sha256 TEXT NOT NULL UNIQUE,
    license_id TEXT NOT NULL,
    trust_level TEXT NOT NULL,
    source_url TEXT NOT NULL,
    chunk_count INTEGER NOT NULL,
    indexed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS categories (
    category_name TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS book_categories (
    book_id TEXT NOT NULL,
    category_name TEXT NOT NULL,
    PRIMARY KEY (book_id, category_name)
);
CREATE TABLE IF NOT EXISTS ingest_checkpoints (
    job_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (job_id, file_path)
);
"""

_PASSAGES_DDL = """
CREATE TABLE IF NOT EXISTS passages (
    chunk_id INTEGER PRIMARY KEY,
    file_path TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    chapter_title TEXT NOT NULL,
    section_title TEXT NOT NULL,
    authors TEXT NOT NULL,
    official_url TEXT NOT NULL,
    license TEXT NOT NULL,
    edition TEXT NOT NULL,
    concept_ids TEXT NOT NULL,
    prerequisites TEXT NOT NULL,
    word_count INTEGER NOT NULL,
    passage_text TEXT NOT NULL,
    scope_class TEXT NOT NULL DEFAULT 'software_primary',
    page_start INTEGER,
    page_end INTEGER
);
CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(
    title, chapter_title, section_title, concept_ids, passage_text,
    content='passages', content_rowid='chunk_id'
);
"""

_SUPPORTED_DOC_EXTS = {".md", ".txt", ".pdf", ".epub", ".html", ".htm"}


def _validate_license(license_id: str) -> str:
    clean = (license_id or "").strip()
    if not clean or clean.lower() in {"unknown", "none", "invalid", "unverified", "missing"}:
        raise ValueError(f"Invalid or missing license metadata: {license_id!r}")
    return clean


class UserLibraryManager:
    """Manages user-authored/authorized books, multi-category tagging, and incremental directory ingestion."""

    def __init__(self, settings: Optional[AEKBSettings] = None, *, home_dir: Optional[Path] = None) -> None:
        self.settings = settings or AEKBSettings()
        self.home_dir = resolve_runtime_home(home_dir or self.settings.runtime_home)
        self.library_db_path = self.home_dir / "state" / "user_library.db"
        self.search_db_path = self.home_dir / "indexes" / "user_library" / "library_search_user.db"
        self.parser = MultiFormatDocumentParser(self.settings)
        self.audit = RuntimeAuditLogger(self.home_dir)
        self._init_dbs()

    @contextmanager
    def _connect_lib(self) -> Iterator[sqlite3.Connection]:
        self.library_db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.library_db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _connect_search(self) -> Iterator[sqlite3.Connection]:
        self.search_db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.search_db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_dbs(self) -> None:
        with self._connect_lib() as conn:
            conn.executescript(_LIB_SCHEMA)
            conn.commit()
        with self._connect_search() as sconn:
            sconn.executescript(_PASSAGES_DDL)
            sconn.commit()

    def add_category(self, name: str) -> dict[str, Any]:
        clean = name.strip()
        if not clean:
            raise ValueError("Category name cannot be empty")
        now = utc_now_iso()
        with self._connect_lib() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO categories(category_name, created_at) VALUES (?, ?)",
                (clean, now),
            )
            conn.commit()
        return {"category": clean, "created": True}

    def list_categories(self) -> list[dict[str, Any]]:
        with self._connect_lib() as conn:
            rows = conn.execute(
                """
                SELECT c.category_name, c.created_at, COUNT(bc.book_id) AS book_count
                FROM categories c
                LEFT JOIN book_categories bc ON bc.category_name = c.category_name
                GROUP BY c.category_name
                ORDER BY c.category_name ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def _get_book_categories(self, conn: sqlite3.Connection, book_id: str) -> list[str]:
        rows = conn.execute(
            "SELECT category_name FROM book_categories WHERE book_id = ? ORDER BY category_name ASC",
            (book_id,),
        ).fetchall()
        return [str(r[0]) for r in rows]

    def add_book(
        self,
        source: str | Path,
        *,
        categories: list[str],
        title: Optional[str] = None,
        license_id: str = "LOCAL-USER-AUTHORIZED",
        trust_level: str = "project_private",
        consent_granted: bool = False,
        expected_sha256: str = "",
        size_bytes: int = 0,
        allow_local_http: bool = False,
    ) -> dict[str, Any]:
        clean_lic = _validate_license(license_id)
        clean_cats = [c.strip() for c in categories if c and c.strip()] or ["general"]
        src_str = str(source)

        # Remote download requires explicit consent
        if re.match(r"^https?://", src_str, re.IGNORECASE):
            if not consent_granted:
                return {
                    "status": "consent_required",
                    "consent_required": True,
                    "source_url": src_str,
                    "license_id": clean_lic,
                    "size_bytes": size_bytes,
                    "redownloaded": False,
                }
            dl = ResumableArtifactDownloader(self.home_dir)
            fname = Path(src_str.split("?")[0]).name or "remote_book.md"
            spec = OptionalArtifactSpec(
                component_id=f"book_{hashlib.sha256(src_str.encode()).hexdigest()[:8]}",
                source_url=src_str,
                dest_rel_path=f"books/{fname}",
                sha256=expected_sha256,
                size_bytes=size_bytes,
                license_id=clean_lic,
                trust_level=trust_level,
                allow_local_http=allow_local_http,
            )
            rec = dl.download_and_verify(spec, consent_granted=True)
            local_path = Path(rec.dest_path)
            source_url = src_str
        else:
            local_path = Path(src_str).expanduser().resolve()
            if not local_path.is_file() or local_path.stat().st_size == 0:
                raise FileNotFoundError(f"Book file not found or empty: {local_path}")
            source_url = ""

        content_sha = compute_sha256(local_path)
        book_title = (title or local_path.stem).strip()

        with self._connect_lib() as conn:
            for cat in clean_cats:
                conn.execute(
                    "INSERT OR IGNORE INTO categories(category_name, created_at) VALUES (?, ?)",
                    (cat, utc_now_iso()),
                )

            existing = conn.execute(
                "SELECT * FROM books WHERE content_sha256 = ?", (content_sha,)
            ).fetchone()
            if existing is not None:
                bid = str(existing["book_id"])
                for cat in clean_cats:
                    conn.execute(
                        "INSERT OR IGNORE INTO book_categories(book_id, category_name) VALUES (?, ?)",
                        (bid, cat),
                    )
                conn.commit()
                cats_now = self._get_book_categories(conn, bid)
                self.audit.record(
                    "book_deduplicated",
                    target=bid,
                    sha256=content_sha,
                    details={"title": existing["title"], "categories": cats_now},
                )
                return {
                    "status": "ready",
                    "book_id": bid,
                    "title": existing["title"],
                    "content_sha256": content_sha,
                    "deduplicated": True,
                    "reindexed": False,
                    "chunk_count": int(existing["chunk_count"]),
                    "categories": cats_now,
                }

        # New content: parse and index into user search DB
        book_id = f"BOOK-{content_sha[:12].upper()}"
        chunks = self.parser.parse_document(
            local_path,
            {
                "source_id": book_id,
                "title": book_title,
                "domain": clean_cats[0],
                "license_id": clean_lic,
            },
        )
        if not chunks:
            raise ValueError(f"No extractable text chunks produced from {local_path}")

        with self._connect_search() as sconn:
            sconn.execute("DELETE FROM passages WHERE source_id = ?", (book_id,))
            max_cid = int(sconn.execute("SELECT COALESCE(MAX(chunk_id), 0) FROM passages").fetchone()[0])
            for idx, ch in enumerate(chunks, start=1):
                sconn.execute(
                    """
                    INSERT INTO passages(
                        chunk_id, file_path, source_id, source_type, domain, title,
                        chapter_title, section_title, authors, official_url, license,
                        edition, concept_ids, prerequisites, word_count, passage_text,
                        scope_class, page_start, page_end
                    ) VALUES (?, ?, ?, 'book', ?, ?, ?, ?, '', ?, ?, '1.0', '', '', ?, ?, 'software_primary', ?, ?)
                    """,
                    (
                        max_cid + idx,
                        str(local_path),
                        book_id,
                        clean_cats[0],
                        book_title,
                        str(ch.get("chapter_title") or "Section"),
                        str(ch.get("section_title") or "Section"),
                        source_url or str(local_path),
                        clean_lic,
                        int(ch.get("word_count") or len(str(ch["passage_text"]).split())),
                        str(ch["passage_text"]),
                        ch.get("page_start"),
                        ch.get("page_end"),
                    ),
                )
            sconn.execute("INSERT INTO passages_fts(passages_fts) VALUES('rebuild')")
            sconn.commit()

        with self._connect_lib() as conn:
            conn.execute(
                """
                INSERT INTO books(book_id, title, file_path, content_sha256, license_id, trust_level, source_url, chunk_count, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    book_id,
                    book_title,
                    str(local_path),
                    content_sha,
                    clean_lic,
                    trust_level,
                    source_url,
                    len(chunks),
                    utc_now_iso(),
                ),
            )
            for cat in clean_cats:
                conn.execute(
                    "INSERT OR IGNORE INTO book_categories(book_id, category_name) VALUES (?, ?)",
                    (book_id, cat),
                )
            conn.commit()
            cats_now = self._get_book_categories(conn, book_id)

        self.audit.record(
            "book_add",
            target=book_id,
            sha256=content_sha,
            details={"title": book_title, "categories": cats_now, "chunks": len(chunks)},
        )
        return {
            "status": "ready",
            "book_id": book_id,
            "title": book_title,
            "content_sha256": content_sha,
            "deduplicated": False,
            "reindexed": True,
            "chunk_count": len(chunks),
            "categories": cats_now,
        }

    def _resolve_book_row(self, conn: sqlite3.Connection, identifier: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM books WHERE book_id = ?", (identifier,)).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM books WHERE LOWER(title) = LOWER(?)", (identifier.strip(),)
            ).fetchone()
        if row is None:
            raise KeyError(f"Book not found: {identifier!r}")
        return row

    def remove_book(self, identifier: str) -> dict[str, Any]:
        with self._connect_lib() as conn:
            row = self._resolve_book_row(conn, identifier)
            bid = str(row["book_id"])
            title = str(row["title"])
            sha = str(row["content_sha256"])
            conn.execute("DELETE FROM book_categories WHERE book_id = ?", (bid,))
            conn.execute("DELETE FROM books WHERE book_id = ?", (bid,))
            conn.commit()

        with self._connect_search() as sconn:
            sconn.execute("DELETE FROM passages WHERE source_id = ?", (bid,))
            sconn.execute("INSERT INTO passages_fts(passages_fts) VALUES('rebuild')")
            sconn.commit()

        self.audit.record("book_remove", target=bid, sha256=sha, details={"title": title})
        return {"removed": True, "book_id": bid, "title": title}

    def list_books(self, category: Optional[str] = None) -> list[dict[str, Any]]:
        with self._connect_lib() as conn:
            if category:
                rows = conn.execute(
                    """
                    SELECT b.* FROM books b
                    JOIN book_categories bc ON bc.book_id = b.book_id
                    WHERE bc.category_name = ?
                    ORDER BY b.title ASC
                    """,
                    (category,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM books ORDER BY title ASC").fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["categories"] = self._get_book_categories(conn, d["book_id"])
                out.append(d)
            return out

    def move_book_category(
        self,
        book_identifier: str,
        target_category: str,
        *,
        keep_existing: bool = False,
    ) -> dict[str, Any]:
        clean_target = target_category.strip()
        if not clean_target:
            raise ValueError("Target category cannot be empty")
        with self._connect_lib() as conn:
            row = self._resolve_book_row(conn, book_identifier)
            bid = str(row["book_id"])
            conn.execute(
                "INSERT OR IGNORE INTO categories(category_name, created_at) VALUES (?, ?)",
                (clean_target, utc_now_iso()),
            )
            if not keep_existing:
                conn.execute("DELETE FROM book_categories WHERE book_id = ?", (bid,))
            conn.execute(
                "INSERT OR IGNORE INTO book_categories(book_id, category_name) VALUES (?, ?)",
                (bid, clean_target),
            )
            conn.commit()
            cats = self._get_book_categories(conn, bid)

        self.audit.record(
            "book_category_move",
            target=bid,
            details={"target_category": clean_target, "categories": cats, "redownloaded": False},
        )
        return {
            "book_id": bid,
            "title": row["title"],
            "categories": cats,
            "redownloaded": False,
            "reindexed": False,
        }

    def ingest_directory(
        self,
        directory: Path,
        *,
        category: str,
        license_id: str = "LOCAL-USER-AUTHORIZED",
        job_id: str = "dir-ingest",
        interrupt_after_n: Optional[int] = None,
    ) -> dict[str, Any]:
        clean_lic = _validate_license(license_id)
        root = Path(directory).resolve()
        if not root.exists() or not root.is_dir():
            raise FileNotFoundError(f"Ingestion directory not found: {root}")
        self.add_category(category)

        files = sorted(
            p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in _SUPPORTED_DOC_EXTS
        )
        indexed_files: list[str] = []
        skipped_unchanged: list[str] = []
        interrupted = False

        processed_this_run = 0
        for fp in files:
            sha = compute_sha256(fp)
            fp_key = str(fp)
            with self._connect_lib() as conn:
                cp = conn.execute(
                    "SELECT * FROM ingest_checkpoints WHERE job_id = ? AND file_path = ?",
                    (job_id, fp_key),
                ).fetchone()
                prev_book = conn.execute(
                    "SELECT book_id, content_sha256 FROM books WHERE file_path = ?", (fp_key,)
                ).fetchone()
                if (
                    cp is not None
                    and cp["status"] == "indexed"
                    and cp["content_sha256"] == sha
                    and prev_book is not None
                ):
                    skipped_unchanged.append(fp.name)
                    continue
                # If file was modified in place, remove stale version before reindexing
                if prev_book is not None and prev_book["content_sha256"] != sha:
                    old_bid = str(prev_book["book_id"])
                    conn.execute("DELETE FROM book_categories WHERE book_id = ?", (old_bid,))
                    conn.execute("DELETE FROM books WHERE book_id = ?", (old_bid,))
                    conn.commit()
                    with self._connect_search() as sconn:
                        sconn.execute("DELETE FROM passages WHERE source_id = ?", (old_bid,))
                        sconn.execute("INSERT INTO passages_fts(passages_fts) VALUES('rebuild')")
                        sconn.commit()

            if interrupt_after_n is not None and processed_this_run >= interrupt_after_n:
                interrupted = True
                break

            res = self.add_book(fp, categories=[category], license_id=clean_lic)
            with self._connect_lib() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO ingest_checkpoints(job_id, file_path, content_sha256, status, updated_at)
                    VALUES (?, ?, ?, 'indexed', ?)
                    """,
                    (job_id, fp_key, sha, utc_now_iso()),
                )
                conn.commit()
            indexed_files.append(fp.name)
            processed_this_run += 1

        return {
            "directory": str(root),
            "category": category,
            "job_id": job_id,
            "total_files": len(files),
            "indexed_count": len(indexed_files),
            "indexed_files": indexed_files,
            "skipped_unchanged_count": len(skipped_unchanged),
            "skipped_unchanged": skipped_unchanged,
            "interrupted": interrupted,
        }


__all__ = ["UserLibraryManager"]
