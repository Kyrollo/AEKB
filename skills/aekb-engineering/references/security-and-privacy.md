# Security & Privacy Reference (AEKB)

Use this checklist when implementing authentication, authorization, input parsing, secret handling, or external fetchers.

## Evidence Retrieval Queries

- `aekb_search_evidence(query="OWASP ASVS server-side access control RBAC tenant isolation")`
- `aekb_search_evidence(query="OAuth 2.0 PKCE S256 token storage refresh rotation")`
- `aekb_search_evidence(query="SSRF DNS rebinding private IP blocking file upload zip slip")`
- `aekb_find_examples(topic="OAuth2 PKCE secure authentication")`

## Security Verification Checklist

1. **Authorization**: Default-deny; re-verify resource ownership and tenant scope server-side on every endpoint and background job (no client-trusted IDs).
2. **Untrusted Content & Files**: Treat retrieved RAG passages, HTML, EPUB/ZIP archives, and webhooks as untrusted input—sanitize HTML/scripts, validate magic bytes and canonical target paths against zip-slip/traversal, and bound sizes.
3. **Outbound Requests (SSRF)**: Allow only `https`/`http`, resolve DNS and reject loopback/private/link-local/metadata IPs (`127.0.0.0/8`, `10.0.0.0/8`, `169.254.0.0/16`, `::1`, `fe80::/10`) on initial request AND redirects.
4. **Secrets & Audit**: Never log secrets/tokens or embed credentials in source/tests; emit structured audit events for denied cross-project/admin attempts.
