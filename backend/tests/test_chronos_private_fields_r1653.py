"""R-IV.1653(e)3, R-IV.1638(h): the earnings calendar does not tell a stranger what Nick holds.

Four of its routes ask for no sign-in, and their rows carry the marks for names held and watched.
A caller without the key or a session gets the market's facts only. Made-up rows; no database.
"""
import inspect
import re
import sys
from datetime import date
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import chronos  # noqa: E402

PRIVATE = {"in_position_book", "in_watchlist", "position_overlap_details"}
ROW = {"id": "made-up", "ticker": "NAME1", "company_name": "Name One", "report_date": date(2027, 1, 28),
       "fiscal_period": "Q4", "fiscal_year": 2026, "timing": "AMC", "eps_estimate": 1.0, "eps_actual": None,
       "revenue_estimate": 2.0, "revenue_actual": None, "market_cap": 3.0, "last_updated": None,
       "expected_move": None, "expected_move_perc": None, "reaction": None, "is_sp500": True,
       "in_position_book": True, "in_watchlist": True, "position_overlap_details": {"etf_positions": ["FUND1"]}}
ROUTES = ("/chronos/calendar", "/chronos/this-week", "/chronos/market-movers", "/chronos/upcoming")


class _Conn:
    async def fetch(self, *a):
        return [dict(ROW)]


class _Pool:
    def acquire(self):
        return self

    async def __aenter__(self):
        return _Conn()

    async def __aexit__(self, *a):
        return False


@pytest.fixture
def client(monkeypatch):
    async def pool():
        return _Pool()

    monkeypatch.setattr(chronos, "get_postgres_client", pool)
    app = FastAPI()
    app.include_router(chronos.router)
    return TestClient(app)


def _keys(node):
    if isinstance(node, dict):
        return set(node) | {k for v in node.values() for k in _keys(v)}
    return {k for v in node for k in _keys(v)} if isinstance(node, list) else set()


def _session(monkeypatch):
    from utils import session
    monkeypatch.setattr(session, "SESSION_SECRET", "made-up-secret-for-this-test")
    return {session.COOKIE_NAME: session.issue_session()}


@pytest.mark.parametrize("route", ROUTES)
def test_a_stranger_gets_the_report_and_not_the_marks(client, route):
    r = client.get(route)
    assert r.status_code == 200 and "NAME1" in r.text
    assert not _keys(r.json()) & PRIVATE and "FUND1" not in r.text
    assert not r.json().get("book_impact") and not r.json().get("watchlist")


@pytest.mark.parametrize("route", ROUTES)
def test_a_wrong_key_and_a_made_up_cookie_are_strangers(client, route):
    from utils.session import COOKIE_NAME
    assert not _keys(client.get(route, headers={"X-API-Key": "not-the-key"}).json()) & PRIVATE
    client.cookies.set(COOKIE_NAME, "made.up")
    assert not _keys(client.get(route).json()) & PRIVATE


@pytest.mark.parametrize("route", ROUTES)
def test_a_signed_in_caller_still_gets_them(client, route, monkeypatch):
    for k, v in _session(monkeypatch).items():
        client.cookies.set(k, v)
    body = client.get(route).json()
    assert PRIVATE <= _keys(body)
    if "book_impact" in body:
        assert [e["ticker"] for e in body["book_impact"]] == ["NAME1"]


def test_the_key_is_a_signed_in_caller_too(client):
    from utils import pivot_auth                               # conftest gives the suite its own made-up key
    body = client.get("/chronos/this-week", headers={"X-API-Key": pivot_auth.PIVOT_API_KEY}).json()
    assert pivot_auth.PIVOT_API_KEY and PRIVATE <= _keys(body)


def test_every_column_is_public_by_name_or_not_served():
    """A column added to the table is private until someone puts it on the public list."""
    assert not chronos.PUBLIC_FIELDS & PRIVATE
    assert set(ROW) - chronos.PUBLIC_FIELDS == PRIVATE
    main = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    ddl = inspect.getsource(chronos.init_chronos_table)
    declared = set(re.findall(r"(?m)^\s{16}([a-z_0-9]+) [A-Z]", ddl)) - {"id"}
    declared |= set(re.findall(r"ADD COLUMN IF NOT EXISTS ([a-z_0-9]+)", main[main.index("earnings_calendar"):][:3000]))
    assert PRIVATE <= declared, "the scan of the table's columns found nothing"
    assert set(ROW) >= {c for c in declared if c in chronos.PUBLIC_FIELDS | PRIVATE}


def test_no_route_of_this_file_serves_a_raw_row_in_the_open():
    src = inspect.getsource(chronos)
    for body in re.split(r"(?m)^@router\.", src)[1:]:
        if body.startswith("get(") and re.search(r"SELECT \*|in_position_book", body) and "require_api_key" not in body.split(":\n", 1)[0]:
            assert "_rows_for(request, rows)" in body, body[:60]
            assert "dict(r) for r in rows" not in body, body[:60]
