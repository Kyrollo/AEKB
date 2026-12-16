# AI, LLM & RAG Systems Reference (AEKB)

Use this checklist when building hybrid retrieval pipelines, embeddings, agent tool contracts, guardrails, or offline benchmarks.

## Evidence Retrieval Queries

- `aekb_search_evidence(query="hybrid retrieval BM25 dense embeddings reciprocal rank fusion RRF")`
- `aekb_search_evidence(query="embedding asymmetric query prefix BGE cosine normalization")`
- `aekb_search_evidence(query="RAG evaluation recall MRR nDCG paired bootstrap out of scope abstention")`
- `aekb_find_examples(topic="information retrieval hybrid rag")`

## AI/RAG Checklist

1. **Prefix & Vector Space Alignment**: Verify whether the embedding runtime (`fastembed`, SentenceTransformers, ONNX) prepends query/passage prefixes automatically; keep query vectors aligned with indexed document vectors (`cosine ~ 1.0`).
2. **Pre-LIMIT Filtering & Fusion**: Push metadata and quarantine filters into SQL/index masks before `LIMIT`/top-k truncation, and combine lexical + neural ranks via Weighted RRF.
3. **Provenance & Abstention**: Never fabricate page numbers (`page_start=None` unless `page_verified=True`), classify explicit `support_state` (`direct`, `partial`, `conflicting`, `insufficient`, `out_of_scope`), and preserve untrusted-content isolation.
4. **Leakage-Free Evaluation**: Tune parameters strictly on `dev`/`val` splits and lock held-out `test` runs with cryptographic hashes and paired bootstrap confidence intervals.
