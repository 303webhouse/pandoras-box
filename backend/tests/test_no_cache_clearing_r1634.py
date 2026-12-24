"""R-IV.1634(d)6: the one-time "drop your stored copies" header of R-IV.1605 is gone.

It ended itself on 2026-12-21. What stays is the page's own no-store, which is what keeps a phone from
running an old copy. A browser that still carries the pv2_fresh marker is served like any other.
"""
import inspect
import sys

import pytest

UA = ("Mozilla/5.0 (Linux; Android 14; SM-S921B) AppleWebKit/537.36 (KHTML, like Gecko) "
      "SamsungBrowser/25.0 Chrome/121.0.0.0 Mobile Safari/537.36")
PAGES = ["/app", "/app/v2"]
ONCE_TOLD = ["/api/stable/regime-strategy", "/api/stable/index-strip"]


@pytest.mark.parametrize("cookie", [None, "pv2_fresh=1"])
@pytest.mark.parametrize("path", ONCE_TOLD + PAGES + ["/manifest.json"])
def test_no_route_clears_a_browser_or_marks_it(client, path, cookie):
    client.cookies.clear()
    r = client.get(path, headers=dict({"user-agent": UA}, **({"cookie": cookie} if cookie else {})))
    assert "clear-site-data" not in r.headers, (path, r.headers)
    assert not [v for v in r.headers.get_list("set-cookie") if v.startswith("pv2_fresh=")], path


@pytest.mark.parametrize("path", PAGES)
def test_the_page_is_still_never_stored(client, path):
    r = client.get(path, headers={"user-agent": UA})
    assert r.status_code == 200 and r.headers.get_list("cache-control") == ["no-store"]


def test_a_crash_in_one_of_the_two_routes_is_the_plain_500(client, monkeypatch):
    """The removed code answered these two itself; without it Starlette does, with the same words."""
    from fastapi.testclient import TestClient

    import api.stable as stable

    async def boom(*a, **k):
        raise RuntimeError("forced by the test")
    monkeypatch.setattr(stable, "_strip_rows", boom)
    r = TestClient(client.app, raise_server_exceptions=False).get("/api/stable/index-strip", headers={"user-agent": UA})
    assert r.status_code == 500 and r.text == "Internal Server Error"


def test_the_code_is_gone(client):
    src = inspect.getsource(sys.modules["main"])
    for word in ("Clear-Site-Data", "pv2_fresh", "_pv2_"):
        assert word not in src, word
