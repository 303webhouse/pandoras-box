"""R-IV.1554(e), build 3: the read guard in log mode.

It refuses nothing; it counts every read (GET, HEAD, /ws) made without the session or the key,
outside the ruled exceptions, one row per caller and route template, and writes the counts in the
background (build 8's rules: a failed write gives them back, nothing counts twice).
"""

import asyncio
from datetime import datetime, timezone

import pytest
from fastapi import Depends, FastAPI, WebSocket
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient

from tests._routes import app_routes
from utils import read_guard
from utils.pivot_auth import require_api_key
from utils.read_guard import ReadGuardMiddleware

KEY = "test-api-key-12345"   # conftest's placeholder


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    with read_guard._lock:
        read_guard._pending.clear()
        read_guard._keys_today.clear()
        read_guard._keys_day = None
        read_guard._pending_since = None
        for k in ("recorded", "written", "overflow", "failed_writes", "dropped"):
            read_guard._stats[k] = 0
        read_guard._stats.update(last_error=None, last_failure=None, last_write=None)
    read_guard._pruned_day = None
    yield


def _app(tmp_path):
    shell = tmp_path / "page.html"
    shell.write_text("<html></html>")
    app = FastAPI()

    @app.get("/api/open/{signal_id}")
    async def open_read(signal_id: str):
        return {"id": signal_id}

    @app.get("/api/keyed", dependencies=[Depends(require_api_key)])
    async def keyed():
        return {"ok": True}

    @app.get("/api/boom")
    async def boom():
        raise RuntimeError("handler failed")

    @app.post("/api/write")
    async def write():
        return {"ok": True}

    for p in read_guard.EXEMPT_PATHS:
        app.add_api_route(p, lambda: {"ok": True}, methods=["GET"])

    @app.get("/mcp/v1/health")
    async def mcp_health():
        return {"ok": True}

    @app.get("/mcp/v1/tools")
    async def mcp_inner():
        return {"ok": True}

    @app.get("/app/page", response_class=FileResponse)
    async def page():
        return FileResponse(str(shell))

    @app.get("/assets/x.js")
    async def asset():
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.close()

    app.add_middleware(ReadGuardMiddleware)
    return app


def _rows():
    with read_guard._lock:
        return [dict(v) for v in read_guard._pending.values()]


def _session_cookie():
    from utils.session import COOKIE_NAME, issue_session
    token = issue_session()
    assert token, "conftest sets the session secret"
    return {COOKIE_NAME: token}


# ── it refuses nothing, and counts the unsigned read ─────────────────────────────────────────

def test_an_unsigned_read_is_served_and_counted_by_route_template(tmp_path):
    c = TestClient(_app(tmp_path))
    for sid in ("a1", "b2", "c3"):
        r = c.get("/api/open/%s?secret=zzz" % sid, headers={
            "user-agent": "probe/1", "referer": "https://hub.example/app/stater?x=1",
            "x-forwarded-for": "198.51.100.7, 10.0.0.1"})
        assert r.status_code == 200 and r.json() == {"id": sid}
    rows = _rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["n"] == 3 and row["method"] == "GET" and row["route"] == "/api/open/{signal_id}"
    assert row["credential"] == "none" and row["status"] == 200
    assert row["source"] == "198.51.100.7" and row["user_agent"] == "probe/1"
    assert row["referer"] == "/app/stater"
    assert "secret" not in repr(row) and "zzz" not in repr(row)     # never a query string


def test_signed_in_and_keyed_reads_are_not_counted(tmp_path):
    c = TestClient(_app(tmp_path))
    assert c.get("/api/open/1", headers={"x-api-key": KEY}).status_code == 200
    assert c.get("/api/open/1", headers={"authorization": "Bearer " + KEY}).status_code == 200
    assert c.get("/api/open/1", cookies=_session_cookie()).status_code == 200
    assert _rows() == []


def test_a_wrong_key_is_counted_as_wrong_and_the_route_own_401_is_kept(tmp_path):
    c = TestClient(_app(tmp_path))
    assert c.get("/api/open/1", headers={"x-api-key": "nope"}).status_code == 200
    assert c.get("/api/keyed").status_code == 401
    by_route = {r["route"]: r for r in _rows()}
    assert by_route["/api/open/{signal_id}"]["credential"] == "key_wrong"
    assert by_route["/api/keyed"]["status"] == 401 and by_route["/api/keyed"]["credential"] == "none"


