"""Real external-service backends: PostgreSQL, DuckDB, Redis (plus SQLite -> backend migration)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Optional

from aekb.observability.telemetry import redact_sensitive
from aekb.runtime.contracts import ProviderDescriptor

_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}", re.IGNORECASE)

PASSAGE_COLUMNS: tuple[str, ...] = (
    "chunk_id", "file_path", "source_id", "source_type", "domain", "title", "chapter_title",
    "section_title", "authors", "official_url", "license", "edition", "concept_ids",
    "prerequisites", "word_count", "passage_text", "scope_class", "page_start", "page_end",
)

_PG_DDL = """
CREATE TABLE IF NOT EXISTS passages (
    chunk_id BIGINT PRIMARY KEY,
    file_path TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT '',
    domain TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    chapter_title TEXT NOT NULL DEFAULT '',
    section_title TEXT NOT NULL DEFAULT '',
    authors TEXT NOT NULL DEFAULT '',
    official_url TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT 'unknown',
    edition TEXT NOT NULL DEFAULT '',
    concept_ids TEXT NOT NULL DEFAULT '',
    prerequisites TEXT NOT NULL DEFAULT '',
    word_count INTEGER NOT NULL DEFAULT 0,
    passage_text TEXT NOT NULL,
    scope_class TEXT NOT NULL DEFAULT 'software_primary',
    page_start INTEGER,
    page_end INTEGER,
    tsv tsvector GENERATED ALWAYS AS (
        to_tsvector('english', coalesce(title,'') || ' ' || coalesce(chapter_title,'') || ' ' ||
                    coalesce(section_title,'') || ' ' || coalesce(passage_text,''))
    ) STORED
);
CREATE INDEX IF NOT EXISTS idx_passages_tsv ON passages USING GIN (tsv);
CREATE INDEX IF NOT EXISTS idx_passages_source ON passages (source_id, chunk_id);
"""

_DUCK_DDL = """
CREATE TABLE IF NOT EXISTS passages (
    chunk_id BIGINT PRIMARY KEY, file_path VARCHAR, source_id VARCHAR, source_type VARCHAR,
    domain VARCHAR, title VARCHAR, chapter_title VARCHAR, section_title VARCHAR, authors VARCHAR,
    official_url VARCHAR, license VARCHAR, edition VARCHAR, concept_ids VARCHAR,
    prerequisites VARCHAR, word_count INTEGER, passage_text VARCHAR, scope_class VARCHAR,
    page_start INTEGER, page_end INTEGER
);
"""


def _tokens(query: str, limit: int = 8) -> list[str]:
    seen: list[str] = []
    for t in _TOKEN_RE.findall((query or "").lower()):
        if t not in seen:
            seen.append(t)
    return seen[:limit]


def _item_from_row(row: dict[str, Any], *, rank: int, index_version: str, method: str) -> dict[str, Any]:
    from aekb.runtime.providers import _row_to_evidence_item

    return _row_to_evidence_item(
        row, rank=rank, index_version=index_version, index_id=index_version.lower(),
        retrieval_method=method, confidence=1.0,
    ).model_dump()


class PostgresStorageProvider:
    """PostgreSQL storage with tsvector/GIN ranking, statement timeout and graceful degradation.

    `connection_factory` may return any DBAPI connection (used to inject SQLite stand-ins in unit tests).
    """

    def __init__(
        self,
        dsn: Optional[str] = None,
        *,
        connection_factory: Optional[Callable[[], Any]] = None,
        connect_timeout: int = 3,
        statement_timeout_ms: int = 5000,
    ) -> None:
        self.dsn = (os.environ.get("AEKB_POSTGRES_DSN", "") if dsn is None else dsn).strip()
        self._connection_factory = connection_factory
        self.connect_timeout = connect_timeout
        self.statement_timeout_ms = statement_timeout_ms
        self._last_error: Optional[str] = None
        self._server_version: Optional[int] = None

    # -- connection helpers -------------------------------------------------
    def _driver(self) -> Optional[str]:
        for mod in ("psycopg", "psycopg2"):
            if importlib.util.find_spec(mod) is not None:
                return mod
        return None

    def _connect(self) -> Any:
        if self._connection_factory is not None:
            return self._connection_factory()
        if not self.dsn:
            raise RuntimeError("missing_postgres_dsn")
        if not re.match(r"^(postgres(ql)?://|host=|dbname=)", self.dsn):
            raise RuntimeError("unsupported_dsn_scheme: only PostgreSQL DSNs are supported")
        drv = self._driver()
        opts = f"-c statement_timeout={int(self.statement_timeout_ms)}"
        if drv == "psycopg":
            import psycopg  # type: ignore

            return psycopg.connect(self.dsn, connect_timeout=self.connect_timeout, options=opts)
        if drv == "psycopg2":
            import psycopg2  # type: ignore

            return psycopg2.connect(self.dsn, connect_timeout=self.connect_timeout, options=opts)
        raise RuntimeError("missing_postgres_driver")

    def _is_sqlite_standin(self, conn: Any) -> bool:
        return "sqlite" in type(conn).__module__.lower()

    @staticmethod
    def _ph(conn: Any) -> str:
        return "?" if "sqlite" in type(conn).__module__.lower() else "%s"

    @staticmethod
    def _rows(cur: Any) -> list[dict[str, Any]]:
        cols = [d[0] for d in (cur.description or [])]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def _classify(self, exc: Exception) -> str:
        msg = redact_sensitive(str(exc))
        low = msg.lower()
        if "password authentication failed" in low or "authentication" in low:
            return f"authentication_failed: {msg.splitlines()[0]}"
        if "does not exist" in low and "database" in low:
            return f"database_missing: {msg.splitlines()[0]}"
        if "timeout" in low or "timed out" in low:
            return f"timeout: {msg.splitlines()[0]}"
        if "refused" in low or "could not connect" in low or "connection failed" in low:
            return f"connection_refused: {msg.splitlines()[0]}"
        return msg.splitlines()[0] if msg else type(exc).__name__

    # -- lifecycle ----------------------------------------------------------
    def ensure_schema(self) -> None:
        conn = self._connect()
        try:
            if self._is_sqlite_standin(conn):
                return
            cur = conn.cursor()
            cur.execute(_PG_DDL)
            conn.commit()
        finally:
            conn.close()

    def bulk_load(self, rows: list[tuple[Any, ...]]) -> int:
        if not rows:
            return 0
        conn = self._connect()
        try:
            ph = self._ph(conn)
            cols = ", ".join(PASSAGE_COLUMNS)
            marks = ", ".join(ph for _ in PASSAGE_COLUMNS)
            sql = f"INSERT INTO passages ({cols}) VALUES ({marks}) ON CONFLICT (chunk_id) DO NOTHING"
            cur = conn.cursor()
            cur.executemany(sql, rows)
            conn.commit()
            return len(rows)
        finally:
            conn.close()

    def is_available(self) -> bool:
        if self._connection_factory is None:
            if not self.dsn:
                self._last_error = "AEKB_POSTGRES_DSN not configured"
                return False
            if self._driver() is None:
                self._last_error = "PostgreSQL driver (psycopg/psycopg2) not installed"
                return False
        try:
            conn = self._connect()
        except Exception as exc:
            self._last_error = self._classify(exc)
            return False
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            try:
                cur.execute("SELECT 1 FROM passages LIMIT 1")
                if cur.fetchone() is None:
                    self._last_error = "passages table is empty (run `aekb storage migrate --to postgres`)"
                    return False
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                self._last_error = "passages table missing (run `aekb storage migrate --to postgres`)"
                return False
            self._last_error = None
            return True
        except Exception as exc:
            self._last_error = self._classify(exc)
            return False
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def server_version(self) -> Optional[int]:
        try:
            conn = self._connect()
        except Exception:
            return None
        try:
            if self._is_sqlite_standin(conn):
                return None
            cur = conn.cursor()
            cur.execute("SHOW server_version_num")
            self._server_version = int(cur.fetchone()[0])
            return self._server_version
        except Exception:
            return None
        finally:
            conn.close()

    def _has_tsvector(self, conn: Any) -> bool:
        if self._is_sqlite_standin(conn):
            return False
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_name='passages' AND column_name='tsv'"
            )
            return cur.fetchone() is not None
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            return False

    def descriptor(self) -> ProviderDescriptor:
        avail = self.is_available()
        caps = ["query_passages", "get_passage", "get_source", "sql_filter"]
        if avail and self._connection_factory is None:
            caps.append("fulltext_rank")
        return ProviderDescriptor(
            name="postgres",
            kind="storage",
            version=str(self._server_version or "1.0.0"),
            capabilities=caps,
            resource_requirements={"requires_dsn": True, "optional_drivers": ["psycopg", "psycopg2"]},
            limitations=["Requires reachable PostgreSQL with migrated passages table"],
            available=avail,
            degraded=False,
            unavailable_reason=None if avail else (self._last_error or "PostgreSQL unavailable"),
        )

    # -- queries ------------------------------------------------------------
    def query_passages(
        self,
        query: str,
        *,
        top_k: int = 8,
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        use_fts5: bool = True,
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            ph = self._ph(conn)
            cur = conn.cursor()
            toks = _tokens(query)
            where = ["p.scope_class != 'ambiguous_requires_review'"]
            params: list[Any] = []
            if domain:
                where.append(f"LOWER(p.domain) LIKE {ph}")
                params.append(f"%{domain.strip().lower()}%")
            if source_type:
                where.append(f"LOWER(p.source_type) = {ph}")
                params.append(source_type.strip().lower())

            if use_fts5 and toks and self._has_tsvector(conn):
                tsq = " | ".join(toks)
                cols = ", ".join(f"p.{c}" for c in PASSAGE_COLUMNS)
                sql = (
                    f"SELECT {cols}, ts_rank_cd(p.tsv, q) AS _rank FROM passages p, to_tsquery('english', %s) q "
                    f"WHERE p.tsv @@ q AND {' AND '.join(where)} ORDER BY _rank DESC LIMIT %s"
                )
                cur.execute(sql, [tsq, *params, max(1, int(top_k))])
                rows = self._rows(cur)
                for r in rows:
                    rk = float(r.pop("_rank") or 0.0)
                    r["_score"] = rk
                    r["_bm25_score"] = rk
                    r["_confidence"] = round(min(0.95, 0.35 + rk / (rk + 0.5) * 0.6), 4)
                    r["_used_fts5"] = True
                    r["_engine"] = "postgres_fts"
                return rows

            clauses = list(where)
            if toks:
                clauses.append("(" + " OR ".join(f"LOWER(p.passage_text) LIKE {ph}" for _ in toks[:6]) + ")")
                params.extend(f"%{t}%" for t in toks[:6])
            sql = f"SELECT p.* FROM passages p WHERE {' AND '.join(clauses)} LIMIT {max(1, int(top_k)) * 3}"
            cur.execute(sql, tuple(params))
            rows = self._rows(cur)
            for r in rows:
                r.pop("tsv", None)
                hay = f"{r.get('title', '')} {r.get('passage_text', '')}".lower()
                ov = (sum(1 for t in toks if t in hay) / len(toks)) if toks else 0.5
                r["_score"] = ov
                r["_confidence"] = round(min(0.8, 0.25 + ov * 0.55), 4)
                r["_used_fts5"] = False
                r["_engine"] = "postgres_like"
            rows.sort(key=lambda x: x["_score"], reverse=True)
            return rows[: max(1, int(top_k))]
        finally:
            conn.close()

    def get_passage(self, passage_id: str, context_window: int = 1) -> dict[str, Any]:
        if "::chunk_" not in passage_id:
            raise KeyError(f"Invalid passage_id: {passage_id}")
        sid, cid_s = passage_id.rsplit("::chunk_", 1)
        cid = int(cid_s)
        conn = self._connect()
        try:
            ph = self._ph(conn)
            cols = ", ".join(PASSAGE_COLUMNS)
            cur = conn.cursor()
            cur.execute(
                f"SELECT {cols} FROM passages WHERE source_id = {ph} AND chunk_id BETWEEN {ph} AND {ph} ORDER BY chunk_id",
                (sid, cid - max(0, context_window), cid + max(0, context_window)),
            )
            rows = self._rows(cur)
            target = next((r for r in rows if int(r["chunk_id"]) == cid), None)
            if target is None:
                raise KeyError(f"Unknown passage_id: {passage_id}")
            return {
                "passage": _item_from_row(target, rank=1, index_version="POSTGRES", method="postgres_sql"),
                "context_before": [r for r in rows if int(r["chunk_id"]) < cid],
                "context_after": [r for r in rows if int(r["chunk_id"]) > cid],
            }
        finally:
            conn.close()

    def get_source(self, source_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            ph = self._ph(conn)
            cur = conn.cursor()
            cur.execute(
                f"SELECT source_id, MIN(title) AS title, MIN(authors) AS author, MIN(domain) AS domain, "
                f"MIN(license) AS license_id, COUNT(*) AS passage_count FROM passages WHERE source_id = {ph} "
                f"GROUP BY source_id",
                (source_id,),
            )
            rows = self._rows(cur)
            if not rows:
                raise KeyError(f"Unknown source_id: {source_id}")
            return rows[0]
        finally:
            conn.close()

    def health(self) -> dict[str, Any]:
        avail = self.is_available()
        return {
            "provider": "postgres",
            "available": avail,
            "error": self._last_error,
            "server_version_num": self.server_version() if avail and self._connection_factory is None else None,
        }


class DuckDBStorageProvider:
    """Embedded DuckDB analytical storage (columnar) with real passages table."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else None
        self._last_error: Optional[str] = None

    def _connect(self, read_only: bool = True) -> Any:
        import duckdb  # type: ignore

        return duckdb.connect(str(self.db_path), read_only=read_only)

    def ensure_schema(self) -> None:
        if importlib.util.find_spec("duckdb") is None or self.db_path is None:
            raise RuntimeError("duckdb unavailable")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect(read_only=False)
        try:
            conn.execute(_DUCK_DDL)
        finally:
            conn.close()

    def bulk_load(self, rows: list[tuple[Any, ...]]) -> int:
        if not rows:
            return 0
        conn = self._connect(read_only=False)
        try:
            n = len(PASSAGE_COLUMNS)
            row_marks = "(" + ", ".join("?" for _ in range(n)) + ")"
            step = 200
            conn.execute("BEGIN")
            for i in range(0, len(rows), step):
                chunk = rows[i : i + step]
                flat = [v for r in chunk for v in r]
                conn.execute(
                    f"INSERT OR IGNORE INTO passages ({', '.join(PASSAGE_COLUMNS)}) VALUES "
                    + ", ".join(row_marks for _ in chunk),
                    flat,
                )
            conn.execute("COMMIT")
            return len(rows)
        finally:
            conn.close()

    def is_available(self) -> bool:
        if importlib.util.find_spec("duckdb") is None:
            self._last_error = "duckdb package not installed"
            return False
        if self.db_path is None or not self.db_path.exists():
            self._last_error = "DuckDB database file not configured or missing"
            return False
        try:
            conn = self._connect()
            try:
                n = conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
            finally:
                conn.close()
            if int(n) == 0:
                self._last_error = "DuckDB passages table is empty"
                return False
            self._last_error = None
            return True
        except Exception as exc:
            self._last_error = f"duckdb error: {redact_sensitive(str(exc)).splitlines()[0]}"
            return False

    def descriptor(self) -> ProviderDescriptor:
        avail = self.is_available()
        return ProviderDescriptor(
            name="duckdb", kind="storage", version="1.0.0",
            capabilities=["query_passages", "get_passage", "get_source", "columnar_scan"],
            resource_requirements={"optional_package": "duckdb"},
            limitations=["Token-overlap scoring (no BM25)"],
            available=avail, degraded=False,
            unavailable_reason=None if avail else self._last_error,
        )

    def _rows(self, conn: Any, sql: str, params: list[Any]) -> list[dict[str, Any]]:
        cur = conn.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def query_passages(
        self, query: str, *, top_k: int = 8, domain: Optional[str] = None,
        source_type: Optional[str] = None, use_fts5: bool = True,
    ) -> list[dict[str, Any]]:
        toks = _tokens(query)
        where = ["scope_class != 'ambiguous_requires_review'"]
        params: list[Any] = []
        if domain:
            where.append("lower(domain) LIKE ?")
            params.append(f"%{domain.strip().lower()}%")
        if source_type:
            where.append("lower(source_type) = ?")
            params.append(source_type.strip().lower())
        score_sql = "0"
        score_params: list[Any] = []
        if toks:
            score_sql = " + ".join(
                "(CASE WHEN lower(passage_text || ' ' || title) LIKE ? THEN 1 ELSE 0 END)" for _ in toks
            )
            score_params = [f"%{t}%" for t in toks]
        sql = (
            f"SELECT *, ({score_sql}) AS _hits FROM passages WHERE {' AND '.join(where)} "
            f"AND ({score_sql}) > 0 ORDER BY _hits DESC LIMIT ?"
        )
        conn = self._connect()
        try:
            rows = self._rows(conn, sql, [*score_params, *params, *score_params, max(1, int(top_k))])
        finally:
            conn.close()
        for r in rows:
            h = float(r.pop("_hits"))
            ov = h / max(1, len(toks))
            r["_score"] = ov
            r["_confidence"] = round(min(0.8, 0.25 + ov * 0.55), 4)
            r["_used_fts5"] = False
            r["_engine"] = "duckdb_scan"
        return rows

    def get_passage(self, passage_id: str, context_window: int = 1) -> dict[str, Any]:
        if "::chunk_" not in passage_id:
            raise KeyError(f"Invalid passage_id: {passage_id}")
        sid, cid_s = passage_id.rsplit("::chunk_", 1)
        cid = int(cid_s)
        conn = self._connect()
        try:
            rows = self._rows(
                conn,
                "SELECT * FROM passages WHERE source_id = ? AND chunk_id BETWEEN ? AND ? ORDER BY chunk_id",
                [sid, cid - max(0, context_window), cid + max(0, context_window)],
            )
        finally:
            conn.close()
        target = next((r for r in rows if int(r["chunk_id"]) == cid), None)
        if target is None:
            raise KeyError(f"Unknown passage_id: {passage_id}")
        return {
            "passage": _item_from_row(target, rank=1, index_version="DUCKDB", method="duckdb_sql"),
            "context_before": [r for r in rows if int(r["chunk_id"]) < cid],
            "context_after": [r for r in rows if int(r["chunk_id"]) > cid],
        }

    def get_source(self, source_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            rows = self._rows(
                conn,
                "SELECT source_id, min(title) AS title, min(authors) AS author, min(domain) AS domain, "
                "min(license) AS license_id, count(*) AS passage_count FROM passages WHERE source_id = ? GROUP BY source_id",
                [source_id],
            )
        finally:
            conn.close()
        if not rows:
            raise KeyError(f"Unknown source_id: {source_id}")
        return rows[0]

    def health(self) -> dict[str, Any]:
        return {"provider": "duckdb", "available": self.is_available(), "error": self._last_error}


class RedisCacheProvider:
    """Redis-backed CacheProvider. Never raises: any Redis failure degrades to a cache miss."""

    def __init__(
        self,
        url: Optional[str] = None,
        *,
        prefix: str = "aekb:",
        client: Optional[Any] = None,
        socket_timeout: float = 0.5,
    ) -> None:
        self.url = (os.environ.get("AEKB_REDIS_URL", "") if url is None else url).strip()
        self.prefix = prefix
        self._client = client
        self.socket_timeout = socket_timeout
        self._hits = 0
        self._misses = 0
        self._errors = 0
        self._last_error: Optional[str] = None

    def _cli(self) -> Any:
        if self._client is None:
            if importlib.util.find_spec("redis") is None:
                raise RuntimeError("redis package not installed")
            if not self.url:
                raise RuntimeError("AEKB_REDIS_URL not configured")
            import redis  # type: ignore

            self._client = redis.Redis.from_url(
                self.url, socket_timeout=self.socket_timeout, socket_connect_timeout=self.socket_timeout
            )
        return self._client

    def is_available(self) -> bool:
        try:
            ok = bool(self._cli().ping())
            self._last_error = None
            return ok
        except Exception as exc:
            self._last_error = redact_sensitive(str(exc)).splitlines()[0]
            return False

    def descriptor(self) -> ProviderDescriptor:
        avail = self.is_available()
        return ProviderDescriptor(
            name="redis_cache", kind="cache", version="1.0.0",
            capabilities=["shared_cache", "ttl", "stats"],
            resource_requirements={"network_required": True},
            limitations=["Failures degrade to cache miss"],
            available=avail, degraded=False,
            unavailable_reason=None if avail else self._last_error,
        )

    def get(self, key: str) -> Optional[Any]:
        try:
            raw = self._cli().get(self.prefix + key)
        except Exception as exc:
            self._errors += 1
            self._last_error = redact_sensitive(str(exc)).splitlines()[0]
            self._misses += 1
            return None
        if raw is None:
            self._misses += 1
            return None
        try:
            self._hits += 1
            return json.loads(raw)
        except Exception:
            self._hits -= 1
            self._misses += 1
            return None

    def set(self, key: str, value: Any, ttl_seconds: int = 300) -> None:
        try:
            self._cli().set(self.prefix + key, json.dumps(value, default=str), ex=max(1, int(ttl_seconds)))
        except Exception as exc:
            self._errors += 1
            self._last_error = redact_sensitive(str(exc)).splitlines()[0]

    def invalidate(self, prefix: str = "") -> int:
        try:
            cli = self._cli()
            n = 0
            for k in cli.scan_iter(match=f"{self.prefix}{prefix}*", count=500):
                cli.delete(k)
                n += 1
            return n
        except Exception as exc:
            self._errors += 1
            self._last_error = redact_sensitive(str(exc)).splitlines()[0]
            return 0

    def stats(self) -> dict[str, int]:
        return {"hits": self._hits, "misses": self._misses, "errors": self._errors, "entries": -1}


def iter_sqlite_passages(sqlite_path: Path, *, limit: Optional[int] = None, batch: int = 2000):
    """Yield batches of passage tuples from a SQLite search DB (read-only)."""
    conn = sqlite3.connect(f"file:{Path(sqlite_path).resolve().as_posix()}?mode=ro", uri=True)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(passages)").fetchall()}
        sel = ", ".join(c if c in cols else f"NULL AS {c}" for c in PASSAGE_COLUMNS)
        sql = f"SELECT {sel} FROM passages ORDER BY chunk_id"
        if limit:
            sql += f" LIMIT {int(limit)}"
        cur = conn.execute(sql)
        while True:
            rows = cur.fetchmany(batch)
            if not rows:
                break
            fixed = []
            for r in rows:
                r = list(r)
                for i, c in enumerate(PASSAGE_COLUMNS):
                    if r[i] is None and c not in ("page_start", "page_end"):
                        r[i] = 0 if c in ("chunk_id", "word_count") else ""
                fixed.append(tuple(r))
            yield fixed
    finally:
        conn.close()


def migrate_sqlite_to_backend(
    sqlite_path: Path, target: Any, *, limit: Optional[int] = None, batch: int = 2000
) -> dict[str, Any]:
    """Copy passages from SQLite into a Postgres/DuckDB provider (idempotent)."""
    target.ensure_schema()
    total = 0
    t0 = time.perf_counter()
    for rows in iter_sqlite_passages(sqlite_path, limit=limit, batch=batch):
        total += target.bulk_load(rows)
    return {"rows_loaded": total, "seconds": round(time.perf_counter() - t0, 2), "available": target.is_available()}


__all__ = [
    "DuckDBStorageProvider",
    "PASSAGE_COLUMNS",
    "PostgresStorageProvider",
    "RedisCacheProvider",
    "iter_sqlite_passages",
    "migrate_sqlite_to_backend",
]
