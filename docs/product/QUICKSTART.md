# AEKB Quickstart Guide

## 1. Prerequisites

- **OS:** Windows 10/11, macOS, or Linux
- **Python:** 3.11+ (full project suite verified on Windows 11 with Python `3.12.10`; POSIX path generation is unit/integration tested, native macOS and Linux runs are not yet verified)
- **Offline readiness:** Ensure local Knowledge Packs (`data/packs/`) and the cached ONNX model (`models/` -> `BAAI/bge-small-en-v1.5`) are present before going offline.

Check dependencies and runtime health.

Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m aekb.cli health
```

macOS / Linux:

```sh
./.venv/bin/python -m pip check
./.venv/bin/python -m aekb.cli health
```

## 2. Verify Installed Knowledge Packs

Run with the environment's Python: `.\.venv\Scripts\python.exe` in PowerShell or `./.venv/bin/python` on macOS/Linux.

```sh
./.venv/bin/python -m aekb.cli packs list
./.venv/bin/python -m aekb.cli packs verify aekb-core-v1
```

## 3. Connect AEKB to Your Target Project

Preview changes without touching any files:

```powershell
.venv\Scripts\python.exe -m aekb.cli install C:\path\to\project --agent antigravity --pack core --dry-run
```

Apply project-local installation (`antigravity`, `claude-code`, `codex`, `generic`, or `all`):

```powershell
.venv\Scripts\python.exe -m aekb.cli install C:\path\to\project --agent antigravity --pack core
.venv\Scripts\python.exe -m aekb.cli status C:\path\to\project
.venv\Scripts\python.exe -m aekb.cli doctor C:\path\to\project
```

> Project installation merges `"aekb"` cleanly into the project's MCP config without deleting existing servers and writes `.aekb-install.json` for deterministic updates and clean removal. Global directories (`~/.gemini`, `~/.claude`, `~/.codex`) are never touched.

## 4. Querying AEKB

Via CLI:

```powershell
.venv\Scripts\python.exe -m aekb.cli search "PostgreSQL MVCC snapshot isolation" --top-k 5
.venv\Scripts\python.exe -m aekb.cli examples "circuit breaker" --language python --top-k 3
.venv\Scripts\python.exe -m aekb.cli check-evidence "PostgreSQL serializable isolation prevents write skew"
```

Via the portable Skill fallback script inside your installed project (automatically discovers `aekb_runtime_root` from `.aekb-install.json`):

```powershell
python .agents/skills/aekb-engineering/scripts/query_aekb.py health
python .agents/skills/aekb-engineering/scripts/query_aekb.py search "HTTP 202 Idempotency-Key" --top-k 5
```

V3.7 is the active default index in this release. To explicitly select it in a POSIX shell:

```sh
AEKB_INDEX_VERSION=V3_7 ./.venv/bin/python -m aekb.cli search "OWASP ASVS OAuth PKCE" --top-k 5
```

In PowerShell, set `$env:AEKB_INDEX_VERSION = "V3_7"` before running ` .\.venv\Scripts\python.exe -m aekb.cli search ...`.

## 5. Updating & Uninstalling

```powershell
# Safe update (aborts with backup in .aekb-backups/ if locally modified; pass --force to overwrite)
.venv\Scripts\python.exe -m aekb.cli update C:\path\to\project

# Clean uninstall preserving all pre-existing user files and third-party MCP servers
.venv\Scripts\python.exe -m aekb.cli uninstall C:\path\to\project
```
