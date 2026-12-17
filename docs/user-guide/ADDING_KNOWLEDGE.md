# Adding Local Knowledge

**Maintainer:** Kerollos Mansour  
**Verification Notice:** CLI ingestion commands are documented from `src/aekb/cli.py`; post-consolidation runtime execution is **DEFERRED — NOT RUN** in this file-only phase.

## Local Corpus Boundary

Store your own permitted documentation, books, and standards under `knowledge/`. Never commit copyrighted or private corpora to public Git (`.gitignore` excludes `knowledge/`).

## Ingesting Local Documents (Illustrative / Deferred)

Install optional ingestion extras (`pip install -e ".[ingestion]"`), then run:

```powershell
.venv\Scripts\python.exe -m aekb.cli ingest .\knowledge\my-docs --category engineering
```

- Supported optional parsers in `pyproject.toml` `[project.optional-dependencies].ingestion`: `pymupdf`, `pypdf`, `filetype`, `EbookLib`, `markitdown`, `rapidocr-onnxruntime`.
- Verify source registry and index status afterward via `aekb health` or `aekb sources`.
