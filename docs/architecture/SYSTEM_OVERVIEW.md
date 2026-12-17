# AEKB System Overview

**Maintainer:** Kerollos Mansour  
**Status:** Version `1.0.0` — verified on Windows 11 x64 (Python 3.12.10).

![System Architecture](../../assets/diagrams/02_System_Architecture.png)

## Product Boundary

AEKB is a local-first **Agent Engineering Intelligence Platform**. It does not generate final answers or execute autonomous edits on behalf of a user; instead, it serves structured `EvidenceBundle` and `SourceRef` payloads to a host coding agent (OpenAI Codex, Google Antigravity, Claude Code, or generic MCP/Skills clients).

## Core Subsystems (`src/aekb/`)

- **Configuration & Path Resolution (`config.py`):** Centralizes `AEKBSettings` (`AEKB_ROOT`, `AEKB_HOME`, `AEKB_MODELS_DIR`, `AEKB_INDEX_VERSION`, `AEKB_API_TOKEN`, `AEKB_MCP_SURFACE`).
- **MCP Server (`mcp/server.py`):** Exposes `public` (7 tools), `maintainer` (10 tools), `legacy_v1` (42 tools), or `all` (52 tools) over `stdio` or `streamable_http`.
- **HTTP API (`api/app.py`):** FastAPI service providing `/health`, `/ready`, and `/v1/*` endpoints with Bearer authentication, security headers, and rate limiting.
- **Retrieval (`retrieval/`):** SQLite FTS5/BM25 (`V3_6`) default path and optional dense ONNX (`V3_7`) candidate path with automatic fallback.
- **Governance (`governance/`):** Two-domain approval state machine and `PreToolUse` hook gate (`hook_gate.py`).
- **Packs & Ingestion (`packs/`, `ingestion/`):** Knowledge Pack manifest verification (SHA-256) and archive/document ingestion pipelines.
