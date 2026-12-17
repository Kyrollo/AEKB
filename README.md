# AEKB — Agent Engineering Knowledge Base

**AEKB** is a local-first, portable **Agent Engineering Intelligence Platform** built on the [Agent Skills](https://agentskills.io/) specification and the Model Context Protocol (MCP).

> **Product Boundary:** AEKB is **not** a chatbot or standalone answer generator. Your host coding agent (**Antigravity**, **Claude Code**, **OpenAI Codex CLI**, or any Skills-compatible agent) performs reasoning, planning, coding, and testing. AEKB supplies structured, traceable `EvidenceBundle` responses with provenance metadata, verified page attribution (`page_verified: true` only), and explicit `support_state` (`direct`, `partial`, `conflicting`, `insufficient`, `out_of_scope`).

> **Technical Preview, Licensing & Security Notice:** This repository is a **technical preview, not a production-certified release**. Project-owned AEKB material is licensed under the **Apache License 2.0** (`Apache-2.0`; see [LICENSE](LICENSE)). Third-party components retain their own applicable licenses and notices, and `Apache-2.0` does **not** grant rights over third-party content, user books, ingested documents, proprietary indexes, or data whose redistribution rights are absent. On `2026-12-17`, the Project Owner accepted the `198` remaining Debian `13.8` base-OS package-level findings (`85` unique `CVE-*` + `14` unique `TEMP-*`) for **Technical Preview scope only** and waived an independent third-party security assessment and Active DAST as Technical Preview release blockers (these assessments have **not** been performed). See [SECURITY.md](SECURITY.md) and [Security & Licensing Policy](docs/runtime/SECURITY_AND_LICENSING_POLICY.md) for full details and production prerequisites.

---

## Requirements & Resource Profile

- **Python:** 3.11+ (verified on Windows 11 `x64` with Python `3.12.10` and in Docker `python:3.12-slim-trixie` `x64`)
- **Docker (optional):** Docker 24+ and Docker Compose v2
- **RAM:** Minimum **2 GB** free for BM25/SQLite mode; **4 GB+** recommended for V3.7 dense ONNX (`BAAI/bge-small-en-v1.5`) + memory-mapped vectors
- **Disk:** ~500 MB for Python dependencies, plus storage for your own local indexes and cached ONNX models

---

## Installation

### One-Command Windows Installation (PowerShell)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

### One-Command Linux / macOS Installation (Bash)

```bash
bash scripts/install.sh
```

Both installers verify Python 3.11+, create `.venv`, install `aekb`, run `pip check`, and execute `scripts/doctor.py`.

### Docker Compose Quickstart

Generate a strong `AEKB_API_TOKEN` (`>= 32` characters; empty or placeholder tokens prevent startup) and start the container:

```bash
cp .env.example .env
# Generate a token and set AEKB_API_TOKEN=<generated-token> in .env:
python -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose -f docker/docker-compose.yml up -d --build
```

Verify container health and stop:

```bash
curl -fsS http://127.0.0.1:8765/health
curl -fsS http://127.0.0.1:8765/ready
docker compose -f docker/docker-compose.yml down
```

---

## Demo Mode vs. Real Deployment

### 1. Demo Mode (Synthetic Quickstart)

This repository does **not** bundle proprietary books, private indexes, or pre-built vector databases. For first-time verification, run the self-contained synthetic demo (creates temporary SQLite FTS5 data in BM25 mode and cleans up):

```powershell
.venv\Scripts\python.exe examples\quickstart.py
```

On Linux/macOS:

```bash
.venv/bin/python examples/quickstart.py
```

### 2. Real Deployment (Local Index & Models)

For real workloads:
1. **Model Cache (`BAAI/bge-small-en-v1.5`):** Place or mount your cached ONNX model directory and point `AEKB_MODELS_DIR` to it (avoids repeated downloads; `BGEQueryEmbedder` loads with `local_files_only=True`).
2. **Index Initialization:** Mount or initialize your knowledge packs/indexes under `data/` (or set `AEKB_V37_INDEX_DIR` / `AEKB_INDEX_VERSION=V3_7`), or run `python -m aekb.cli init <project-path>` / `python -m aekb.cli ingest <docs-dir> --category <name>`.
3. **API Authentication & Network Exposure:** No-token mode is restricted to loopback (`127.0.0.1`, `::1`, `localhost`) development usage. Any non-loopback or Docker Compose bind requires a strong, non-placeholder `AEKB_API_TOKEN` (`>= 32` characters, generated via `python -c "import secrets; print(secrets.token_urlsafe(32))"`). Interactive documentation routes (`/docs`, `/redoc`, `/openapi.json`) remain available on loopback binds and are automatically disabled (`404`) on non-loopback binds. For external deployments, terminate TLS and enforce `Strict-Transport-Security` (HSTS) at a reverse proxy.

---

## Startup, Shutdown, and Health Checks

- **Doctor / Environment Check:** `python scripts/doctor.py`
- **CLI Health:** `python -m aekb.cli health`
- **Start HTTP API:** `python -m aekb.cli serve-api --host 127.0.0.1 --port 8765`
- **Start MCP Server (`public` 7-tool surface):** `python -m aekb.cli serve-mcp --surface public`
- **Shutdown:** Press `Ctrl+C` (or send `SIGTERM`) for graceful shutdown.

---

## Troubleshooting

- **`/ready` returns `not_ready` or `degraded: true`:** Expected on a fresh install with no index mounted (`search_db_exists: false`). Run `examples/quickstart.py` for demo mode, or mount/initialize `data/` for real queries.
- **V3.7 falls back to V3.6 or reports missing BGE model:** Ensure `AEKB_MODELS_DIR` (or `models/embeddings/bge-small-en-v1.5`) contains the cached `BAAI/bge-small-en-v1.5` ONNX files.
- **HTTP `401` on `/v1/*`:** `AEKB_API_TOKEN` is configured; pass `Authorization: Bearer <token>`.
- **Further details:** See [Troubleshooting](docs/product/TROUBLESHOOTING.md) and [Security & Licensing Policy](docs/runtime/SECURITY_AND_LICENSING_POLICY.md).
