"""
Source-of-Truth Registry Database & Deduplication Engine for the
Global Scientific Books, Research and Technical Engineering Library.

Maintains SQLite registry (`source_registry.db`) and exports deterministic
`SOURCE_REGISTRY.csv` and `BOOK_LICENSE_AND_RIGHTS_MANIFEST.csv`.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import urlparse, urlunparse

KB_ROOT = Path(os.environ["AEKB_ROOT"]).resolve() if os.environ.get("AEKB_ROOT") else Path(__file__).resolve().parents[2]
REGISTRY_DIR = KB_ROOT / "data" / "databases" / "source-registry"
REGISTRY_DB_PATH = REGISTRY_DIR / "source_registry.db"
SOURCE_REGISTRY_CSV = KB_ROOT / "data" / "manifests" / "SOURCE_REGISTRY.csv"
BOOK_RIGHTS_CSV = KB_ROOT / "data" / "manifests" / "BOOK_LICENSE_AND_RIGHTS_MANIFEST.csv"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_title(title: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def normalize_edition(edition: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", " ", (edition or "1st").lower()).strip()
    replacements = {
        "first": "1",
        "1st": "1",
        "second": "2",
        "2nd": "2",
        "third": "3",
        "3rd": "3",
        "fourth": "4",
        "4th": "4",
        "fifth": "5",
        "5th": "5",
        "sixth": "6",
        "6th": "6",
        "seventh": "7",
        "7th": "7",
    }
    tokens = [replacements.get(tok, tok) for tok in cleaned.split() if tok not in {"ed", "edition"}]
    return " ".join(tokens) if tokens else "1"


def normalize_identifier(isbn_or_doi: str) -> str:
    val = (isbn_or_doi or "").strip()
    if not val:
        return ""
    low = val.lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if low.startswith(prefix):
            return "doi:" + low[len(prefix):].strip()
    if re.match(r"^10\.\d{4,9}/\S+$", low):
        return "doi:" + low
    digits = re.sub(r"[^0-9xX]", "", val)
    if len(digits) in (10, 13):
        return "isbn:" + digits.upper()
    return low


def canonicalize_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url.strip())
    scheme = "https" if parsed.scheme in ("http", "https") else parsed.scheme
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((scheme, netloc, path, "", "", ""))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class SourceRecord:
    source_id: str
    title: str
    authors: str
    publisher: str
    isbn_or_doi: str
    publication_date: str
    edition: str
    source_type: str
    domain: str
    license: str
    permissions: str
    official_url: str
    download_url: str
    local_file_location: str
    full_text_availability: str
    verification_date: str
    last_update: str
    content_checksum: str
    peer_review_status: str
    confidence_and_maturity: str
    related_concept_ids: str
    attribution_text: str = ""
    share_alike_required: bool = False
    non_commercial_only: bool = False
    no_derivatives: bool = False
    version_notes: str = ""
    word_count: int = 0
    chapter_count: int = 0
    work_id: str = ""
    editors: str = ""
    subdomains: str = ""
    importance_classification: str = "essential_foundational"
    authority_evidence: str = ""
    alternative_urls: str = ""
    discovery_source: str = "curated_manifest"
    rights_status: str = ""
    acquisition_status: str = "not_acquired"
    conversion_status: str = "not_applicable"
    ingestion_status: str = "registered"
    related_books: str = ""
    related_papers: str = ""
    related_standards: str = ""


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    authors TEXT NOT NULL,
    publisher TEXT NOT NULL,
    isbn_or_doi TEXT NOT NULL DEFAULT '',
    normalized_id TEXT NOT NULL DEFAULT '',
    publication_date TEXT NOT NULL DEFAULT '',
    edition TEXT NOT NULL DEFAULT '',
    normalized_edition TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL,
    domain TEXT NOT NULL,
    license TEXT NOT NULL,
    permissions TEXT NOT NULL,
    attribution_text TEXT NOT NULL DEFAULT '',
    share_alike_required INTEGER NOT NULL DEFAULT 0,
    non_commercial_only INTEGER NOT NULL DEFAULT 0,
    no_derivatives INTEGER NOT NULL DEFAULT 0,
    official_url TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    download_url TEXT NOT NULL DEFAULT '',
    local_file_location TEXT NOT NULL DEFAULT '',
    full_text_availability TEXT NOT NULL,
    verification_date TEXT NOT NULL,
    last_update TEXT NOT NULL,
    content_checksum TEXT NOT NULL DEFAULT '',
    peer_review_status TEXT NOT NULL,
    confidence_and_maturity TEXT NOT NULL,
    related_concept_ids TEXT NOT NULL DEFAULT '',
    version_notes TEXT NOT NULL DEFAULT '',
    word_count INTEGER NOT NULL DEFAULT 0,
    chapter_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_sources_norm_id ON sources(normalized_id);
CREATE INDEX IF NOT EXISTS idx_sources_canon_url ON sources(canonical_url);
CREATE INDEX IF NOT EXISTS idx_sources_title_ed ON sources(normalized_title, normalized_edition);
CREATE INDEX IF NOT EXISTS idx_sources_domain ON sources(domain);
CREATE INDEX IF NOT EXISTS idx_sources_type ON sources(source_type);

CREATE TABLE IF NOT EXISTS book_metadata (
    book_id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL,
    book_status TEXT NOT NULL,
    local_storage_eligible INTEGER NOT NULL DEFAULT 0,
    conversion_eligible INTEGER NOT NULL DEFAULT 0,
    ai_ingestion_eligible INTEGER NOT NULL DEFAULT 0,
    metadata_completeness_score REAL NOT NULL DEFAULT 0.0,
    metadata_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_book_meta_work ON book_metadata(work_id);
CREATE INDEX IF NOT EXISTS idx_book_meta_status ON book_metadata(book_status);
"""

