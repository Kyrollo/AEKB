# Security Policy

## Reporting a Vulnerability

Please report suspected security vulnerabilities privately to the repository maintainers rather than opening a public GitHub issue. Include:

- Affected component or endpoint
- Reproduction steps or proof of concept
- Potential impact

## Security Controls

- **Archive & Download Safety:** `safe_extract_archive` blocks Zip-Slip, Tar-Slip, symlinks, hardlinks, and absolute paths. Remote downloads validate exact byte size and SHA-256 checksums before atomic activation.
- **SSRF & Untrusted Content Isolation:** Remote fetchers enforce HTTP(S)-only schemes, resolve DNS before connecting, and block loopback, RFC1918 private networks, and cloud metadata IPs. Retrieved passages are tagged as untrusted source data (`is_agent_reasoning = false`).
- **Authentication & Rate Limiting:** Set `AEKB_API_TOKEN` to require Bearer authentication on `/v1/*` HTTP endpoints. Sliding-window rate limiting (`AEKB_API_RATE_LIMIT_RPM`) is enabled by default.
- **Container Hardening:** The Docker image runs as non-root UID `10001` (`aekbuser`) on `python:3.12-slim-trixie`.

## Pending Security & Licensing Sign-Offs

Before public release or production deployment, maintainers must complete:
- Formal license assignment and third-party notice review
- Security owner sign-off on base OS CVE dispositions (`python:3.12-slim-trixie` / Debian 13.8)
- DAST / ZAP verification for any internet-facing deployment
