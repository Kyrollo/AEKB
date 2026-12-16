"""Create a 100% synthetic local demo dataset for AEKB quickstart verification."""

from __future__ import annotations

import sqlite3
from pathlib import Path

DEMO_PASSAGES = [
    (
        "demo-outbox.md",
        "DEMO-DIST-001",
        "synthetic_note",
        "Distributed Systems",
        "Transactional Outbox Pattern",
        "Chapter 1",
        "Idempotent Relay",
        "AEKB Synthetic Demo",
        "https://example.invalid/demo/outbox",
        "CC0-1.0",
        "1.0",
        "outbox,idempotency",
        "",
        26,
        "The Transactional Outbox pattern persists domain state and outbox events in the same database transaction, and consumers enforce idempotency using an Idempotency-Key.",
        "software_primary",
    ),
    (
        "demo-mvcc.md",
        "DEMO-DB-001",
        "synthetic_note",
        "Database Engineering",
        "PostgreSQL MVCC Notes",
        "Chapter 2",
        "Snapshot Isolation",
        "AEKB Synthetic Demo",
        "https://example.invalid/demo/mvcc",
        "CC0-1.0",
        "1.0",
        "mvcc,postgres,isolation",
        "",
        22,
        "PostgreSQL MVCC snapshot isolation lets readers see a consistent point-in-time snapshot without blocking concurrent writers, while serializable isolation prevents write skew.",
        "software_primary",
    ),
    (
        "demo-circuit.md",
        "DEMO-SRE-001",
        "synthetic_note",
        "SRE and Observability",
        "Circuit Breaker Guide",
        "Chapter 3",
        "Failure Isolation",
        "AEKB Synthetic Demo",
        "https://example.invalid/demo/circuit-breaker",
        "CC0-1.0",
        "1.0",
        "circuit_breaker,resilience",
        "",
        20,
        "A circuit breaker trips open after repeated downstream timeouts to fail fast, protect thread pools, and probe recovery in half-open state.",
        "software_primary",
    ),
]


def seed_demo_workspace(root_dir: Path) -> Path:
    """Create a minimal synthetic SQLite FTS5 search DB and platform DB under root_dir."""
    search_dir = root_dir / "data" / "databases" / "search"
    platform_dir = root_dir / "data" / "databases" / "platform"
    runtime_dir = root_dir / "data" / "runtime"
    search_dir.mkdir(parents=True, exist_ok=True)
    platform_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    search_db = search_dir / "library_search.db"
    if search_db.exists():
        search_db.unlink()

    conn = sqlite3.connect(str(search_db))
    try:
        conn.executescript(
            """
            CREATE TABLE passages (
                chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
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
                concept_ids TEXT NOT NULL DEFAULT '',
                prerequisites TEXT NOT NULL DEFAULT '',
                word_count INTEGER NOT NULL,
                passage_text TEXT NOT NULL,
                scope_class TEXT NOT NULL DEFAULT 'software_primary'
            );
            CREATE VIRTUAL TABLE passages_fts USING fts5(
                title, chapter_title, section_title, concept_ids, passage_text,
                content='passages', content_rowid='chunk_id', tokenize='porter unicode61'
            );
            CREATE TRIGGER passages_ai AFTER INSERT ON passages BEGIN
                INSERT INTO passages_fts(rowid, title, chapter_title, section_title, concept_ids, passage_text)
                VALUES (new.chunk_id, new.title, new.chapter_title, new.section_title, new.concept_ids, new.passage_text);
            END;
            """
        )
        conn.executemany(
            """
            INSERT INTO passages (
                file_path, source_id, source_type, domain, title, chapter_title, section_title,
                authors, official_url, license, edition, concept_ids, prerequisites,
                word_count, passage_text, scope_class
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            DEMO_PASSAGES,
        )
        conn.commit()
    finally:
        conn.close()

    return search_db


if __name__ == "__main__":
    target = Path("./data/demo").resolve()
    db_path = seed_demo_workspace(target)
    print(f"Seeded synthetic demo search DB at: {db_path}")
