"""R-IV.1656(f): the read guard decides before the answer is built. Still log mode.

The verdict an enforce mode would take is taken for real, from the path and the credential, before the
request goes on; the older check, from the route that served it, is made after and the two are
compared. The refusal is written and tested here, and only a line of code can turn it on.
"""
import ast
import inspect
import re

import pytest
from fastapi.testclient import TestClient

from tests._routes import app_routes
from tests.test_read_guard_r1554 import KEY, _app, _fresh, _rows, _session_cookie  # noqa: F401
from utils import read_guard

PHONE = ["/api/phone/home"] + ["/api/phone/screen/" + n
                               for n in ("futures", "flow", "sectors", "rates", "vol", "levels", "next")]


@pytest.fixture
def enforce(monkeypatch):
    monkeypatch.setattr(read_guard, "MODE", "enforce")


def test_the_mode_is_log_and_no_setting_can_change_it():
    """Turning it on is a push, and that needs Nick's word (R-IV.1656(f))."""
    assert read_guard.MODE == "log"
    tree = ast.parse(inspect.getsource(read_guard))
    sets = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "MODE" for t in n.targets)]
    assert len(sets) == 1 and isinstance(sets[0].value, ast.Constant)
    assert "READ_GUARD" not in inspect.getsource(read_guard)               # no environment switch


# ── the open list ────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", PHONE)
def test_the_phones_eight_reads_are_open(path):
    assert read_guard.exempt_by_path(path)


@pytest.mark.parametrize("path", ["/api/phone", "/api/phone/", "/api/phone/book", "/api/phone/home/x", "/api/phone/homes",
                                  "/api/phone/screen", "/api/phone/screen/", "/api/phone/screen/book",
                                  "/api/phone/screen/vol/x", "/x/api/phone/home", "/api/v2/positions"])
def test_nothing_beside_them_is(path):
    """A BOOK route added under /api/phone is refused by default."""
    assert not read_guard.exempt_by_path(path)


def test_the_open_list_is_the_phones_own_screens():
    from stable_engine import phone_home
    names = set(re.search(r"\(\?:([a-z|]+)\)", read_guard.OPEN_READS[1].pattern).group(1).split("|"))
    assert names == set(getattr(phone_home, "SCREENS", names)) - {"home"}


# ── the verdict before the answer is the one after it, for every read the app has ────────────

def test_every_page_and_route_of_the_app_gets_the_same_verdict_both_ways(client):
    shells = read_guard.shell_patterns(client.app)
    assert len(shells) > 5
    checked = 0
    for r in app_routes(client.app):
        path = getattr(r, "path", None)
        if not path or not (getattr(r, "methods", None) or set()) & {"GET", "HEAD"}:
            continue
        sample = re.sub(r"\{[^}]+\}", "x1", path)
        if read_guard.exempt_by_path(sample):
            continue
        assert any(rx.match(sample) for rx in shells) == read_guard.is_page_shell(r), path
        checked += 1
    assert checked > 200


def test_in_log_mode_everything_is_served_and_nothing_disagrees(tmp_path):
    c = TestClient(_app(tmp_path))
    assert c.get("/api/open/1").status_code == 200 and c.get("/app/page").status_code == 200
    assert c.get("/nothing-here").status_code == 404
    h = read_guard.health_block()
    assert h["disagreed"] == 0 and h["decides"] == "before the answer" and h["mode"] == "log"
    assert {r["route"] for r in _rows()} == {"/api/open/{signal_id}", read_guard.NO_ROUTE}


def test_a_disagreement_is_counted_and_named_and_refuses_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(read_guard, "shell_patterns", lambda app: ())         # the page is not recognised early
    c = TestClient(_app(tmp_path))
    assert c.get("/app/page").status_code == 200
    h = read_guard.health_block()
    assert h["disagreed"] == 1 and h["last_disagreed"] == "GET /app/page" and _rows() == []


# ── what enforcing would do ──────────────────────────────────────────────────────────────────

def test_enforced_a_stranger_is_refused_before_the_handler_runs(tmp_path, enforce):
    app, ran = _app(tmp_path), []

    @app.get("/api/secretish")
    async def secretish():
        ran.append(1)
        return {"x": 1}

    c = TestClient(app)
    r = c.get("/api/secretish")
    assert r.status_code == 401 and r.json() == {"detail": "Sign in first"} and ran == []
    assert c.head("/api/secretish").status_code == 401 and ran == []
    assert c.get("/api/secretish", headers={"x-api-key": "nope"}).status_code == 401 and ran == []
    assert {(x["status"], x["credential"]) for x in _rows()} == {(401, "none"), (401, "key_wrong")}


def test_enforced_the_signed_in_and_the_open_list_are_served(tmp_path, enforce):
    c = TestClient(_app(tmp_path))
    assert c.get("/api/open/1", headers={"x-api-key": KEY}).status_code == 200
    assert c.get("/api/open/1", cookies=_session_cookie()).status_code == 200
    for p in list(read_guard.EXEMPT_PATHS) + ["/mcp/v1/tools", "/app/page", "/assets/x.js"]:
        assert TestClient(_app(tmp_path)).get(p).status_code == 200, p


def test_enforced_a_stranger_cannot_open_the_socket(tmp_path, enforce):
    from starlette.websockets import WebSocketDisconnect
    c = TestClient(_app(tmp_path))
    with pytest.raises(WebSocketDisconnect) as e:
        with c.websocket_connect("/ws"):
            pass
    assert e.value.code == 4401


def test_enforced_writes_are_still_the_write_guards(tmp_path, enforce):
    assert TestClient(_app(tmp_path)).post("/api/write").status_code == 200


def test_enforced_on_the_real_app_the_phone_opens_and_the_market_reads_do_not(client, enforce):
    assert client.get("/api/phone/home").status_code != 401
    assert client.get("/api/phone/screen/vol").status_code != 401
    assert client.get("/app").status_code == 200 and client.get("/health").status_code != 401
    for p in ("/api/stable/futures", "/api/chronos/calendar", "/api/bias/daily", "/"):
        assert client.get(p).status_code == 401, p
