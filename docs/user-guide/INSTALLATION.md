# Installation Guide

**Maintainer:** Kerollos Mansour  
**Verification Notice:** Commands below reflect `scripts/install.ps1`, `scripts/install.sh`, and `v0.1.0-preview.1`; post-consolidation runtime execution is **DEFERRED — NOT RUN** in this file-only phase.

## Requirements

- **Python:** `3.11+` (previously verified on Windows 11 `x64` Python `3.12.10` and Docker `python:3.12-slim-trixie` `x64`)
- **RAM:** 2 GB+ for BM25/SQLite (`V3_6`); 4 GB+ recommended for `V3_7` dense ONNX

## Windows (PowerShell)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

With development/ingestion extras:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -WithDev
```

## Linux / macOS (Bash)

```bash
bash scripts/install.sh
```

> *Platform note:* Linux execution was previously verified inside `python:3.12-slim-trixie` Docker; native macOS execution has not been verified.
