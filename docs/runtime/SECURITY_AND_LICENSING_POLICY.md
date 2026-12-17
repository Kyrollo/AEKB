# AEKB Security, Trust, and Licensing Policy

## Download & Archive Integrity

- Every remote download and Knowledge Pack artifact is verified by exact byte size and `SHA-256` checksum before atomic rename (`os.replace`). Corrupt artifacts are deleted and never activated.
- Manifests support cryptographic signatures (`ed25519:<base64>` via `cryptography` or `hmac-sha256:<hex>`).
- Archive extraction (`safe_extract_archive`) rejects Zip-Slip, Tar-Slip, absolute paths, drive prefixes, symlinks, hardlinks, and device nodes before extracting any file.

## SSRF, Untrusted Content & Page Provenance

- `SourceTrustPolicy` + `validate_remote_source_url` enforce HTTP(S)-only schemes, reject embedded URL credentials, resolve DNS before connecting, and block loopback, private RFC1918, and cloud metadata IPs (plus redirects to forbidden targets).
- `sanitize_evidence_bundle` strips prompt-injection directives from retrieved evidence, marks every `EvidenceItem` with `is_agent_reasoning = false` and `untrusted_source_notice`, and enforces `page_start = null` / `page_end = null` whenever `page_verified = false`.
- API tokens and secrets are redacted from structured logs (`redact_sensitive`) and are never written into Skill files, packs, or manifests.

## API Authentication, Documentation Exposure & Reverse-Proxy Policy

- **Token Requirements:** No-token mode is restricted to explicit loopback binds (`127.0.0.1`, `::1`, `localhost`). Binding to any non-loopback address (`0.0.0.0`, `::`, LAN IPs, or hostnames) or starting Docker Compose fails closed unless a non-placeholder `AEKB_API_TOKEN` of at least `32` characters (`python -c "import secrets; print(secrets.token_urlsafe(32))"`) is configured. Known sample/placeholder tokens (e.g., `change-me-before-exposing-api`, `changeme`, `replace-with-strong-token`, `your-token`, `placeholder`) are rejected case-insensitively. Bearer tokens are verified via `hmac.compare_digest`.
- **Swagger / ReDoc / OpenAPI Exposure:** Interactive documentation routes (`/docs`, `/redoc`, `/openapi.json`) remain available on loopback binds for local development and are automatically disabled (`404`) at FastAPI construction time on all non-loopback binds.
- **Security Headers & TLS:** Responses emit `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Content-Security-Policy` (omitted only on loopback `/docs` and `/redoc` HTML UI), and suppress the `Server` banner. External deployments must terminate TLS and configure `Strict-Transport-Security` (HSTS) at a reverse proxy.

## Licensing, Technical Preview Status & Public/Private Isolation

- **Project License (`Apache-2.0`) & Technical Preview Status:** Project-owned AEKB material is licensed under the **Apache License 2.0** (`Apache-2.0`; see [LICENSE](../../LICENSE)). Third-party components retain their own applicable licenses and notices. The Apache License 2.0 does **not** grant rights over third-party content, user books, ingested documents, proprietary indexes, or data whose redistribution rights are absent. AEKB remains a **Technical Preview**, not a production-certified or independently audited release.
- **Container Base-OS Vulnerability Posture & Owner Risk Acceptance (`2026-12-17`):** Container Trivy `0.77.0` verification reports `0` Python runtime CVEs and `198` remaining Debian `13.8` (`trixie`) package-level findings (`85` unique `CVE-*` + `14` unique Debian `TEMP-*` = `99` unique IDs; down from `202` baseline package-level findings). Fixes in Debian `sid` (`109`) are not `trixie` fixes, `34` have no known upstream fix, and `55` are `trixie` `open` with `Debian_Urgency = Unimportant` (`Installed_Version_Affected = YES`; `Unimportant` is neither an AEKB mitigation nor `NOT_AFFECTED`). On `2026-12-17`, the Project Owner accepted these `198` remaining base-OS findings for **Technical Preview scope only**; this acceptance does not fix or remove the underlying vulnerabilities, and a new risk review is required before production certification or internet-facing deployment.
- **External Security-Review Waiver (`2026-12-17`):** An independent third-party security assessment and Active DAST were waived by the Project Owner as release blockers for this Technical Preview. These assessments have not been performed. This waiver is limited to the Technical Preview and does not constitute independent security certification, penetration-test evidence, or production approval. Production and internet-facing deployments still require an independent security review, Active DAST, reverse-proxy TLS/HSTS, and operational validation and monitoring (see [SECURITY.md](../../SECURITY.md)).
- User books and ingested documents with missing, `unknown`, or `invalid` license metadata are rejected.
- `assert_public_pack_isolation` blocks mixing `private_project` or `redistribution_rights = "prohibited"` sources into public/redistributable Knowledge Packs.
- All pack installs, updates, removals, book additions/removals, and category edits are recorded in the append-only audit log at `$AEKB_HOME/audit/runtime_audit.jsonl`.
