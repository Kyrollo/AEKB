# Security Policy

## Reporting a Vulnerability

Please report suspected security vulnerabilities privately to the repository maintainers rather than opening a public GitHub issue. Include:

- Affected component or endpoint
- Reproduction steps or proof of concept
- Potential impact

## Security Controls

- **Archive & Download Safety:** `safe_extract_archive` blocks Zip-Slip, Tar-Slip, symlinks, hardlinks, and absolute paths. Remote downloads validate exact byte size and SHA-256 checksums before atomic activation.
- **SSRF & Untrusted Content Isolation:** Remote fetchers enforce HTTP(S)-only schemes, resolve DNS before connecting, and block loopback, RFC1918 private networks, and cloud metadata IPs. Retrieved passages are tagged as untrusted source data (`is_agent_reasoning = false`).
- **Authentication, Headers & Rate Limiting:** `/v1/*` protected endpoints enforce constant-time Bearer token verification (`hmac.compare_digest`). Running without `AEKB_API_TOKEN` is restricted to explicit loopback binds (`127.0.0.1`, `::1`, `localhost`); non-loopback and Docker Compose binds fail closed unless a non-placeholder `AEKB_API_TOKEN` of at least `32` characters (`python -c "import secrets; print(secrets.token_urlsafe(32))"`) is configured. Interactive documentation routes (`/docs`, `/redoc`, `/openapi.json`) are enabled on loopback binds and automatically disabled (`404`) on non-loopback binds. All API and error responses emit `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Content-Security-Policy`, and suppress the Uvicorn `Server` banner; external TLS termination and `Strict-Transport-Security` (HSTS) must be enforced at a reverse proxy. Sliding-window rate limiting (`AEKB_API_RATE_LIMIT_RPM`) is enabled by default.
- **Container Hardening & Scan Baseline:** The Docker image runs as non-root UID `10001` (`aekbuser`) on digest-pinned `python:3.12-slim-trixie` with available Debian security updates applied (`libc6`/`libc-bin` `2.41-12+deb13u6`, `openssl`/`libssl3t64` `3.5.10-1~deb13u1`, `libzstd1` `1.5.7+dfsg-1+deb13u1`, `login.defs`/`passwd` `1:4.17.5-0+deb13u1`). Internal Trivy `0.77.0` verification reports `0` Python runtime package CVEs and `198` remaining upstream Debian `13.8` **package-level findings** (down from `202` baseline package-level findings after `4` `login.defs`/`passwd` findings were fixed; these are package-level counts, not unique CVEs). The `198` remaining findings map to `99` unique vulnerability identifiers overall (`85` unique `CVE-*` and `14` unique Debian `TEMP-*` identifiers, tracked separately): `109` have fixes in Debian `sid` only (which are not `trixie` fixes and remain open in `trixie`), `34` are open with no known upstream fix, and `55` are `trixie` status `open` with Debian `urgency=Unimportant` (`Installed_Version_Affected = YES`; Debian `Unimportant` is an upstream triage classification, **not** an AEKB mitigation and **not** `NOT_AFFECTED`). Not all remaining findings are reachable or exploitable through AEKB, nor are they claimed to be harmless. Internal isolated OWASP ZAP `2.17.1` passive Baseline verification across two separate scan scopes (unauthenticated and authenticated JSON API on non-loopback container bind) completed with `0` alerts; zero passive Baseline alerts do not mean the application is secure or that Active DAST was performed.

## Technical Preview Risk Acceptance, Waiver & Production Prerequisites

This repository is a **technical preview**, not an independently audited or production-certified release.

- **Project License (`2026-12-17`):** Project-owned AEKB material is licensed under `Apache-2.0` (see [LICENSE](LICENSE)). Third-party dependencies and OS packages retain their own licenses and notices.
- **Owner Base-OS Risk Acceptance (`2026-12-17`, Technical Preview Only):** The Project Owner explicitly accepted the documented residual risk for all `198` remaining Debian `13.8` OS package-level findings (`109` `FIX_AVAILABLE_IN_SID_NOT_TRIXIE`, `34` `OPEN_WITH_NO_KNOWN_UPSTREAM_FIX`, `55` `DEBIAN_UNIMPORTANT`; `0` `CRITICAL`, `49` `HIGH`, `60` `MEDIUM`, `68` `LOW`, `21` `UNKNOWN`) for the **Technical Preview** release only. Acceptance does not fix or remove the underlying vulnerabilities, does not mark them `FIXED` or `NOT_AFFECTED`, and requires a new risk review before production certification or internet-facing deployment.
- **External Security-Review Waiver (`2026-12-17`, Technical Preview Only):** An independent third-party security assessment and Active DAST were waived by the Project Owner as release blockers for this Technical Preview. These assessments have not been performed. This waiver is limited to the Technical Preview and does not constitute independent security certification, penetration-test evidence, or production approval.
- **Mandatory Prerequisites Before Production or Internet-Facing Deployment:**
  - Independent third-party security review / audit
  - Active DAST and penetration testing
  - New base-OS vulnerability risk review and remediation assessment
  - Upstream reverse-proxy TLS termination, `Strict-Transport-Security` (HSTS), and operational validation/monitoring
