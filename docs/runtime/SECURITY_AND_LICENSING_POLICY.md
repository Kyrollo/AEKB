# AEKB Security, Trust, and Licensing Policy

## Download & Archive Integrity

- Every remote download and Knowledge Pack artifact is verified by exact byte size and `SHA-256` checksum before atomic rename (`os.replace`). Corrupt artifacts are deleted and never activated.
- Manifests support cryptographic signatures (`ed25519:<base64>` via `cryptography` or `hmac-sha256:<hex>`).
- Archive extraction (`safe_extract_archive`) rejects Zip-Slip, Tar-Slip, absolute paths, drive prefixes, symlinks, hardlinks, and device nodes before extracting any file.

## SSRF, Untrusted Content & Page Provenance

- `SourceTrustPolicy` + `validate_remote_source_url` enforce HTTP(S)-only schemes, reject embedded URL credentials, resolve DNS before connecting, and block loopback, private RFC1918, and cloud metadata IPs (plus redirects to forbidden targets).
- `sanitize_evidence_bundle` strips prompt-injection directives from retrieved evidence, marks every `EvidenceItem` with `is_agent_reasoning = false` and `untrusted_source_notice`, and enforces `page_start = null` / `page_end = null` whenever `page_verified = false`.
- API tokens and secrets are redacted from structured logs (`redact_sensitive`) and are never written into Skill files, packs, or manifests.

## Licensing & Public/Private Isolation

- User books and ingested documents with missing, `unknown`, or `invalid` license metadata are rejected.
- `assert_public_pack_isolation` blocks mixing `private_project` or `redistribution_rights = "prohibited"` sources into public/redistributable Knowledge Packs.
- All pack installs, updates, removals, book additions/removals, and category edits are recorded in the append-only audit log at `$AEKB_HOME/audit/runtime_audit.jsonl`.
