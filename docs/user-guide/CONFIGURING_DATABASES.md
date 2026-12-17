# Configuring Databases and Backends

**Maintainer:** Kerollos Mansour

## Default Backend: SQLite

AEKB uses local SQLite databases under `AEKB_ROOT/data/` by default:
- `data/databases/search/library_search.db` (FTS5/BM25 search index)
- `data/databases/platform/aekb_platform.db` (platform/KG baseline)
- `data/databases/source-registry/source_registry.db` (source metadata & rights)
- `data/runtime/aekb_runtime.db` (mutable runtime state, plans, approvals, audit)

Override paths via `AEKB_PLATFORM_DB`, `AEKB_RUNTIME_DB`, or `AEKB_HOME` (`.env.example`).

## Optional Backends (`pyproject.toml`)

Optional dependency groups exist in `pyproject.toml`:
- `postgres`: `psycopg[binary]>=3.1`, `psycopg-pool>=3.2` (`AEKB_POSTGRES_DSN`)
- `duckdb`: `duckdb>=1.0` (`AEKB_DUCKDB_PATH`)
- `redis`: `redis>=5.0`

> **Important:** Switching from SQLite to PostgreSQL/DuckDB/Redis is **not** automatic or plug-and-play. Always back up existing SQLite databases and manifests first, run schema migrations for the target adapter, and re-index/verify parity before cutover.
