![AEKB Library Banner](assets/logo/AEKB_GitHub_Library_Banner.png)

<p align="center">
  <img src="assets/logo/AEKB_Main_Logo.png" alt="AEKB Main Logo" width="240" />
</p>

# AEKB v1.0.0 — Agent Engineering Knowledge Base

**Author & Copyright Owner:** [Kerollos Mansour](https://github.com/Kyrollos)  
**License:** Apache License 2.0 ([LICENSE](LICENSE)) — applies to project-owned AEKB material only. Third-party dependencies, models, and user-ingested documents retain their own licenses.

**AEKB** is a local-first, portable **Agent Engineering Intelligence Platform** built on the [Agent Skills](https://agentskills.io/) specification and the **Model Context Protocol (MCP)**.

> **Product Boundary:** AEKB is **not** a chatbot or standalone answer generator. Your host coding agent (**OpenAI Codex**, **Google Antigravity**, **Claude Code**, or any MCP/Skills-compatible client) remains responsible for reasoning, planning, coding, and testing. AEKB supplies structured, traceable `EvidenceBundle` responses with `SourceRef` provenance, `page_verified` attribution, and explicit `support_state` (`direct`, `partial`, `conflicting`, `insufficient`, `out_of_scope`).

---

## Core Features

- **Unified Agent Skill (`skills/aekb-engineering/`):** Single Skill entry point combining engineering evidence retrieval, architecture/security/database reference checklists, corpus onboarding, Knowledge Pack management, and index health operations.
- **MCP Server (`src/aekb/mcp/server.py`):** Supports `public` (7 read-only tools), `maintainer` (10 tools), `legacy_v1` (42 tools), and `all` (52 tools) over `stdio` or `streamable_http`.
- **FastAPI HTTP API (`src/aekb/api/app.py`):** `/health`, `/ready`, and `/v1/*` endpoints with constant-time Bearer token verification (`hmac.compare_digest`), non-loopback fail-closed token enforcement (`>= 32` chars), security headers, and rate limiting.
- **Hybrid Retrieval & Deterministic Fallback (`src/aekb/retrieval/`):** Local SQLite FTS5/BM25 (`V3_6`) with optional dense ONNX retrieval (`BAAI/bge-small-en-v1.5` via `fastembed` + `onnxruntime`) and automatic fallback when local models or indexes are absent.
- **Versioned Contracts (`schemas/`):** JSON Schemas for `EvidenceBundle`, `SourceRef`, `PackManifest`, `RuntimeHealth`, and `AEKBError`.
- **Governance & Safety Controls (`src/aekb/governance/`, `src/aekb/ingestion/`):** Two-domain approval gate (`hook_gate.py`), Zip-Slip/Tar-Slip archive checks, SSRF-guarded remote fetching, and untrusted-content tagging (`is_agent_reasoning: false`).

---

## Architecture & Workflow

![Product Concept and Boundary](assets/diagrams/01_Project_Concept_and_Product_Boundary.png)

![System Architecture](assets/diagrams/02_System_Architecture.png)

| Workflow | Visual |
| :--- | :--- |
| **Hybrid Retrieval & Evidence Flow** | ![Hybrid Retrieval](assets/diagrams/04_Hybrid_Retrieval_and_Evidence_Flow.png) |
| **MCP Integration** | ![MCP Integration](assets/diagrams/05_MCP_Integration.png) |

See [docs/README.md](docs/README.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the complete documentation index.

---

## Genuine Application Outputs

| Doctor & Runtime Health | Synthetic Quickstart Demo |
| :---: | :---: |
| ![AEKB Doctor](assets/screenshots/02_doctor_and_health.png) | ![AEKB Quickstart](assets/screenshots/03_quickstart_demo.png) |

| EvidenceBundle & Provenance | FastAPI `/health` & `/ready` |
| :---: | :---: |
| ![EvidenceBundle Output](assets/screenshots/04_evidence_bundle_provenance.png) | ![FastAPI Health](assets/screenshots/05_fastapi_health_ready.png) |

---

## Technology Stack

- **Language & CLI:** Python `>=3.11`, Typer, Rich, Pydantic v2, `pydantic-settings`
- **API & Protocol:** FastAPI, Uvicorn, HTTPX, Requests, `mcp>=2.0` (`MCPServer`)
- **Storage & Search (Default):** SQLite (FTS5/BM25), NumPy, SciPy
- **Optional Dense Embeddings:** `fastembed==0.9.1`, `onnxruntime==1.31.1` (`BAAI/bge-small-en-v1.5`)
- **Optional Backends (Extras):** PostgreSQL (`psycopg`, `psycopg-pool`), DuckDB (`duckdb`), Redis (`redis`)
- **Optional Ingestion (Extras):** `pymupdf`, `pypdf`, `filetype`, `EbookLib`, `markitdown`, `rapidocr-onnxruntime`, `beautifulsoup4`, `lxml`, `markdownify`, `tree-sitter`, `tree-sitter-language-pack`
- **Containerization:** Docker (`python:3.12-slim-trixie`, non-root UID `10001`)

---

## Quick Installation & First Run

The public repository does **not** bundle private books, pre-built indexes, SQLite databases, vector arrays, or ONNX weights. `examples/quickstart.py` creates a temporary synthetic SQLite FTS5/BM25 index and cleans up afterward.

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
.venv\Scripts\python.exe examples\quickstart.py
.venv\Scripts\python.exe scripts\doctor.py
.venv\Scripts\python.exe -m aekb.cli health
```

```bash
# Linux / macOS (Bash)
bash scripts/install.sh
.venv/bin/python examples/quickstart.py
.venv/bin/python scripts/doctor.py
.venv/bin/python -m aekb.cli health
```

- [Installation Guide](docs/user-guide/INSTALLATION.md)
- [Quickstart Guide](docs/user-guide/QUICKSTART.md)
- [Unified Skill Guide & Mapping](docs/skills/UNIFIED_SKILL.md)
- [Adding Local Knowledge](docs/user-guide/ADDING_KNOWLEDGE.md)

---

## Configuration, MCP & API

- **Environment Template:** Copy [.env.example](.env.example) to `.env` (`AEKB_ROOT`, `AEKB_HOME`, `AEKB_MODELS_DIR`, `AEKB_INDEX_VERSION`, `AEKB_API_TOKEN`, `AEKB_MCP_SURFACE`).
- **MCP Setup:** [Codex](docs/mcp/SETUP_CODEX.md) | [Antigravity](docs/mcp/SETUP_ANTIGRAVITY.md) | [Generic MCP Client](docs/mcp/GENERIC_CLIENT.md)
- **Model & Database Customization:** [Configuring Models](docs/user-guide/CONFIGURING_MODELS.md) | [Configuring Databases](docs/user-guide/CONFIGURING_DATABASES.md)
- **HTTP API Deployment:** [Remote API Deployment](docs/runtime/REMOTE_API_DEPLOYMENT.md)

---

## Public vs Local Data Boundary & Security

![Public vs Local Data Boundary](assets/diagrams/07_Public_vs_Local_Data_Boundary.png)

- **Public Repository:** Source code, unified Skill (`skills/aekb-engineering/`), schemas, tests, synthetic examples, Dockerfiles, and documentation only. `knowledge/`, `data/`, `models/`, `backups/`, `.agents/`, and `.env` are excluded via `.gitignore`.
- **Release Status & Security Disclosures:** AEKB is released as `v1.0.0` under **ongoing development**—further modifications, improvements, and refinements are expected. AEKB implements Bearer token auth, SSRF guards, archive extraction checks, security headers, and rate limiting, but **must not be interpreted as vulnerability-free or fully production-certified**. Independent third-party security review and Active DAST have **not** been performed, `198` Debian `13.8` OS package-level findings remain unresolved in `python:3.12-slim-trixie`, and some operational/production-readiness gates (`G5`–`G7`, `WP-6.2`, `WP-6.4`, `WP-6.7`, `WP-6.8`) remain blocked or unverified. The project owner accepted these documented residual risks for the `v1.0.0` release scope; see [SECURITY.md](SECURITY.md) for complete disclosures.

---

## Documentation & Project Files

- **Full Docs Index:** [docs/README.md](docs/README.md)
- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Changelog:** [CHANGELOG.md](CHANGELOG.md)
- **v1.0.0 Release Notes:** [release-notes/v1.0.0.md](release-notes/v1.0.0.md)
- **License:** [LICENSE](LICENSE) (`Apache-2.0`, `Copyright 2026 Kerollos Mansour`)

<p align="center">
  <img src="assets/logo/AEKB_Square_Icon.png" alt="AEKB Square Icon" width="56" />
  <img src="assets/logo/AEKB_Favicon.png" alt="AEKB Favicon" width="56" />
</p>
