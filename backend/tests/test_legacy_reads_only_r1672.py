"""R-IV.1672(b)2 and 1673(f): no position and no cash is added, changed or closed from the oldest page.

The page (index.html and app.js, served at /app/legacy and at every other /app/<name> that has no page
of its own) cut a fraction of a share when a position was added or edited there, and its cash box closed as
if it had saved when the hub had refused. The forms are gone; one line stands where each stood. The routes
behind them stay, for our own code. tests/test_r1672_legacy_reads_only.py uses the page in a browser;
this file holds the sources to it, so that a form cannot come back unseen.
"""
from __future__ import annotations

import io
import pathlib
import re

import pytest

FRONTEND = pathlib.Path(__file__).resolve().parents[2] / "frontend"
LINE = '<p class="positions-moved">Positions are kept in the new page. <a href="/app#positions">Open it</a></p>'
CASH = '<p class="positions-moved">Cash is kept in the new page. <a href="/app#positions/cash">Open it</a></p>'

#: Every request of this page that is not a read and that touches the book's own routes, with what it is.
#: Anything else under these routes is a position or cash being written, and fails below.
STAYS = {
    ("POST", "/v2/positions/mark-to-market"): "asks the hub to fetch prices",
}
BOOK_ROUTE = re.compile(r"^/(v2/positions|signals/[^/]+/accept|positions|options/positions|portfolio)\b")


def _read(name: str) -> str:
    return io.open(FRONTEND / name, encoding="utf-8-sig").read()


def _code(js: str) -> str:
    """The script without its comments, so that a sentence about a route is not taken for a request."""
    js = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
    return re.sub(r"(?m)(^|[\s;{}])//[^\n]*", r"\1", js)


def _writes(js: str) -> list:
    """(method, route) of every fetch in `js` that names a method other than GET."""
    out = []
    for m in re.finditer(r"\bfetch\(", js):
        depth, end = 0, None
        for i in range(m.end() - 1, min(len(js), m.end() + 4000)):
            depth += {"(": 1, ")": -1}.get(js[i], 0)
            if depth == 0:
                end = i
                break
        call = js[m.end():end]
        method = re.search(r"\bmethod\s*:\s*['\"](\w+)['\"]", call)
        if not method or method.group(1).upper() == "GET":
            continue
        route = re.match(r"\s*(?:`\$\{API_URL\}([^`?]*)|API_URL\s*\+\s*['\"]([^'\"?]*)|['\"`]([^'\"`?]*))", call)
        said = next((g for g in (route.groups() if route else ()) if g is not None), "?")
        out.append((method.group(1).upper(), re.sub(r"\$\{[^}]*\}", "x", said)))
    return out


def _of_the_book(writes) -> set:
    return {(m, r) for m, r in writes if BOOK_ROUTE.match(r)}


def test_no_request_of_the_page_writes_a_position_or_cash():
    assert _of_the_book(_writes(_code(_read("app.js")))) == set(STAYS)


@pytest.mark.parametrize("planted, found", [
    ("fetch(`${API_URL}/v2/positions`, { method: 'POST', body: JSON.stringify(b) })", ("POST", "/v2/positions")),
    ("await fetch(`${API_URL}/v2/positions/${id}`, {\n  method: 'PATCH' })", ("PATCH", "/v2/positions/x")),
    ("fetch(`${API_URL}/v2/positions/${posId}`, { method: 'DELETE' })", ("DELETE", "/v2/positions/x")),
    ("fetch(`${API_URL}/v2/positions/${a.b}/close`, { headers: h(), method: \"POST\" })", ("POST", "/v2/positions/x/close")),
    ("fetch(`${API_URL}/signals/${s.signal_id}/accept`, { method: 'POST' })", ("POST", "/signals/x/accept")),
    ("fetch(API_URL + '/signals/1/accept-options', { method: 'POST' })", ("POST", "/signals/1/accept-options")),
    ("const resp = await fetch(`${API_URL}/v2/positions/reconcile-cash`, {\n method: 'POST', body: b })", ("POST", "/v2/positions/reconcile-cash")),
    ("await fetch(`${API_URL}/portfolio/balances/update`, {\n method: 'POST' })", ("POST", "/portfolio/balances/update")),
    ("await fetch(`${API_URL}/portfolio/cash-flows`, {\n method: 'POST' })", ("POST", "/portfolio/cash-flows")),
])
def test_the_search_finds_each_kind_that_was_there(planted, found):
    """The nine requests the page had until these changes; a search that finds nothing proves nothing."""
    assert _of_the_book(_writes(planted)) == {found}


def test_reads_and_the_page_s_other_writes_are_not_taken_for_one():
    js = """fetch(`${API_URL}/v2/positions?status=OPEN`); fetch(`${API_URL}/v2/positions/greeks`); fetch(`${API_URL}/portfolio/balances`);
            fetch(`${API_URL}/signals/${id}/dismiss`, { method: 'POST' });
            fetch(`${API_URL}/trade-ideas/group-action`, { method: 'POST' });"""
    assert _of_the_book(_writes(js)) == set()
    assert len(_writes(js)) == 2


def test_one_line_stands_in_each_of_the_five_places():
    html = _read("index.html")
    assert (html.count(LINE), html.count(CASH), html.count("positions-moved\">")) == (4, 1, 5)
    for panel, before in (("trades-panel", 'id="tradeSignals"'), ("positions-panel", 'id="openPositions"'),
                          ("crypto-trades-panel", 'id="cryptoSignalsList"'),
                          ("crypto-positions-panel", 'id="cryptoPositionsList"')):
        at = html.index('<div class="%s">' % panel)
        assert LINE in html[at:html.index(before, at)], panel
    # in the account strip the line is outside the part that opens, so that it is read without a click
    at = html.index('id="portfolio-summary-card"')
    assert CASH in html[at:html.index('id="portfolioDetail"', at)]


def test_the_forms_left_the_page_and_the_script():
    html, js = _read("index.html"), _code(_read("app.js"))
    for gone in ("addToPositionModal", "positionEntryModal", "positionCloseModal", "manualPositionModal",
                 "optionsModalOverlay", "addPositionBtn", "addCryptoPositionBtn"):
        assert gone not in html, gone
        assert gone not in js, gone
    for gone in ("unifiedPositionModal", "positionEditModal", "position-remove-btn", 'data-action="select"',
                 "cashUpdateModal", "withdrawModal", "withdraw-btn", "rh-cash-link", "drift-reconcile-btn"):
        assert gone not in js, gone
        assert gone not in html, gone


def test_the_page_keeps_its_address_and_the_older_desktop_still_leads_there(client):
    r = client.get("/app/legacy")
    assert r.status_code == 200 and "/app.js?v=" in r.text and LINE in r.text
    v2 = _read("v2.html")
    # the last one stays: it is the way to the breaker's reset (R-IV.1684(e))
    assert re.findall(r'class="v2-legacy-link" href="([^"]+)"', v2) == ["/app", "/app/abacus", "/app/legacy"]
