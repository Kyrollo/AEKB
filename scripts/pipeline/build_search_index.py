"""
Incremental Full-Text & Hybrid Search Indexer + Retrieval Engine (`build_search_index.py`).

Features:
1. Preserves original Markdown books, papers, and technical implementation modules untouched.
2. Incremental file indexing (`indexed_files` table tracks `file_sha256` & `mtime_ns`; unchanged files are skipped!).
3. Structure-aware section chunking preserving:
   - `source_id`, `source_type`, `domain`, `title`, `chapter_title`, `section_title`,
   - `authors`, `official_url`, `license`, `edition`, `concept_ids`, `prerequisites`.
4. Multi-stage retrieval architecture:
   - Lexical BM25 via SQLite FTS5 (`porter unicode61`, column-weighted BM25).
   - Concept & prerequisite metadata boosting.
   - Dense Latent Semantic Vectors (TF-IDF + Truncated SVD via `scipy.sparse.linalg.svds` + `numpy`) stored in `semantic_vectors.npz`.
   - Hybrid Reciprocal Rank Fusion (RRF) combining FTS5-BM25 + Dense SVD similarity + Concept Match.
5. Built-in retrieval benchmark (`--benchmark`) measuring Recall@5 and MRR across Lexical vs Semantic vs Hybrid RRF.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
import time
from collections import Counter
from pathlib import Path
from typing import Any, Optional

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.linalg import svds

from aekb.config import resolve_aekb_path
from registry_db import KB_ROOT, REGISTRY_DIR, REGISTRY_DB_PATH, SourceRegistryDB, utc_now_iso

SEARCH_DB_PATH = KB_ROOT / "data" / "databases" / "search" / "library_search.db"
SEMANTIC_NPZ_PATH = KB_ROOT / "data" / "vectors" / "semantic_vectors.npz"
BGE_NPZ_PATH = KB_ROOT / "data" / "vectors" / "bge_vectors.npz"
CORPUS_VERSION = "aekb-corpus-2026.12.05"
INDEX_VERSION = "fts5-svd96-bge384-v3.5"
BGE_MODEL_NAME = "BAAI/bge-small-en-v1.5"

SEARCH_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS indexed_files (
    file_path TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL,
    word_count INTEGER NOT NULL,
    indexed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS passages (
    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    chapter_title TEXT NOT NULL,
    section_title TEXT NOT NULL,
    authors TEXT NOT NULL,
    official_url TEXT NOT NULL,
    license TEXT NOT NULL,
    edition TEXT NOT NULL,
    concept_ids TEXT NOT NULL DEFAULT '',
    prerequisites TEXT NOT NULL DEFAULT '',
    word_count INTEGER NOT NULL,
    passage_text TEXT NOT NULL,
    scope_class TEXT NOT NULL DEFAULT 'software_primary'
);

CREATE INDEX IF NOT EXISTS idx_passages_file ON passages(file_path);
CREATE INDEX IF NOT EXISTS idx_passages_source ON passages(source_id);
CREATE INDEX IF NOT EXISTS idx_passages_domain ON passages(domain);
CREATE INDEX IF NOT EXISTS idx_passages_scope_class ON passages(scope_class);

CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(
    title,
    chapter_title,
    section_title,
    concept_ids,
    passage_text,
    content='passages',
    content_rowid='chunk_id',
    tokenize='porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS passages_ai AFTER INSERT ON passages BEGIN
    INSERT INTO passages_fts(rowid, title, chapter_title, section_title, concept_ids, passage_text)
    VALUES (new.chunk_id, new.title, new.chapter_title, new.section_title, new.concept_ids, new.passage_text);
END;

CREATE TRIGGER IF NOT EXISTS passages_ad AFTER DELETE ON passages BEGIN
    INSERT INTO passages_fts(passages_fts, rowid, title, chapter_title, section_title, concept_ids, passage_text)
    VALUES ('delete', old.chunk_id, old.title, old.chapter_title, old.section_title, old.concept_ids, old.passage_text);
END;

CREATE TABLE IF NOT EXISTS concepts (
    concept_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    domain TEXT NOT NULL,
    prerequisites TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT ''
);
"""

STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "are", "was", "were", "have",
    "has", "had", "not", "but", "you", "all", "can", "her", "his", "its", "our", "out",
    "into", "who", "what", "when", "where", "which", "how", "why", "will", "would",
    "should", "could", "their", "there", "been", "being", "than", "then", "them", "these",
    "those", "such", "also", "each", "more", "most", "other", "some", "only", "over",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def split_markdown_into_sections(
    md_text: str,
    default_chapter: str,
    max_words: int = 450,
    overlap_words: int = 50,
) -> list[tuple[str, str, str, int]]:
    """
    Splits Markdown by `#` / `##` / `###` headings into coherent retrievable passages
    returning `(chapter_title, section_title, passage_text, word_count)`.
    """
    lines = md_text.replace("\r\n", "\n").split("\n")
    chapter_title = default_chapter
    section_title = default_chapter
    buf: list[str] = []
    sections: list[tuple[str, str, str]] = []

    def _flush() -> None:
        txt = "\n".join(buf).strip()
        if txt and len(re.findall(r"\b\w+\b", txt)) >= 12:
            sections.append((chapter_title, section_title, txt))
        buf.clear()

    for line in lines:
        m_h1 = re.match(r"^#\s+(.+)$", line)
        m_h23 = re.match(r"^(#{2,4})\s+(.+)$", line)
        if m_h1:
            _flush()
            chapter_title = m_h1.group(1).strip()
            section_title = chapter_title
            buf.append(line)
        elif m_h23:
            _flush()
            section_title = m_h23.group(2).strip()
            buf.append(line)
        else:
            buf.append(line)
    _flush()

    chunks: list[tuple[str, str, str, int]] = []
    for chap, sec, text in sections:
        words = text.split()
        if len(words) <= max_words:
            wc = len(re.findall(r"\b\w+\b", text))
            chunks.append((chap, sec, text, wc))
        else:
            step = max(100, max_words - overlap_words)
            for start in range(0, len(words), step):
                slice_words = words[start : start + max_words]
                if len(slice_words) < 20 and start > 0:
                    break
                sub_txt = " ".join(slice_words)
                wc = len(re.findall(r"\b\w+\b", sub_txt))
                chunks.append((chap, sec, sub_txt, wc))
    return chunks


