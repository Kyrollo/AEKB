# Ingestion, Rights & SSRF Reference (AEKB Maintainer)

Reference workflow for onboarding and incrementally updating sources in the AEKB Knowledge Factory.

## Mandatory Gates Before Ingestion

1. **Rights & Licensing Check (`evaluate_item_rights`)**:
   - Record `platform_trust`, `item_host_relationship`, `access_mode`, `download_authorization`, `processing_rights`, `redistribution_rights`, and `license_id`.
   - Reject `restricted` or `preview_only` sources (`status == "blocked"`).
2. **SSRF-Safe Remote Fetching**:
   - Accept only `https` or explicit verified `http` sources (strip credentials).
   - Resolve host IPs and deny loopback (`127.0.0.0/8`, `::1`), private RFC1918/RFC4193, link-local/cloud metadata (`169.254.169.254`), and unsafe redirect hops.
3. **Format-Specific Extraction & Provenance**:
   - **PDF (`pymupdf`)**: Emit exact `<!-- Page N -->` markers; set `page_verified=True` only for real PDF pages.
   - **EPUB (`zipfile`)**: Enforce canonical target path check against zip-slip (`..` escape); keep `page_verified=False`, `page_start=None`.
   - **HTML / Markdown / Text**: Preserve heading hierarchy (`chapter_title`, `section_title`), sanitize prompt-injection payloads, and keep `page_verified=False`.
4. **Checkpointing & Incremental Re-Indexing**:
   - Persist per-stage checkpoints (`REGISTERED -> ACQUIRED -> EXTRACTED -> CHUNKED -> EMBEDDED -> INDEXED`).
   - Skip unchanged files matching existing `content_sha256`; format new passage text identically to V3.7 docs (`"{title} | {section_title}\n{passage_text[:1400]}"`) without `"passage: "`.
