# Debugging & Remediation Reference (AEKB)

Use this checklist when investigating bugs, regressions, concurrency glitches, or silent failures.

## Evidence Retrieval Queries

- `aekb_search_evidence(query="systematic debugging root cause analysis minimal patch regression")`
- `aekb_search_evidence(query="SQLite database is locked concurrent read only mmap Windows")`
- `aekb_search_evidence(query="memory leak diagnostics profiling latency tail p95")`
- `aekb_get_related_evidence(target="KN-REGRESSION-TEST-PYRAMID")`

## Remediation Checklist

1. **Reproduce Before Fixing**: Capture the failing input, stack trace, and exact state in an isolated failing regression test before modifying implementation code.
2. **Isolate Root Cause**: Trace data flow and state boundaries rather than masking exceptions with broad `try/except` fallbacks or magic constants.
3. **Minimal Reversible Diff**: Patch the underlying cause locally; preserve public contracts and unrelated modules.
4. **Full Impact Run**: Re-run the new reproduction test plus affected dependency suites after the final edit.
