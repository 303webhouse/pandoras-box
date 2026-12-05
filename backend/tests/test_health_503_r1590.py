"""Build 10 (R-IV.1590(c)): /health answers 503 when the database cannot be reached at all.

Only three entries move the status code: postgres:pool_exhausted, postgres:error and
postgres:disconnected. Every other degradation stays 200, and the body is the same either way.
scripts/await_deploy.py must still read the build on a 503.
"""
import ast
import http.server
import importlib.util
import json
import os
import threading

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
REPO = os.path.dirname(BACKEND)

THE_THREE = {"postgres:pool_exhausted", "postgres:error", "postgres:disconnected"}


@pytest.fixture
def main(client):
    """The app module, imported only AFTER the shared client fixture has mocked the database:
    importing it first binds the real database client and the app then tries to connect."""
    import main as _m
    return _m


# ── 1. the rule ───────────────────────────────────────────────────────────────────────────

def test_exactly_three_entries_mean_the_database_is_unreachable(main):
    assert set(main.HEALTH_DB_UNREACHABLE) == THE_THREE


@pytest.mark.parametrize("entry", sorted(THE_THREE))
def test_each_of_the_three_answers_503(main, entry):
    assert main.health_status_code(["signals_freshness:stale", entry]) == 503


@pytest.mark.parametrize("degraded_by", [
    [], None,
    ["postgres:pool_error"],                    # the client is connected; only the probe erred
    ["signals_freshness:stale"],
    ["stable_jobs:late"],
    ["read_guard:unwritten", "uw_spend_ledger:unwritten"],
    ["postgres:pool_exhausted_soon"],           # a near-miss is not one of the three
])
def test_every_other_degradation_stays_200(main, degraded_by):
    assert main.health_status_code(degraded_by) == 200


def test_every_return_in_the_route_goes_through_the_one_answer():
    """A return that built its own response would bypass the rule."""
    src = open(os.path.join(BACKEND, "main.py"), encoding="utf-8").read()
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "health_check")
    rets = [n for n in ast.walk(fn) if isinstance(n, ast.Return)]
    assert len(rets) == 2, len(rets)
    for r in rets:
        assert isinstance(r.value, ast.Call) and getattr(r.value.func, "id", None) == "_health_answer", \
            ast.unparse(r)


# ── 2. the live route, through the app ───────────────────────────────────────────────────

def test_a_normal_answer_follows_the_rule_on_its_own_entries(client):
    r = client.get("/health")
    body = r.json()
    want = 503 if THE_THREE & set(body.get("degraded_by") or []) else 200
    assert r.status_code == want, (r.status_code, body.get("degraded_by"))
    assert "build" in body and "status" in body


def test_a_wedged_pool_answers_503_with_the_same_body(client, monkeypatch):
    import database.postgres_client as pgc

    async def exhausted(*a, **k):
        return {"state": "exhausted", "waited_s": 2.0}
    monkeypatch.setattr(pgc, "pool_probe", exhausted)
    r = client.get("/health")
    body = r.json()
    assert r.status_code == 503
    assert body["status"] == "degraded"
    assert "postgres:pool_exhausted" in body["degraded_by"]
    assert "build" in body and body["postgres_pool"]["state"] == "exhausted"


def test_a_client_that_raises_answers_503_and_still_serves_the_full_body(client, main, monkeypatch):

    async def boom():
        raise OSError("database unreachable")
    monkeypatch.setattr(main, "get_postgres_client", boom)
    r = client.get("/health")
    body = r.json()
    assert r.status_code == 503
    assert "postgres:error" in body["degraded_by"]
    assert body["postgres"] == "error"
    assert "market_calendar" in body and "build" in body


# ── 3. scripts/await_deploy.py on a 503 ──────────────────────────────────────────────────

def _await_deploy():
    spec = importlib.util.spec_from_file_location(
        "_await_deploy_r1590", os.path.join(REPO, "scripts", "await_deploy.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _serve(code, raw):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d/health" % srv.server_address[1]


@pytest.mark.parametrize("code", [200, 503])
def test_await_deploy_reads_the_build_on_200_and_on_503(code):
    body = {"status": "degraded" if code == 503 else "healthy",
            "degraded_by": ["postgres:error"] if code == 503 else [],
            "build": {"commit": "abc1234def"}}
    srv, url = _serve(code, json.dumps(body).encode())
    try:
        commit, status, err = _await_deploy().read_served(url, timeout=5)
    finally:
        srv.shutdown()
    assert (commit, status, err) == ("abc1234def", body["status"], None)


def test_await_deploy_names_a_503_that_is_not_a_health_answer():
    srv, url = _serve(503, b"<html>bad gateway</html>")
    try:
        commit, status, err = _await_deploy().read_served(url, timeout=5)
    finally:
        srv.shutdown()
    assert commit is None and status is None and err.startswith("HTTP 503")
