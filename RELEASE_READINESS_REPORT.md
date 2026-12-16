# AEKB V3.7 — Public Release Readiness Report

**Status:** **STAGING PACKAGE READY — HOLD PUBLIC PUSH PENDING LEGAL & SECURITY SIGN-OFF**

---

## 1. Exact Source & Base Identity

| Artifact / Binding | Verified Identity |
|---|---|
| Target Repository | `https://github.com/Kyrollo/AEKB` (not pushed) |
| Source Worktree | `<workspace-parent>\.aekb_v37_remediation_worktree` (unmodified) |
| Git Base Commit | `6ebff6cca80213a3af258ad09684fef6dcc839b7` (`aekb-v3.7-remediation-20261215`) |
| Closure Report SHA-256 | `99ed8f3bc3b2b46bb80c1e5acf69eb3d3e06722815c28519effc21e49a9acd0e` |
| Verified Docker Image | `sha256:5eb75f56fb2d36c58752aef3f7639679f88d9a65ebb740c1d9f605e876081240` |
| Release Staging Directory | `<workspace-parent>\aekb-v3.7-release-staging` |

---

## 2. Final Staging Directory Tree

```text
aekb-v3.7-release-staging/
├── .dockerignore
├── .env.example
├── .gitignore
├── CONTRIBUTING.md
├── pyproject.toml
├── README.md
├── RELEASE_READINESS_REPORT.md
├── requirements-lock.txt
├── SECURITY.md
├── docker/
│   ├── docker-compose.yml
│   ├── Dockerfile
│   └── requirements-runtime.lock
├── docs/
│   ├── product/
│   │   ├── AGENT_SETUP.md
│   │   ├── QUICKSTART.md
│   │   └── TROUBLESHOOTING.md
│   └── runtime/
│       ├── CROSS_PLATFORM_SETUP.md
│       ├── REMOTE_API_DEPLOYMENT.md
│       ├── SECURITY_AND_LICENSING_POLICY.md
│       └── TROUBLESHOOTING_AND_RESUME.md
├── examples/
│   ├── mcp_config.example.json
│   ├── quickstart.py
│   └── seed_demo.py
├── schemas/
│   ├── aekb_error.v1.schema.json
│   ├── evidence_bundle.v1.schema.json
│   ├── g5_curated_claims.schema.json
│   ├── pack_manifest.v1.schema.json
│   ├── runtime_health.v1.schema.json
│   └── source_ref.v1.schema.json
├── scripts/
│   ├── doctor.py
│   ├── install.ps1
│   ├── install.sh
│   └── pipeline/
│       ├── build_search_index.py
│       ├── grounding_engine.py
│       └── registry_db.py
├── skills/
│   ├── aekb-engineering/
│   └── aekb-knowledge-maintainer/
├── src/
│   └── aekb/
└── tests/
    └── unit/
        ├── test_public_quickstart.py
        └── test_release_support.py
```

---

## 3. Included vs. Excluded File Categories