def compute_markdown_chunk_pages(
    chunk_texts: list[str] | tuple[str, ...],
    *,
    initial_page: Optional[int] = None,
) -> list[tuple[Optional[int], Optional[int]]]:
    """Delegate Markdown chunk page attribution to the shared canonical page_attribution helper."""
    from aekb.ingestion.page_attribution import attribute_pages_for_ordered_chunks

    return attribute_pages_for_ordered_chunks(chunk_texts, initial_page=initial_page)


def discover_indexable_files(registry: SourceRegistryDB) -> list[tuple[Path, dict[str, Any]]]:
    """
    Gather all indexable Markdown files across:
    1. `25-FULL-TEXT-BOOKS/<book>/chapters/*.md` + `25-FULL-TEXT-BOOKS/restricted-bibliographic/*.md`
    2. `26-RESEARCH-PAPERS/by-discipline/**/{FULL_PAPER.md,PAPER_RECORD.md}`
    3. `27-TECHNICAL-IMPLEMENTATION-LIBRARY/**/MODULE.md`
    4. Existing curated domain modules `01-SOFTWARE-ENGINEERING`..`24-REFERENCE-IMPLEMENTATIONS`
    """
    sources_by_id = {s["source_id"]: s for s in registry.list_sources()}
    sources_by_loc: dict[str, dict[str, Any]] = {}
    for s in sources_by_id.values():
        loc = s.get("local_file_location") or ""
        if loc:
            p = (KB_ROOT / loc).resolve() if not Path(loc).is_absolute() else Path(loc).resolve()
            sources_by_loc[str(p).lower()] = s

    discovered: list[tuple[Path, dict[str, Any]]] = []

    # 1. Full-text book chapters (index individual chapter files, NOT duplicate FULL_BOOK.md!)
    books_dir = KB_ROOT / "25-FULL-TEXT-BOOKS"
    if books_dir.exists():
        for book_dir in sorted(books_dir.iterdir()):
            if not book_dir.is_dir():
                continue
            if book_dir.name == "restricted-bibliographic":
                for md_file in sorted(book_dir.glob("*.md")):
                    meta_s = sources_by_loc.get(str(md_file.resolve()).lower(), {})
                    discovered.append((md_file, meta_s))
                continue
            meta_json = book_dir / "metadata.json"
            meta_data = json.loads(meta_json.read_text(encoding="utf-8")) if meta_json.exists() else {}
            sid = meta_data.get("source_id", "")
            reg_meta = sources_by_id.get(sid, meta_data)
            chaps_dir = book_dir / "chapters"
            if chaps_dir.exists():
                for cf in sorted(chaps_dir.glob("*.md")):
                    discovered.append((cf, reg_meta))

    # 1b. Wave 4 Engineering Expansion books (`35-WAVE4-ENGINEERING-EXPANSION/ingested-books/<book>/chapters/*.md`)
    w4_books_dir = KB_ROOT / "35-WAVE4-ENGINEERING-EXPANSION" / "ingested-books"
    if w4_books_dir.exists():
        for book_dir in sorted(w4_books_dir.iterdir()):
            if not book_dir.is_dir():
                continue
            meta_json = book_dir / "metadata.json"
            meta_data = json.loads(meta_json.read_text(encoding="utf-8")) if meta_json.exists() else {}
            sid = meta_data.get("source_id", "")
            reg_meta = sources_by_id.get(sid, meta_data)
            chaps_dir = book_dir / "chapters"
            if chaps_dir.exists():
                for cf in sorted(chaps_dir.glob("*.md")):
                    discovered.append((cf, reg_meta))

    # 1c. Wave 5 Massive Book Acquisition (`36-WAVE5-MASSIVE-BOOK-ACQUISITION/library/<cat>/<book>/chapters/*.md`)
    w5_lib_dir = KB_ROOT / "36-WAVE5-MASSIVE-BOOK-ACQUISITION" / "library"
    if w5_lib_dir.exists():
        for cat_dir in sorted(w5_lib_dir.iterdir()):
            if not cat_dir.is_dir():
                continue
            for book_dir in sorted(cat_dir.iterdir()):
                if not book_dir.is_dir():
                    continue
                meta_json = book_dir / "metadata.json"
                meta_data = json.loads(meta_json.read_text(encoding="utf-8")) if meta_json.exists() else {}
                sid = meta_data.get("source_id", "")
                reg_meta = sources_by_id.get(sid, meta_data)
                chaps_dir = book_dir / "chapters"
                if chaps_dir.exists():
                    for cf in sorted(chaps_dir.glob("*.md")):
                        discovered.append((cf, reg_meta))

    # 2. Research papers (index FULL_PAPER.md when present, plus PAPER_RECORD.md for synthesis/metadata)
    papers_dir = KB_ROOT / "26-RESEARCH-PAPERS" / "by-discipline"
    if papers_dir.exists():
        for paper_dir in sorted(papers_dir.glob("*/*")):
            if not paper_dir.is_dir():
                continue
            meta_json = paper_dir / "metadata.json"
            meta_data = json.loads(meta_json.read_text(encoding="utf-8")) if meta_json.exists() else {}
            sid = meta_data.get("source_id", "")
            reg_meta = sources_by_id.get(sid, meta_data)
            full_p = paper_dir / "FULL_PAPER.md"
            rec_p = paper_dir / "PAPER_RECORD.md"
            if full_p.exists():
                discovered.append((full_p, reg_meta))
            elif rec_p.exists():
                discovered.append((rec_p, reg_meta))

    # 3. Technical Implementation Library modules
    impl_dir = KB_ROOT / "27-TECHNICAL-IMPLEMENTATION-LIBRARY"
    if impl_dir.exists():
        for mod_md in sorted(impl_dir.glob("*/MODULE.md")):
            meta_json = mod_md.parent / "metadata.json"
            meta_data = json.loads(meta_json.read_text(encoding="utf-8")) if meta_json.exists() else {}
            sid = meta_data.get("source_id", f"IMPL-{mod_md.parent.name.upper()}")
            reg_meta = sources_by_id.get(sid, meta_data)
            if not reg_meta:
                reg_meta = {
                    "source_id": sid,
                    "source_type": "implementation_module",
                    "domain": meta_data.get("domain", "Technical Implementation"),
                    "title": meta_data.get("title", mod_md.parent.name),
                    "authors": "Agent Engineering Knowledge Base",
                    "official_url": meta_data.get("official_url", "local://27-TECHNICAL-IMPLEMENTATION-LIBRARY"),
                    "license": "CC-BY-4.0",
                    "edition": "2026.12",
                    "related_concept_ids": meta_data.get("related_concept_ids", ""),
                }
            discovered.append((mod_md, reg_meta))

    # 4. Standards & Specifications (30) + Cross-Source Scientific Syntheses (31)
    std_dir = KB_ROOT / "30-STANDARDS-AND-SPECIFICATIONS"
    if std_dir.exists():
        for md_f in sorted(std_dir.glob("*.md")):
            sid = md_f.stem.upper()
            reg_meta = sources_by_id.get(sid, {
                "source_id": sid,
                "source_type": "standard_specification",
                "domain": "Standards and Specifications",
                "title": md_f.stem.upper(),
                "authors": "Standards Body",
                "official_url": "",
                "license": "ALL-RIGHTS-RESERVED",
                "edition": "Current",
                "related_concept_ids": "",
            })
            discovered.append((md_f, reg_meta))

    syn_dir = KB_ROOT / "31-SCIENTIFIC-SYNTHESES-AND-FOUNDATIONS"
    if syn_dir.exists():
        for md_f in sorted(syn_dir.glob("*.md")):
            discovered.append(
                (
                    md_f,
                    {
                        "source_id": f"SYNTHESIS-{md_f.stem.upper()}",
                        "source_type": "scientific_synthesis",
                        "domain": "Cross-Domain Synthesis",
                        "title": md_f.stem.replace("-", " ").title(),
                        "authors": "Agent Engineering Knowledge Base",
                        "official_url": f"file:///{md_f.as_posix()}",
                        "license": "CC-BY-4.0",
                        "edition": "2026.12",
                        "related_concept_ids": "",
                    },
                )
            )

    # 5. Existing baseline domain summaries (01..24) preserved from original KB
    for idx_num in range(1, 25):
        prefix = f"{idx_num:02d}-"
        for folder in sorted(KB_ROOT.glob(f"{prefix}*")):
            if folder.is_dir():
                for md_f in sorted(folder.glob("*.md")):
                    discovered.append(
                        (
                            md_f,
                            {
                                "source_id": f"KB-SUMMARY-{folder.name}",
                                "source_type": "kb_domain_summary",
                                "domain": folder.name[3:].replace("-", " ").title(),
                                "title": f"AEKB Summary: {md_f.stem.replace('_', ' ').title()}",
                                "authors": "Agent Engineering Knowledge Base",
                                "official_url": f"file:///{md_f.as_posix()}",
                                "license": "CC-BY-4.0",
                                "edition": "1.0",
                                "related_concept_ids": "",
                            },
                        )
                    )
    return discovered


