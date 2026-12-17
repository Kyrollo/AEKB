# Evidence and Provenance Contracts

**Maintainer:** Kerollos Mansour

## Schema Contracts (`schemas/`)

AEKB validates structured outputs against versioned JSON schemas under `schemas/`:

- `evidence_bundle.v1.schema.json`
- `source_ref.v1.schema.json`
- `pack_manifest.v1.schema.json`
- `runtime_health.v1.schema.json`
- `aekb_error.v1.schema.json`

## Support States & Attribution

- **`support_state`:** Explicitly classifies evidence support as `direct`, `partial`, `conflicting`, `insufficient`, or `out_of_scope`.
- **`page_verified`:** Page numbers are emitted only when verified (`page_verified: true`); unverified page attributions are never fabricated.
- **`SourceRef`:** Captures `source_id`, title, rights/license metadata, and passage provenance so host agents can cite verifiable local sources.
