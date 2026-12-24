"""R-IV.1658(a): the chart and grid libraries are served from our own site, as their authors shipped them.

Before this a third site delivered both; with it down, the desktop's grid, BOOK and every chart were gone.
The bytes are checked against the SHA-256 the packages publish, so a changed library is never served
under the name of the published one. A new version is a new folder, new figures here and a new pin.
"""
import base64
import hashlib
import pathlib
import re

import pytest

FRONTEND = pathlib.Path(__file__).resolve().parents[2] / "frontend"
VENDOR = FRONTEND / "assets" / "vendor"
#: file -> (bytes, the package's published SHA-256 in base64)
PUBLISHED = {
    "chartjs-4.4.3/chart.umd.js": (205363, "bnCMssK0FgTbH13sAXJIVuxTrIZ4maHk4s+48Kzmvtk="),
    "chartjs-4.4.3/LICENSE.md": (1093, "QahKosq6ZF+WahjZwgVrc+bTqB2AvABGvAARomNNTM4="),
    "gridstack-11.1.2/gridstack-all.js": (83354, "FUcRqWskJpHnRmD+5rgOlOgYvD5MYLr1YjPErGYdAmY="),
    "gridstack-11.1.2/gridstack.min.css": (4057, "vCrqdTGH+bU3VXRq2zclNpa4wWPzlckSyiaWo0wOOTg="),
    "gridstack-11.1.2/LICENSE": (1135, "hdZYI00YdTgJuKeGKBM5zWP6jgx6mZSBA3eeSLRMzYQ="),
}
LOADED = {"index.html": ["chartjs-4.4.3/chart.umd.js"],
          "v2.html": ["gridstack-11.1.2/gridstack.min.css", "chartjs-4.4.3/chart.umd.js", "gridstack-11.1.2/gridstack-all.js"]}
#: The outside sites a page may still load from: TradingView's charts and the letters.
OUTSIDE = {"s3.tradingview.com", "fonts.googleapis.com", "fonts.gstatic.com"}


@pytest.mark.parametrize("name", sorted(PUBLISHED))
def test_each_file_is_the_published_one(name):
    """Read as bytes: .gitattributes keeps the folder out of line-ending conversion on every machine."""
    data = (VENDOR / name).read_bytes()
    assert (len(data), base64.b64encode(hashlib.sha256(data).digest()).decode()) == PUBLISHED[name]


def test_nothing_else_is_in_the_folder():
    assert {p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*") if p.is_file()} == set(PUBLISHED)


@pytest.mark.parametrize("folder", ["chartjs-4.4.3/LICENSE.md", "gridstack-11.1.2/LICENSE"])
def test_the_licence_is_beside_the_library(folder):
    text = (VENDOR / folder).read_text(encoding="utf-8")
    assert "MIT" in text and "Permission is hereby granted" in text


@pytest.mark.parametrize("page", sorted(LOADED))
def test_the_page_loads_our_copies_in_the_same_order(page):
    html = (FRONTEND / page).read_text(encoding="utf-8")
    assert re.findall(r'(?:src|href)="/assets/vendor/([^"?]+)\?v=\d+"', html) == LOADED[page]
    assert html.index("chart.umd.js") < html.index("/app.js?v=" if page == "index.html" else "/v2.js?v=")


@pytest.mark.parametrize("page", sorted(p.name for p in FRONTEND.glob("*.html")))
def test_no_page_asks_a_delivery_site(page):
    html = (FRONTEND / page).read_text(encoding="utf-8")
    loads = re.findall(r"""<(?:script|link)\b[^>]*?(?:src|href)=["']https?://([^/"']+)""", html)
    loads += re.findall(r"""\.(?:src|href)\s*=\s*["']https?://([^/"']+)""", html)
    assert set(loads) <= OUTSIDE, set(loads) - OUTSIDE


def test_the_app_serves_them(client):
    for name, kind in (("chartjs-4.4.3/chart.umd.js", "javascript"), ("gridstack-11.1.2/gridstack-all.js", "javascript"),
                       ("gridstack-11.1.2/gridstack.min.css", "text/css")):
        r = client.get("/assets/vendor/" + name + "?v=1", headers={"accept-encoding": "identity"})
        assert r.status_code == 200 and kind in r.headers["content-type"], name
        assert len(r.content) == PUBLISHED[name][0], name
