# Contributing to AEKB

Thank you for your interest in contributing to AEKB.

## Development Setup

Windows:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -WithDev
```

Linux / macOS:
```bash
WITH_DEV=1 bash scripts/install.sh
```

## Running Public Tests

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_public_quickstart.py tests/unit/test_release_support.py tests/unit/test_workspace_long_paths.py tests/unit/test_evidence_validator.py tests/unit/test_w1_contracts_and_index_config.py tests/unit/test_w6_security_and_isolation.py
```

## Guidelines

- Keep changes minimal, typed, and well-tested.
- Never commit `.env`, API tokens, credentials, local databases (`*.db`), vector files (`*.npy`, `*.npz`), or copyrighted corpus files.
- Preserve versioned `EvidenceBundle` and JSON schema contracts under `schemas/`.
