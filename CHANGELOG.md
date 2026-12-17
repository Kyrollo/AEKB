# Changelog

All notable changes to AEKB are documented in this file.

## [1.0.0] — Candidate Release (`AEKB v1.0.0 — Agent Engineering Knowledge Base`)

### Changed
- Consolidated the project into the single canonical root `E:\AEKB Skill\`.
- Unified all Agent Skills (`aekb-engineering` + `aekb-knowledge-maintainer`) into one comprehensive Skill under `skills/aekb-engineering/` with organized references and portable CLI bridge.
- Updated package and release metadata to `1.0.0`, `Copyright 2026 Kerollos Mansour`, and `Apache-2.0` (`LICENSE`, `pyproject.toml`, `src/aekb/__init__.py`).
- Organized public branding, architecture diagrams, and genuine application screenshots under `assets/logo/`, `assets/diagrams/`, and `assets/screenshots/`.
- Expanded documentation under `docs/` covering architecture, installation, quickstart, unified Skill usage, CLI, MCP, HTTP API, configuration, data/models, Docker, security transparency, and troubleshooting.
- Hardened `.gitignore` to exclude private corpora, SQLite databases, vectors, ONNX weights, `.venv`, secrets, backups, and internal reports.

### Security & Governance Disclosures
- Project-owned material is licensed under Apache License 2.0 (`Copyright 2026 Kerollos Mansour`). Third-party dependencies, models, and user-ingested documents retain their own licenses.
- Independent third-party security assessment and Active DAST have **not** been performed; 198 Debian `13.8` base-OS package-level findings remain unresolved in the container base image. Publication of `v1.0.0` requires explicit owner disposition.
