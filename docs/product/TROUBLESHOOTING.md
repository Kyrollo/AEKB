# Troubleshooting & Recovery Guide

## 1. Run Diagnostics First

```powershell
.venv\Scripts\python.exe -m aekb.cli health
.venv\Scripts\python.exe -m aekb.cli doctor C:\path\to\project
```

`doctor` checks four layers:
1. Portable Skill validation (`SKILL.md` frontmatter, line count `<= 250`, no forbidden tokens).
2. Project-local MCP configuration (`aekb.mcp.server` entry present).
3. Subprocess invocation of `query_aekb.py health`.
4. Bound Knowledge Pack SHA-256 and vector dimension checks (`packs verify`).

## 2. Common Issues

- **`Conflict detected in locally modified AEKB-managed files` during `aekb update`**:
  `PortableAEKBInstaller.update()` computes SHA-256 checksums of all AEKB-managed files recorded at install time. If you edited a managed file (e.g., `SKILL.md`), AEKB copies your modified file to `<target>/.aekb-backups/<timestamp>/` before aborting. Inspect the backup diff and rerun with `--force` if you want to restore canonical files.
- **V3.7 falls back to V3.6 (`degraded: true` or `fallback_used: true`)**:
  Check `aekb health` for `fallback_reasons`. Common causes:
  - Missing or incomplete `data/indexes/v3_7/` artifacts or leftover `.BUILDING` sentinel.
  - Missing local ONNX model cache under `models/` while offline (`HF_HUB_OFFLINE=1` / `TRANSFORMERS_OFFLINE=1`).
- **Strict Offline Verification Fails with Model Download Error**:
  Warm the BGE cache once (`BAAI/bge-small-en-v1.5`) into `models/` while online, verify `.venv\Scripts\python.exe -m aekb.cli packs verify aekb-core-v1`, then enable offline flags:
  ```powershell
  $env:HF_HUB_OFFLINE = "1"
  $env:TRANSFORMERS_OFFLINE = "1"
  ```
- **Protected Directories / Safety Errors (`Refusing to mutate global agent directory`)**:
  `aekb install`, `update`, and `uninstall` intentionally block `~/.gemini`, `~/.claude`, `~/.codex`, path traversal (`..`), symlinks/junctions, and AEKB's own repository root. Pass an explicit user project folder instead.
- **API Startup Refusal (`Refusing to bind AEKB API to non-loopback host` or Placeholder Token Error)**:
  No-token mode is restricted to loopback (`127.0.0.1`, `::1`, `localhost`). Docker Compose and any non-loopback bind require a strong, non-placeholder `AEKB_API_TOKEN` of at least `32` characters. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"` and set `AEKB_API_TOKEN` in `.env`.
- **`/docs`, `/redoc`, or `/openapi.json` returns HTTP `404` in Docker or Remote Mode**:
  Expected behavior on any non-loopback bind (`0.0.0.0`, `::`, LAN IP, or hostname). Interactive Swagger/ReDoc/OpenAPI endpoints are enabled only when AEKB binds to loopback (`127.0.0.1`, `::1`, `localhost`).

## 3. Rollback & Platform Backups

- **Index Rollback (`V3_7 -> V3_6`)**: Programmatic rollback is implemented by `rollback_active_index(settings)` in [`src/aekb/retrieval/index_config.py`](../../src/aekb/retrieval/index_config.py#L477-L488) (`V3_6` remains active default unless `ACTIVE_INDEX.json` was explicitly created; see also [Troubleshooting, Resume, and Repair Guide](../runtime/TROUBLESHOOTING_AND_RESUME.md)).
- **Platform Runtime Backups**:
  ```powershell
  .venv\Scripts\python.exe -m aekb.cli backup --label pre-upgrade
  .venv\Scripts\python.exe -m aekb.cli restore backups\<backup_folder>
  ```
