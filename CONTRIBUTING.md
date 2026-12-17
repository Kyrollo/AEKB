# Contributing, Installation & First Run Guide

<p align="center">
  <img src="assets/logo/AEKB_Main_Logo.png" alt="AEKB Main Logo" width="160" />
</p>

**Author / Maintainer:** [Kerollos Mansour](https://github.com/Kyrollo)  
**Repository:** <https://github.com/Kyrollo/AEKB>

Thank you for contributing to **AEKB (Agent Engineering Knowledge Base)**. This guide is the single canonical reference for setting up your environment, installing AEKB, configuring runtime settings, running your first verification checks, executing tests, troubleshooting issues, and preparing contributions.

---

## A. Introduction

![What is AEKB](assets/pic/cards/what_is_aekb.png)

**AEKB** is a local-first **Agent Engineering Intelligence Platform** built on the [Agent Skills](https://agentskills.io/) specification and the **Model Context Protocol (MCP)**. Rather than acting as a standalone chatbot, AEKB retrieves grounded `EvidenceBundle` responses with `SourceRef` provenance for host coding agents (OpenAI Codex, Google Antigravity, Claude Code, or any MCP/Skills-compatible client).

A **successful basic installation** means:
1. Python `3.11+` and an isolated `.venv` are configured with `aekb` installed (`aekb.__version__ == "1.0.0"`).
2. `scripts/doctor.py` reports `python_ok: true` and `examples/quickstart.py` completes a synthetic SQLite FTS5/BM25 query (`support_state: "direct"`).
3. Unit tests (`pytest tests/unit -v`) pass.

**Basic package installation vs. a full local knowledge-base environment:**
- **Required (included in public repo):** Python package (`src/aekb/`), unified Skill (`skills/aekb-engineering/`), JSON schemas (`schemas/`), installers (`scripts/`), synthetic demo (`examples/quickstart.py`), and unit tests (`tests/unit/`).
- **Local / User-Supplied (not bundled in public repo):** Permitted knowledge corpora (`knowledge/`), built SQLite FTS5/BM25 or V3.7 indexes (`data/indexes/`), vector arrays, runtime databases (`data/runtime/`), and cached `BAAI/bge-small-en-v1.5` ONNX model weights (`models/`).
- **Optional Integrations:** PostgreSQL (`postgres` extra), DuckDB (`duckdb` extra), Redis (`redis` extra), document ingestion parsers (`ingestion` extra), and Docker / Docker Compose (`docker/`).

---

## B. System Requirements and Prerequisites

![System Requirements and Prerequisites](assets/contributing/c01_system_requirements.png)

| Requirement | Supported / Verified Scope | Notes |
|---|---|---|
| **Operating System** | Windows 11 `x64` (verified); Linux `x64` (`python:3.12-slim-trixie` Docker verified) | Native macOS follows standard Unix venv/Bash paths (`scripts/install.sh`) but has not been natively verified. |
| **Python** | `>=3.11` (verified on Python `3.12.10`) | Declared in `pyproject.toml` (`requires-python = ">=3.11"`). |
| **Git** | Git `2.x+` | Required for cloning and diff inspection. |
| **pip & venv** | Standard `pip` + `python -m venv` | Upgraded during installation (`pip`, `setuptools`, `wheel`). |
| **RAM** | `2 GB+` (`V3_6` SQLite FTS5/BM25); `4 GB+` recommended (`V3_7` dense ONNX) | Documented in `docs/user-guide/INSTALLATION.md`. |
| **Optional Docker** | Docker Engine + Docker Compose v2 | Only needed if running `docker/Dockerfile` / `docker/docker-compose.yml`. |
| **Network vs. Offline** | Internet needed for initial `pip` install and optional model download | Runtime retrieval and `examples/quickstart.py` run offline once dependencies (and optional local index/model) are present. |

Verify installed prerequisites before starting:

```powershell
# Windows (PowerShell)
python --version
git --version
python -m pip --version
```

```bash
# Linux / macOS (Bash)
python3 --version
git --version
python3 -m pip --version
```

---

## C. Getting the Source Code

![Getting the Source Code](assets/contributing/c02_clone_and_root.png)

1. Clone the repository from GitHub:
   ```bash
   git clone https://github.com/Kyrollo/AEKB.git
   ```
2. Enter the repository root:
   ```bash
   cd AEKB
   ```
3. Confirm you are at the canonical repository root (`README.md`, `pyproject.toml`, `src/aekb/`, `scripts/`, `skills/aekb-engineering/`, `schemas/`, `tests/unit/`, `examples/` should all be visible):
   ```powershell
   # Windows (PowerShell)
   Get-Location
   Test-Path pyproject.toml, src\aekb\__init__.py, scripts\doctor.py
   ```
   ```bash
   # Linux / macOS (Bash)
   pwd
   ls -la pyproject.toml src/aekb/__init__.py scripts/doctor.py
   ```

---

## D. Python Environment Setup

![Python Environment Setup](assets/contributing/c03_python_venv_setup.png)

Always isolate AEKB in a project-local `.venv` virtual environment.

### 1. Create and Activate `.venv`

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```
If PowerShell blocks script activation, allow local scripts for your user or current session:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

**Linux / macOS (Bash):**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 2. Upgrade Packaging Tools and Verify Paths

**Windows (PowerShell):**
```powershell
.venv\Scripts\python.exe -m pip install --upgrade pip setuptools wheel
.venv\Scripts\python.exe -c "import sys; print(sys.executable)"
```

**Linux / macOS (Bash):**
```bash
.venv/bin/python -m pip install --upgrade pip setuptools wheel
.venv/bin/python -c "import sys; print(sys.executable)"
```

Expected result: `sys.executable` points inside `<repo>\.venv\Scripts\python.exe` (Windows) or `<repo>/.venv/bin/python` (Linux/macOS). If `pip` fails behind a proxy or with SSL/build errors, verify network access to PyPI, confirm Python is `3.11+`, and re-run after upgrading `pip`.

---

## E. Install AEKB

![Installing AEKB and Optional Extras](assets/contributing/c04_install_methods.png)

### Recommended Method for Contributors (Editable + Dev/Test/Ingestion Extras)

Using the repository installer scripts (creates `.venv` if missing, installs `-e ".[dev]"`, runs `pip check`, and runs `scripts/doctor.py`):

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -WithDev
```

```bash
# Linux / macOS (Bash)
WITH_DEV=1 bash scripts/install.sh
```

Or install manually into your active `.venv`:

```bash
pip install -e ".[dev]"
```

### Other Supported Installation Methods

| Method | Command | When to Use |
|---|---|---|
| **Standard editable install** | `pip install -e .` (or `scripts/install.ps1` / `scripts/install.sh` without `-WithDev` / `WITH_DEV=1`) | Local runtime/CLI/MCP usage without `pytest` or ingestion extras. |
| **Built wheel install** | `pip install aekb-1.0.0-py3-none-any.whl` | Installing a release artifact into a clean environment. Note: CLI/runtime commands require `AEKB_ROOT` pointing to an AEKB root containing `scripts/pipeline/`. |
| **Optional extras** | `pip install -e ".[postgres]"`, `".[duckdb]"`, `".[redis]"`, `".[ingestion]"` | Only when enabling Postgres/DuckDB/Redis backends or PDF/EPUB/OCR ingestion. |
| **Pinned lockfile** | `pip install -r requirements-lock.txt` | Reproducing pinned dependency versions; do not mix incompatible lockfiles (`docker/requirements-runtime.lock` is for the minimal container runtime). |

---

## F. Configuration and Environment Variables

![Configuration and Environment Variables](assets/contributing/c05_env_configuration.png)

AEKB reads settings via `AEKBSettings` (`src/aekb/config.py`) from environment variables and an optional `.env` file.

1. Create a local `.env` from the template (never commit `.env`):
   ```powershell
   # Windows (PowerShell)
   Copy-Item .env.example .env
   ```
   ```bash
   # Linux / macOS (Bash)
   cp .env.example .env
   ```
2. Key variables defined in `.env.example`:

| Variable | Default / Example | Required? | Purpose |
|---|---|---|---|
| `AEKB_ROOT` | `.` (repo root) | Recommended | Root directory of the AEKB workspace (`scripts/pipeline/`, `data/`, `models/`). |
| `AEKB_HOME` | `~/.aekb` | Optional | User-writable runtime state directory. |
| `AEKB_INDEX_VERSION` | `V3_7` | Optional | Retrieval index family: `V3_7` (hybrid ONNX+FTS5) or `V3_6` (FTS5/LSA baseline). |
| `AEKB_MODELS_DIR` | `./models/embeddings/bge-small-en-v1.5` | Optional | Override for cached `BAAI/bge-small-en-v1.5` ONNX model directory. |
| `AEKB_V37_INDEX_DIR` | `./data/indexes/v3_7` | Optional | Override for V3.7 index directory. |
| `AEKB_RUNTIME_DB` | `./data/runtime/aekb_runtime.db` | Optional | Override for runtime governance SQLite database. |
| `AEKB_API_HOST` | `127.0.0.1` | Optional | HTTP API bind host. Non-loopback binds fail closed without `AEKB_API_TOKEN`. |
| `AEKB_API_PORT` | `8765` | Optional | HTTP API port. |
| `AEKB_API_TOKEN` | *(empty)* | **Required** for non-loopback / Docker Compose | Bearer token (`>= 32` characters; placeholder values are rejected). |
| `AEKB_API_RATE_LIMIT_RPM` | `600` | Optional | Per-minute API rate limit. |
| `AEKB_MCP_SURFACE` | `public` | Optional | MCP tool exposure: `public` (7 tools), `maintainer` (10), `legacy_v1` (42), or `all` (52). |

3. **Generate and verify secrets safely (never print real tokens in logs or commits):**
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
   Verify configuration without exposing secret values:
   ```powershell
   .venv\Scripts\python.exe -c "from aekb.config import AEKBSettings; s=AEKBSettings(); print({'root_dir': str(s.root_dir), 'index_version': s.index_version, 'token_configured': bool(s.api_token)})"
   ```

---

## G. Knowledge Base and Runtime Setup

![Storage Architecture](assets/diagrams/04_Storage_Architecture.png)

![Index Versioning and Integrity](assets/diagrams/08_Index_Lifecycle.png)

Installing the `aekb` Python package does **not** populate a private knowledge corpus, pre-built indexes, or ONNX weights:
- **Active Index Discovery:** AEKB checks `data/indexes/ACTIVE_INDEX.json` (and `MANIFEST_V3_7.json` for `V3_7`) to locate `search_db` and `knowledge_platform_db`.
- **Empty / Fresh Clone Behavior:** On a fresh clone without `data/` or `models/`, `scripts/doctor.py` reports `search_db_exists: false`, `platform_db_exists: false`, `models_dir_exists: false`, and `degraded: true` with `fallback_reasons`. This is expected until you initialize a corpus or run the synthetic quickstart.
- **Dense Embeddings (`V3_7`):** Requires `fastembed` + `onnxruntime` and a cached `BAAI/bge-small-en-v1.5` model under `AEKB_MODELS_DIR`. When absent, AEKB falls back to SQLite FTS5/BM25 (`V3_6`) or degraded mode rather than crashing.
- **Adding Local Knowledge:** See [docs/user-guide/ADDING_KNOWLEDGE.md](docs/user-guide/ADDING_KNOWLEDGE.md) and [docs/user-guide/CONFIGURING_MODELS.md](docs/user-guide/CONFIGURING_MODELS.md).
- **Optional Docker API:** Copy `.env.example` to `.env`, set a 32+ char `AEKB_API_TOKEN`, and run `docker compose -f docker/docker-compose.yml config` to validate before `up`.

---

## H. First Run — Step by Step

![Contributor First Run](assets/diagrams/10_First_Run.png)

Run these commands from the repository root (examples below show Windows; replace `.venv\Scripts\python.exe` with `.venv/bin/python` on Linux/macOS):

1. **Verify package import and version** (confirms `aekb` is installed in `.venv`):
   ```powershell
   .venv\Scripts\python.exe -c "import aekb; print(aekb.__version__)"
   ```
   Expected output: `1.0.0`. Failure indicates `.venv` is not installed or wrong Python is invoked.

2. **Inspect the CLI** (confirms entry points and available subcommands):
   ```powershell
   .venv\Scripts\python.exe -m aekb.cli --help
   ```
   Expected output: Typer help listing `health`, `doctor`, `search`, `serve-api`, `serve-mcp`, `validate-skills`, `ingest`, `packs`, etc.

3. **Run the environment doctor** (checks Python `3.11+`, `root_dir`, `models_dir`, `active_index`, DB presence, and `degraded` state):
   ```powershell
   .venv\Scripts\python.exe scripts\doctor.py
   ```
   Expected output: JSON with `"python_ok": true`. On a fresh clone without local data, `"search_db_exists": false` and `"degraded": true` are normal; on an initialized local corpus, `"degraded": false` and `"search_db_exists": true`.

4. **Run the self-contained synthetic quickstart** (verifies end-to-end indexing and retrieval without requiring private data):
   ```powershell
   .venv\Scripts\python.exe examples\quickstart.py
   ```
   Expected output:
   ```json
   {
     "query": "Transactional Outbox idempotency",
     "support_state": "direct",
     "item_count": 1,
     "top_title": "Transactional Outbox Pattern"
   }
   ```

5. **Run CLI health** (reports runtime DB, index directory, FTS/dense availability, and degraded/fallback state):
   ```powershell
   .venv\Scripts\python.exe -m aekb.cli health
   ```
   Expected output: JSON with `"contract_version": "1.0.0"`, `"status": "healthy"` (when local index/DBs exist) or `"degraded"` / `"unavailable"` (when no local index is initialized yet).

6. **Run a sample knowledge query** (only when a local index is initialized):
   ```powershell
   .venv\Scripts\python.exe -m aekb.cli search "Transactional Outbox Pattern" --top-k 3 --mode hybrid
   ```
   Interpret `support_state` in the returned `EvidenceBundle`:
   - `direct`: Grounded passages directly support the query.
   - `partial`: Relevant evidence found, but incomplete coverage.
   - `conflicting`: Retrieved sources contain competing claims.
   - `insufficient` / `out_of_scope`: No sufficient grounded evidence in the local index.
   - Check `degraded` and `fallback_reasons` in `health` if dense retrieval falls back to `bm25`.

| CLI Command Overview | Doctor & Runtime Health |
| :---: | :---: |
| ![AEKB CLI Overview](assets/screenshots/01_cli_overview.png) | ![AEKB Doctor and Health](assets/screenshots/02_doctor_and_health.png) |

| Synthetic Quickstart Demo | EvidenceBundle & SourceRef Provenance |
| :---: | :---: |
| ![AEKB Quickstart Demo](assets/screenshots/03_quickstart_demo.png) | ![EvidenceBundle Output](assets/screenshots/04_evidence_bundle_provenance.png) |

---

## I. Installation Verification Checklist

![Installation Verification Checklist](assets/contributing/c06_verification_tiers.png)

Use this checklist to distinguish package readiness from full local-corpus or external-service readiness:

- **1. Package Installation Successful**
  - [ ] `.venv\Scripts\python.exe -m pip check` → `No broken requirements found.`
  - [ ] `.venv\Scripts\python.exe -c "import aekb; print(aekb.__version__)"` → `1.0.0`
  - [ ] `.venv\Scripts\python.exe -m aekb.cli --help` → exits `0`
- **2. Local Runtime Operational (No Private Corpus Needed)**
  - [ ] `.venv\Scripts\python.exe scripts\doctor.py` → `"python_ok": true`
  - [ ] `.venv\Scripts\python.exe examples\quickstart.py` → `"support_state": "direct"`, `"item_count": 1`
  - [ ] `.venv\Scripts\python.exe -m pytest tests/unit -v` → all unit tests pass
  - [ ] `.venv\Scripts\python.exe -m aekb.cli validate-skills` → unified Skill valid (`aekb-engineering`)
- **3. Knowledge-Base Data Available (Local Corpus Only)**
  - [ ] `.venv\Scripts\python.exe -m aekb.cli health` → `"status": "healthy"`, `"degraded": false`, `"offline_ready": true`
  - [ ] `.venv\Scripts\python.exe -m aekb.cli search "Transactional Outbox Pattern" --top-k 3 --mode hybrid` → returns `EvidenceBundle` with valid `SourceRef` provenance
- **4. External Infrastructure Operational (Optional)**
  - [ ] `docker compose -f docker/docker-compose.yml config` (if using Docker)
  - [ ] `.venv\Scripts\python.exe -m aekb.cli services` (if using Postgres/DuckDB/Redis)

---

## J. Running Tests

![Running Unit Tests](assets/contributing/c07_running_tests.png)

Unit tests live under `tests/unit/` (configured in `pyproject.toml` with `testpaths = ["tests"]`, `pythonpath = ["src", "scripts/pipeline", "scripts/maintenance"]`, and `asyncio_mode = "auto"`). Requires `[dev]` extras (`pytest`, `pytest-asyncio`, `pytest-cov`).

```powershell
# Windows (PowerShell): run all unit tests
.venv\Scripts\python.exe -m pytest tests/unit -v

# Run a single test file or keyword filter
.venv\Scripts\python.exe -m pytest tests/unit/test_release_support.py -v
.venv\Scripts\python.exe -m pytest tests/unit -k "security" -v
```

```bash
# Linux / macOS (Bash)
.venv/bin/python -m pytest tests/unit -v
```

*(Note: `tests/integration` is not part of the public repository.)* If a test fails with `PermissionError` on Windows temp directories, pass `--basetemp=.pytest_tmp_run` and remove `.pytest_tmp_run` afterward.

---

## K. Development Workflow

![Development Workflow](assets/contributing/c08_dev_workflow.png)

1. **Repository Organization:**
   - `src/aekb/` — core Python package (`api`, `mcp`, `retrieval`, `governance`, `ingestion`, `packs`, `adapters`, `domain`, `services`, `skills`, `workspace`)
   - `skills/aekb-engineering/` — unified Agent Skill (`SKILL.md`, `references/`, `scripts/query_aekb.py`)
   - `schemas/` — versioned JSON contracts (`*.v1.schema.json`)
   - `scripts/` — `install.ps1`, `install.sh`, `doctor.py`, `pipeline/`, `maintenance/`
   - `examples/` — `quickstart.py`, `seed_demo.py`, `mcp_config.example.json`
   - `tests/unit/` — unit test suite
   - `docs/` — architecture, user guides, developer guides, MCP setup, security docs
2. **Code & Contract Guidelines:**
   - Keep changes minimal, typed, and covered by unit tests in `tests/unit/`.
   - Preserve versioned `EvidenceBundle` and JSON schema contracts under `schemas/`.
   - Keep `skills/aekb-engineering/` clean, concise, and portable (no machine-specific absolute paths).
   - Never commit `.env`, API tokens, credentials, local SQLite databases (`*.db*`), vector files (`*.npy`, `*.npz`), ONNX weights (`*.onnx`), `backups/`, or copyrighted corpus files.
3. **Validate Before Submitting:**
   - Run `.venv\Scripts\python.exe -m pytest tests/unit -v`, `scripts/doctor.py`, `examples/quickstart.py`, and `.venv\Scripts\python.exe -m aekb.cli validate-skills`.
   - Inspect `git status` and `git diff` to ensure no private or machine-specific files are staged.

---

## L. Troubleshooting

![Common Troubleshooting Guide](assets/contributing/c09_troubleshooting.png)

| Problem | Symptom | Likely Cause | Diagnostic Command | Corrective Action | Expected Result |
|---|---|---|---|---|---|
| **Python `< 3.11`** | Installer exits with `Python 3.11+ is required` | Older system Python on `PATH` | `python --version` | Install Python `3.11+` (e.g. `3.12`) and pass `-PythonExe` / `PYTHON_BIN` | `python_ok: true` |
| **PowerShell blocks activation** | `Activate.ps1 cannot be loaded because running scripts is disabled` | Restricted PowerShell execution policy | `Get-ExecutionPolicy` | Run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` | `(.venv)` prompt activates |
| **Dependency install fails** | `pip install` fails on wheel/network | Outdated `pip` or offline environment | `.venv\Scripts\python.exe -m pip --version` | Upgrade `pip setuptools wheel` or use `pip install --no-build-isolation` | `pip check` reports no broken requirements |
| **Missing `build_search_index`** | `ModuleNotFoundError: No module named 'build_search_index'` | Wheel installed without `AEKB_ROOT` pointing to a root with `scripts/pipeline/` | `echo $env:AEKB_ROOT` | Set `AEKB_ROOT` to the AEKB root or install editable from source (`pip install -e .`) | `aekb.cli health` runs cleanly |
| **Wrong working directory** | `scripts\doctor.py` not found or relative `.env` ignored | Running from parent/system directory | `Get-Location` / `pwd` | `cd` into the repository root containing `pyproject.toml` | Relative paths resolve |
| **Missing corpus / indexes** | `health` shows `degraded: true` or `search_db_exists: false` | Fresh clone has no bundled private `data/` | `.venv\Scripts\python.exe scripts\doctor.py` | Run `examples\quickstart.py` for demo, or initialize local corpus per `ADDING_KNOWLEDGE.md` | `quickstart.py` returns `direct` |
| **Missing BGE ONNX model** | `bge_model_available: false` in `health` | `BAAI/bge-small-en-v1.5` not cached in `AEKB_MODELS_DIR` | `.venv\Scripts\python.exe -m aekb.cli health` | Set `AEKB_MODELS_DIR` to cached model or use `AEKB_INDEX_VERSION=V3_6` / `mode="bm25"` | BM25 / FTS5 retrieval works offline |
| **Invalid `ACTIVE_INDEX.json`** | `health` reports fallback reasons or hash mismatch | Corrupted/missing pointer or manifest artifact | `.venv\Scripts\python.exe scripts\doctor.py` | Verify `data/indexes/ACTIVE_INDEX.json` and `MANIFEST_V3_7.json` paths/hashes | `degraded: false` |
| **External service / API auth error** | HTTP API fails startup or returns `401` | Non-loopback bind without `AEKB_API_TOKEN` (`>= 32` chars) | Check `.env` `AEKB_API_HOST` / `AEKB_API_TOKEN` presence | Set a 32+ char token in `.env` or bind `127.0.0.1` | `/health` and `/ready` respond `200` |
| **Unit test temp permission error** | `pytest` fails with `PermissionError` in Windows temp | Locked temp dir on Windows | `.venv\Scripts\python.exe -m pytest tests/unit -v` | Run with `--basetemp=.pytest_tmp_run` | All unit tests pass |

---

## M. Cleanup and Reset

![Cleanup and Reset](assets/contributing/c10_cleanup_and_reset.png)

Deactivate the virtual environment when finished:

```bash
deactivate
```

To remove only disposable local test/build caches (safe; does **not** touch `data/`, `knowledge/`, `models/`, or `backups/`):

```powershell
# Windows (PowerShell)
Remove-Item -Recurse -Force .pytest_cache, .pytest_tmp_run, build -ErrorAction SilentlyContinue
```

```bash
# Linux / macOS (Bash)
rm -rf .pytest_cache .pytest_tmp_run build
```

> **Warning:** Never delete `data/`, `knowledge/`, `models/`, `backups/`, or Docker persistent volumes unless you intentionally want to discard your local knowledge corpus, indexes, model cache, or recovery snapshots.

---

## N. Further Documentation

- [Documentation Index](docs/README.md)
- [Architecture Overview](docs/ARCHITECTURE.md)
- [Unified Skill Guide (`aekb-engineering`)](docs/skills/UNIFIED_SKILL.md)
- [Installation Guide](docs/user-guide/INSTALLATION.md) & [Quickstart Guide](docs/user-guide/QUICKSTART.md)
- [Adding Local Knowledge](docs/user-guide/ADDING_KNOWLEDGE.md)
- [Configuring Models](docs/user-guide/CONFIGURING_MODELS.md) & [Configuring Databases](docs/user-guide/CONFIGURING_DATABASES.md)
- [MCP Setup: Codex](docs/mcp/SETUP_CODEX.md) | [Antigravity](docs/mcp/SETUP_ANTIGRAVITY.md) | [Generic Client](docs/mcp/GENERIC_CLIENT.md)
- [Remote API Deployment](docs/runtime/REMOTE_API_DEPLOYMENT.md)
- [Development Guide](docs/developer-guide/DEVELOPMENT.md) & [Testing and Release Guide](docs/developer-guide/TESTING_AND_RELEASE.md)
- [Security Policy](SECURITY.md) & [License (Apache-2.0)](LICENSE)
