# Development Guide

**Maintainer:** Kerollos Mansour

## Project Layout (`E:\AEKB Skill\`)

- `src/aekb/` — core Python package (`api`, `mcp`, `retrieval`, `governance`, `ingestion`, `packs`, `adapters`, `domain`, `services`)
- `scripts/` — installers (`install.ps1`, `install.sh`), `doctor.py`, `pipeline/`, `maintenance/`
- `schemas/` — versioned JSON contracts (`*.v1.schema.json`)
- `tests/` — unit, integration, and benchmark suites
- `examples/` — self-contained synthetic `quickstart.py`
- `docker/` — `Dockerfile` and `docker-compose.yml`
- `docs/` — architecture, user guides, MCP setup, security, benchmarks, and `docs/assets/`

## Code Quality & Conventions

- Keep changes minimal, typed, and tested; preserve `schemas/` contracts.
- Never commit `.env`, API tokens, local SQLite DBs (`*.db*`), vectors (`*.npy`, `*.npz`), ONNX weights (`*.onnx`), or copyrighted corpus files.
- See [CONTRIBUTING.md](../../CONTRIBUTING.md) for dev setup commands (deferred in this file-only phase).
