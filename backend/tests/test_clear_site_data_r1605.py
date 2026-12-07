"""R-IV.1605(c), (g): a browser still running an old copy of the phone page is told, once, to drop
its stored copies; a browser that fetches /app itself is marked as needing no telling.

Through the real app and its real routes (the conftest `client`). The client is shared by the
module and keeps cookies, so every call here starts from an empty jar and sends exactly the
cookie it means to.
  1. a first call with a Mozilla User-Agent and no cookie gets `Clear-Site-Data: "cache"` and
     the pv2_fresh cookie;
  2. a call carrying the cookie gets neither;
  3. a User-Agent without "Mozilla" gets neither;
  4. with the clock on or after 2026-12-21 (injected) nothing is added, on any of the routes;
  5. /app and /app/v2 set the cookie and still say exactly one Cache-Control, no-store;
  plus: only "cache" is ever asked for, and other routes are untouched.
"""
from __future__ import annotations

import sys
from datetime import date

import pytest

UA = "Mozilla/5.0 (Linux; Android 14; SM-S921B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/25.0 Chrome/121.0.0.0 Mobile Safari/537.36"
CLEAR = ["/api/stable/regime-strategy", "/api/stable/index-strip"]
PAGES = ["/app", "/app/v2"]


def _get(client, path, ua=UA, cookie=None):
    client.cookies.clear()
    headers = {"user-agent": ua}
    if cookie:
        headers["cookie"] = cookie
    return client.get(path, headers=headers)


def _set_cookies(resp):
    return [v for v in resp.headers.get_list("set-cookie") if v.startswith("pv2_fresh=")]


@pytest.fixture
def clock(client, monkeypatch):
    main = sys.modules["main"]

    def at(d):
        monkeypatch.setattr(main, "_pv2_today", lambda: d)
    at(date(2026, 12, 7))
    return at


@pytest.mark.parametrize("path", CLEAR)
def test_first_call_without_the_cookie_is_told_to_clear_the_cache(client, clock, path):
    r = _get(client, path)
    assert r.headers.get_list("clear-site-data") == ['"cache"'], (path, r.status_code, r.headers)
    sc = _set_cookies(r)
    assert len(sc) == 1, sc
    low = sc[0].lower()
    assert sc[0].startswith("pv2_fresh=1;"), sc
    for part in ("path=/", "max-age=31536000", "secure", "httponly", "samesite=lax"):
        assert part in low, (part, sc)


@pytest.mark.parametrize("path", CLEAR)
def test_a_browser_carrying_the_cookie_is_not_told_again(client, clock, path):
    r = _get(client, path, cookie="pv2_fresh=1")
    assert "clear-site-data" not in r.headers, (path, r.headers)
    assert _set_cookies(r) == [], r.headers


@pytest.mark.parametrize("path", CLEAR)
@pytest.mark.parametrize("ua", ["curl/8.4.0", "python-httpx/0.28", ""])
def test_a_caller_that_is_not_a_browser_gets_neither(client, clock, path, ua):
    r = _get(client, path, ua=ua)
    assert "clear-site-data" not in r.headers, (path, ua, r.headers)
    assert _set_cookies(r) == [], (path, ua)


@pytest.mark.parametrize("d", [date(2026, 12, 21), date(2027, 3, 1)])
@pytest.mark.parametrize("path", CLEAR + PAGES)
def test_from_the_cut_off_nothing_is_added(client, clock, path, d):
    clock(d)
    r = _get(client, path)
    assert "clear-site-data" not in r.headers, (path, d, r.headers)
    assert _set_cookies(r) == [], (path, d)


@pytest.mark.parametrize("ua", [UA, "curl/8.4.0"])
def test_a_crash_in_the_route_keeps_its_500_and_still_carries_the_header(client, clock, monkeypatch, ua):
    """(c)6: whatever the status. The real index-strip route, made to raise: the answer is the same
    500 Starlette gives (text/plain "Internal Server Error"), with the header for a browser only."""
    import api.stable as stable

    async def boom(*a, **k):
        raise RuntimeError("forced by the test")
    monkeypatch.setattr(stable, "_strip_rows", boom)
    r = _get(client, "/api/stable/index-strip", ua=ua)
    assert r.status_code == 500, r.status_code
    assert r.text == "Internal Server Error", r.text
    assert r.headers.get("content-type", "").startswith("text/plain"), r.headers
    if ua == UA:
        assert r.headers.get_list("clear-site-data") == ['"cache"'], r.headers
        assert len(_set_cookies(r)) == 1, r.headers
    else:
        assert "clear-site-data" not in r.headers and _set_cookies(r) == [], r.headers


def test_the_day_before_the_cut_off_still_tells(client, clock):
    clock(date(2026, 12, 20))
    r = _get(client, CLEAR[0])
    assert r.headers.get_list("clear-site-data") == ['"cache"']


@pytest.mark.parametrize("path", PAGES)
@pytest.mark.parametrize("cookie", [None, "pv2_fresh=1"])
def test_the_page_sets_the_cookie_and_stays_no_store(client, clock, path, cookie):
    r = _get(client, path, cookie=cookie)
    assert r.status_code == 200, (path, r.status_code)
    assert r.headers.get_list("cache-control") == ["no-store"], r.headers.get_list("cache-control")
    assert len(_set_cookies(r)) == 1, r.headers
    assert "clear-site-data" not in r.headers, r.headers


@pytest.mark.parametrize("path", ["/app/stater", "/manifest.json", "/api/stable/regime", "/v2.js"])
def test_other_routes_are_untouched(client, clock, path):
    r = _get(client, path)
    assert "clear-site-data" not in r.headers, (path, r.headers)
    assert _set_cookies(r) == [], (path, r.headers)


def test_only_cache_is_ever_asked_for():
    """'cookies', 'storage' or '*' would sign Nick out. The middleware's source names only "cache"."""
    import ast
    import inspect
    main = sys.modules.get("main")
    if main is None:
        pytest.skip("main not imported")
    src = inspect.getsource(main._pv2_clear_stale_cache)
    consts = [n.value for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert '"cache"' in consts, consts
    for bad in ('"cookies"', '"storage"', '"*"', '"executionContexts"'):
        assert not any(bad in c for c in consts), (bad, consts)
