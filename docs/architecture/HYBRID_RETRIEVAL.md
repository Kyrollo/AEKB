# Hybrid Retrieval and Fallback

**Maintainer:** Kerollos Mansour

![Hybrid Retrieval and Evidence Flow](../../assets/diagrams/04_Hybrid_Retrieval_and_Evidence_Flow.png)

## Retrieval Paths

1. **V3.6 Baseline (Default / Fallback):** SQLite FTS5/BM25 (`data/databases/search/library_search.db`) with optional LSA vectors (`data/vectors/semantic_vectors.npz`). Requires no ONNX model cache.
2. **V3.7 Candidate Dense Path (Optional):** `BAAI/bge-small-en-v1.5` ONNX embeddings (`fastembed==0.9.1`, `onnxruntime==1.31.1`) paired with memory-mapped `doc_vecs_v3_7.npy`, `chunk_ids_v3_7.npy`, `valid_mask_v3_7.npy`, and `library_search_v3_7.db`.

## Fallback Behavior

- `BGEQueryEmbedder` loads with `local_files_only=True` from `AEKB_MODELS_DIR` (default `models/embeddings/bge-small-en-v1.5`).
- If the V3.7 dense model or index files are absent, AEKB falls back to the V3.6 SQLite FTS5/BM25 path and reports `degraded: true` and `fallback_reasons` in `aekb_health` / `/ready`.
- V3.7 remains a **candidate** architecture pending unresolved release gates (`G5`/`G6`/`G7` blocked, `G2`/`G4` conditional, `WP-6.2` blocked, `WP-6.8` failed as of `2026-12-16`).
