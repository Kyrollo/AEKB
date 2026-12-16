# Knowledge Packs & Index Operations Reference (AEKB Maintainer)

Operational reference for Knowledge Pack profiles, integrity checks, and index switching.

## Pack Profiles

- `core`: Compact offline starter pack (~top architectural, database, API, security, and testing sources with verified BGE + FTS5 indexes).
- `standard`: Balanced developer engineering pack across primary software domains.
- `full`: Complete offline AEKB V3.7 index binding (`334,597` aligned chunks + local BGE ONNX cache).

## Verification & Rollback Checklist

1. **Pack Verification (`aekb packs verify <pack_id>`)**:
   - Recompute SHA-256 checksums for every file listed in `PACK_MANIFEST.json`.
   - Confirm `embedding_spec.model_id == "BAAI/bge-small-en-v1.5"`, `dimension == 384`, `query_prefix == "query: "`.
   - Check SQLite `passages` / `passages_fts` integrity and `.npy` shapes via `mmap_mode="r"`.
2. **Atomic Index Promotion & Rollback**:
   - Never modify V3.6 baseline databases or frozen benchmarks.
   - Use `atomic_switch_active_index` (`ACTIVE_INDEX.json` via temp file + `os.replace`) only after verified benchmark gates pass.
   - Keep `V3_6` fallback intact; if `.BUILDING` exists or any V3.7 check fails, resolve cleanly to `V3_6` with `degraded=True`.
