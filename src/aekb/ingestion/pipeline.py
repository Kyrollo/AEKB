"""22-stage checkpointed, idempotent ingestion and completeness pipeline (Spec Section 6.1)."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.adapters.sqlite_registry import SQLiteRegistryAdapter
from aekb.config import AEKBSettings, ensure_seeded_runtime_db
from aekb.domain.models import CorpusScopeClass, HonestStatus, utc_now_iso
from aekb.taxonomy.software_taxonomy import classify_text_scope

PIPELINE_STAGES: tuple[str, ...] = (
    "01_discovery",
    "02_candidate_normalization",
    "03_deduplication_and_edition",
    "04_rights_and_access_validation",
    "05_acquisition",
    "06_file_integrity",
    "07_completeness_verification",
    "08_format_normalization",
    "09_structural_parsing",
    "10_ocr_if_appropriate",
    "11_chapter_segmentation",
    "12_metadata_extraction",
    "13_concept_entity_extraction",
    "14_pattern_practice_extraction",
    "15_relationship_extraction",
    "16_provenance_alignment",
    "17_quality_validation",
    "18_full_text_indexing",
    "19_vector_embedding",
    "20_knowledge_graph_update",
    "21_retrieval_benchmark_update",
    "22_ingestion_report",
)


def _ensure_legacy_pipeline_on_path(settings: AEKBSettings) -> None:
    pdir = str(settings.root_dir / "scripts" / "pipeline")
    if pdir not in sys.path:
        sys.path.insert(0, pdir)


class CheckpointedIngestionPipeline:
    """Restartable, checkpointed ingestion orchestrator wrapping verified document/completeness tools."""

    def __init__(self, settings: AEKBSettings, store: Optional[SQLitePlatformStore] = None) -> None:
        self.settings = settings
        self.store = store or SQLitePlatformStore(ensure_seeded_runtime_db(settings))
        self.registry = SQLiteRegistryAdapter(settings.source_registry_db)

    def verify_file_integrity_and_completeness(
        self,
        book_dir: Path,
        job_id: str = "manual",
        ocr_confidence: Optional[float] = None,
    ) -> dict[str, Any]:
        """Run completeness & OCR quality gates; never mark truncated/low-confidence files verified_complete."""
        item_key = book_dir.name
        prev = self.store.get_checkpoint(job_id, "07_completeness_verification", item_key)
        if prev and prev["status"] == HonestStatus.VERIFIED_COMPLETE.value:
            return prev["details"]

        _ensure_legacy_pipeline_on_path(self.settings)
        from verify_book_completeness import verify_single_book  # type: ignore

        raw_dir = book_dir / "raw"
        raw_files = [p for p in raw_dir.rglob("*") if p.is_file()] if raw_dir.exists() else []
        zero_byte = [p.name for p in raw_files if p.stat().st_size == 0]

        if zero_byte:
            report = {
                "book_slug": item_key,
                "status": HonestStatus.DOWNLOADED_UNVERIFIED.value,
                "issues": [f"Zero-byte raw file(s): {', '.join(zero_byte)}"],
                "verified_at": utc_now_iso(),
            }
            self.store.set_checkpoint(job_id, "07_completeness_verification", item_key, HonestStatus.DOWNLOADED_UNVERIFIED.value, report)
            return report

        if ocr_confidence is not None and ocr_confidence < 0.72:
            report = {
                "book_slug": item_key,
                "status": HonestStatus.PARTIALLY_PROCESSED.value,
                "issues": [f"Low OCR confidence ({ocr_confidence:.2f} < 0.72); quarantined from authoritative code recommendations."],
                "ocr_confidence": ocr_confidence,
                "verified_at": utc_now_iso(),
            }
            self.store.set_checkpoint(job_id, "07_completeness_verification", item_key, HonestStatus.PARTIALLY_PROCESSED.value, report)
            return report

        res = verify_single_book(book_dir)
        honest = HonestStatus.VERIFIED_COMPLETE if res.get("status") == "PASS" else HonestStatus.PARTIALLY_PROCESSED
        out = {**res, "honest_status": honest.value}
        self.store.set_checkpoint(job_id, "07_completeness_verification", item_key, honest.value, out)
        return out

    def process_raw_document(self, file_path: Path, job_id: str = "manual") -> dict[str, Any]:
        """Inspect and safely process a single raw file (PDF/HTML/Markdown/ZIP) with traversal/zip-bomb guards."""
        if not file_path.exists() or file_path.stat().st_size == 0:
            return {"status": HonestStatus.DOWNLOADED_UNVERIFIED.value, "reason": "Missing or zero-byte file"}

        _ensure_legacy_pipeline_on_path(self.settings)
        from unified_doc_pipeline import detect_mime, process_document  # type: ignore

        mime = detect_mime(file_path)
        sha = hashlib.sha256(file_path.read_bytes()).hexdigest()
        res = process_document(file_path, self.settings.docs_dir / "_processed_staging")
        status = HonestStatus.INDEXED.value if res.get("status") in ("OK", "PASS", "PROCESSED") else HonestStatus.PARTIALLY_PROCESSED.value
        payload = {"file": str(file_path), "mime": mime, "sha256": sha, "pipeline_result": res, "status": status}
        self.store.set_checkpoint(job_id, "09_structural_parsing", file_path.name, status, payload)
        return payload

    def classify_and_register_scope(self, title: str, domain: str = "", sample: str = "") -> CorpusScopeClass:
        scope_cls, _, _ = classify_text_scope(title, domain, sample)
        return scope_cls
