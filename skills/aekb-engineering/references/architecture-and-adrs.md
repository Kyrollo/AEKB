# Architecture & ADRs Reference (AEKB)

Use this checklist when choosing system styles, bounded contexts, consistency boundaries, or drafting Architecture Decision Records.

## Evidence Retrieval Queries

- `aekb_search_evidence(query="modular monolith vs microservices bounded context trade-offs")`
- `aekb_search_evidence(query="hexagonal ports and adapters dependency rule")`
- `aekb_search_evidence(query="transactional outbox saga distributed consistency")`
- `aekb_find_examples(topic="transactional outbox idempotency")`

## Decision Checklist (Host Agent Reasoning)

1. **Simplicity vs. Distribution**: Prefer a modular monolith unless independent deployment cadence, fault isolation, or heterogeneous scaling is empirically required.
2. **State & Messaging**: Across service boundaries, avoid distributed two-phase commit; pair local DB state mutations with an outbox table and idempotent consumers.
3. **Resilience**: Enforce timeouts, bounded retries with jitter, bulkheads, and circuit breakers on every remote hop.
4. **ADR Traceability**: Cite verified `source_id` / `passage_id` entries (`page_start` only if `page_verified == true`), record explicit trade-offs and rejected options, and state falsifiable review criteria.
