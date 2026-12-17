# Configuring Embedding Models

**Maintainer:** Kerollos Mansour

![Configuration Extension Points](../../assets/diagrams/06_Configuration_Extension_Points.png)

## Current Default Dense Model

- **Model Identifier:** `BAAI/bge-small-en-v1.5` (ONNX via `fastembed==0.9.1` and `onnxruntime==1.31.1`)
- **Cache Directory:** Configured via `AEKB_MODELS_DIR` (defaults to `models/embeddings/bge-small-en-v1.5` under `AEKB_ROOT`).
- **Offline Loading:** `BGEQueryEmbedder` loads with `local_files_only=True` so runtime queries do not attempt unexpected network downloads.

## Changing Models & Index Compatibility

- **Not plug-and-play:** Dense vector artifacts (`doc_vecs_v3_7.npy`, `chunk_ids_v3_7.npy`, `valid_mask_v3_7.npy`) are tied to the exact model identifier, embedding dimension, and chunking order.
- **When re-embedding / re-indexing is required:** Any change to the embedding model, tokenizer, or vector dimension requires regenerating `doc_vecs_v3_7.npy`, `chunk_ids_v3_7.npy`, `valid_mask_v3_7.npy`, and `MANIFEST_V3_7.json` before switching `ACTIVE_INDEX.json`.
- **Fallback:** If the ONNX model cache or V3.7 index is missing, AEKB falls back to SQLite FTS5/BM25 (`V3_6`).
