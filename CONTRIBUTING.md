# Contributing to AEKB

**Author / Maintainer:** [Kerollos Mansour](https://github.com/Kyrollo)

Thank you for contributing to AEKB.

## Development Setup

Windows:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -WithDev
```

Linux / macOS:
```bash
WITH_DEV=1 bash scripts/install.sh
```

## Running Unit Tests

```powershell
.venv\Scripts\python.exe -m pytest tests/unit -v
```

## Guidelines

- Keep changes minimal, typed, and tested.
- Never commit `.env`, API tokens, credentials, local SQLite databases (`*.db*`), vector files (`*.npy`, `*.npz`), ONNX weights (`*.onnx`), backups, or copyrighted corpus files.
- Preserve versioned `EvidenceBundle` and JSON schema contracts under `schemas/`.
- Keep the unified Skill under `skills/aekb-engineering/` clean, concise, and portable (no machine-specific absolute paths).
