# Quickstart Guide (Synthetic Demo)

**Maintainer:** Kerollos Mansour  
**Verification Notice:** Commands below are documented from `examples/quickstart.py` and `v0.1.0-preview.1`; post-consolidation runtime execution is **DEFERRED — NOT RUN** in this file-only phase.

## Run the Self-Contained Demo

The public repository does not bundle private books, pre-built indexes, or ONNX weights. `examples/quickstart.py` creates a temporary SQLite FTS5/BM25 database, runs a synthetic query, prints structured `EvidenceBundle` output, and cleans up its temporary directory.

```powershell
# Windows
.venv\Scripts\python.exe examples\quickstart.py
```

```bash
# Linux / macOS
.venv/bin/python examples/quickstart.py
```

## Health & CLI Check (Illustrative / Deferred)

```powershell
.venv\Scripts\python.exe scripts\doctor.py
.venv\Scripts\python.exe -m aekb.cli health
```
