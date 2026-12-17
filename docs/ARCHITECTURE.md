# AEKB Architecture

**Author / Maintainer:** [Kerollos Mansour](https://github.com/Kyrollo)  
**Version:** `1.0.0`

![System Architecture](../assets/diagrams/02_System_Architecture.png)

## Design Principles

1. **Evidence Provider, Not Reasoning Replacement:** AEKB supplies grounded `EvidenceBundle` payloads; the host agent performs reasoning, planning, coding, and testing.
2. **Local-First & Portable:** Runs locally using SQLite FTS5/BM25 (`V3_6`) with optional dense ONNX embeddings (`BAAI/bge-small-en-v1.5`) and optional PostgreSQL/DuckDB/Redis adapters.
3. **Strict Provenance & Untrusted Data Tagging:** All retrieved passages carry `source_id`, `rights_status`, `page_verified`, and `is_agent_reasoning: false`.
4. **Public vs Local Boundary:** Source, schemas, unified Skill, tests, and docs are public; `knowledge/`, `data/`, `models/`, and `backups/` remain local.

## Detailed Architecture Docs

- [System Overview](architecture/SYSTEM_OVERVIEW.md)
- [Knowledge Ingestion Pipeline](architecture/KNOWLEDGE_INGESTION.md)
- [Hybrid Retrieval & Fallback](architecture/HYBRID_RETRIEVAL.md)
- [Evidence & Provenance Contracts](architecture/EVIDENCE_AND_PROVENANCE.md)
