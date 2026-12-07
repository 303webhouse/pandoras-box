"""Build 14 (R-IV.1595(f) step 1): the /register redirect allowlist in LOG MODE.

Nothing is refused: the proxy is built without allowed_client_redirect_uris, exactly as before.
Each redirect address seen at /register and at /authorize is logged as scheme, host and path only,
with whether the proposed list WOULD accept it. The register and authorize checks go through the
real HTTP app (memory: MCP tests go through the server, not a mocked wrapper).
"""

import base64
import hashlib
import logging

import pytest
from starlette.testclient import TestClient

from hub_mcp import auth as A

BASE = "https://hub.example.test/mcp/v1"
CLIENT_SECRETISH = "client-id-must-not-be-logged-7f3a"


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv(A.GITHUB_CLIENT_ID_ENV, "upstream-id-x")
    monkeypatch.setenv(A.GITHUB_CLIENT_SECRET_ENV, "upstream-secret-y")
    monkeypatch.setenv(A.ALLOWED_USERS_ENV, "someone")
    monkeypatch.setenv(A.PUBLIC_BASE_URL_ENV, BASE)
    p = A.build_oauth_provider()
    assert p is not None
    return p


@pytest.fixture
def client(provider):
    from fastmcp import FastMCP
    app = FastMCP("b14", auth=provider).http_app(path="/mcp")
    with TestClient(app, base_url="https://hub.example.test", follow_redirects=False) as c:
        yield c


def _lines(caplog):
    return [r.getMessage() for r in caplog.records if A.REDIRECT_LOG_TAG in r.getMessage()]


# ── nothing is enforced ──────────────────────────────────────────────────────────────────────
def test_the_provider_logs_but_enforces_nothing(provider):
    assert isinstance(provider, A.RedirectLoggingOAuthProxy)
    assert provider._allowed_client_redirect_uris is None


def test_the_proposed_list_is_the_four_addresses_and_never_empty():
    assert A.REDIRECT_ALLOWLIST_PROPOSED == (
        "https://claude.ai/api/mcp/auth_callback",
        "https://claude.com/api/mcp/auth_callback",
        "http://localhost",
        "http://127.0.0.1",
    )


# ── the matcher (the library's own) ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("uri", [
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    "http://localhost:33418/callback",
    "http://localhost/callback",
    "http://127.0.0.1:5173/oauth/cb",
])
def test_each_listed_address_matches(uri):
    assert A.would_match(uri) is True


@pytest.mark.parametrize("uri", [
    "http://localhost@evil.example/callback",
    "https://claude.ai.evil.example/api/mcp/auth_callback",
    "https://evil-claude.ai/api/mcp/auth_callback",
    "http://claude.ai/api/mcp/auth_callback",
    "https://claude.ai/api/mcp/auth_callback/../../steal",
    "https://claude.ai/api/mcp/other",
    "https://evil.example/callback",
])
def test_near_misses_do_not_match(uri):
    assert A.would_match(uri) is False


# ── /register through the server ────────────────────────────────────────────────────────────
def _register(client, redirect_uris):
    r = client.post("/register", json={
        "redirect_uris": redirect_uris,
        "client_name": "b14-test",
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    })
    return r


def test_register_still_accepts_an_unlisted_address_and_logs_it(client, caplog):
    caplog.set_level(logging.INFO, logger=A.logger.name)
    r = _register(client, ["https://evil.example/cb?steal=SECRETQUERY#frag"])
    assert r.status_code == 201, r.text          # log mode: still accepted
    lines = _lines(caplog)
    assert len(lines) == 1
    line = lines[0]
    assert "register scheme=https host=evil.example path=/cb would_match=False" in line
    assert "SECRETQUERY" not in line and "frag" not in line
    cid = r.json()["client_id"]
    assert cid not in " ".join(r.getMessage() for r in caplog.records)


def test_register_logs_one_line_per_address(client, caplog):
    caplog.set_level(logging.INFO, logger=A.logger.name)
    r = _register(client, ["https://claude.ai/api/mcp/auth_callback", "http://localhost:4000/cb"])
    assert r.status_code == 201, r.text
    lines = _lines(caplog)
    assert len(lines) == 2
    assert "host=claude.ai path=/api/mcp/auth_callback would_match=True" in lines[0]
    assert "host=localhost path=/cb would_match=True" in lines[1]
    assert ":4000" not in lines[1]


# ── /authorize through the server ───────────────────────────────────────────────────────────
def test_authorize_logs_the_requested_address_and_carries_on(client, caplog):
    r = _register(client, ["https://claude.ai/api/mcp/auth_callback"])
    cid = r.json()["client_id"]
    caplog.clear()
    caplog.set_level(logging.INFO, logger=A.logger.name)
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    a = client.get("/authorize", params={
        "client_id": cid, "response_type": "code",
        "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
        "code_challenge": challenge, "code_challenge_method": "S256",
        "state": "STATEVALUE123", "resource": BASE + "/mcp",
    })
    assert a.status_code in (302, 303, 307), a.text     # the flow continues as before
    lines = _lines(caplog)
    assert len(lines) == 1
    assert "authorize scheme=https host=claude.ai path=/api/mcp/auth_callback would_match=True" in lines[0]
    joined = " ".join(r.getMessage() for r in caplog.records)
    assert "STATEVALUE123" not in joined and cid not in lines[0]


# ── logging never breaks a sign-in ──────────────────────────────────────────────────────────
def test_a_logging_fault_does_not_break_register(client, caplog, monkeypatch):
    def boom(uri):
        raise RuntimeError("matcher blew up")
    monkeypatch.setattr(A, "would_match", boom)
    caplog.set_level(logging.INFO, logger=A.logger.name)
    r = _register(client, ["https://claude.ai/api/mcp/auth_callback"])
    assert r.status_code == 201, r.text
    assert any("could not be logged" in l for l in _lines(caplog))


def test_no_redirect_at_authorize_is_said_not_guessed(caplog):
    caplog.set_level(logging.INFO, logger=A.logger.name)
    A.log_redirect("authorize", None)
    assert "redirect=none-given" in _lines(caplog)[0]