def test_writes_are_left_to_the_write_guard(tmp_path):
    c = TestClient(_app(tmp_path))
    assert c.post("/api/write").status_code == 200
    assert _rows() == []


def test_head_is_a_read(tmp_path):
    c = TestClient(_app(tmp_path))
    c.head("/api/open/9")
    assert [r["method"] for r in _rows()] == ["HEAD"]


def test_a_handler_that_raises_is_still_counted(tmp_path):
    c = TestClient(_app(tmp_path), raise_server_exceptions=False)
    assert c.get("/api/boom").status_code == 500
    assert [r["route"] for r in _rows()] == ["/api/boom"]


def test_unmatched_paths_collapse_into_one_row(tmp_path):
    c = TestClient(_app(tmp_path))
    for p in ("/wp-admin", "/.env", "/x/y/z"):
        assert c.get(p).status_code == 404
    rows = _rows()
    assert len(rows) == 1 and rows[0]["route"] == read_guard.NO_ROUTE and rows[0]["n"] == 3


def test_the_ws_upgrade_is_counted(tmp_path):
    c = TestClient(_app(tmp_path))
    with c.websocket_connect("/ws"):
        pass
    rows = _rows()
    assert len(rows) == 1 and rows[0]["method"] == "WS" and rows[0]["route"] == "/ws"


# ── the ruled exceptions, and the ruled non-exceptions ──────────────────────────────────────

def test_the_ruled_exceptions_are_not_counted(tmp_path):
    c = TestClient(_app(tmp_path))
    for p in list(read_guard.EXEMPT_PATHS) + ["/mcp/v1/tools", "/app/page", "/assets/x.js"]:
        assert c.get(p).status_code == 200, p
    assert _rows() == []


def test_the_exception_list_is_exactly_the_ruled_one():
    assert set(read_guard.EXEMPT_PATHS) == {
        "/health", "/api/auth/session",
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-authorization-server/mcp/v1",
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp/v1",
    }
    for p in ("/docs", "/openapi.json", "/redoc", "/mcp/v1/health"):
        assert not read_guard.exempt_by_path(p), p
    assert read_guard.exempt_by_path("/mcp/v1") and read_guard.exempt_by_path("/mcp/v1/x")


def test_mcp_health_docs_and_openapi_are_counted(tmp_path):
    app = _app(tmp_path)
    app.openapi_url  # the default /openapi.json and /docs exist on a plain FastAPI app
    c = TestClient(app)
    for p in ("/mcp/v1/health", "/openapi.json", "/docs"):
        assert c.get(p).status_code == 200, p
    assert {r["route"] for r in _rows()} == {"/mcp/v1/health", "/openapi.json", "/docs"}


def test_the_production_page_shells_are_file_routes(client):
    """The shells main.py serves are known by their response class, not by a list."""
    by_path = {getattr(r, "path", None): r for r in app_routes(client.app)}
    for p in ("/app", "/app/stater", "/app/abacus", "/v2.js", "/manifest.json"):
        assert read_guard.is_page_shell(by_path[p]), p
    for p in ("/api/bias/{timeframe}", "/health"):
        assert not read_guard.is_page_shell(by_path[p]), p


def test_main_registers_the_guard_inside_the_write_guard(client):
    names = [m.cls.__name__ for m in client.app.user_middleware]
    assert names[0] == "WriteGuardMiddleware" and names[1] == "ReadGuardMiddleware"


# ── the flood bound ─────────────────────────────────────────────────────────────────────────

def test_past_the_daily_key_cap_new_callers_are_only_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(read_guard, "MAX_KEYS_PER_DAY", 2)
    c = TestClient(_app(tmp_path))
    for ua in ("a", "b", "c", "d", "a"):
        c.get("/api/open/1", headers={"user-agent": ua})
    assert len(_rows()) == 2 and sum(r["n"] for r in _rows()) == 3
    h = read_guard.health_block()
    assert h["overflow"] == 2 and h["recorded"] == 5
    assert h["recorded"] == h["written"] + h["pending_reads"] + h["dropped"] + h["overflow"]


# ── the writer ──────────────────────────────────────────────────────────────────────────────

