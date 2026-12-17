# AEKB Remote API Deployment Guide

## Starting the HTTP API

Generate a cryptographically strong token (`>= 32` characters; known placeholders such as `change-me-before-exposing-api` or `replace-with-strong-token` are rejected):

```sh
export AEKB_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
AEKB_API_RATE_LIMIT_RPM=600 aekb serve-api --host 127.0.0.1 --port 8765
```

- **Loopback vs. Non-Loopback Binding:** Running without `AEKB_API_TOKEN` is restricted to explicit loopback development binds (`127.0.0.1`, `::1`, `localhost`). Binding to any non-loopback interface (`0.0.0.0`, `::`, LAN IPs, or hostnames) fails closed unless a non-placeholder `AEKB_API_TOKEN` of at least `32` characters is configured.
- **Interactive Documentation Exposure (`/docs`, `/redoc`, `/openapi.json`):** Enabled automatically on loopback binds (`127.0.0.1`, `::1`, `localhost`) for local development, and disabled (`404`) at application startup on all non-loopback binds (`0.0.0.0`, `::`, LAN IPs, and hostnames).
- **Reverse Proxy & TLS:** AEKB speaks HTTP locally; for external deployments, place a TLS-terminating reverse proxy in front of AEKB and configure `Strict-Transport-Security` (HSTS) at the proxy layer.

## Endpoints & Contract Parity

- `GET /health` — Basic liveness probe (`{"status": "ok", "service": "aekb"}`).
- `GET /ready` — Index and database readiness.
- `GET /v1/capabilities` — Negotiates `contract_version`, `active_index`, `supported_modes`, `fts_available`, `dense_available`, `auth_required`, and `rate_limit_rpm`.
- `POST /v1/evidence/search` — Returns the exact same `EvidenceBundle` JSON schema (`1.0.0`) as local CLI and MCP surfaces.
- `GET /v1/evidence/sources/{source_id}` — Canonical `SourceRef`.
- `GET /v1/evidence/passages/{passage_id}` — Passage with context window.
- `POST /v1/evidence/examples`, `/v1/evidence/related`, `/v1/evidence/check` — Parity evidence operations.

## Headers, Caching, Compression & Rate Limiting

- **Auth:** Bearer token enforced via constant-time comparison (`hmac.compare_digest`) against `AEKB_API_TOKEN`. Tokens are never written into Skill files, packs, or logs.
- **Security Headers:** All API and error responses emit `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'` (omitted only on loopback `/docs` and `/redoc` HTML UI; non-loopback binds disable `/docs`, `/redoc`, and `/openapi.json` completely), and suppress the Uvicorn `Server` banner. `Strict-Transport-Security` (HSTS) is intentionally delegated to the TLS-terminating reverse proxy.
- **Caching:** `/v1/capabilities` and `/v1/evidence/*` emit `Cache-Control: private, max-age=60`, `ETag`, `X-AEKB-Contract-Version`, `X-AEKB-Index-Version`, `X-AEKB-Retrieval-Mode`, and `X-AEKB-Degraded`.
- **Compression:** `GZipMiddleware` compresses responses >= 512 bytes.
- **Rate Limiting:** Sliding-window limiter (`AEKB_API_RATE_LIMIT_RPM`, default `600`) returns HTTP `429` with `Retry-After: 60`.

## Client Fallback Chain

Clients using `UnifiedEvidenceResolver` evaluate tiers in strict order:
`Session Cache -> Local Index -> Trusted Remote API (bounded timeout) -> Offline Fallback`.
