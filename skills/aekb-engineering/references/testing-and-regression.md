# Testing & Regression Reference (AEKB)

Use this checklist before and after code, schema, configuration, or retrieval modifications.

## Evidence Retrieval Queries

- `aekb_search_evidence(query="fuzzing property based testing mutation coverage verification")`
- `aekb_search_evidence(query="contract testing CDC integration test containers")`
- `aekb_search_evidence(query="negative authorization tests multi-tenant isolation")`
- `aekb_find_examples(topic="software testing verification property based")`

## Verification Checklist

1. **Test Before & After**: Establish baseline pass/fail status before editing; run targeted unit, integration, contract, and security tests after every logical edit.
2. **Negative & Boundary Coverage**: Test invalid inputs, unauthorized/cross-tenant access, missing files, corrupt artifacts, and fallback degradation explicitly.
3. **No Test Weakening**: Never skip, delete, silence, or relax assertions to force a green run; distinguish pre-existing failures from new regressions cleanly.
4. **Honest Reporting**: Only claim a check passed after executing the final edit's exact command cleanly with `0` unacknowledged failures or skipped checks.
