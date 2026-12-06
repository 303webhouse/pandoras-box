"""R-IV.1601(d), build 15: /app is never stored; /manifest.json is revalidated before use.

On 12-05 Nick's phone showed a copy of the phone view days out of date. /app was served with
`no-cache` (store, revalidate before use), and a phone that resumes a page from memory never
revalidates. `no-store` keeps the page out of every cache, so a reopened /app is fetched fresh.

Each rule has a check, through the real app and its real routes (the conftest `client`):
  1. /app and its alias /app/v2 say exactly one Cache-Control, `no-store`;
  2. /manifest.json says `no-cache` (it had none);
  3. the other HTML pages keep the middleware's `no-cache`, and the pinned assets are untouched.
"""
from __future__ import annotations

import pytest


def _cc(resp):
    return resp.headers.get_list("cache-control")


@pytest.mark.parametrize("path", ["/app", "/app/v2"])
def test_the_page_is_never_stored(client, path):
    r = client.get(path)
    assert r.status_code == 200, (path, r.status_code)
    assert "text/html" in r.headers.get("content-type", "")
    assert _cc(r) == ["no-store"], (path, _cc(r))


def test_the_manifest_is_revalidated(client):
    r = client.get("/manifest.json")
    assert r.status_code == 200
    assert _cc(r) == ["no-cache"], _cc(r)


@pytest.mark.parametrize("path", ["/app/stater", "/app/abacus", "/app/legacy"])
def test_the_other_pages_keep_no_cache(client, path):
    r = client.get(path)
    assert r.status_code == 200, (path, r.status_code)
    assert _cc(r) == ["no-cache"], (path, _cc(r))


@pytest.mark.parametrize("path", ["/v2.js", "/assets/phone-v2/phone-v2.js"])
def test_the_pinned_assets_are_untouched(client, path):
    r = client.get(path)
    assert r.status_code == 200, (path, r.status_code)
    assert "no-store" not in ",".join(_cc(r)), (path, _cc(r))
