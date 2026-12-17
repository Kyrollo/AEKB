"""Comprehensive unit tests for SEC-003 (HTTP security headers), SEC-004 (API auth), and SEC-006 (placeholder & weak token protection)."""

from __future__ import annotations

import os
import secrets
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aekb.api.app import create_app, is_loopback_host, is_placeholder_api_token, validate_api_bind_security
from aekb.config import AEKBSettings
from aekb.services.platform import AEKBPlatformService
from examples.seed_demo import seed_demo_workspace

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_client(tmp_path: Path, *, api_token: str | None = None, rate_limit_rpm: int = 15) -> tuple[TestClient, str]:
    tok = secrets.token_urlsafe(32) if api_token is None else api_token
    seed_demo_workspace(tmp_path)
    settings = AEKBSettings(
        root_dir=tmp_path,
        runtime_home_override=tmp_path / "home",
        runtime_db_override=tmp_path / "data" / "runtime" / "aekb_runtime.db",
        api_token=tok,
        api_rate_limit_rpm=rate_limit_rpm,
    )
    return TestClient(create_app(AEKBPlatformService(settings), rate_limit_rpm=rate_limit_rpm)), tok


def _assert_security_headers(resp, *, expect_csp: bool = True) -> None:
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    assert resp.headers.get("referrer-policy") == "no-referrer"
    if expect_csp:
        assert resp.headers.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'"


def test_loopback_vs_non_loopback_hosts() -> None:
    for host in ("127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost", "LOCALHOST", "  127.0.0.1  "):
        assert is_loopback_host(host) is True

    for host in ("0.0.0.0", "::", "[::]", "192.168.1.50", "10.0.0.8", "unknown-host.internal", ""):
        assert is_loopback_host(host) is False


@pytest.mark.parametrize(
    "placeholder",
    [
        "change-me-before-exposing-api",
        "CHANGE-ME-BEFORE-EXPOSING-API",
        "   change-me-before-exposing-api   ",
        "change_me_before_exposing_api",
        "changeme",
        "ChangeMe",
        "changeme-please-12345678901234567890",
        "replace-with-strong-token",
        "Replace With Strong Token",
        "your-token",
        "YOUR_TOKEN_HERE",
        "placeholder",
        "\tplaceholder\n",
        "sample-token-1234567890123456789012345",
        "secret",
        "password",
    ],
)
def test_placeholder_token_detection_and_rejection(placeholder: str) -> None:
    assert is_placeholder_api_token(placeholder) is True
    expected_msg = (
        'Refusing to start AEKB API with a placeholder AEKB_API_TOKEN. '
        'Generate a strong secret with: python -c "import secrets; print(secrets.token_urlsafe(32))"'
    )
    for host in ("0.0.0.0", "::", "192.168.1.10", "127.0.0.1", "localhost"):
        with pytest.raises(ValueError, match="placeholder") as exc_info:
            validate_api_bind_security(host, placeholder)
        assert str(exc_info.value) == expected_msg


def test_weak_and_strong_tokens_on_bind() -> None:
    # Empty token allowed only on loopback
    for host in ("127.0.0.1", "::1", "[::1]", "localhost"):
        validate_api_bind_security(host, "")

    # Empty token rejected on IPv4 wildcard, IPv6 wildcard, LAN IP, unknown hostname
    for host in ("0.0.0.0", "::", "[::]", "192.168.1.20", "api.internal.local", ""):
        with pytest.raises(ValueError, match="without AEKB_API_TOKEN"):
            validate_api_bind_security(host, "")
        with pytest.raises(ValueError, match="without AEKB_API_TOKEN"):
            validate_api_bind_security(host, "    ")

    # Weak non-empty token (< 32 chars) rejected on non-loopback without leaking the token
    weak_tok = "rand_9f8a7b6c5d4e3f2a1b"  # 23 chars
    assert len(weak_tok) < 32
    for host in ("0.0.0.0", "::", "192.168.1.20", "api.internal.local"):
        with pytest.raises(ValueError, match="at least 32 characters") as exc_info:
            validate_api_bind_security(host, weak_tok)
        assert weak_tok not in str(exc_info.value)

    # Strong randomly generated token (>= 32 chars) accepted on all hosts
    strong_tok = secrets.token_urlsafe(32)
    assert len(strong_tok) >= 32
    assert is_placeholder_api_token(strong_tok) is False
    for host in ("0.0.0.0", "::", "[::]", "192.168.1.20", "api.internal.local", "127.0.0.1", "::1"):
        validate_api_bind_security(host, strong_tok)


