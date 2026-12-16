"""Incremental Knowledge Factory: SSRF-safe acquisition, rights gating, multi-format parsing, checkpoints & selective indexing (W5)."""

from __future__ import annotations

import hashlib
import html.parser
import http.client
import ipaddress
import json
import os
import posixpath
import re
import socket
import sqlite3
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np

from aekb.acquisition.rights import OPEN_LICENSES, evaluate_item_rights
from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings, ensure_seeded_runtime_db
from aekb.domain.contracts import IndexFamily
from aekb.domain.models import HonestStatus, utc_now_iso
from aekb.ingestion.page_attribution import attribute_pages_for_ordered_chunks
from aekb.ingestion.pipeline import CheckpointedIngestionPipeline
from aekb.retrieval.v37_engine import BGEQueryEmbedder

_TAG_WS_RE = re.compile(r"\s+")
_HEADING_MD_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_PASSAGES_DDL = """
CREATE TABLE IF NOT EXISTS passages (
    chunk_id INTEGER PRIMARY KEY,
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
    concept_ids TEXT NOT NULL,
    prerequisites TEXT NOT NULL,
    word_count INTEGER NOT NULL,
    passage_text TEXT NOT NULL,
    scope_class TEXT NOT NULL DEFAULT 'software_primary',
    page_start INTEGER,
    page_end INTEGER
);
"""
_PASSAGES_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(
    title, chapter_title, section_title, concept_ids, passage_text,
    content='passages', content_rowid='chunk_id'
);
"""


def _is_forbidden_ip(ip_str: str) -> bool:
    ip_obj = ipaddress.ip_address(ip_str)
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_remote_source_url(url: str) -> str:
    """Enforce SSRF protections: HTTP(S) only, no embedded credentials, no private/loopback/metadata IPs."""
    parsed = urllib.parse.urlsplit((url or "").strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported remote URL scheme: {scheme!r}")
    if parsed.username or parsed.password:
        raise ValueError("Remote source URLs must not contain embedded credentials")
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("Remote source URL missing hostname")
    low_host = hostname.lower()
    if low_host in {"localhost", "localhost.localdomain", "metadata.google.internal"}:
        raise ValueError(f"Blocked forbidden local/metadata hostname: {hostname}")

    try:
        # Direct IP literal check first
        ip_literal = ipaddress.ip_address(hostname.strip("[]"))
        if _is_forbidden_ip(str(ip_literal)):
            raise ValueError(f"Blocked non-public IP literal: {ip_literal}")
    except ValueError as exc:
        if "Blocked" in str(exc):
            raise
        # Resolve DNS hostnames safely
        try:
            infos = socket.getaddrinfo(hostname, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as dns_exc:
            raise ValueError(f"Failed DNS resolution for remote host {hostname}: {dns_exc}") from dns_exc
        if not infos:
            raise ValueError(f"No DNS records returned for {hostname}")
        for info in infos:
            addr = info[4][0].split("%")[0]
            if _is_forbidden_ip(addr):
                raise ValueError(f"Blocked SSRF target IP {addr} resolved for host {hostname}")

    return urllib.parse.urlunsplit((scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))


class _SSRFSafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Optional[urllib.request.Request]:
        absolute_next = urllib.parse.urljoin(req.full_url, newurl)
        validate_remote_source_url(absolute_next)
        return super().redirect_request(req, fp, code, msg, headers, absolute_next)


class _StructuredHTMLParser(html.parser.HTMLParser):
    """Strip <script>/<style> and preserve heading hierarchy from HTML documents."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._heading_tag: Optional[str] = None
        self._heading_buf: list[str] = []
        self._text_buf: list[str] = []
        self.sections: list[tuple[str, str]] = []
        self._current_heading = "Introduction"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        low = tag.lower()
        if low in {"script", "style", "noscript"}:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if low in {"h1", "h2", "h3", "h4"}:
            self._flush_section()
            self._heading_tag = low
            self._heading_buf = []
        elif low in {"p", "li", "pre", "code", "div", "tr", "br"}:
            self._text_buf.append("\n")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in {"script", "style", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if self._heading_tag == low:
            heading_txt = _TAG_WS_RE.sub(" ", "".join(self._heading_buf)).strip()
            if heading_txt:
                self._current_heading = heading_txt
            self._heading_tag = None
            self._heading_buf = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._heading_tag is not None:
            self._heading_buf.append(data)
        else:
            self._text_buf.append(data)

    def _flush_section(self) -> None:
        body = _TAG_WS_RE.sub(" ", "".join(self._text_buf)).strip()
        self._text_buf = []
        if body:
            self.sections.append((self._current_heading, body))

    def close(self) -> None:
        super().close()
        self._flush_section()


@dataclass(frozen=True)
class SourceSpec:
    """Declarative source registration entry for Knowledge Factory ingestion."""

    source_id: str
    title: str
    location: str  # Local file path or public http(s) URL
    domain: str = "software-engineering"
    authors: str = ""
    edition: str = "1st"
    source_type: str = "open_book_full_text"
    concept_ids: str = ""
    platform_trust: str = "official_publisher"
    item_host_relationship: str = "hosted_by_source"
    access_mode: str = "public_direct_download"
    download_authorization: str = "confirmed_explicit"
    processing_rights: str = "confirmed"
    redistribution_rights: str = "allowed_under_license"
    license_id: str = "CC-BY-4.0"
    official_url: str = ""


class IncrementalKnowledgeFactory:
    """Checkpointed, rights-gated multi-format Knowledge Factory with selective FTS+BGE updates."""

    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        self.settings = settings or AEKBSettings()
        self.store = SQLitePlatformStore(ensure_seeded_runtime_db(self.settings))
        self.pipeline = CheckpointedIngestionPipeline(self.settings, self.store)
        pdir = str(self.settings.root_dir / "scripts" / "pipeline")
        if pdir not in __import__("sys").path:
            __import__("sys").path.insert(0, pdir)
        from grounding_engine import sanitize_untrusted_text  # type: ignore

        self._sanitize = sanitize_untrusted_text

    def _acquire_bytes(self, location: str, work_dir: Path) -> tuple[Path, str]:
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", location):
            safe_url = validate_remote_source_url(location)
            opener = urllib.request.build_opener(_SSRFSafeRedirectHandler())
            req = urllib.request.Request(safe_url, headers={"User-Agent": "AEKB-KnowledgeFactory/1.0"})
            with opener.open(req, timeout=30) as resp:
                raw = resp.read(50 * 1024 * 1024)  # 50 MB hard cap per remote file
                ctype = (resp.headers.get("Content-Type") or "").lower()
            suffix = Path(urllib.parse.urlsplit(safe_url).path).suffix.lower()
            if not suffix:
                if "pdf" in ctype:
                    suffix = ".pdf"
                elif "epub" in ctype:
                    suffix = ".epub"
                elif "html" in ctype:
                    suffix = ".html"
                else:
                    suffix = ".md"
            dst = work_dir / f"acquired{suffix}"
            dst.write_bytes(raw)
            return dst, safe_url

        local = Path(location)
        if not local.is_absolute():
            local = (self.settings.root_dir / local).resolve()
        if not local.exists() or local.stat().st_size == 0:
            raise FileNotFoundError(f"Missing or zero-byte source file: {local}")
        return local, str(local)

    def _extract_chunks(self, file_path: Path, spec: SourceSpec) -> list[dict[str, Any]]:
        ext = file_path.suffix.lower()
        raw_chunks: list[dict[str, Any]] = []

        if ext == ".pdf":
            import pymupdf

            doc = pymupdf.open(str(file_path))
            try:
                for page_idx in range(len(doc)):
                    page_num = page_idx + 1
                    txt = _TAG_WS_RE.sub(" ", doc[page_idx].get_text("text") or "").strip()
                    if len(txt.split()) < 3:
                        continue
                    for piece in self._split_words(txt, max_words=280):
                        marked = f"<!-- Page {page_num} -->\n{piece}"
                        raw_chunks.append(
                            {
                                "chapter_title": f"Page {page_num}",
                                "section_title": f"Page {page_num}",
                                "passage_text": marked,
                                "page_start": page_num,
                                "page_end": page_num,
                            }
                        )
            finally:
                doc.close()

        elif ext == ".epub":
            raw_chunks.extend(self._extract_epub_chunks(file_path))

        elif ext in {".html", ".htm"}:
            parser = _StructuredHTMLParser()
            parser.feed(file_path.read_text(encoding="utf-8", errors="replace"))
            parser.close()
            for heading, body in parser.sections:
                for piece in self._split_words(body, max_words=280):
                    raw_chunks.append(
                        {
                            "chapter_title": heading,
                            "section_title": heading,
                            "passage_text": piece,
                            "page_start": None,
                            "page_end": None,
                        }
                    )

        else:
            # Markdown / plain text
            text = file_path.read_text(encoding="utf-8", errors="replace")
            chap = spec.title
            sec = "Introduction"
            buf: list[str] = []
            sections: list[tuple[str, str, str]] = []
            for line in text.splitlines():
                hm = _HEADING_MD_RE.match(line)
                if hm:
                    if buf:
                        body = "\n".join(buf).strip()
                        if body:
                            sections.append((chap, sec, body))
                        buf = []
                    lvl = len(hm.group(1))
                    heading_txt = hm.group(2).strip()
                    if lvl == 1:
                        chap = heading_txt
                        sec = heading_txt
                    else:
                        sec = heading_txt
                else:
                    buf.append(line)
            if buf:
                body = "\n".join(buf).strip()
                if body:
                    sections.append((chap, sec, body))

            md_chunks: list[dict[str, Any]] = []
            for c_title, s_title, body in sections:
                clean_body = _TAG_WS_RE.sub(" ", body).strip()
                if not clean_body:
                    continue
                for piece in self._split_words(clean_body, max_words=280):
                    md_chunks.append(
                        {
                            "chapter_title": c_title,
                            "section_title": s_title,
                            "passage_text": piece,
                            "page_start": None,
                            "page_end": None,
                        }
                    )
            if md_chunks:
                md_spans = attribute_pages_for_ordered_chunks(
                    [ch["passage_text"] for ch in md_chunks]
                )
                for ch, (p_start, p_end) in zip(md_chunks, md_spans):
                    ch["page_start"] = p_start
                    ch["page_end"] = p_end
                raw_chunks.extend(md_chunks)

        # Prompt-injection sanitization, quality filter & exact content dedup
        seen_hashes: set[str] = set()
        verified_chunks: list[dict[str, Any]] = []
        for ch in raw_chunks:
            sanitized, _ = self._sanitize(ch["passage_text"])
            wc = len(sanitized.split())
            if wc < 3:
                continue
            digest = hashlib.sha256(" ".join(sanitized.lower().split()).encode("utf-8")).hexdigest()
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            verified_chunks.append({**ch, "passage_text": sanitized, "word_count": wc})
        return verified_chunks

    @staticmethod
    def _split_words(text: str, *, max_words: int = 280) -> list[str]:
        words = text.split()
        if len(words) <= max_words:
            return [text]
        out: list[str] = []
        step = max(max_words - 30, 50)
        for i in range(0, len(words), step):
            seg = " ".join(words[i : i + max_words]).strip()
            if seg:
                out.append(seg)
            if i + max_words >= len(words):
                break
        return out

    def _extract_epub_chunks(self, epub_path: Path) -> list[dict[str, Any]]:
        chunks: list[dict[str, Any]] = []
        with zipfile.ZipFile(epub_path, "r") as zf:
            # Strict zip-slip traversal check across all archive members
            for info in zf.infolist():
                norm = posixpath.normpath(info.filename.replace("\\", "/"))
                if norm.startswith("/") or norm.startswith("..") or "/../" in norm:
                    raise ValueError(f"Blocked unsafe EPUB archive path traversal entry: {info.filename}")

            names = set(zf.namelist())
            opf_path: Optional[str] = None
            if "META-INF/container.xml" in names:
                root = ET.fromstring(zf.read("META-INF/container.xml"))
                for rf in root.iter():
                    if rf.tag.endswith("rootfile") and rf.attrib.get("full-path"):
                        opf_path = rf.attrib["full-path"]
                        break

            html_members: list[str] = []
            if opf_path and opf_path in names:
                opf_root = ET.fromstring(zf.read(opf_path))
                base_dir = posixpath.dirname(opf_path)
                manifest_hrefs: dict[str, str] = {}
                spine_ids: list[str] = []
                for el in opf_root.iter():
                    if el.tag.endswith("item") and el.attrib.get("id") and el.attrib.get("href"):
                        manifest_hrefs[el.attrib["id"]] = posixpath.normpath(
                            posixpath.join(base_dir, el.attrib["href"])
                        )
                    elif el.tag.endswith("itemref") and el.attrib.get("idref"):
                        spine_ids.append(el.attrib["idref"])
                for sid in spine_ids:
                    href = manifest_hrefs.get(sid)
                    if href and href in names:
                        html_members.append(href)
            if not html_members:
                html_members = sorted(
                    n for n in names if n.lower().endswith((".xhtml", ".html", ".htm"))
                )

            for member in html_members:
                parser = _StructuredHTMLParser()
                parser.feed(zf.read(member).decode("utf-8", errors="replace"))
                parser.close()
                for heading, body in parser.sections:
                    for piece in self._split_words(body, max_words=280):
                        chunks.append(
                            {
                                "chapter_title": heading,
                                "section_title": heading,
                                "passage_text": piece,
                                "page_start": None,
                                "page_end": None,
                            }
                        )
        return chunks

    def ingest_source(
        self,
        spec: SourceSpec,
        target_index_dir: Path,
        *,
        job_id: str = "factory-manual",
        ocr_confidence: Optional[float] = None,
        compute_bge_vectors: bool = True,
    ) -> dict[str, Any]:
        """Run rights-gated, checkpointed, selective incremental ingestion into target_index_dir."""
        # Guard against ever mutating immutable baseline V3.6 or canonical V3.7 stores directly
        resolved_target = target_index_dir.resolve()
        for protected_dir in (
            self.settings.library_search_db.parent.resolve(),
            (self.settings.indexes_dir / "v3_7").resolve(),
        ):
            if resolved_target == protected_dir:
                raise PermissionError(
                    f"Knowledge Factory refuses to overwrite protected canonical store {protected_dir}; use a staging or pack directory."
                )

        # Stage 1: Mandatory 7-field Rights Gate
        rights = evaluate_item_rights(
            platform_trust=spec.platform_trust,
            item_host_relationship=spec.item_host_relationship,
            access_mode=spec.access_mode,
            download_authorization=spec.download_authorization,
            processing_rights=spec.processing_rights,
            redistribution_rights=spec.redistribution_rights,
            license_id=spec.license_id,
        )
        if not rights.acquire_locally or not rights.index_locally:
            return {
                "source_id": spec.source_id,
                "status": rights.status.value,
                "reason": rights.reason,
                "chunks_indexed": 0,
            }

        if ocr_confidence is not None and ocr_confidence < 0.72:
            return {
                "source_id": spec.source_id,
                "status": HonestStatus.PARTIALLY_PROCESSED.value,
                "reason": f"Low OCR confidence ({ocr_confidence:.2f} < 0.72)",
                "chunks_indexed": 0,
            }

        # Stage 2: SSRF-safe Acquisition & Content Fingerprint
        with tempfile.TemporaryDirectory() as tmp_dl:
            local_file, resolved_loc = self._acquire_bytes(spec.location, Path(tmp_dl))
            content_sha = hashlib.sha256(local_file.read_bytes()).hexdigest()

            prev_cp = self.store.get_checkpoint(job_id, "factory_source_indexed", spec.source_id)
            if (
                prev_cp
                and prev_cp.get("status") == HonestStatus.INDEXED.value
                and prev_cp.get("details", {}).get("content_sha256") == content_sha
                and (resolved_target / "library_search_v3_7.db").exists()
            ):
                return {
                    "source_id": spec.source_id,
                    "status": HonestStatus.INDEXED.value,
                    "skipped_unchanged": True,
                    "content_sha256": content_sha,
                    "chunks_indexed": int(prev_cp["details"].get("chunks_indexed", 0)),
                }

            self.store.set_checkpoint(
                job_id,
                "factory_acquired",
                spec.source_id,
                HonestStatus.VERIFIED_COMPLETE.value,
                {"location": resolved_loc, "content_sha256": content_sha},
            )

            # Stage 3: Format Extraction & Structural Chunking
            chunks = self._extract_chunks(local_file, spec)
            if not chunks:
                return {
                    "source_id": spec.source_id,
                    "status": HonestStatus.DOWNLOADED_UNVERIFIED.value,
                    "reason": "No extractable content chunks produced",
                    "chunks_indexed": 0,
                }
            self.store.set_checkpoint(
                job_id,
                "factory_chunked",
                spec.source_id,
                HonestStatus.VERIFIED_COMPLETE.value,
                {"chunk_count": len(chunks), "content_sha256": content_sha},
            )

        # Stage 4: BGE Embedding Generation matching exact V3.7 vector space (no "passage: " prefix)
        resolved_target.mkdir(parents=True, exist_ok=True)
        building_sentinel = resolved_target / ".BUILDING"
        building_sentinel.write_text(f"Updating {spec.source_id} at {utc_now_iso()}\n", encoding="utf-8")

        try:
            if compute_bge_vectors:
                embedder = BGEQueryEmbedder.get_instance("BAAI/bge-small-en-v1.5", self.settings.models_dir)
                model = embedder._ensure_loaded()
                doc_texts = [
                    f"{spec.title} | {ch['section_title']}\n{ch['passage_text'][:1400]}"
                    for ch in chunks
                ]
                emb_rows = [np.asarray(v, dtype=np.float32) for v in model.embed(doc_texts, batch_size=32)]
                new_vecs = np.vstack(emb_rows) if emb_rows else np.zeros((0, 384), dtype=np.float32)
                norms = np.linalg.norm(new_vecs, axis=1, keepdims=True)
                norms[norms == 0.0] = 1.0
                new_vecs = new_vecs / norms
            else:
                new_vecs = np.zeros((len(chunks), 384), dtype=np.float32)

            # Stage 5: Selective SQLite + FTS5 + Atomic Numpy Rebuild
            search_db = resolved_target / "library_search_v3_7.db"
            platform_db = resolved_target / "aekb_platform_v3_7.db"
            if not platform_db.exists():
                SQLitePlatformStore(platform_db)

            conn = sqlite3.connect(str(search_db), timeout=30.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.executescript(_PASSAGES_DDL + _PASSAGES_FTS_DDL)
                existing_max = conn.execute("SELECT COALESCE(MAX(chunk_id), 0) FROM passages").fetchone()[0]
                next_cid = int(existing_max) + 1

                old_ids = [
                    int(r[0])
                    for r in conn.execute(
                        "SELECT chunk_id FROM passages WHERE source_id = ?",
                        (spec.source_id,),
                    ).fetchall()
                ]
                if old_ids:
                    conn.execute("DELETE FROM passages WHERE source_id = ?", (spec.source_id,))

                inserted_cids: list[int] = []
                for idx, ch in enumerate(chunks):
                    cid = next_cid + idx
                    inserted_cids.append(cid)
                    conn.execute(
                        """
                        INSERT INTO passages(
                            chunk_id, file_path, source_id, source_type, domain, title,
                            chapter_title, section_title, authors, official_url, license,
                            edition, concept_ids, prerequisites, word_count, passage_text,
                            scope_class, page_start, page_end
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, 'software_primary', ?, ?)
                        """,
                        (
                            cid,
                            resolved_loc,
                            spec.source_id,
                            spec.source_type,
                            spec.domain,
                            spec.title,
                            ch["chapter_title"],
                            ch["section_title"],
                            spec.authors,
                            spec.official_url or resolved_loc,
                            spec.license_id,
                            spec.edition,
                            spec.concept_ids,
                            int(ch["word_count"]),
                            ch["passage_text"],
                            ch["page_start"],
                            ch["page_end"],
                        ),
                    )
                conn.execute("INSERT INTO passages_fts(passages_fts) VALUES('rebuild')")
                conn.commit()
            finally:
                conn.close()

            # Rebuild aligned chunk_ids_v3_7.npy, doc_vecs_v3_7.npy, valid_mask_v3_7.npy atomically
            vecs_p = resolved_target / "doc_vecs_v3_7.npy"
            cids_p = resolved_target / "chunk_ids_v3_7.npy"
            mask_p = resolved_target / "valid_mask_v3_7.npy"

            keep_vecs = np.zeros((0, 384), dtype=np.float32)
            keep_cids = np.zeros((0,), dtype=np.int64)
            keep_mask = np.zeros((0,), dtype=bool)
            old_set = set(old_ids)
            if vecs_p.exists() and cids_p.exists() and mask_p.exists():
                prev_cids = np.load(cids_p)
                prev_vecs = np.load(vecs_p)
                prev_mask = np.load(mask_p)
                keep_bool = np.array([int(c) not in old_set for c in prev_cids], dtype=bool)
                keep_cids = prev_cids[keep_bool]
                keep_vecs = prev_vecs[keep_bool]
                keep_mask = prev_mask[keep_bool]

            new_cids_arr = np.array(inserted_cids, dtype=np.int64)
            new_mask_arr = np.ones((len(inserted_cids),), dtype=bool)

            merged_cids = np.concatenate([keep_cids, new_cids_arr])
            merged_vecs = np.vstack([keep_vecs, new_vecs]) if keep_vecs.size else new_vecs
            merged_mask = np.concatenate([keep_mask, new_mask_arr])

            order = np.argsort(merged_cids)
            merged_cids = merged_cids[order]
            merged_vecs = merged_vecs[order].astype(np.float32)
            merged_mask = merged_mask[order].astype(bool)

            def _atomic_npy(path: Path, arr: np.ndarray) -> str:
                tmp = path.with_name(path.name + ".tmp.npy")
                np.save(tmp, arr)
                os.replace(tmp, path)
                return hashlib.sha256(path.read_bytes()).hexdigest()

            sha_vecs = _atomic_npy(vecs_p, merged_vecs)
            sha_cids = _atomic_npy(cids_p, merged_cids)
            sha_mask = _atomic_npy(mask_p, merged_mask)
            sha_sdb = hashlib.sha256(search_db.read_bytes()).hexdigest()
            sha_pdb = hashlib.sha256(platform_db.read_bytes()).hexdigest()

            manifest = {
                "manifest_version": "1.0",
                "manifest_id": f"IDX-FACTORY-{hashlib.sha256(str(resolved_target).encode()).hexdigest()[:8].upper()}",
                "index_version": IndexFamily.V3_7.value,
                "generated_at": utc_now_iso(),
                "corpus_snapshot": {
                    "total_passages": int(len(merged_cids)),
                    "eligible_passages": int(np.sum(merged_mask)),
                    "quarantined_passages": int(len(merged_mask) - np.sum(merged_mask)),
                },
                "embedding_model": {
                    "model_id": "BAAI/bge-small-en-v1.5",
                    "dimension": 384,
                    "dtype": "float32",
                    "normalization": "L2",
                    "passage_prefix": "passage: ",
                    "query_prefix": "query: ",
                },
                "reranker": {"enabled": False},
                "artifacts": {
                    "library_search_db": {"rel_path": search_db.name, "size_bytes": search_db.stat().st_size, "sha256": sha_sdb},
                    "aekb_platform_db": {"rel_path": platform_db.name, "size_bytes": platform_db.stat().st_size, "sha256": sha_pdb},
                    "doc_vecs": {"rel_path": vecs_p.name, "shape": list(merged_vecs.shape), "dtype": "float32", "size_bytes": vecs_p.stat().st_size, "sha256": sha_vecs},
                    "chunk_ids": {"rel_path": cids_p.name, "shape": list(merged_cids.shape), "dtype": "int64", "size_bytes": cids_p.stat().st_size, "sha256": sha_cids},
                    "valid_mask": {"rel_path": mask_p.name, "shape": list(merged_mask.shape), "dtype": "bool", "size_bytes": mask_p.stat().st_size, "sha256": sha_mask},
                },
            }
            man_tmp = resolved_target / "MANIFEST_V3_7.json.tmp"
            man_tmp.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            os.replace(man_tmp, resolved_target / "MANIFEST_V3_7.json")
        finally:
            if building_sentinel.exists():
                building_sentinel.unlink()

        self.store.set_checkpoint(
            job_id,
            "factory_source_indexed",
            spec.source_id,
            HonestStatus.INDEXED.value,
            {
                "content_sha256": content_sha,
                "chunks_indexed": len(chunks),
                "target_index_dir": str(resolved_target),
            },
        )
        return {
            "source_id": spec.source_id,
            "status": HonestStatus.INDEXED.value,
            "skipped_unchanged": False,
            "content_sha256": content_sha,
            "chunks_indexed": len(chunks),
            "target_index_dir": str(resolved_target),
            "verified_page_chunks": sum(1 for c in chunks if c["page_start"] is not None),
        }


__all__ = [
    "IncrementalKnowledgeFactory",
    "SourceSpec",
    "validate_remote_source_url",
]
