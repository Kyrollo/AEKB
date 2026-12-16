---
name: aekb-knowledge-maintainer
description: Manage AEKB Knowledge Factory ingestion, licensing/rights gates, Knowledge Pack packaging/verification, retrieval benchmarking, and atomic V3.6/V3.7 index switching/rollback. Activate ONLY when maintaining, updating, verifying, or debugging the AEKB corpus, Knowledge Packs, ingestion pipelines, or search index versions. Do NOT activate for application feature development or general coding tasks.
---

# AEKB Knowledge Maintainer

This skill governs corpus maintenance, Knowledge Pack lifecycle operations, retrieval quality benchmarking, and safe index promotions. Application coding, system architecture, and feature debugging belong to `aekb-engineering`, not this skill.

## When to Activate

Activate `aekb-knowledge-maintainer` only for:
- Registering external or local engineering sources and running the AEKB Knowledge Factory ingestion pipeline.
- Auditing source licensing, redistribution rights, and quarantine/SSRF boundaries.
- Building, installing, verifying, updating, or removing Knowledge Packs (`core`, `standard`, `full`).
- Running V3.6/V3.7 retrieval evaluation suites, PDF page-provenance audits, and index promotion or rollback.

## Core Maintainer Workflows

### 1. Corpus Onboarding & Incremental Ingestion
- Register sources with explicit `rights_metadata` (`evaluate_item_rights`). Never ingest `restricted` or `preview_only` sources.
- Validate URLs through AEKB's SSRF guard (block private/loopback/link-local IP ranges and unsafe redirects).
- Run checkpointed extraction (`PDF` with `PyMuPDF` page markers, `EPUB` with zip-slip checks, `HTML`, `Markdown`) followed by sanitization and selective index update:
  - `aekb sources list`
  - `aekb ingest run --source <path_or_url> --source-id <id> --target-pack <pack_dir>`

### 2. Knowledge Pack Lifecycle
- Inspect pack size, compatibility, and checksums:
  - `aekb packs list`
  - `aekb packs info <pack_id>`
  - `aekb packs verify <pack_id>`
  - `aekb packs install <archive_or_dir>`
  - `aekb packs remove <pack_id>`
- Always verify SHA-256 checksums, SQLite `passages` integrity, and embedding spec compatibility (`model_id`, `dimension`, `query_prefix`) before using a pack offline.

### 3. Safe Index Promotion & Rollback
- Never mutate protected V3.6 stores or unactivated benchmark splits.
- Run retrieval benchmarks on `dev`/`val` for tuning before touching held-out verification.
- Promote or roll back atomically via `ACTIVE_INDEX.json` (which refuses degraded/corrupt candidates and keeps transition history):
  - `aekb health --json`
  - Maintain `V3_6` ready as deterministic fallback whenever `V3_7` verification fails or `.BUILDING` is present.

## Operational References

- Source rights, SSRF checks & checkpointed ingestion: [ingestion-and-rights.md](./references/ingestion-and-rights.md)
- Knowledge Packs & index operations: [packs-and-index-operations.md](./references/packs-and-index-operations.md)