class _Conn:
    def __init__(self, fail_at=None):
        self.calls, self.fail_at = [], fail_at

    async def execute(self, sql, *args):
        self.calls.append((sql, args))
        if self.fail_at and self.fail_at in sql:
            raise ConnectionError("down")
        return "INSERT 0 1"

    def transaction(self):
        conn = self

        class _T:
            async def __aenter__(self):
                conn.calls.append(("BEGIN", ()))

            async def __aexit__(self, *exc):
                conn.calls.append(("ROLLBACK" if exc[0] else "COMMIT", ()))
        return _T()


class _Pool:
    def __init__(self, conn):
        self.conn, self.acquired = conn, 0

    def acquire(self):
        pool = self

        class _A:
            async def __aenter__(self):
                pool.acquired += 1
                return pool.conn

            async def __aexit__(self, *exc):
                return False
        return _A()


def _note(ua="u", n=1):
    for _ in range(n):
        read_guard.note({"day": datetime(2026, 12, 7, tzinfo=timezone.utc).date(), "method": "GET",
                         "route": "/api/x", "path_sample": "/api/x", "credential": "none",
                         "status": 200, "source": "198.51.100.7", "user_agent": ua,
                         "origin": None, "referer": None,
                         "at": datetime(2026, 12, 7, 15, tzinfo=timezone.utc), "build": "b"})


def test_flush_writes_in_one_transaction_ddl_first():
    _note("a", 2)
    _note("b", 1)
    conn = _Conn()
    pool = _Pool(conn)
    assert asyncio.run(read_guard.flush(pool)) == 3
    sqls = [c[0] for c in conn.calls]
    assert sqls[0] == read_guard.DDL and sqls[1] == "BEGIN"
    ups = [c for c in conn.calls if c[0] == read_guard.UPSERT]
    assert len(ups) == 2 and sorted(u[1][11] for u in ups) == [1, 2]
    assert sqls.index("COMMIT") > sqls.index("BEGIN") and pool.acquired == 1
    h = read_guard.health_block()
    assert h["written"] == 3 and h["pending_reads"] == 0


def test_a_failed_write_gives_the_counts_back_and_is_counted():
    _note("a", 2)
    assert asyncio.run(read_guard.flush(_Pool(_Conn(fail_at="INSERT INTO read_guard_tally")))) == 0
    h = read_guard.health_block()
    assert h["pending_reads"] == 2 and h["failed_writes"] == 1 and h["last_error"] == "ConnectionError"
    assert asyncio.run(read_guard.flush(_Pool(_Conn()))) == 2
    assert read_guard.health_block()["written"] == 2


def test_a_failed_prune_after_the_commit_counts_nothing_twice():
    _note("a", 2)
    assert asyncio.run(read_guard.flush(_Pool(_Conn(fail_at="DELETE FROM read_guard_tally")))) == 2
    h = read_guard.health_block()
    assert h["written"] == 2 and h["pending_reads"] == 0 and h["failed_writes"] == 0


def test_the_upsert_adds_to_the_day_row_and_keeps_its_first_time():
    up = read_guard.UPSERT
    assert "ON CONFLICT (day, key) DO UPDATE SET n = read_guard_tally.n + EXCLUDED.n" in up
    assert "LEAST(read_guard_tally.first_at" in up and "GREATEST(read_guard_tally.last_at" in up


def test_shutdown_drop_is_counted(monkeypatch):
    monkeypatch.setenv("WRITE_GUARD_RECORD", "off")
    _note("a", 4)
    asyncio.run(read_guard.flush_at_shutdown())
    h = read_guard.health_block()
    assert h["dropped"] == 4 and h["pending_reads"] == 0
    assert h["recorded"] == h["written"] + h["pending_reads"] + h["dropped"] + h["overflow"]


def test_the_writer_does_not_start_in_the_test_suite():
    asyncio.run(asyncio.wait_for(read_guard.run_drainer(every_s=0.01), 1.0))   # returns at once
    assert not read_guard.drainer_running()


def test_unwritten_counts_raise_the_alarm_after_ten_minutes():
    _note("a", 1)
    with read_guard._lock:
        read_guard._pending_since = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
    assert not read_guard.health_block(now=datetime(2026, 12, 7, 15, 9, tzinfo=timezone.utc))["unwritten_alarm"]
    assert read_guard.health_block(now=datetime(2026, 12, 7, 15, 11, tzinfo=timezone.utc))["unwritten_alarm"]


def test_health_carries_the_block(client):
    body = client.get("/health").json()
    assert body["read_guard"]["mode"] == "log"
