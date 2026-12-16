# AEKB Troubleshooting, Resume, and Repair Guide

## Installation State Machine

`aekb init` tracks state atomically per target workspace under `$AEKB_HOME/state/install_state_<hash>.json`:

`Detected -> Planned -> CoreReady -> OptionalPending -> Downloaded -> Indexed -> Verified -> Ready`

If an optional pack or model fails or lacks download consent, Core installation still completes so you can start working immediately with lexical BM25 fallback.

## Resuming & Repairing

```sh
# Resume pending or interrupted downloads from byte offset (.part) with explicit consent
aekb resume /path/to/project --yes

# Retry one specific component
aekb retry <component_id> /path/to/project --yes

# Re-verify checksums, repair broken project Skill/MCP files, and re-run smoke query
aekb repair /path/to/project
```

## Handled Failure Codes & Remediation

| Failure Code | Cause | Action |
|---|---|---|
| `no_network` | Offline or unreachable host | Work locally with Core or run `aekb resume` once online |
| `proxy_or_tls_failure` | Proxy error or untrusted TLS certificate | Verify `HTTPS_PROXY` and CA bundle, then run `aekb resume` |
| `permission_denied` | Target or `AEKB_HOME` unwritable | Fix directory permissions or set writable `AEKB_HOME` |
| `low_disk_space` | Insufficient space for atomic staging | Free disk space and run `aekb resume` |
| `interrupted_download` | Connection dropped mid-transfer | `.part` file preserved; run `aekb resume` to continue via HTTP `Range` |
| `corrupt_archive` | SHA-256 mismatch or unsafe archive | Corrupt `.part` deleted & never activated; run `aekb retry <component>` |
| `wrong_architecture` | Artifact arch mismatches host | Use matching architecture pack or lexical BM25 fallback |
| `unsupported_python` | Python `< 3.11` | Upgrade virtual environment to Python 3.11+ |
| `locked_file` | File locked by another process | Close locking process and run `aekb repair` |
| `invalid_license_metadata` | Missing or unknown license | Supply valid license ID before indexing |
| `missing_api_credentials` | Remote auth required without token | Set `AEKB_API_TOKEN` in environment and run `aekb resume` |