BOOK_STATUS_ENUM = (
    "DISCOVERED_ONLY",
    "METADATA_VERIFIED",
    "OFFICIAL_SOURCE_FOUND",
    "AUTHORIZED_FULL_TEXT_AVAILABLE",
    "FULL_TEXT_ACQUIRED",
    "FULL_TEXT_CONVERSION_IN_PROGRESS",
    "PARTIALLY_INGESTED",
    "FULL_TEXT_INGESTED",
    "COMPLETENESS_VERIFIED",
    "INDEXED_AND_SEARCHABLE",
    "RESTRICTED_METADATA_ONLY",
    "PERMISSION_REQUIRED",
    "ACCESS_UNAVAILABLE",
    "CONVERSION_FAILED",
)


class SourceRegistryDB:
    def __init__(self, db_path: Path = REGISTRY_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(sources)").fetchall()}
            extra_cols = {
                "work_id": "TEXT NOT NULL DEFAULT ''",
                "editors": "TEXT NOT NULL DEFAULT ''",
                "subdomains": "TEXT NOT NULL DEFAULT ''",
                "importance_classification": "TEXT NOT NULL DEFAULT 'essential_foundational'",
                "authority_evidence": "TEXT NOT NULL DEFAULT ''",
                "alternative_urls": "TEXT NOT NULL DEFAULT ''",
                "discovery_source": "TEXT NOT NULL DEFAULT 'curated_manifest'",
                "rights_status": "TEXT NOT NULL DEFAULT ''",
                "acquisition_status": "TEXT NOT NULL DEFAULT 'not_acquired'",
                "conversion_status": "TEXT NOT NULL DEFAULT 'not_applicable'",
                "ingestion_status": "TEXT NOT NULL DEFAULT 'registered'",
                "related_books": "TEXT NOT NULL DEFAULT ''",
                "related_papers": "TEXT NOT NULL DEFAULT ''",
                "related_standards": "TEXT NOT NULL DEFAULT ''",
            }
            for col_name, col_def in extra_cols.items():
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE sources ADD COLUMN {col_name} {col_def}")

    def find_duplicate(self, record: SourceRecord) -> Optional[str]:
        """
        Deduplicate by:
        1. Exact source_id
        2. Normalized DOI or ISBN + normalized_edition (preserves distinct editions!)
        3. Canonical URL + normalized_edition (for single-book URLs)
        4. Normalized Title + Normalized Edition + Source Type
        Never merges distinct editions!
        """
        norm_title = normalize_title(record.title)
        norm_ed = normalize_edition(record.edition)
        norm_id = normalize_identifier(record.isbn_or_doi)
        canon_url = canonicalize_url(record.official_url)

        with self._connect() as conn:
            row = conn.execute(
                "SELECT source_id FROM sources WHERE source_id = ?",
                (record.source_id,),
            ).fetchone()
            if row:
                return str(row["source_id"])

            if norm_id:
                row = conn.execute(
                    "SELECT source_id FROM sources WHERE normalized_id = ? AND normalized_edition = ?",
                    (norm_id, norm_ed),
                ).fetchone()
                if row:
                    return str(row["source_id"])

            row = conn.execute(
                """
                SELECT source_id FROM sources
                WHERE normalized_title = ? AND normalized_edition = ? AND source_type = ?
                """,
                (norm_title, norm_ed, record.source_type),
            ).fetchone()
            if row:
                return str(row["source_id"])

            # Only deduplicate by canonical_url when title also overlaps (some umbrellas host multiple books, e.g. sre.google/books)
            if canon_url:
                row = conn.execute(
                    """
                    SELECT source_id FROM sources
                    WHERE canonical_url = ? AND normalized_title = ? AND normalized_edition = ?
                    """,
                    (canon_url, norm_title, norm_ed),
                ).fetchone()
                if row:
                    return str(row["source_id"])
        return None

    def upsert_source(self, record: SourceRecord) -> str:
        existing_id = self.find_duplicate(record)
        target_id = existing_id or record.source_id
        norm_title = normalize_title(record.title)
        norm_ed = normalize_edition(record.edition)
        norm_id = normalize_identifier(record.isbn_or_doi)
        canon_url = canonicalize_url(record.official_url)
        work_id = record.work_id or f"WORK-{sha256_text(norm_title)[:12].upper()}"
        rights_status = record.rights_status or (
            "open_full_text_permitted"
            if record.full_text_availability == "complete_markdown"
            else ("public_domain" if record.license == "PUBLIC-DOMAIN" else "commercial_or_restricted")
        )
        acq_status = record.acquisition_status
        conv_status = record.conversion_status
        ing_status = record.ingestion_status
        if record.full_text_availability == "complete_markdown":
            acq_status = "legally_acquired"
            conv_status = "converted_and_verified"
            ing_status = "fully_ingested"
        elif record.full_text_availability in ("bibliographic_only", "abstract_and_notes", "standard_metadata_and_summary"):
            if acq_status == "not_acquired":
                acq_status = "metadata_only_restricted"
            if ing_status == "registered":
                ing_status = "bibliographically_verified"

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    source_id, title, normalized_title, authors, publisher,
                    isbn_or_doi, normalized_id, publication_date, edition, normalized_edition,
                    source_type, domain, license, permissions, attribution_text,
                    share_alike_required, non_commercial_only, no_derivatives,
                    official_url, canonical_url, download_url, local_file_location,
                    full_text_availability, verification_date, last_update,
                    content_checksum, peer_review_status, confidence_and_maturity,
                    related_concept_ids, version_notes, word_count, chapter_count,
                    work_id, editors, subdomains, importance_classification,
                    authority_evidence, alternative_urls, discovery_source,
                    rights_status, acquisition_status, conversion_status,
                    ingestion_status, related_books, related_papers, related_standards
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?
                )
                ON CONFLICT(source_id) DO UPDATE SET
                    title = excluded.title,
                    normalized_title = excluded.normalized_title,
                    authors = excluded.authors,
                    publisher = excluded.publisher,
                    isbn_or_doi = CASE WHEN excluded.isbn_or_doi != '' THEN excluded.isbn_or_doi ELSE sources.isbn_or_doi END,
                    normalized_id = CASE WHEN excluded.normalized_id != '' THEN excluded.normalized_id ELSE sources.normalized_id END,
                    publication_date = excluded.publication_date,
                    edition = excluded.edition,
                    normalized_edition = excluded.normalized_edition,
                    source_type = excluded.source_type,
                    domain = excluded.domain,
                    license = excluded.license,
                    permissions = excluded.permissions,
                    attribution_text = excluded.attribution_text,
                    share_alike_required = excluded.share_alike_required,
                    non_commercial_only = excluded.non_commercial_only,
                    no_derivatives = excluded.no_derivatives,
                    official_url = excluded.official_url,
                    canonical_url = excluded.canonical_url,
                    download_url = excluded.download_url,
                    local_file_location = excluded.local_file_location,
                    full_text_availability = excluded.full_text_availability,
                    verification_date = excluded.verification_date,
                    last_update = excluded.last_update,
                    content_checksum = excluded.content_checksum,
                    peer_review_status = excluded.peer_review_status,
                    confidence_and_maturity = excluded.confidence_and_maturity,
                    related_concept_ids = excluded.related_concept_ids,
                    version_notes = excluded.version_notes,
                    word_count = excluded.word_count,
                    chapter_count = excluded.chapter_count,
                    work_id = excluded.work_id,
                    editors = excluded.editors,
                    subdomains = excluded.subdomains,
                    importance_classification = excluded.importance_classification,
                    authority_evidence = excluded.authority_evidence,
                    alternative_urls = excluded.alternative_urls,
                    discovery_source = excluded.discovery_source,
                    rights_status = excluded.rights_status,
                    acquisition_status = excluded.acquisition_status,
                    conversion_status = excluded.conversion_status,
                    ingestion_status = excluded.ingestion_status,
                    related_books = excluded.related_books,
                    related_papers = excluded.related_papers,
                    related_standards = excluded.related_standards
                """,
                (
                    target_id,
                    record.title,
                    norm_title,
                    record.authors,
                    record.publisher,
                    record.isbn_or_doi,
                    norm_id,
                    record.publication_date,
                    record.edition,
                    norm_ed,
                    record.source_type,
                    record.domain,
                    record.license,
                    record.permissions,
                    record.attribution_text,
                    int(record.share_alike_required),
                    int(record.non_commercial_only),
                    int(record.no_derivatives),
                    record.official_url,
                    canon_url,
                    record.download_url,
                    record.local_file_location,
                    record.full_text_availability,
                    record.verification_date,
                    record.last_update,
                    record.content_checksum,
                    record.peer_review_status,
                    record.confidence_and_maturity,
                    record.related_concept_ids,
                    record.version_notes,
                    record.word_count,
                    record.chapter_count,
                    work_id,
                    record.editors,
                    record.subdomains,
                    record.importance_classification,
                    record.authority_evidence,
                    record.alternative_urls,
                    record.discovery_source,
                    rights_status,
                    acq_status,
                    conv_status,
                    ing_status,
                    record.related_books,
                    record.related_papers,
                    record.related_standards,
                ),
            )
        return target_id

    def list_sources(self, source_type: Optional[str] = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if source_type:
                rows = conn.execute(
                    "SELECT * FROM sources WHERE source_type = ? ORDER BY domain, title, edition",
                    (source_type,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM sources ORDER BY source_type, domain, title, edition"
                ).fetchall()
            return [dict(r) for r in rows]

    def export_csv_manifests(
        self,
        source_csv_path: Path = SOURCE_REGISTRY_CSV,
        book_rights_csv_path: Path = BOOK_RIGHTS_CSV,
    ) -> tuple[int, int]:
        rows = self.list_sources()
        source_fields = [
            "source_id",
            "title",
            "authors",
            "publisher",
            "isbn_or_doi",
            "publication_date",
            "edition",
            "source_type",
            "domain",
            "license",
            "permissions",
            "official_url",
            "download_url",
            "local_file_location",
            "full_text_availability",
            "verification_date",
            "last_update",
            "content_checksum",
            "peer_review_status",
            "confidence_and_maturity",
            "related_concept_ids",
            "word_count",
            "chapter_count",
            "version_notes",
        ]
        with source_csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=source_fields, extrasaction="ignore")
            writer.writeheader()
            for r in rows:
                writer.writerow(r)

        book_rows = [
            r for r in rows if r["source_type"] in (
                "open_textbook_full",
                "restricted_book_bibliographic",
                "discovered_book_bibliographic",
            )
        ]
        rights_fields = [
            "source_id",
            "source_type",
            "title",
            "authors",
            "publisher",
            "edition",
            "publication_date",
            "domain",
            "license",
            "full_text_availability",
            "permissions",
            "license_field_populated",
            "license_url_found",
            "license_identity_verified",
            "license_terms_reviewed",
            "local_storage_authorized",
            "conversion_authorized",
            "ai_ingestion_authorized",
            "attribution_requirements_recorded",
            "license_verification_status",
            "attribution_text",
            "share_alike_required",
            "non_commercial_only",
            "no_derivatives",
            "official_url",
            "download_url",
            "local_file_location",
            "verification_date",
            "content_checksum",
        ]
        with book_rights_csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=rights_fields, extrasaction="ignore")
            writer.writeheader()
            for r in book_rows:
                stype = r["source_type"]
                lic = (r.get("license") or "").strip()
                pop = bool(lic and lic.lower() not in ("unknown", "unspecified"))
                is_full = stype == "open_textbook_full"
                is_curated_rest = stype == "restricted_book_bibliographic"
                reviewed = is_full or is_curated_rest
                url_found = bool(r.get("official_url"))
                attr_rec = bool(r.get("attribution_text"))
                if is_full:
                    v_status = "AI_INGESTION_AUTHORIZED"
                elif is_curated_rest:
                    v_status = "LICENSE_TERMS_REVIEWED"
                elif pop:
                    v_status = "LICENSE_FIELD_POPULATED"
                else:
                    v_status = "UNVERIFIED"
                out_row = dict(r)
                out_row.update({
                    "license_field_populated": pop,
                    "license_url_found": url_found,
                    "license_identity_verified": reviewed,
                    "license_terms_reviewed": reviewed,
                    "local_storage_authorized": is_full,
                    "conversion_authorized": is_full,
                    "ai_ingestion_authorized": is_full,
                    "attribution_requirements_recorded": attr_rec,
                    "license_verification_status": v_status,
                })
                writer.writerow(out_row)

        return len(rows), len(book_rows)

    def summary_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            by_type = {
                r["source_type"]: r["cnt"]
                for r in conn.execute(
                    "SELECT source_type, COUNT(*) AS cnt FROM sources GROUP BY source_type"
                ).fetchall()
            }
            domains = [
                r["domain"]
                for r in conn.execute("SELECT DISTINCT domain FROM sources ORDER BY domain").fetchall()
            ]
            totals = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_sources,
                    SUM(CASE WHEN license != '' AND license != 'Unknown' THEN 1 ELSE 0 END) AS verified_licenses,
                    SUM(word_count) AS total_words,
                    SUM(chapter_count) AS total_chapters
                FROM sources
                """
            ).fetchone()
            return {
                "by_type": by_type,
                "domains_count": len(domains),
                "domains": domains,
                "total_sources": totals["total_sources"] or 0,
                "verified_licenses": totals["verified_licenses"] or 0,
                "total_words": totals["total_words"] or 0,
                "total_chapters": totals["total_chapters"] or 0,
            }

    def upsert_book_metadata(
        self,
        book_id: str,
        work_id: str,
        book_status: str,
        local_storage_eligible: bool,
        conversion_eligible: bool,
        ai_ingestion_eligible: bool,
        metadata_completeness_score: float,
        metadata_dict: dict[str, Any],
    ) -> None:
        if book_status not in BOOK_STATUS_ENUM:
            raise ValueError(f"Invalid book_status: {book_status}")
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO book_metadata (
                    book_id, work_id, book_status,
                    local_storage_eligible, conversion_eligible, ai_ingestion_eligible,
                    metadata_completeness_score, metadata_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(book_id) DO UPDATE SET
                    work_id = excluded.work_id,
                    book_status = excluded.book_status,
                    local_storage_eligible = excluded.local_storage_eligible,
                    conversion_eligible = excluded.conversion_eligible,
                    ai_ingestion_eligible = excluded.ai_ingestion_eligible,
                    metadata_completeness_score = excluded.metadata_completeness_score,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    book_id,
                    work_id,
                    book_status,
                    int(local_storage_eligible),
                    int(conversion_eligible),
                    int(ai_ingestion_eligible),
                    float(metadata_completeness_score),
                    json.dumps(metadata_dict, ensure_ascii=False),
                    now,
                ),
            )

    def get_book_metadata(self, book_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM book_metadata WHERE book_id = ?", (book_id,)).fetchone()
            if not row:
                return None
            out = dict(row)
            out["metadata"] = json.loads(out.pop("metadata_json"))
            return out
