# Testing and Release Guide

**Author / Maintainer:** Kerollos Mansour  
**Version:** `1.0.0`

## Running Tests

```powershell
.venv\Scripts\python.exe -m pytest tests/unit -v
```

## Release Checklist

- Verify `pyproject.toml`, `src/aekb/__init__.py`, `CHANGELOG.md`, `release-notes/v1.0.0.md`, and `LICENSE` (`Copyright 2026 Kerollos Mansour`, Apache-2.0).
- Build distribution artifacts (`python -m build`) and generate `SHA256SUMS`.
- Run clean-environment wheel install, `scripts/doctor.py`, `examples/quickstart.py`, `aekb.cli health`, MCP handshake, and secret/link scans.