def tokenize_for_svd(text: str) -> list[str]:
    toks = re.findall(r"[a-z][a-z0-9_\-]{2,24}", text.lower())
    return [t for t in toks if t not in STOPWORDS]


def build_semantic_svd_vectors(conn: sqlite3.Connection, n_components: int = 96, max_vocab: int = 12000) -> dict[str, Any]:
    """Build compact LSA/SVD dense semantic embeddings over all passages using `scipy.sparse.linalg.svds`."""
    rows = conn.execute(
        "SELECT chunk_id, title, section_title, concept_ids, passage_text FROM passages ORDER BY chunk_id"
    ).fetchall()
    if len(rows) < 8:
        return {"built": False, "reason": "Too few passages for SVD"}

    doc_tokens: list[Counter[str]] = []
    df_counts: Counter[str] = Counter()
    chunk_ids = np.array([int(r[0]) for r in rows], dtype=np.int64)

    for r in rows:
        combined = f"{r[1]} {r[2]} {r[3]} {r[4]}"
        cnt = Counter(tokenize_for_svd(combined))
        doc_tokens.append(cnt)
        for term in cnt.keys():
            df_counts[term] += 1

    n_docs = len(rows)
    vocab_items = [
        (term, df)
        for term, df in df_counts.items()
        if 2 <= df <= int(0.85 * n_docs)
    ]
    vocab_items.sort(key=lambda x: x[1], reverse=True)
    vocab_items = vocab_items[:max_vocab]
    if len(vocab_items) < 16:
        return {"built": False, "reason": "Vocabulary too small"}

    vocab = {term: idx for idx, (term, _) in enumerate(vocab_items)}
    idf = np.array([math.log((1.0 + n_docs) / (1.0 + df)) + 1.0 for _, df in vocab_items], dtype=np.float32)

    indptr = [0]
    indices: list[int] = []
    data: list[float] = []
    for cnt in doc_tokens:
        total = sum(cnt.values()) or 1
        for term, freq in cnt.items():
            v_idx = vocab.get(term)
            if v_idx is not None:
                tf = (1.0 + math.log(freq)) / (1.0 + math.log(total))
                indices.append(v_idx)
                data.append(tf * float(idf[v_idx]))
        indptr.append(len(indices))

    tfidf = csr_matrix((np.array(data, dtype=np.float32), np.array(indices, dtype=np.int32), np.array(indptr, dtype=np.int32)), shape=(n_docs, len(vocab)))
    k = min(n_components, min(tfidf.shape) - 2)
    if k < 4:
        return {"built": False, "reason": "Matrix rank too small"}

    u, s, vt = svds(tfidf, k=k)
    # Sort singular values descending
    order = np.argsort(s)[::-1]
    u = u[:, order]
    s = s[order]
    vt = vt[order, :]

    doc_vecs = (u * s).astype(np.float32)
    norms = np.linalg.norm(doc_vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    doc_vecs = doc_vecs / norms

    vocab_terms = np.array([t for t, _ in vocab_items])
    np.savez_compressed(
        SEMANTIC_NPZ_PATH,
        chunk_ids=chunk_ids,
        doc_vecs=doc_vecs,
        vt=vt.astype(np.float32),
        idf=idf,
        vocab_terms=vocab_terms,
    )
    return {
        "built": True,
        "documents": n_docs,
        "vocab_size": len(vocab),
        "dimensions": int(k),
        "path": str(SEMANTIC_NPZ_PATH),
    }


def build_neural_bge_vectors(
    conn: sqlite3.Connection,
    model_name: str = "BAAI/bge-small-en-v1.5",
    batch_size: int = 128,
) -> dict[str, Any]:
    """
    Build or incrementally update 384-D normalized neural embeddings using `fastembed` (ONNX CPU).
    Caches embeddings by `(chunk_id, text_sha256)` so unchanged passages are never re-embedded.
    """
    try:
        from fastembed import TextEmbedding
    except ImportError:
        return {"built": False, "reason": "fastembed not installed"}

    rows = conn.execute(
        "SELECT chunk_id, title, section_title, passage_text FROM passages ORDER BY chunk_id"
    ).fetchall()
    if not rows:
        return {"built": False, "reason": "No passages to embed"}

    cached: dict[int, tuple[str, np.ndarray]] = {}
    if BGE_NPZ_PATH.exists():
        try:
            old = np.load(BGE_NPZ_PATH, allow_pickle=False)
            old_ids = old["chunk_ids"]
            old_hashes = old["text_hashes"]
            old_vecs = old["doc_vecs"]
            for i in range(len(old_ids)):
                cached[int(old_ids[i])] = (str(old_hashes[i]), old_vecs[i])
        except Exception:
            cached = {}

    to_embed_indices: list[int] = []
    to_embed_texts: list[str] = []
    all_ids = np.array([int(r[0]) for r in rows], dtype=np.int64)
    all_hashes: list[str] = []
    out_vecs: list[Optional[np.ndarray]] = [None] * len(rows)

    for idx, r in enumerate(rows):
        cid = int(r[0])
        txt = f"{r[1]} | {r[2]}\n{r[3][:1400]}"
        t_hash = sha256_bytes(txt.encode("utf-8"))[:16]
        all_hashes.append(t_hash)
        prev = cached.get(cid)
        if prev is not None and prev[0] == t_hash:
            out_vecs[idx] = prev[1]
        else:
            to_embed_indices.append(idx)
            to_embed_texts.append(txt)

    if to_embed_texts:
        embedder = TextEmbedding(model_name=model_name)
        chunk_step = 2048
        for start in range(0, len(to_embed_texts), chunk_step):
            end = min(start + chunk_step, len(to_embed_texts))
            sub_embs = list(embedder.embed(to_embed_texts[start:end], batch_size=batch_size))
            for pos, vec in zip(to_embed_indices[start:end], sub_embs):
                arr = np.asarray(vec, dtype=np.float32)
                norm = float(np.linalg.norm(arr))
                out_vecs[pos] = (arr / norm) if norm > 0 else arr
            print(f"[BGE-EMBED] {end}/{len(to_embed_texts)} passages encoded", flush=True)

    mat = np.vstack([v for v in out_vecs if v is not None]).astype(np.float32)
    np.savez_compressed(
        BGE_NPZ_PATH,
        chunk_ids=all_ids,
        text_hashes=np.array(all_hashes),
        doc_vecs=mat,
    )
    return {
        "built": True,
        "model": model_name,
        "documents": len(rows),
        "newly_embedded": len(to_embed_texts),
        "reused_cached": len(rows) - len(to_embed_texts),
        "dimensions": int(mat.shape[1]),
        "path": str(BGE_NPZ_PATH),
    }


def build_or_update_index(force_rebuild: bool = False, rebuild_vectors: bool = True) -> dict[str, Any]:
    t0 = time.perf_counter()
    REGISTRY_DIR.mkdir(parents=True, exist_ok=True)
    if force_rebuild and SEARCH_DB_PATH.exists():
        SEARCH_DB_PATH.unlink()

    registry = SourceRegistryDB(REGISTRY_DB_PATH)
    candidates = discover_indexable_files(registry)

    conn = sqlite3.connect(str(SEARCH_DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.executescript(SEARCH_SCHEMA_SQL)

    # Concept prerequisite lookup
    prereq_map = {
        r["concept_id"]: r["prerequisites"]
        for r in conn.execute("SELECT concept_id, prerequisites FROM concepts").fetchall()
    }

    existing_files = {
        r["file_path"]: (r["file_sha256"], r["mtime_ns"])
        for r in conn.execute("SELECT file_path, file_sha256, mtime_ns FROM indexed_files").fetchall()
    }
    # Preserve quarantine & computing_adjacent scope_class per source_id across incremental reindexing
    cols = {r[1] for r in conn.execute("PRAGMA table_info(passages)").fetchall()}
    if "scope_class" not in cols:
        conn.execute("ALTER TABLE passages ADD COLUMN scope_class TEXT NOT NULL DEFAULT 'software_primary'")
    existing_scope_by_sid = {
        r[0]: r[1]
        for r in conn.execute("SELECT source_id, scope_class FROM passages WHERE scope_class != 'software_primary' GROUP BY source_id").fetchall()
    }
    quarantined_sids: set[str] = set()
    if REGISTRY_DB_PATH.exists():
        _rconn = sqlite3.connect(str(REGISTRY_DB_PATH))
        try:
            if _rconn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='quarantine_audit_log'").fetchone():
                quarantined_sids = {r[0] for r in _rconn.execute("SELECT source_id FROM quarantine_audit_log WHERE decision='RETAIN_IN_QUARANTINE'").fetchall()}
        finally:
            _rconn.close()

    seen_paths: set[str] = set()
    added_or_updated = 0
    skipped_unchanged = 0
    chunks_added = 0

    with conn:
        for file_path, meta in candidates:
            if not file_path.exists():
                continue
            rel_key = str(file_path.resolve())
            seen_paths.add(rel_key)
            stat = file_path.stat()
            raw_bytes = file_path.read_bytes()
            f_hash = sha256_bytes(raw_bytes)

            prev = existing_files.get(rel_key)
            if prev and prev[0] == f_hash and not force_rebuild:
                skipped_unchanged += 1
                continue

            # Remove stale chunks for this file before re-inserting
            conn.execute("DELETE FROM passages WHERE file_path = ?", (rel_key,))

            md_text = raw_bytes.decode("utf-8", errors="replace")
            default_chap = file_path.stem.replace("-", " ").title()
            sections = split_markdown_into_sections(md_text, default_chap)

            c_ids = meta.get("related_concept_ids", "")
            prereqs = ";".join(
                sorted(
                    {
                        p
                        for cid in [x.strip() for x in c_ids.split(";") if x.strip()]
                        for p in [y.strip() for y in prereq_map.get(cid, "").split(";") if y.strip()]
                    }
                )
            )

            total_f_words = 0
            sid_val = meta.get("source_id", f"LOCAL-{file_path.stem}")
            if sid_val in quarantined_sids:
                scope_cls = "ambiguous_requires_review"
            else:
                scope_cls = existing_scope_by_sid.get(sid_val, meta.get("domain_scope", "software_primary") or "software_primary")
            for chap_t, sec_t, p_txt, wc in sections:
                total_f_words += wc
                conn.execute(
                    """
                    INSERT INTO passages (
                        file_path, source_id, source_type, domain, title,
                        chapter_title, section_title, authors, official_url,
                        license, edition, concept_ids, prerequisites, word_count, passage_text, scope_class
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rel_key,
                        sid_val,
                        meta.get("source_type", "document"),
                        meta.get("domain", "General"),
                        meta.get("title", file_path.stem),
                        chap_t,
                        sec_t,
                        meta.get("authors", "Unknown"),
                        meta.get("official_url", ""),
                        meta.get("license", "Unknown"),
                        meta.get("edition", "1.0"),
                        c_ids,
                        prereqs,
                        wc,
                        p_txt,
                        scope_cls,
                    ),
                )
            chunks_added += len(sections)
            added_or_updated += 1
            conn.execute(
                """
                INSERT INTO indexed_files (file_path, source_id, file_sha256, mtime_ns, chunk_count, word_count, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_path) DO UPDATE SET
                    source_id = excluded.source_id,
                    file_sha256 = excluded.file_sha256,
                    mtime_ns = excluded.mtime_ns,
                    chunk_count = excluded.chunk_count,
                    word_count = excluded.word_count,
                    indexed_at = excluded.indexed_at
                """,
                (
                    rel_key,
                    meta.get("source_id", f"LOCAL-{file_path.stem}"),
                    f_hash,
                    stat.st_mtime_ns,
                    len(sections),
                    total_f_words,
                    utc_now_iso(),
                ),
            )

        # Clean up deleted files
        deleted_files = set(existing_files.keys()) - seen_paths
        for d_path in deleted_files:
            conn.execute("DELETE FROM passages WHERE file_path = ?", (d_path,))
            conn.execute("DELETE FROM indexed_files WHERE file_path = ?", (d_path,))

    vec_info = {"built": False, "skipped": True}
    if rebuild_vectors and (added_or_updated > 0 or not SEMANTIC_NPZ_PATH.exists()):
        vec_info = build_semantic_svd_vectors(conn)

    totals = conn.execute(
        "SELECT COUNT(*) AS chunks, COALESCE(SUM(word_count), 0) AS words FROM passages"
    ).fetchone()
    files_cnt = conn.execute("SELECT COUNT(*) AS fcnt FROM indexed_files").fetchone()["fcnt"]
    conn.close()

    elapsed = round(time.perf_counter() - t0, 3)
    return {
        "indexed_at": utc_now_iso(),
        "elapsed_seconds": elapsed,
        "files_total": files_cnt,
        "files_added_or_updated": added_or_updated,
        "files_skipped_unchanged": skipped_unchanged,
        "files_removed": len(deleted_files),
        "total_passages": totals["chunks"],
        "total_words_indexed": totals["words"],
        "semantic_vectors": vec_info,
    }


class LibrarySearchEngine:
    def __init__(
        self,
        db_path: Path = SEARCH_DB_PATH,
        npz_path: Path = SEMANTIC_NPZ_PATH,
        bge_npz_path: Path = BGE_NPZ_PATH,
    ) -> None:
        self.db_path = db_path
        self.npz_path = npz_path
        self.bge_npz_path = bge_npz_path
        self._sem_cache: Optional[dict[str, Any]] = None
        self._bge_cache: Optional[dict[str, Any]] = None
        self._bge_model: Any = None

    def _load_bge(self) -> Optional[dict[str, Any]]:
        if self._bge_cache is not None:
            return self._bge_cache
        if not self.bge_npz_path.exists():
            return None
        npz = np.load(self.bge_npz_path, allow_pickle=False)
        self._bge_cache = {"chunk_ids": npz["chunk_ids"], "doc_vecs": npz["doc_vecs"]}
        return self._bge_cache

    def _encode_bge_query(self, query: str) -> Optional[np.ndarray]:
        if self._bge_model is None:
            from fastembed import TextEmbedding
            self._bge_model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
        vec = np.asarray(next(self._bge_model.embed([query])), dtype=np.float32)
        nrm = float(np.linalg.norm(vec))
        return (vec / nrm) if nrm > 0 else vec

    def _load_semantic(self) -> Optional[dict[str, Any]]:
        if self._sem_cache is not None:
            return self._sem_cache
        if not self.npz_path.exists():
            return None
        npz = np.load(self.npz_path, allow_pickle=False)
        vocab_terms = [str(x) for x in npz["vocab_terms"]]
        self._sem_cache = {
            "chunk_ids": npz["chunk_ids"],
            "doc_vecs": npz["doc_vecs"],
            "vt": npz["vt"],
            "idf": npz["idf"],
            "vocab": {t: i for i, t in enumerate(vocab_terms)},
        }
        return self._sem_cache

    def _query_tokens(self, raw_query: str) -> list[str]:
        tokens = [
            t for t in re.findall(r"[a-zA-Z0-9]+", raw_query.lower())
            if len(t) >= 2 and t not in STOPWORDS
        ]
        if not tokens:
            tokens = re.findall(r"[a-zA-Z0-9]+", raw_query.lower())
        return tokens

    def _fts_query(self, raw_query: str) -> str:
        tokens = self._query_tokens(raw_query)
        return " OR ".join(f'"{t}"' for t in tokens[:14])

    @staticmethod
    def route_query(query: str) -> dict[str, Any]:
        """Classify query intent to prioritize authoritative source types & domains."""
        q = query.lower()
        if any(k in q for k in ("rfc ", "iso ", "ieee ", "nist ", "standard", "compliance", "owasp", "asvs", "misra")):
            return {"intent": "standards_compliance", "preferred_types": ["standard_specification", "open_textbook_full"]}
        if any(k in q for k in ("implement", "python", "rust", "code", "pytorch", "fastapi", "pytest", "allocator", "parser")):
            return {"intent": "implementation", "preferred_types": ["implementation_module", "open_textbook_full"]}
        if any(k in q for k in ("postgresql", "sql", "mvcc", "vacuum", "opentelemetry", "api", "kubernetes", "cncf")):
            return {"intent": "current_api_docs", "preferred_types": ["open_textbook_full", "standard_specification"]}
        if any(k in q for k in ("theorem", "proof", "eigenvalue", "integral", "calculus", "maxwell", "thermodynamics", "bayes", "matrix")):
            return {"intent": "theoretical_math_science", "preferred_types": ["open_textbook_full", "scientific_synthesis"]}
        if any(k in q for k in ("paper", "benchmark", "ablation", "trade-off", "controvers", "hypothesis", "arxiv")):
            return {"intent": "disputed_or_research", "preferred_types": ["research_paper_full", "scientific_synthesis", "research_paper_bibliographic"]}
        return {"intent": "general", "preferred_types": []}

    def search(
        self,
        query: str,
        top_k: int = 8,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        author: Optional[str] = None,
        edition: Optional[str] = None,
        concept_id: Optional[str] = None,
        use_routing: bool = False,
        max_per_chapter: Optional[int] = None,
        max_per_book: Optional[int] = None,
        adaptive_diversity: bool = False,
        deduplicate_near_identical: bool = False,
        exact_dedup: bool = False,
        rerank_top_n: int = 15,
        jaccard_threshold: float = 0.72,
        use_graph: bool = False,
    ) -> list[dict[str, Any]]:
        # Legacy hardcoded 8-key substring expansion dict removed (W2 TD-05; fixed "ros" in "cross-entropy" bug).
        # Parameter `use_graph` is kept for backward-compatible caller signatures; safe boundary linking lives in aekb.retrieval.entity_linker.
        _ = use_graph
        route_info = self.route_query(query) if use_routing else {"intent": "general", "preferred_types": []}
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row

        lexical_ranks: dict[int, int] = {}
        lexical_scores: dict[int, float] = {}
        semantic_ranks: dict[int, int] = {}
        semantic_scores: dict[int, float] = {}

        if mode in ("neural", "hybrid_neural"):
            bge = self._load_bge()
            if bge is not None:
                q_vec = self._encode_bge_query(query)
                if q_vec is not None:
                    sims = bge["doc_vecs"] @ q_vec
                    top_indices = np.argsort(sims)[::-1][: max(top_k * 6, 40)]
                    for rank_idx, arr_i in enumerate(top_indices, 1):
                        cid = int(bge["chunk_ids"][arr_i])
                        semantic_ranks[cid] = rank_idx
                        semantic_scores[cid] = float(sims[arr_i])

        if mode in ("bm25", "hybrid", "hybrid_neural", "graph_assisted", "hybrid_graph"):
            fts_q = self._fts_query(query)
            if fts_q:
                sql = """
                SELECT p.chunk_id,
                       -bm25(passages_fts, 8.0, 4.0, 4.0, 5.0, 1.0) AS score
                FROM passages_fts
                JOIN passages p ON p.chunk_id = passages_fts.rowid
                WHERE passages_fts MATCH ?
                """
                params: list[Any] = [fts_q]
                if domain:
                    sql += " AND LOWER(p.domain) LIKE ?"
                    params.append(f"%{domain.lower()}%")
                if source_type:
                    sql += " AND p.source_type = ?"
                    params.append(source_type)
                sql += " ORDER BY score DESC LIMIT ?"
                params.append(max(top_k * 6, 40))

                for rank_idx, r in enumerate(conn.execute(sql, params).fetchall(), 1):
                    cid = int(r["chunk_id"])
                    lexical_ranks[cid] = rank_idx
                    lexical_scores[cid] = float(r["score"])

        # Two-stage CPU-efficient neural reranking with versioned passage embedding cache
        if mode == "hybrid_neural" and not semantic_ranks and lexical_ranks:
            top_cids = [cid for cid, _ in sorted(lexical_ranks.items(), key=lambda x: x[1])[:rerank_top_n]]
            if not hasattr(self, "_bge_passage_cache"):
                self._bge_passage_cache = {}
                self._bge_cache_hits = 0
                self._bge_cache_misses = 0
            missing_cids = []
            for c in top_cids:
                ck = (CORPUS_VERSION, BGE_MODEL_NAME, c)
                if ck in self._bge_passage_cache:
                    self._bge_cache_hits += 1
                else:
                    self._bge_cache_misses += 1
                    missing_cids.append(c)
            if missing_cids:
                ph = ",".join("?" for _ in missing_cids)
                cand_rows = conn.execute(
                    f"SELECT chunk_id, title, section_title, passage_text FROM passages WHERE chunk_id IN ({ph})",
                    missing_cids,
                ).fetchall()
                if cand_rows:
                    if self._bge_model is None:
                        from fastembed import TextEmbedding
                        self._bge_model = TextEmbedding(model_name=BGE_MODEL_NAME)
                    texts = [f"{r['title']} | {r['section_title']}\n{r['passage_text'][:750]}" for r in cand_rows]
                    vecs = np.vstack([np.asarray(v, dtype=np.float32) for v in self._bge_model.embed(texts, batch_size=32)])
                    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
                    norms[norms == 0] = 1.0
                    vecs /= norms
                    for i, r in enumerate(cand_rows):
                        self._bge_passage_cache[(CORPUS_VERSION, BGE_MODEL_NAME, int(r["chunk_id"]))] = vecs[i]
            cached_cids = [c for c in top_cids if (CORPUS_VERSION, BGE_MODEL_NAME, c) in self._bge_passage_cache]
            if cached_cids:
                if self._bge_model is None:
                    from fastembed import TextEmbedding
                    self._bge_model = TextEmbedding(model_name=BGE_MODEL_NAME)
                q_vec = self._encode_bge_query(query)
                cand_mat = np.vstack([self._bge_passage_cache[(CORPUS_VERSION, BGE_MODEL_NAME, c)] for c in cached_cids])
                sims = cand_mat @ q_vec
                order = np.argsort(sims)[::-1]
                for rank_idx, pos in enumerate(order, 1):
                    cid = int(cached_cids[int(pos)])
                    semantic_ranks[cid] = rank_idx
                    semantic_scores[cid] = float(sims[int(pos)])

        if mode in ("semantic", "hybrid"):
            sem = self._load_semantic()
            if sem is not None:
                q_cnt = Counter(tokenize_for_svd(query))
                q_vec_vocab = np.zeros(len(sem["vocab"]), dtype=np.float32)
                tot = sum(q_cnt.values()) or 1
                for term, freq in q_cnt.items():
                    idx = sem["vocab"].get(term)
                    if idx is not None:
                        q_vec_vocab[idx] = ((1.0 + math.log(freq)) / (1.0 + math.log(tot))) * float(sem["idf"][idx])
                if np.any(q_vec_vocab):
                    q_latent = sem["vt"] @ q_vec_vocab
                    norm = float(np.linalg.norm(q_latent))
                    if norm > 0:
                        q_latent = q_latent / norm
                        sims = sem["doc_vecs"] @ q_latent
                        top_indices = np.argsort(sims)[::-1][: max(top_k * 6, 40)]
                        for rank_idx, arr_i in enumerate(top_indices, 1):
                            cid = int(sem["chunk_ids"][arr_i])
                            semantic_ranks[cid] = rank_idx
                            semantic_scores[cid] = float(sims[arr_i])

        candidate_ids = set(lexical_ranks.keys()) | set(semantic_ranks.keys())
        if not candidate_ids:
            conn.close()
            return []

        rrf_k = 60.0
        scored_ids: list[tuple[int, float]] = []
        for cid in candidate_ids:
            if mode == "bm25":
                sc = lexical_scores.get(cid, 0.0)
            elif mode in ("semantic", "neural"):
                sc = semantic_scores.get(cid, 0.0)
            elif mode == "hybrid_neural":
                # Hybrid RRF combining FTS5 BM25 + BAAI/bge-small-en-v1.5 neural dense vectors
                s_lex = (0.55 / (rrf_k + lexical_ranks[cid])) if cid in lexical_ranks else 0.0
                s_sem = (0.45 / (rrf_k + semantic_ranks[cid])) if cid in semantic_ranks else 0.0
                sc = s_lex + s_sem
            else:
                # Hybrid RRF (weighted 0.70 BM25 + 0.30 Dense LSA)
                s_lex = (0.70 / (rrf_k + lexical_ranks[cid])) if cid in lexical_ranks else 0.0
                s_sem = (0.30 / (rrf_k + semantic_ranks[cid])) if cid in semantic_ranks else 0.0
                sc = s_lex + s_sem
            scored_ids.append((cid, sc))

        scored_ids.sort(key=lambda x: x[1], reverse=True)
        selected_ids = [cid for cid, _ in scored_ids[: max(top_k * 4, 24)]]

        placeholders = ",".join("?" for _ in selected_ids)
        rows_map = {
            int(r["chunk_id"]): dict(r)
            for r in conn.execute(
                f"SELECT * FROM passages WHERE chunk_id IN ({placeholders})",
                selected_ids,
            ).fetchall()
        }
        conn.close()

        results: list[dict[str, Any]] = []
        pref_types = set(route_info.get("preferred_types") or [])
        chapter_counts: dict[tuple[str, str], int] = {}
        book_counts: dict[str, int] = {}
        seen_exact_hashes: set[str] = set()
        selected_token_sets: list[set[str]] = []
        top_score_ref = scored_ids[0][1] if scored_ids else 0.0
        for cid, final_score in scored_ids:
            row = rows_map.get(cid)
            if not row:
                continue
            if domain and domain.lower() not in row["domain"].lower():
                continue
            if source_type and row["source_type"] != source_type:
                continue
            if author and author.lower() not in row["authors"].lower():
                continue
            if edition and edition.lower() not in row["edition"].lower():
                continue
            if concept_id and concept_id.upper() not in row["concept_ids"].upper():
                continue
            if exact_dedup:
                norm_txt = re.sub(r"\s+", " ", row["passage_text"].strip().lower())
                h_txt = hashlib.sha256(norm_txt.encode("utf-8")).hexdigest()
                if h_txt in seen_exact_hashes:
                    continue
                seen_exact_hashes.add(h_txt)
            if deduplicate_near_identical:
                toks = set(re.findall(r"[a-zA-Z0-9]{3,}", row["passage_text"][:600].lower()))
                is_near_dup = False
                for prev_toks in selected_token_sets:
                    union_len = len(toks | prev_toks)
                    if union_len > 0 and (len(toks & prev_toks) / union_len) >= jaccard_threshold:
                        is_near_dup = True
                        break
                if is_near_dup:
                    continue
                selected_token_sets.append(toks)
            ch_key = (row["source_id"], row["chapter_title"])
            if max_per_chapter is not None and chapter_counts.get(ch_key, 0) >= max_per_chapter:
                if not (adaptive_diversity and top_score_ref > 0 and final_score >= 0.80 * top_score_ref):
                    continue
            if max_per_book is not None and book_counts.get(row["source_id"], 0) >= max_per_book:
                continue
            chapter_counts[ch_key] = chapter_counts.get(ch_key, 0) + 1
            book_counts[row["source_id"]] = book_counts.get(row["source_id"], 0) + 1
            boosted_score = final_score * (1.15 if (pref_types and row["source_type"] in pref_types) else 1.0)
            m_ch = re.search(r"(?:chapters/|/)(\d{1,3})-", row["file_path"])
            ch_num = int(m_ch.group(1)) if m_ch else 1
            snippet = re.sub(r"\s+", " ", row["passage_text"]).strip()[:420]
            resolved_fp = resolve_aekb_path(row["file_path"], KB_ROOT)
            try:
                portable_fp = resolved_fp.relative_to(KB_ROOT.resolve()).as_posix()
            except ValueError:
                portable_fp = str(resolved_fp)
            results.append(
                {
                    "chunk_id": cid,
                    "passage_id": f"{row['source_id']}::chunk_{cid}",
                    "book_id": row["source_id"],
                    "work_id": f"WORK-{row['source_id']}",
                    "edition_id": f"{row['source_id']}::{(row['edition'] or '1st').replace(' ', '_')}",
                    "chapter_number": ch_num,
                    "score": round(boosted_score, 6),
                    "bm25_score": round(lexical_scores.get(cid, 0.0), 4),
                    "semantic_cosine": round(semantic_scores.get(cid, 0.0), 4),
                    "query_route": route_info["intent"],
                    "source_id": row["source_id"],
                    "source_type": row["source_type"],
                    "domain": row["domain"],
                    "title": row["title"],
                    "chapter_title": row["chapter_title"],
                    "section_title": row["section_title"],
                    "authors": row["authors"],
                    "official_url": row["official_url"],
                    "license": row["license"],
                    "edition": row["edition"],
                    "concept_ids": row["concept_ids"],
                    "prerequisites": row["prerequisites"],
                    "file_path": portable_fp,
                    "converted_md_path": portable_fp,
                    "citation": f"{row['title']} ({row['edition']}) — Ch. {ch_num}: {row['chapter_title']} § {row['section_title']} [{portable_fp}]",
                    "snippet": snippet,
                }
            )
            if len(results) >= top_k:
                break
        if pref_types:
            results.sort(key=lambda x: x["score"], reverse=True)
        return results

    def search_with_confidence(
        self,
        query: str,
        top_k: int = 5,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        use_routing: bool = True,
        max_per_chapter: int = 2,
    ) -> dict[str, Any]:
        """Run retrieval with duplicate-chapter suppression, confidence scoring, and OOS abstention."""
        results = self.search(
            query=query,
            top_k=top_k,
            mode=mode,
            domain=domain,
            source_type=source_type,
            use_routing=use_routing,
            max_per_chapter=max_per_chapter,
        )
        question_verbs = {"explain", "compare", "describe", "define", "state", "list", "give", "does", "work", "together", "needed", "prevent", "guarantee", "related", "proprietary", "benchmarks", "experimental"}
        q_tokens = [t for t in self._query_tokens(query) if len(t) >= 3 and t not in question_verbs]
        if not results:
            return {
                "query": query,
                "mode": mode,
                "results": [],
                "confidence": 0.0,
                "token_coverage": 0.0,
                "abstain": True,
                "abstention_reason": "No matching passages found in index.",
            }
        top_hay = " ".join(
            f"{r.get('title','')} {r.get('chapter_title','')} {r.get('section_title','')} {r.get('snippet','')}"
            for r in results[:3]
        ).lower()
        matched_tokens = sum(1 for t in q_tokens if t in top_hay)
        token_cov = (matched_tokens / len(q_tokens)) if q_tokens else 0.0
        max_single_cov = 0.0
        if q_tokens:
            for r in results[:3]:
                rh = f"{r.get('title','')} {r.get('chapter_title','')} {r.get('section_title','')} {r.get('snippet','')}".lower()
                max_single_cov = max(max_single_cov, sum(1 for t in q_tokens if t in rh) / len(q_tokens))
        top_bm25 = float(results[0].get("bm25_score", 0.0))
        top_sem = float(results[0].get("semantic_cosine", 0.0))

        # Calibrated confidence combining lexical token coverage & BM25/semantic signals
        bm25_norm = min(top_bm25 / 35.0, 1.0)
        if mode == "semantic":
            confidence = round(0.55 * max(top_sem, 0.0) + 0.45 * token_cov, 4)
        elif mode == "hybrid_neural":
            confidence = round(0.40 * max(top_sem, 0.0) + 0.35 * bm25_norm + 0.25 * token_cov, 4)
        else:
            confidence = round(0.50 * bm25_norm + 0.50 * token_cov, 4)

        abstain = False
        reason = ""
        if token_cov < 0.38 or (len(q_tokens) >= 4 and max_single_cov < 0.35):
            abstain = True
            reason = f"Low query token coverage in top-3 passages (agg={token_cov:.2f}, max_single={max_single_cov:.2f})."
        elif mode != "semantic" and top_bm25 < 12.0 and token_cov < 0.55:
            abstain = True
            reason = f"Weak lexical BM25 score ({top_bm25:.2f} < 12.0) and partial coverage ({token_cov:.2f})."
        elif mode == "hybrid_neural" and top_sem < 0.54 and token_cov < 0.50:
            abstain = True
            reason = f"Low neural semantic cosine ({top_sem:.3f} < 0.54) and partial coverage ({token_cov:.2f})."

        return {
            "query": query,
            "mode": mode,
            "results": results,
            "confidence": confidence,
            "token_coverage": round(token_cov, 4),
            "top_bm25": round(top_bm25, 4),
            "abstain": abstain,
            "abstention_reason": reason,
        }


def run_retrieval_benchmark(golden_queries: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare BM25, Semantic SVD, and Hybrid RRF across golden queries."""
    engine = LibrarySearchEngine()
    metrics: dict[str, Any] = {}
    for mode in ("bm25", "semantic", "hybrid"):
        hits_at_5 = 0
        rr_sum = 0.0
        latencies_ms: list[float] = []
        details: list[dict[str, Any]] = []
        for gq in golden_queries:
            t0 = time.perf_counter()
            res = engine.search(gq["query"], top_k=5, mode=mode)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            expected_terms = [t.lower() for t in gq["expected_keywords"]]
            matched_rank = None
            for idx, r in enumerate(res, 1):
                hay = f"{r['source_id']} {r['title']} {r['chapter_title']} {r['section_title']} {r['snippet']}".lower()
                if any(term in hay for term in expected_terms):
                    matched_rank = idx
                    break
            if matched_rank is not None:
                hits_at_5 += 1
                rr_sum += 1.0 / matched_rank
            details.append(
                {
                    "query": gq["query"],
                    "matched_rank": matched_rank,
                    "top_hit": f"{res[0]['title']} :: {res[0]['section_title']}" if res else "NONE",
                    "top_source_id": res[0]["source_id"] if res else "NONE",
                    "license": res[0]["license"] if res else "NONE",
                }
            )
        n = max(len(golden_queries), 1)
        metrics[mode] = {
            "queries": len(golden_queries),
            "recall_at_5": round(hits_at_5 / n, 4),
            "mrr_at_5": round(rr_sum / n, 4),
            "avg_latency_ms": round(sum(latencies_ms) / n, 2),
            "details": details,
        }
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description="Build or query the incremental full-text & hybrid search index.")
    parser.add_argument("--rebuild", action="store_true", help="Force full index rebuild")
    parser.add_argument("--build-neural", action="store_true", help="Build/update 384-D BAAI/bge-small-en-v1.5 neural vectors")
    parser.add_argument("--query", help="Run a search query and print cited passages")
    parser.add_argument("--mode", default="hybrid_neural", choices=["bm25", "semantic", "hybrid", "neural", "hybrid_neural"])
    parser.add_argument("--domain", help="Filter by domain substring")
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()

    if args.query:
        eng = LibrarySearchEngine()
        print(json.dumps(eng.search(args.query, top_k=args.top_k, mode=args.mode, domain=args.domain), indent=2))
    else:
        stats = build_or_update_index(force_rebuild=args.rebuild)
        if args.build_neural:
            with sqlite3.connect(str(SEARCH_DB_PATH)) as nconn:
                stats["neural_bge"] = build_neural_bge_vectors(nconn)
        print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
