# AEKB V3.7 — Final Consolidation & Staging Acceptance Report

**Decision:** **CANONICAL DIRECTORY VERIFIED — HOLD PUBLIC PUSH PENDING LEGAL & SECURITY SIGN-OFF**

---

## 1. Source Identity & Verified Backup

| Item | Verified Value |
|---|---|
| Canonical Directory | `<workspace-parent>\AEKB` |
| Source Worktree (Unmodified) | `<workspace-parent>\.aekb_v37_remediation_worktree` |
| Source Git Base | `6ebff6cca80213a3af258ad09684fef6dcc839b7` (`aekb-v3.7-remediation-20261215`) |
| Closure Report SHA-256 | `99ed8f3bc3b2b46bb80c1e5acf69eb3d3e06722815c28519effc21e49a9acd0e` |
| Verified Remediation Docker Image | `sha256:5eb75f56fb2d36c58752aef3f7639679f88d9a65ebb740c1d9f605e876081240` |
| Staging-Built Docker Image | `aekb:staging-acceptance` (config `sha256:a25224e0583c4e996cea1f5474af97fc3b8c80d82971f9b80a34221c88516111`) |
| Verified Backup Archive | `<workspace-parent>\backups\aekb-v3.7-release-staging-backup-20261216.zip` |
| Verified Backup SHA-256 | `2094EA2D6E6F4E6B3CD643F132FEFA8E27569F12AFFF9C7860CADFDE5AA7C8C0` |

---

## 2. Audit Summary (Staging vs. Verified V3.7 Worktree)

- **Source Diff Audit:** Only 4 files in `src/` differ from `.aekb_v37_remediation_worktree`, strictly for public release hygiene and configurability:
  1. `src/aekb/config.py`: Removed personal `<user-home>\...` path from `LEGACY_AEKB_ROOTS`; added `AEKB_MODELS_DIR` override.
  2. `src/aekb/acquisition/catalog_parser.py`: Replaced personal `<user-home>\Downloads\...` default path with relative `data/manifests/AEKB_ALL_BOOKS_DOWNLOAD_FULL_DIRECT_LINKS.md`.
  3. `src/aekb/api/app.py`: Added FastAPI `lifespan` handler to close `store`/`registry` cleanly on shutdown.
  4. `src/aekb/retrieval/orchestrator.py`: Added fallback to package-relative `scripts/pipeline` when `settings.root_dir / "scripts" / "pipeline"` does not exist (enabling demo/isolated `AEKBSettings(root_dir=...)`).
- **Missing / Extra Runtime Files:** `0` missing runtime files, `0` unexpected extra files.
- **Lockfiles & Docker:** `pyproject.toml`, `docker/requirements-runtime.lock` (73 pinned Linux runtime packages), `requirements-lock.txt`, and `docker/Dockerfile` match the verified worktree.

---

## 3. Clean Install & Acceptance Test Results

| Check | Environment | Outcome |
|---|---|---|
| Clean Windows Install (`scripts/install.ps1`) | Fresh temp dir `%TEMP%\aekb_clean_install_test`, Python `3.12.10` | **PASSED** (`pip check` clean, `doctor.py` exit 0, `quickstart.py` -> `support_state: direct`) |
| Clean Linux Install (`scripts/install.sh`) | Fresh `python:3.12-slim-trixie` container (`/tmp/aekb_linux`), Python `3.12.16` | **PASSED** (`pip check` clean, `doctor.py` exit 0, `quickstart.py` -> `support_state: direct`; UTF-8 BOM + CRLF on `install.sh` subsequently fixed in staging/canonical) |
| Docker Build from Staging | `docker build -f docker/Dockerfile -t aekb:staging-acceptance` | **PASSED** (`aekb-0.1.0` wheel built, `pip check` clean, `aekb:staging-acceptance` created) |
| Docker API (Empty Mount) | `aekb:staging-acceptance` on port `18767` with zero mounted data | **PASSED** (`/health` -> `ok`, `/ready` -> `not_ready`, `degraded: true`) |
| Docker API (Synthetic Demo) | `aekb:staging-acceptance` on port `18766` with synthetic demo DB | **PASSED** (`/health` -> `ok`, `/ready` -> `ready`, `/v1/evidence/search` -> `support_state: direct`, `count: 1`, `top: Transactional Outbox Pattern`) |
| Staged Package Unit Tests | `pytest tests/unit -v` in staging | **PASSED** (`10 passed in 1.63s`, 0 failed, 0 skipped) |
| Regression Tests Against Staged `src/` | 9 unit test files from `.aekb_v37_remediation_worktree` with `PYTHONPATH=staging/src` | **50 passed, 10 failed** in `23.10s` (all 10 failures due to absent internal `data/indexes/v3_7`, `source_registry.db`, or `reports/runtime/` fixtures — 0 code regressions). *Note: The full 294-test isolated suite was NOT re-run against the 4 staging-only edits.* |

---

## 4. Folder Consolidation Mapping

See `CONSOLIDATION_MANIFEST.json` for the machine-readable mapping of all retained and excluded folders. All original worktrees (`.aekb_v37_remediation_worktree`, `.aekb_candidate_worktree`, `.aekb_wp05_remediation_worktree`) and `aekb-v3.7-release-staging` remain preserved on disk.

---

## 5. Remaining Blockers Before Public Release

1. **Licensing:** `pyproject.toml` omits `license` and no `LICENSE` file is included; legal clearance and third-party `.so` / LGPL / GPL / MPL notice review are required.
2. **Security Sign-Off:** Debian 13.8 base OS CVEs (48 HIGH, 0 CRITICAL, 0 Python CVEs, 0 fixable upstream in `sha256:5eb75f56...`) and DAST/ZAP sign-off remain pending Security Owner disposition.
3. **Evaluation Gates:** External human review for G5/G6 remains pending per `V37_FINAL_CLOSURE_REPORT.md`.
