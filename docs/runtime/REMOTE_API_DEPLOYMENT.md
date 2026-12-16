# AEKB Remote API Deployment Guide

## Starting the HTTP API

```sh
AEKB_API_TOKEN="replace-with-strong-token" AEKB_API_RATE_LIMIT_RPM=600 \
  aekb serve-api --host 127.0.0.1 --port 8765
```

## Endpoints & Contract Parity

- `GET /health` — Basic liveness probe (`{"status": "ok", "service": "aekb"}`).
- `GET /ready` — Index and database readiness.
- `GET /v1/capabilities` — Negotiates `contract_version`, `active_index`, `supported_modes`, `fts_available`, `dense_available`, `auth_required`, and `rate_limit_rpm`.
- `POST /v1/evidence/search` — Returns the exact same `EvidenceBundle` JSON schema (`1.0.0`) as local CLI and MCP surfaces.
- `GET /v1/evidence/sources/{source_id}` — Canonical `SourceRef`.
- `GET /v1/evidence/passages/{passage_id}` — Passage with context window.
- `POST /v1/evidence/examples`, `/v1/evidence/related`, `/v1/evidence/check` — Parity evidence operations.

## Headers, Caching, Compression & Rate Limiting

- **Auth:** Bearer token enforced via `AEKB_API_TOKEN`. Tokens are never written into Skill files, packs, or logs.
- **Caching:** `/v1/capabilities` and `/v1/evidence/*` emit `Cache-Control: private, max-age=60`, `ETag`, `X-AEKB-Contract-Version`, `X-AEKB-Index-Version`, `X-AEKB-Retrieval-Mode`, and `X-AEKB-Degraded`.
- **Compression:** `GZipMiddleware` compresses responses >= 512 bytes.
- **Rate Limiting:** Sliding-window limiter (`AEKB_API_RATE_LIMIT_RPM`, default `600`) returns HTTP `429` with `Retry-After: 60`.

## Client Fallback Chain

Clients using `UnifiedEvidenceResolver` evaluate tiers in strict order:
`Session Cache -> Local Index -> Trusted Remote API (bounded timeout) -> Offline Fallback`.
