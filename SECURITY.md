# Security Policy

**Maintainer:** Kerollos Mansour (<https://github.com/Kyrollo>)

## Reporting a Vulnerability

Please report suspected security vulnerabilities privately to the repository maintainer rather than opening a public GitHub issue. Include:

- Affected component or endpoint
- Reproduction steps or proof of concept
- Potential impact

## Implemented Security Controls

- **Archive & Download Safety:** `safe_extract_archive` blocks Zip-Slip, Tar-Slip, symlinks, hardlinks, and absolute paths. Remote downloads validate exact byte size and SHA-256 checksums before activation.
- **SSRF & Untrusted Content Isolation:** Remote fetchers enforce HTTP(S)-only schemes, resolve DNS before connecting, and block loopback, RFC1918 private networks, and cloud metadata IPs. Retrieved passages are tagged as untrusted source data (`is_agent_reasoning = false`).
- **Authentication, Headers & Rate Limiting:** `/v1/*` protected endpoints enforce constant-time Bearer token verification (`hmac.compare_digest`). No-token mode is restricted to explicit loopback binds (`127.0.0.1`, `::1`, `localhost`); non-loopback and Docker Compose binds fail closed unless a non-placeholder `AEKB_API_TOKEN` (`>= 32` characters) is configured. Interactive docs (`/docs`, `/redoc`, `/openapi.json`) are disabled (`404`) on non-loopback binds. API responses emit `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Content-Security-Policy`. Sliding-window rate limiting (`AEKB_API_RATE_LIMIT_RPM`) is enabled by default.
- **Container Hardening:** The Docker image runs as non-root UID `10001` (`aekbuser`) on digest-pinned `python:3.12-slim-trixie`.

## Transparent Security Status & Unresolved Findings

AEKB `v1.0.0` is under **ongoing development** (further modifications, improvements, and refinements are expected) and must **not** be interpreted as vulnerability-free, independently security-audited, or fully production-certified:

- **Python Runtime Dependencies:** `0` known CVEs reported in prior Trivy `0.77.0` / `pip-audit` checks.
- **Base OS Container Findings (`python:3.12-slim-trixie` / Debian `13.8`):** Prior Trivy `0.77.0` scanning recorded `198` Debian `13.8` OS package-level findings (`85` unique `CVE-*`, `14` unique Debian `TEMP-*`; `0` Critical, `49` High, `60` Medium, `68` Low, `21` Unknown). These findings remain **unresolved**.
- **Assessments Not Performed:**
  - Independent third-party security assessment / penetration test: **NOT PERFORMED**.
  - Active DAST: **NOT PERFORMED** (prior OWASP ZAP `2.17.1` passive Baseline checks are not Active DAST).
- **Operational & Production-Readiness Gates:** External/operational gates (`G5`, `G6`, `G7`, `WP-6.2`, `WP-6.4`, `WP-6.7`, `WP-6.8`) remain **blocked or unverified** for full production GA.
- **Owner Residual-Risk Acceptance:** The project owner formally accepted these documented residual risks for the `v1.0.0` release scope (`ADR-PROJ-2858CDA2-F3DE5C`). Owner risk acceptance is **not** equivalent to a completed security audit or technical gate clearance.
- **Operator Precautions:**
  - Bind HTTP API to loopback (`127.0.0.1`) for local use.
  - For any non-loopback exposure, require a strong `AEKB_API_TOKEN`, terminate TLS at a reverse proxy, enforce `Strict-Transport-Security` (HSTS), and perform your own independent security review and base-OS vulnerability assessment.
