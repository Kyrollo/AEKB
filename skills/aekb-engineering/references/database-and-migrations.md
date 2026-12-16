# Database Engineering & Migrations Reference (AEKB)

Use this checklist when designing schemas, tenant isolation, indexes, transactions, or zero-downtime migrations.

## Evidence Retrieval Queries

- `aekb_search_evidence(query="PostgreSQL MVCC isolation levels serializable snapshot")`
- `aekb_search_evidence(query="multi-tenant row level security schema isolation")`
- `aekb_search_evidence(query="B-tree composite index selectivity expand contract migration")`
- `aekb_find_examples(topic="database indexing btree mvcc")`

## Design & Migration Checklist

1. **Tenant Isolation**: Enforce tenant scoping in the data layer (e.g., PostgreSQL RLS policies plus composite `(tenant_id, id)` keys) verified with negative cross-tenant tests.
2. **Indexes & Query Plans**: Design composite indexes around equality-before-range predicate order; inspect `EXPLAIN (ANALYZE, BUFFERS)` rather than guessing index usage.
3. **Transactions**: Keep transactions short, acquire locks in deterministic order, and prevent lost updates with optimistic versioning or explicit row locks.
4. **Reversible Migrations**: Use expand/contract (add nullable columns -> backfill -> dual-write/switch -> drop old column) so rollbacks never lose committed writes.