def test_env_example_and_docker_compose_token_safety(tmp_path: Path) -> None:
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "AEKB_API_TOKEN=\n" in env_example.replace("\r\n", "\n")
    assert "change-me-before-exposing-api" not in env_example

    # Docker Compose config must fail when AEKB_API_TOKEN is empty
    empty_env_file = tmp_path / ".env.empty"
    empty_env_file.write_text("AEKB_API_TOKEN=\n", encoding="utf-8")
    clean_env = {k: v for k, v in os.environ.items() if k != "AEKB_API_TOKEN"}
    clean_env["AEKB_API_TOKEN"] = ""
    proc = subprocess.run(
        ["docker", "compose", "--env-file", str(empty_env_file), "-f", str(REPO_ROOT / "docker" / "docker-compose.yml"), "config"],
        env=clean_env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0

    # Placeholder token is rejected by server bind check even if passed into Compose
    with pytest.raises(ValueError, match="placeholder"):
        validate_api_bind_security("0.0.0.0", "change-me-before-exposing-api")


def test_bearer_auth_valid_invalid_malformed_non_ascii_and_placeholder(tmp_path: Path) -> None:
    client, valid_tok = _make_client(tmp_path)

    # Missing token -> 401
    r_missing = client.post("/v1/evidence/search", json={"query": "Outbox", "top_k": 2, "mode": "bm25"})
    assert r_missing.status_code == 401
    _assert_security_headers(r_missing)

    # Invalid token -> 401
    r_invalid = client.post(
        "/v1/evidence/search",
        headers={"Authorization": "Bearer wrong-token-value-12345678901234567890"},
        json={"query": "Outbox", "top_k": 2, "mode": "bm25"},
    )
    assert r_invalid.status_code == 401
    _assert_security_headers(r_invalid)

    # Malformed & control-char ASCII headers -> 401 without unhandled exception
    for bad_hdr in (
        "Basic dXNlcjpwYXNz",
        "Bearer",
        "Bearer   ",
        "Bearer tok extra",
        f"Token {valid_tok}",
        "Bearer tok\x7fbad",
    ):
        r_bad = client.post(
            "/v1/evidence/search",
            headers={"Authorization": bad_hdr},
            json={"query": "Outbox", "top_k": 2, "mode": "bm25"},
        )
        assert r_bad.status_code == 401
        _assert_security_headers(r_bad)

    # Non-ASCII raw bytes in Authorization header (sent via raw byte tuple) -> 401 without unhandled exception
    r_non_ascii = client.post(
        "/v1/evidence/search",
        headers=[(b"authorization", "Bearer tøkën-üñîçødé-ß".encode("utf-8"))],
        json={"query": "Outbox", "top_k": 2, "mode": "bm25"},
    )
    assert r_non_ascii.status_code == 401
    _assert_security_headers(r_non_ascii)

    # Valid token -> 200
    r_ok = client.post(
        "/v1/evidence/search",
        headers={"Authorization": f"Bearer {valid_tok}"},
        json={"query": "Outbox", "top_k": 2, "mode": "bm25"},
    )
    assert r_ok.status_code == 200
    _assert_security_headers(r_ok)

    # Even if an app is programmatically instantiated with a placeholder token, verify_auth rejects it
    bad_client, _ = _make_client(tmp_path / "sub", api_token="change-me-before-exposing-api")
    r_ph = bad_client.post(
        "/v1/evidence/search",
        headers={"Authorization": "Bearer change-me-before-exposing-api"},
        json={"query": "Outbox", "top_k": 2, "mode": "bm25"},
    )
    assert r_ph.status_code == 401


def test_empty_token_localhost_and_security_headers_all_statuses(tmp_path: Path) -> None:
    # Localhost no-token client still works
    local_client, _ = _make_client(tmp_path / "local", api_token="")
    r_local = local_client.post("/v1/evidence/search", json={"query": "Outbox", "top_k": 2, "mode": "bm25"})
    assert r_local.status_code == 200
    _assert_security_headers(r_local)

    # Error & rate-limit responses (404, 422, 429) + /docs
    client, tok = _make_client(tmp_path / "err", rate_limit_rpm=2)
    hdrs = {"Authorization": f"Bearer {tok}"}

    _assert_security_headers(client.get("/health"))
    r_docs = client.get("/docs")
    assert r_docs.status_code == 200
    _assert_security_headers(r_docs, expect_csp=False)
    assert "content-security-policy" not in r_docs.headers

    r_404 = client.get("/v1/evidence/sources/DOES-NOT-EXIST", headers=hdrs)
    assert r_404.status_code == 404
    _assert_security_headers(r_404)

    r_422 = client.post("/v1/evidence/search", headers=hdrs, json={"top_k": "not-an-int"})
    assert r_422.status_code == 422
    _assert_security_headers(r_422)

    r_429 = client.post("/v1/evidence/search", headers=hdrs, json={"query": "Outbox", "top_k": 1, "mode": "bm25"})
    assert r_429.status_code == 429
    assert r_429.headers.get("retry-after") == "60"
    _assert_security_headers(r_429)


@pytest.mark.parametrize("loopback_host", ["127.0.0.1", "::1", "[::1]", "localhost"])
def test_loopback_bind_exposes_swagger_redoc_and_openapi(tmp_path: Path, loopback_host: str) -> None:
    seed_demo_workspace(tmp_path)
    settings = AEKBSettings(
        root_dir=tmp_path,
        runtime_home_override=tmp_path / "home",
        runtime_db_override=tmp_path / "data" / "runtime" / "aekb_runtime.db",
        api_host=loopback_host,
        api_token="",
    )
    client = TestClient(create_app(AEKBPlatformService(settings), bind_host=loopback_host))

    r_docs = client.get("/docs")
    assert r_docs.status_code == 200
    _assert_security_headers(r_docs, expect_csp=False)
    assert "content-security-policy" not in r_docs.headers

    r_redoc = client.get("/redoc")
    assert r_redoc.status_code == 200
    _assert_security_headers(r_redoc, expect_csp=False)

    r_openapi = client.get("/openapi.json")
    assert r_openapi.status_code == 200
    assert r_openapi.json().get("info", {}).get("title") == "AEKB Engineering Intelligence API"
    _assert_security_headers(r_openapi, expect_csp=True)


@pytest.mark.parametrize(
    "non_loopback_host",
    ["0.0.0.0", "::", "[::]", "192.168.1.50", "10.0.0.9", "api.internal.example", ""],
)
def test_non_loopback_bind_disables_docs_redoc_and_openapi_while_preserving_api(
    tmp_path: Path, non_loopback_host: str
) -> None:
    tok = secrets.token_urlsafe(32)
    seed_demo_workspace(tmp_path)
    settings = AEKBSettings(
        root_dir=tmp_path,
        runtime_home_override=tmp_path / "home",
        runtime_db_override=tmp_path / "data" / "runtime" / "aekb_runtime.db",
        api_host=non_loopback_host,
        api_token=tok,
    )
    client = TestClient(create_app(AEKBPlatformService(settings), bind_host=non_loopback_host))

    # Documentation and schema routes must not be registered -> 404 with full CSP + security headers
    for doc_path in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"):
        r_doc = client.get(doc_path)
        assert r_doc.status_code == 404, f"Expected 404 for {doc_path} on {non_loopback_host}, got {r_doc.status_code}"
        _assert_security_headers(r_doc, expect_csp=True)

    # Normal probes, auth protection, and authenticated API still work cleanly
    r_health = client.get("/health")
    assert r_health.status_code == 200
    _assert_security_headers(r_health, expect_csp=True)

    r_unauth = client.post("/v1/evidence/search", json={"query": "Outbox", "top_k": 2, "mode": "bm25"})
    assert r_unauth.status_code == 401
    _assert_security_headers(r_unauth, expect_csp=True)

    r_auth = client.post(
        "/v1/evidence/search",
        headers={"Authorization": f"Bearer {tok}"},
        json={"query": "Outbox", "top_k": 2, "mode": "bm25"},
    )
    assert r_auth.status_code == 200
    assert r_auth.json()["support_state"] == "direct"
    _assert_security_headers(r_auth, expect_csp=True)

