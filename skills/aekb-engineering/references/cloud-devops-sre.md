# Cloud, DevOps & SRE Reference (AEKB)

Use this checklist when configuring CI/CD, containers, instrumentation, health checks, SLOs, or rollout/rollback plans.

## Evidence Retrieval Queries

- `aekb_search_evidence(query="OpenTelemetry traces metrics logs context propagation W3C TraceContext")`
- `aekb_search_evidence(query="SLI SLO error budget alerting multi-window burn rate")`
- `aekb_search_evidence(query="blue green canary rollback liveness readiness health checks")`
- `aekb_find_examples(topic="reliability circuit breaker rate limiter")`

## Operations Checklist

1. **Health vs. Readiness**: Separate shallow `/health` liveness from `/ready` / `aekb_health` dependency readiness (reporting `degraded` reasons cleanly without masking failures).
2. **Telemetry**: Propagate `traceparent`/correlation IDs, track stage latency histograms (`p50`/`p95`/`p99`), and redact credentials before emitting logs.
3. **Resilience & Rollout**: Back atomic config/index switches (`os.replace()`) with health verification and 1-step rollback history.
4. **Backups & Disaster Recovery**: Test restore checksums and RPO/RTO assumptions rather than assuming snapshot creation equals recovery.
