# Knowledge Ingestion Pipeline

**Maintainer:** Kerollos Mansour

![Knowledge Ingestion Pipeline](../../assets/diagrams/03_Knowledge_Ingestion_Pipeline.png)

## Overview

AEKB's ingestion subsystem (`src/aekb/ingestion/`) processes local documentation, standards, technical books, and code examples into normalized chunks, source registry metadata, and FTS5/vector indexes.

## Key Safeguards

- **Archive Safety (`safe_extract_archive`):** Blocks Zip-Slip, Tar-Slip, symlinks, hardlinks, and absolute paths.
- **Download Integrity:** Remote fetchers enforce HTTP(S)-only schemes, DNS resolution before connection, SSRF blocks (loopback, RFC1918, cloud metadata IPs), and exact byte-size + SHA-256 verification.
- **Untrusted Content Tagging:** Retrieved/ingested passages carry `is_agent_reasoning = false` so host agents treat corpus text as untrusted data.

## Optional Ingestion Dependencies (`pyproject.toml`)

- `pymupdf==2.2`, `pypdf>=5.0`, `filetype>=1.2`, `EbookLib>=0.18`, `markitdown>=0.1`, `rapidocr-onnxruntime>=1.4`
- HTML/code parsing: `beautifulsoup4`, `lxml`, `markdownify`, `tree-sitter`, `tree-sitter-language-pack`

> *Note:* No OCR language-coverage claim is made beyond what `rapidocr-onnxruntime` provides; runtime ingestion was not executed in this file-only consolidation phase.
