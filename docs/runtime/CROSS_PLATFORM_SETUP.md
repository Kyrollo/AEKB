# AEKB Cross-Platform Setup Guide

## Overview

AEKB installs a lightweight project-local Skill and MCP bridge into target repositories while keeping shared runtime manifests, Knowledge Packs, embedding models, indexes, and caches in a single shared user directory (`~/.aekb/` or `$AEKB_HOME`).

## Quick Setup (`aekb init`)

```sh
# Initialize current project with automatic capability detection and profile selection
aekb init .

# Explicit agent and non-interactive consent for optional downloads
aekb init /path/to/project --agent claude-code --yes

# Strictly offline initialization (never crosses network boundaries)
aekb init /path/to/project --offline
```

## Optional External Service Backends & Resilience

Install optional database and cache drivers when using PostgreSQL, DuckDB, or Redis:

```sh
pip install -e ".[postgres,duckdb,redis]"
```

Migrate passages and verify external services and fallback plans:

```sh
# Check SQLite fallback, PostgreSQL, DuckDB, Redis, and Remote API health
AEKB_POSTGRES_DSN="postgresql://user:pass@localhost:5432/aekb" \
AEKB_REDIS_URL="redis://localhost:6379/0" \
AEKB_DUCKDB_PATH="/path/to/aekb.duckdb" \
aekb services check

# Copy passages from active SQLite index into PostgreSQL or DuckDB
aekb storage migrate --to postgres --dsn "postgresql://user:pass@localhost:5432/aekb"
aekb storage migrate --to duckdb --path "/path/to/aekb.duckdb"
```

When a service is missing, unreachable, slow, misconfigured, or schema-incomplete, `ResilientStorageProvider` + `CircuitBreaker` and `RedisCacheProvider` degrade cleanly to local SQLite or cache-miss behavior with explicit diagnostics and secret redaction.

## Read-Only Container Mounts (`-v data:/app/data:ro`)

AEKB automatically detects non-writable `data/` mounts (such as Docker read-only volume mounts) via:

- `AEKBSettings.runtime_db` automatic fallback to `$AEKB_HOME/runtime/aekb_runtime.db`
- Shared `open_sqlite_ro()` (`?mode=ro` with `?mode=ro&immutable=1` fallback for WAL databases)

## Supported Platforms & Verification Status

| Platform | Architecture | Verification Status | Notes |
|---|---|---|---|
| **Windows 11** | `x64` | **Verified on Windows 11** | Python `3.12.10` |
| **Ubuntu Linux (WSL2)** | `x64` | **Not independently verified for this public technical preview** | Acceptance script is not included in the public technical preview; verify locally via [`scripts/doctor.py`](../../scripts/doctor.py) and [`examples/quickstart.py`](../../examples/quickstart.py) |
| **Docker (`python:3.12-slim-trixie`)** | `x64` | **Verified in Docker** | Built from [`docker/Dockerfile`](../../docker/Dockerfile). Docker runtime verified in the documented environment. Read-only data mount support is implemented; separate behavioral verification is not claimed. |
| **macOS Intel** | `x64` | **Not natively verified** | Acceptance script and CI workflow are not included in the public technical preview |
| **macOS Apple Silicon** | `arm64` | **Not natively verified** | Acceptance script and CI workflow are not included in the public technical preview |
| **Linux ARM64** | `arm64` | **Not natively verified** | CI workflow is not included in the public technical preview |

## Shared Home Layout (`~/.aekb/` / `$AEKB_HOME`)

- `runtime/RUNTIME_MANIFEST.json` — Versioned runtime manifest (`schema_version: 1.0.0`) and migration history.
- `packs/` — Installed Knowledge Packs shared across all linked projects without duplication.
- `models/` — Local embedding model caches (`BAAI/bge-small-en-v1.5`).
- `indexes/` — Shared index pointers and isolated `user_library/` index.
- `cache/` — Disk cache entries.
- `state/` — Install state machine checkpoints, `projects.json`, `user_overrides.json`, and `user_library.db`.
- `audit/runtime_audit.jsonl` — Append-only lifecycle audit log.

## Agent Integrations

- **Claude Code:** Installs `.claude/skills/aekb-engineering/` and merges `"aekb"` with `"type": "stdio"` into `.mcp.json` while preserving all existing MCP servers.
- **OpenAI Codex CLI:** Installs `.agents/skills/aekb-engineering/` and merges a managed `# BEGIN AEKB MANAGED MCP` block into `.codex/config.toml` while preserving unrelated TOML settings.
- **Antigravity:** Installs `.agents/skills/aekb-engineering/` and merges `.agents/mcp.json`.
- **Generic Agents:** Installs `skills/aekb-engineering/` with `scripts/query_aekb.py` CLI/HTTP bridge.
