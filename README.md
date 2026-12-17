![AEKB Library Banner](assets/logo/AEKB_GitHub_Library_Banner.png)

<p align="center">
  <img src="assets/logo/AEKB_Main_Logo.png" alt="AEKB Main Logo" width="210" />
</p>

# AEKB — Agent Engineering Knowledge Base

**AEKB is a local-first engineering knowledge base and hybrid retrieval runtime that turns technical books and documentation into verifiable, source-cited evidence for AI coding agents.**

[![Version](https://img.shields.io/badge/version-1.0.0-1b6b33?style=flat-square)](release-notes/v1.0.0.md)
[![License](https://img.shields.io/badge/license-Apache--2.0-2e7d32?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-14532d?style=flat-square)](pyproject.toml)
[![Protocol](https://img.shields.io/badge/MCP-7%20public%20tools-388e3c?style=flat-square)](docs/mcp/GENERIC_CLIENT.md)
[![Active Index](https://img.shields.io/badge/active%20index-V3__7%20(hybrid)-2b8a3e?style=flat-square)](docs/architecture/HYBRID_RETRIEVAL.md)

**Author & Copyright Owner:** [Kerollos Mansour](https://github.com/Kyrollo) · **License:** Apache License 2.0 ([LICENSE](LICENSE))

---

## 1. What is AEKB?

![What is AEKB](assets/pic/cards/what_is_aekb.png)

> **What to notice:** AEKB sits *between* your raw engineering books/documentation and your AI coding agent. It does not generate answers itself—it indexes documents locally and serves structured, verifiable `EvidenceBundle` payloads to agents over MCP.

An ordinary folder full of PDFs, EPUBs, and Markdown files is **not** searchable by meaning: an AI agent cannot reliably scan hundreds of megabytes of books per prompt without blowing through its context window or guessing citations.

- **Folder of Books:** Unstructured files on disk; requires manual opening and Ctrl+F keyword hunting.
- **Searchable Knowledge Base:** Books are registered with rights/metadata, parsed into clean sections, and split into addressable passages (`passage_id`).
- **Hybrid Retrieval System:** AEKB indexes those passages in **SQLite FTS5/BM25** (exact keyword & symbol matching) and **dense vector embeddings** (`BAAI/bge-small-en-v1.5` via ONNX), fusing both rankings with **Reciprocal Rank Fusion (RRF)**.
- **AI Agent Using Retrieved Evidence:** Your coding agent (**Antigravity**, **Codex**, or any MCP/Skills client) calls AEKB's MCP tools to pull exact passages, section paths, and citations before writing code or architecture guidance.

---

## 2. Why AEKB Exists & What Problem It Solves

![Problem and Solution](assets/pic/cards/problem_and_solution.png)

> **What to notice:** AEKB addresses scattered technical references, untraceable AI answers, and privacy requirements by keeping all corpora, databases, and embeddings strictly on your local machine.

| Engineering Challenge | How AEKB Helps |
|---|---|
| **AI agents lack deep, book-level engineering detail** | Grounds agents in passages from curated engineering books, standards, and official docs. |
| **Knowledge is scattered across long PDFs, EPUBs, and docs** | Consolidates supported formats into one unified, indexed passage store. |
| **Answers lack traceable sources** | Every result includes `SourceRef` metadata (`source_id`, `passage_id`, `title`, `section_path`, `license_id`, and `page_start`/`page_end` when verified). |
| **Repeating research wastes context and time** | Agents query targeted top-k chunks on demand instead of pasting entire chapters into prompts. |
| **Private or licensed books must stay local** | Corpora, SQLite DBs, vectors, and ONNX models stay on your disk and are excluded from Git via `.gitignore`. |

> **Honest Boundary:** AEKB does **not** guarantee that retrieved text or an agent's final answer is error-free. Instead, provenance and explicit `support_state` (`direct`, `partial`, `conflicting`, `insufficient`, `out_of_scope`) make every claim auditable.

---

## 3. Who Uses AEKB & AEKB at a Glance

![AEKB at a Glance](assets/diagrams/01_AEKB_Overview.png)

*Editable SVG source:* [01_AEKB_Overview.svg](assets/diagrams/01_AEKB_Overview.svg)

> **What to notice:** Three roles collaborate without mixing responsibilities: the **Developer** asks questions and audits citations; the **Local AI Agent** decides when to search and synthesizes responses; and the **AEKB Runtime** executes local indexing and hybrid retrieval.

### Key Capabilities

- **Unified Agent Skill ([skills/aekb-engineering/](skills/aekb-engineering/)):** Single portable Skill entry point (`SKILL.md` + 10 reference guides + `scripts/query_aekb.py`) covering architecture, databases, APIs, security, testing, debugging, DevOps, AI/RAG, ingestion, and index operations.
- **Local MCP Server (`src/aekb/mcp/server.py`):** Exposes `public` (7 read-only tools), `maintainer` (10 tools), `legacy_v1` (42 tools), and `all` (52 tools) over `stdio` or `streamable_http`.
- **FastAPI HTTP API (`src/aekb/api/app.py`):** Optional `/health`, `/ready`, and `/v1/*` endpoints with constant-time Bearer token auth (`hmac.compare_digest`), non-loopback fail-closed enforcement (`>= 32` chars), security headers, and rate limiting.
- **Hybrid Retrieval & Deterministic Fallback (`src/aekb/retrieval/`):** SQLite FTS5/BM25 (`V3_6`) + `BAAI/bge-small-en-v1.5` ONNX dense vectors (`V3_7`) combined via RRF, with automatic fallback if a model or index is absent.
- **Safety & Governance Controls (`src/aekb/governance/`, `src/aekb/ingestion/`):** Untrusted-content tagging (`is_agent_reasoning: false`), SSRF-guarded remote fetchers, Zip-Slip/Tar-Slip archive protection, and approval-gated workspace hooks.

---

## 4. System Architecture

![Complete System Architecture](assets/diagrams/02_System_Architecture.png)

*Editable SVG source:* [02_System_Architecture.svg](assets/diagrams/02_System_Architecture.svg)

> **What to notice:** The dashed bottom cards honestly separate **optional extras** (`postgres`, `duckdb`, `redis`, Docker, document `ingestion`) and **disabled runtime stages** (the cross-encoder reranker is disabled; Knowledge Graph expansion is off by default in hybrid search).

| Layer | Module / Path | Responsibility | Status |
|---|---|---|---|
| **Clients & Skill** | `aekb.cli`, Antigravity, Codex, `skills/aekb-engineering/` | User CLI, MCP host agents, and portable Skill workflows | Implemented & Verified |
| **MCP Interface** | `src/aekb/mcp/server.py` | 7 `public` read-only evidence & health tools over `stdio` | Implemented & Verified |
| **HTTP API** | `src/aekb/api/app.py` | `/health`, `/ready`, `/v1/*` with Bearer auth & rate limit | Implemented & Verified |
| **Core Runtime** | `src/aekb/services/platform.py`, `src/aekb/retrieval/` | Query normalization/routing, FTS5 + BGE + RRF, validation | Implemented & Verified |
| **Ingestion Factory** | `src/aekb/ingestion/` | 22-stage checkpointed pipeline, rights gates, chunking | Implemented (Optional `[ingestion]` extra) |
| **Optional Backends** | `pyproject.toml` extras | PostgreSQL, DuckDB, Redis, Docker Compose | Optional / Config-dependent |
| **Reranker** | `v37_engine.py` | Cross-encoder reranking (`reranker_enabled: false`) | **Disabled** |

---

## 5. Book & Document Lifecycle (Ingestion Pipeline)

![Book and Document Lifecycle](assets/diagrams/03_Book_Document_Lifecycle.png)

*Editable SVG source:* [03_Book_Document_Lifecycle.svg](assets/diagrams/03_Book_Document_Lifecycle.svg)

> **What to notice:** Raw books and derived indexes are strictly separated. Every source passes through rights/license validation and file integrity checks before entering the searchable index.

### 5.1 Finding, Registering & Respecting Rights

- **Discovery & Acquisition (`src/aekb/acquisition/`, `src/aekb/ingestion/factory.py`):** AEKB supports registering local permitted files (`aekb book`, `aekb ingest`) and SSRF-safe fetching from explicitly allowed open-license URLs (blocking loopback, private RFC1918, and cloud metadata IPs).
- **Copyright & Licensing:** AEKB **never** implies that every book can be downloaded freely. Each source records `source_id`, `title`, `authors`, `edition`, `official_url`, `license`, and 7-field `rights_status` in `source_registry.db`.
- **Deduplication & Completeness:** Sources are hashed and checked by `verify_file_integrity_and_completeness` (`src/aekb/ingestion/pipeline.py`); zero-byte or truncated files are flagged `downloaded_unverified` and quarantined from authoritative recommendations.

### 5.2 Supported Document Formats & OCR

Verified handlers in `src/aekb/ingestion/factory.py` and `pyproject.toml` (`[ingestion]` extra):

| Format | Handler | Notes |
|---|---|---|
| **PDF** (`.pdf`) | `pymupdf` / `pypdf` | Extracts text with page attribution (`page_attribution.py`) |
| **EPUB** (`.epub`) | `EbookLib` | Parses book chapters and metadata |
| **Markdown** (`.md`) | Native heading parser | Splits cleanly by `#`–`####` section hierarchy |
| **HTML** (`.html`, `.htm`) | `beautifulsoup4` / `lxml` / `markdownify` | Strips markup and normalizes text |
| **Scanned PDFs (Optional OCR)** | `rapidocr-onnxruntime` | Optional only when `[ingestion]` extra is installed; passages with OCR confidence `< 0.72` are marked `partially_processed` and quarantined |

### 5.3 Pipeline Stages (`src/aekb/ingestion/pipeline.py`)

`01_discovery` → `02_candidate_normalization` → `03_deduplication_and_edition` → `04_rights_and_access_validation` → `05_acquisition` → `06_file_integrity` → `07_completeness_verification` → `08_format_normalization` → `09_structural_parsing` → `10_ocr_if_appropriate` → `11_chapter_segmentation` → `12_metadata_extraction` → `13_concept_entity_extraction` → `14_pattern_practice_extraction` → `15_relationship_extraction` → `16_provenance_alignment` → `17_quality_validation` → `18_full_text_indexing` → `19_vector_embedding` → `20_knowledge_graph_update` → `21_retrieval_benchmark_update` → `22_ingestion_report`.

---

## 6. Storage Architecture & Where Knowledge Lives

![Storage Architecture](assets/diagrams/04_Storage_Architecture.png)

*Editable SVG source:* [04_Storage_Architecture.svg](assets/diagrams/04_Storage_Architecture.svg)

> **What to notice:** AEKB does **not** use an external vector database (no Pinecone, Milvus, or Qdrant server required). Embeddings are stored locally as NumPy/mmap artifacts alongside SQLite FTS5.

| Directory / File | Contents | Preserved vs. Regenerable |
|---|---|---|
| `knowledge/` | Original books, technical docs, papers, standards | **Preserved** (never overwritten; gitignored) |
| `data/databases/source-registry/source_registry.db` | Registered books, editions, licenses, rights | **Preserved** (gitignored) |
| `data/databases/search/library_search.db` | SQLite passages & FTS5 full-text tables | **Regenerable** from corpus (gitignored) |
| `data/indexes/ACTIVE_INDEX.json` | Atomic pointer to active index (`V3_7` or `V3_6`) | **Preserved** runtime pointer (gitignored) |
| `data/indexes/v3_7_candidate/` | `MANIFEST_V3_7.json` (SHA-256), FTS5 DB, dense vectors | **Regenerable** & SHA-256 verified (gitignored) |
| `data/runtime/aekb_runtime.db` | Project plans, ADRs, approvals, checkpoints, audit log | **Preserved** (gitignored) |
| `models/embeddings/bge-small-en-v1.5/` | Local ONNX embedding model cache | **Re-downloadable** / cached locally (gitignored) |

---

## 7. How Retrieval & Hybrid Search Work

![Retrieval Engine (Hybrid Search)](assets/diagrams/05_Hybrid_Retrieval.png)

*Editable SVG source:* [05_Hybrid_Retrieval.svg](assets/diagrams/05_Hybrid_Retrieval.svg)

> **What to notice:** Every query runs **two complementary retrieval paths in parallel**—exact keyword matching (**FTS5/BM25**) and semantic meaning matching (**BGE dense vectors**)—and merges them with **Reciprocal Rank Fusion (RRF)**. The cross-encoder reranker is **disabled**, and Knowledge Graph expansion is **off by default** in hybrid search.

1. **Query Processing (`query_normalizer.py`, `query_router.py`):** Normalizes the question, extracts exact code/camelCase symbols, and classifies the query route.
2. **Keyword Retrieval (SQLite FTS5 / BM25):** Matches exact terminology (e.g., `"Transactional"`, `"Outbox"`, SQL/API identifiers) and ranks by BM25 term relevance.
3. **Semantic Retrieval (`BAAI/bge-small-en-v1.5`):** Encodes the query into a 384-dimensional vector using local ONNX (`fastembed` + `onnxruntime`) and scores cosine similarity against memory-mapped passage vectors—finding relevant passages even when synonyms or phrasing differ.
4. **Hybrid Fusion (RRF):** Reciprocal Rank Fusion combines both ranked lists so passages strong in *either* exact terms or semantic meaning surface near the top, while `evidence_selector.py` enforces per-source and per-chapter diversity caps.
5. **Evidence Validation & Sanitization (`evidence_validator.py`):** Calibrates `support_state` and tags every passage with `untrusted_source_notice` and `sanitized: true` (`is_agent_reasoning: false`).

---

## 8. Evidence, Citations & Provenance

![Evidence and Provenance](assets/diagrams/09_Evidence_Provenance.png)

*Editable SVG source:* [09_Evidence_Provenance.svg](assets/diagrams/09_Evidence_Provenance.svg)

> **What to notice:** AEKB never strips attribution. Every passage in an `EvidenceBundle` links back to a `SourceRef` with `source_id`, `passage_id`, `section_path`, `license_id`, `rights_status`, and `page_start`/`page_end` (when `page_verified` is `true`).

### Live Output Example (`EvidenceBundle`)

![AEKB EvidenceBundle and SourceRef Provenance](assets/screenshots/04_evidence_bundle_provenance.png)

---

## 9. Local Agent & MCP Integration (Antigravity & Codex)

![Local Agent and MCP Integration](assets/diagrams/06_Local_Agent_MCP_Integration.png)

*Editable SVG source:* [06_Local_Agent_MCP_Integration.svg](assets/diagrams/06_Local_Agent_MCP_Integration.svg)

> **What to notice:** AEKB runs locally via `.venv\Scripts\python.exe -m aekb.mcp.server` (with `AEKB_ROOT` set to your repo root and `AEKB_MCP_SURFACE=public`). It exposes **7 read-only MCP tools** and never calls external LLMs itself.

### The 7 `public` MCP Tools (`src/aekb/mcp/server.py`)

| Tool Name | Key Parameters | Purpose |
|---|---|---|
| `aekb_search_evidence` | `query`, `top_k=6`, `mode="hybrid"`, `domain`, `source_type`, `author`, `edition` | Hybrid search returning a grounded `EvidenceBundle`. |
| `aekb_get_source` | `source_id` | Retrieve canonical `SourceRef` attribution, rights status, and passage counts. |
| `aekb_get_passage` | `passage_id`, `context_window=1` | Fetch a verified passage with adjacent same-source context chunks. |
| `aekb_find_examples` | `topic`, `language`, `domain`, `top_k=5` | Retrieve concrete implementation patterns and code examples. |
| `aekb_get_related_evidence` | `target`, `top_k=5` | Retrieve graph-linked entities and related evidence for a `passage_id` or concept. |
| `aekb_check_evidence` | `claim`, `passage_ids`, `top_k=5` | Verify whether a technical claim is supported by cited passages or retrieved evidence. |
| `aekb_health` | *(none)* | Check runtime readiness, active index (`V3_7`/`V3_6`), fallback diagnostics, and packs. |

See [Codex Setup](docs/mcp/SETUP_CODEX.md), [Antigravity Setup](docs/mcp/SETUP_ANTIGRAVITY.md), and [Generic MCP Client](docs/mcp/GENERIC_CLIENT.md) for client configuration templates.

---

## 10. End-to-End Question Lifecycle

![End-to-End Query Lifecycle](assets/diagrams/07_Query_Lifecycle.png)

*Editable SVG source:* [07_Query_Lifecycle.svg](assets/diagrams/07_Query_Lifecycle.svg)

> **What to notice:** When a developer asks *"Explain the transactional outbox pattern and when to use it"*, the host agent calls `aekb_search_evidence`, AEKB runs dual FTS5 + BGE retrieval + RRF on `V3_7`, returns sanitized passages with `SourceRef` metadata, and the host agent writes the final cited answer.

---

## 11. Index Versioning, Integrity & Recovery

![Index Versioning and Integrity](assets/diagrams/08_Index_Lifecycle.png)

*Editable SVG source:* [08_Index_Lifecycle.svg](assets/diagrams/08_Index_Lifecycle.svg)

> **What to notice:** Indexes are versioned (`V3_6` baseline, `V3_7` hybrid) rather than overwritten in place. `resolve_active_index_config` reads `ACTIVE_INDEX.json`, verifies SHA-256 checksums in `MANIFEST_V3_7.json`, and falls back automatically to `V3_6` (`degraded: true`) if artifacts or models are missing.

---

## 12. Genuine Application Outputs

| CLI Command Overview | Doctor & Runtime Health |
| :---: | :---: |
| ![AEKB CLI Overview](assets/screenshots/01_cli_overview.png) | ![AEKB Doctor and Health](assets/screenshots/02_doctor_and_health.png) |

| Synthetic Quickstart Demo | FastAPI `/health` & `/ready` |
| :---: | :---: |
| ![AEKB Quickstart Demo](assets/screenshots/03_quickstart_demo.png) | ![FastAPI Health and Ready](assets/screenshots/05_fastapi_health_ready.png) |

---

## 13. Installation, Setup & First Run

![Contributor First Run](assets/diagrams/10_First_Run.png)

*Editable SVG source:* [10_First_Run.svg](assets/diagrams/10_First_Run.svg)

For complete step-by-step installation instructions (Windows PowerShell & Linux/macOS), `.env` configuration, verification checklists, unit tests, and troubleshooting, see the **[Installation, Setup & First Run Guide](CONTRIBUTING.md)**.

---

## 14. Documentation Navigation

- **[Contributing, Installation & First Run Guide](CONTRIBUTING.md)** — Canonical setup, env vars, first-run walkthrough, tests, troubleshooting
- **[Documentation Index](docs/README.md)** — Full map of user, developer, architecture, MCP, and runtime guides
- **[System Architecture](docs/ARCHITECTURE.md)** & **[Hybrid Retrieval](docs/architecture/HYBRID_RETRIEVAL.md)**
- **[Unified Skill Guide (`aekb-engineering`)](docs/skills/UNIFIED_SKILL.md)** — Old-to-new Skill consolidation map
- **[Adding Local Knowledge](docs/user-guide/ADDING_KNOWLEDGE.md)** · **[Configuring Models](docs/user-guide/CONFIGURING_MODELS.md)** · **[Configuring Databases](docs/user-guide/CONFIGURING_DATABASES.md)**
- **[MCP Setup: Codex](docs/mcp/SETUP_CODEX.md)** · **[Antigravity](docs/mcp/SETUP_ANTIGRAVITY.md)** · **[Generic Client](docs/mcp/GENERIC_CLIENT.md)**
- **[Remote API Deployment](docs/runtime/REMOTE_API_DEPLOYMENT.md)**
- **[Changelog](CHANGELOG.md)** · **[v1.0.0 Release Notes](release-notes/v1.0.0.md)**

---

## 15. Security, Offline Behavior & Current Status

- **Offline Behavior (`offline_ready`):** Once dependencies, a local index, and (for `V3_7`) cached `BAAI/bge-small-en-v1.5` ONNX weights are present, all retrieval and MCP queries run 100% offline. Initial `pip` installs, model downloads, and optional remote URL acquisitions require network access.
- **Public vs. Local Boundary:** Only source code, unified Skill, schemas, tests, synthetic examples, Dockerfiles, docs, and visual assets belong in Git. `knowledge/`, `data/`, `models/`, `backups/`, `.agents/`, and `.env` are excluded via [.gitignore](.gitignore).
- **Security & Release Disclosures:** AEKB `v1.0.0` is under **ongoing development**—further modifications, improvements, and refinements are expected. AEKB implements Bearer token auth, SSRF guards, archive extraction checks, security headers, and rate limiting, but **must not be interpreted as vulnerability-free or fully production-certified**. Independent third-party security assessment and Active DAST have **not** been performed, `198` Debian `13.8` OS package-level findings remain unresolved in `python:3.12-slim-trixie`, and external/production-readiness gates (`G5`–`G7`, `WP-6.2`, `WP-6.4`, `WP-6.7`, `WP-6.8`) remain blocked or unverified. The project owner accepted these documented residual risks for the `v1.0.0` release scope (`ADR-PROJ-2858CDA2-F3DE5C`). See [SECURITY.md](SECURITY.md) for complete disclosures.

---

## 16. License & Copyright

Licensed under the **Apache License 2.0** ([LICENSE](LICENSE)) — `Copyright 2026 Kerollos Mansour`. Apache 2.0 applies to project-owned AEKB material only; third-party dependencies, models, and user-ingested documents retain their respective licenses.