### Included
- **Core Application (`src/aekb/`)**: Full V3.7/V3.6 retrieval, FastAPI `/v1` API, MCP server, CLI, SDK, workspace/portable installers, and governance modules. Staging-only sanitization removed personal `<user-home>\...` paths from `config.py` and `acquisition/catalog_parser.py`, added `AEKB_MODELS_DIR` override support in `config.py`, added `FastAPI` `lifespan` cleanup in `api/app.py`, and added a `scripts/pipeline` path fallback in `retrieval/orchestrator.py`.
- **Runtime Pipeline (`scripts/pipeline/`)**: Only the 3 runtime modules required by `Dockerfile` (`build_search_index.py`, `grounding_engine.py`, `registry_db.py`).
- **Contracts & Skills**: `schemas/*.json` and `skills/` (`aekb-engineering`, `aekb-knowledge-maintainer`).
- **Dependencies & Docker**: `pyproject.toml`, `docker/requirements-runtime.lock` (73 pinned Linux runtime packages), `requirements-lock.txt`, `docker/Dockerfile`, `docker/docker-compose.yml`, `.dockerignore`.
- **Developer & User Experience**: `scripts/install.ps1`, `scripts/install.sh`, `scripts/doctor.py`, `.env.example`, `examples/seed_demo.py`, `examples/quickstart.py`, `examples/mcp_config.example.json`, `README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `.gitignore`, and user-facing `docs/`.
- **Minimal Public Tests**: `tests/unit/test_public_quickstart.py` and `tests/unit/test_release_support.py`.

### Excluded
- **Internal Databases, Indexes & Vectors**: `data/` (`aekb_runtime.db`, indexes, packs), `models/` (ONNX weights), `knowledge/`, `backups/`.
- **Internal Reports, Benchmarks & Evidence**: `reports/`, `V37_FINAL_CLOSURE_REPORT(3).md`, `tests/benchmarks/`, internal `.agents/`, `.serena/`, `.pytest_cache/`, `.pytest_tmp/`.
- **Experimental / Historical Scripts & Docs**: Non-runtime `scripts/pipeline/*.py`, `scripts/maintenance/`, `scripts/validate/`, `docs/historical/`, `docs/product/start-here/`.

---

## 4. Installation Instructions

- **Windows (PowerShell):** `powershell -ExecutionPolicy Bypass -File scripts\install.ps1`
- **Linux / macOS (Bash):** `bash scripts/install.sh`
- **Docker Compose:** `cp .env.example .env && docker compose -f docker/docker-compose.yml up -d --build`
- **Synthetic Quickstart Demo:** `.venv\Scripts\python.exe examples\quickstart.py` (or `.venv/bin/python examples/quickstart.py`)
- **Health / Doctor:** `python scripts/doctor.py` or `python -m aekb.cli health`

---

## 5. Verification Results (Staging)

| Check | Command | Outcome |
|---|---|---|
| Doctor check | `python scripts\doctor.py` | **PASSED** (exit 0; Python `3.12.10`, reports `search_db_exists: false` honestly when no index mounted) |
| CLI health | `python -m aekb.cli health` | **PASSED** (exit 0; JSON `RuntimeHealth` contract emitted) |
| Synthetic Quickstart | `python examples\quickstart.py` | **PASSED** (`"support_state": "direct"`, `"item_count": 1`, `"top_title": "Transactional Outbox Pattern"`) |
| Public Unit Suite | `pytest tests/unit -v` | **PASSED** (`10 passed in 1.23s`, 0 failed, 0 skipped) |
| Docker API Startup | `docker run -d --rm -p 18765:8765 sha256:5eb75f56... python -m aekb.cli serve-api --host 0.0.0.0 --port 8765` | **PASSED** (`/health` -> `{"status":"ok","service":"aekb"}`, `/ready` -> `200 OK`) |
| Secret & Personal Path Scan | PowerShell `Select-String` + extension audit across all staging files | **PASSED** (`ZERO_HITS`; zero `.db`, `.npy`, `.npz`, `.onnx`, `.env`, `.pem`, `.key`) |

---

## 6. Security, Licensing, and Remaining Blockers

1. **First-Party License Missing (Legal Blocker):** `pyproject.toml` intentionally omits a `license` field and no `LICENSE` file is included. Legal approval is required before making `https://github.com/Kyrollo/AEKB` public.
2. **Third-Party Native / Copyleft Notices:** Per `V37_FINAL_CLOSURE_REPORT.md`, the Linux runtime closure (`docker/requirements-runtime.lock` + Debian 13.8 base) includes 40 bundled `.so` libraries across `numpy`, `pillow`, `psycopg-binary`, and `scipy`, plus LGPL/GPL/MPL components in the OS/runtime SBOM requiring legal notice clearance.
3. **Container OS CVEs:** Offline Trivy scan on `sha256:5eb75f56...` reported 0 CRITICAL, 0 Python CVEs, 0 secrets, and 48 HIGH across 12 Debian 13.8 packages with 0 upstream `FixedVersion` available; Security Owner risk acceptance and DAST/ZAP sign-off remain pending.
4. **External Evaluation Gates:** G5 (human-adjudicated claims) and G6 (blinded unseen confirmatory evaluation) remain pending external human review per the closure report.
