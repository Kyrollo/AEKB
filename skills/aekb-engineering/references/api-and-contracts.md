# API & Integration Contracts Reference (AEKB)

Use this checklist when designing REST, GraphQL, gRPC, webhook, or CLI/SDK contracts.

## Evidence Retrieval Queries

- `aekb_search_evidence(query="REST API versioning idempotency key HTTP 202 long running operations")`
- `aekb_search_evidence(query="cursor pagination vs offset pagination API consistency")`
- `aekb_search_evidence(query="webhook HMAC signature replay protection delivery")`
- `aekb_check_evidence(claim="POST mutations creating asynchronous jobs return HTTP 202 with status URL")`

## Contract Checklist

1. **Idempotency**: Require an `Idempotency-Key` with payload-fingerprint validation on non-idempotent POST create/payment/command endpoints.
2. **Async Work**: Return `202 Accepted` with `Location` / status resource and `Retry-After` rather than blocking request threads on long operations.
3. **Pagination & Ordering**: Use opaque cursor pagination (`limit` + `cursor`) tied to an explicit unique tie-breaker key when datasets mutate concurrently.
4. **Compatibility & Errors**: Return structured machine-readable error contracts (`error_code`, `message`, `recoverable`), and verify parity across API, SDK, CLI, and MCP surfaces.
