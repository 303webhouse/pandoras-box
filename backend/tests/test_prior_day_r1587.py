"""GET /api/board/prior-day/{ticker} -- R-IV.1587(c), build 9.

The rules, one test each:
  * a bar is CURRENT only when its date is the market calendar's prior session (the newest day
    whose close has passed); an OLDER newest bar is served degraded, with its own date;
  * a bar dated after the prior session (today's provisional row) is never read: the SQL bounds
    the date by the prior session, and a fake table holding today's row proves it;
  * no bar at all -> available: false; a failed read -> available: false with the error named;
  * a high or low that is missing is never served as zero;
  * the route requires sign-in (401 without it);
  * no vendor module is imported by the read;
  * the read creates the table before it selects (R-IV.1052(b): a read never waits on a writer),
    with the DDL taken from stable_engine.db, the table's one author.
"""
from __future__ import annotations

import ast
import asyncio
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0])

from services.read_only import prior_day as P  # noqa: E402

ET = ZoneInfo("America/New_York")
BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Friday 2026-12-04: mid-session the prior session is Thu 12-03; after the close it is 12-04.
MID_SESSION = datetime(2026, 12, 4, 12, 0, tzinfo=ET)
AFTER_CLOSE = datetime(2026, 12, 4, 17, 0, tzinfo=ET)
SATURDAY = datetime(2026, 12, 5, 12, 0, tzinfo=ET)


class _Conn:
    """A first-boot-honest fake: SELECT fails with UndefinedTable until the DDL has run."""

    def __init__(self, rows, fail=None):
        self.rows = rows            # {(ticker, date): (h, l, c)}
        self.created = False
        self.fail = fail
        self.sql = []

    async def execute(self, sql, *a):
        self.sql.append(sql)
        if "CREATE TABLE IF NOT EXISTS stable_daily_bars" in sql:
            self.created = True
        return "OK"

    async def fetchrow(self, sql, tk, bound):
        self.sql.append(sql)
        if self.fail:
            raise self.fail
        if not self.created:
            raise RuntimeError('relation "stable_daily_bars" does not exist')
        assert "date <= $2" in sql, "the read must be bounded by the prior session"
        mine = sorted((d for (t, d) in self.rows if t == tk and d <= bound), reverse=True)
        if not mine:
            return None
        h, l, c = self.rows[(tk, mine[0])]
        return {"date": mine[0], "h": h, "l": l, "c": c}


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False
        return _Ctx()


ROWS = {
    ("SPY", date(2026, 12, 2)): (742.0, 731.0, 735.0),
    ("SPY", date(2026, 12, 3)): (740.24, 733.44, 738.1),
    ("SPY", date(2026, 12, 4)): (999.0, 1.0, 500.0),     # today's provisional row: never read mid-session
    ("RSP", date(2026, 12, 1)): (190.5, 188.2, 189.0),   # the feed dropped 12-02 and 12-03
    ("DIA", date(2026, 12, 3)): (None, 505.0, 508.0),    # a bar with no high
}


def read(tk, now, rows=ROWS, fail=None):
    conn = _Conn(rows, fail)
    out = asyncio.run(P.get_prior_day(tk, now=now, pool=_Pool(conn)))
    return out, conn


def test_the_prior_session_is_current_and_todays_own_row_is_never_read():
    out, conn = read("SPY", MID_SESSION)
    assert out["available"] is True and out["degraded"] is False
    assert (out["session"], out["prior_session"]) == ("2026-12-03", "2026-12-03")
    assert (out["high"], out["low"], out["close"]) == (740.24, 733.44, 738.1)
    assert out["anchor"] == "close" and out["as_of"] == "2026-12-03T21:00:00+00:00"
    assert isinstance(out["data_age_seconds"], (int, float))


def test_after_the_close_the_prior_session_is_today_and_an_unstored_today_is_degraded():
    rows = {k: v for k, v in ROWS.items() if k != ("SPY", date(2026, 12, 4))}
    out, _ = read("SPY", AFTER_CLOSE, rows)
    assert out["prior_session"] == "2026-12-04" and out["session"] == "2026-12-03"
    assert out["available"] is True and out["degraded"] is True
    assert "not stored yet" in out["basis"]


def test_after_the_close_a_stored_today_is_current():
    out, _ = read("SPY", AFTER_CLOSE)
    assert out["session"] == "2026-12-04" and out["degraded"] is False


def test_a_weekend_reads_friday():
    out, _ = read("SPY", SATURDAY)
    assert out["prior_session"] == "2026-12-04"


def test_an_older_newest_bar_is_served_DEGRADED_with_its_own_date():
    out, _ = read("RSP", MID_SESSION)
    assert out["available"] is True and out["degraded"] is True
    assert out["session"] == "2026-12-01" and out["prior_session"] == "2026-12-03"
    assert (out["high"], out["low"]) == (190.5, 188.2)


def test_no_bar_is_unavailable_not_zero():
    out, _ = read("SMH", MID_SESSION)
    assert out["available"] is False and out["degraded"] is True
    assert "high" not in out and "low" not in out


def test_a_missing_high_is_never_served_as_zero():
    out, _ = read("DIA", MID_SESSION)
    assert out["available"] is False and "high" not in out and "no high or low" in out["basis"]


def test_a_failed_read_is_unavailable_and_names_the_error():
    out, _ = read("SPY", MID_SESSION, fail=ConnectionError("down"))
    assert out["available"] is False and out["error"] == "ConnectionError"


def test_not_a_ticker_is_refused_without_a_read():
    out, conn = read("spy; drop", MID_SESSION)
    assert out["available"] is False and conn.sql == []


def test_the_read_creates_the_table_first_from_the_one_author():
    out, conn = read("SPY", MID_SESSION)
    from stable_engine.db import DAILY_BARS_DDL, SCHEMA_SQL
    assert conn.sql[0] == DAILY_BARS_DDL, "the DDL must run before the SELECT"
    assert DAILY_BARS_DDL in SCHEMA_SQL, "the writers' schema must carry the same DDL"


def test_the_read_imports_no_vendor():
    tree = ast.parse(open(os.path.join(BACKEND, "services", "read_only", "prior_day.py"), encoding="utf-8").read())
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module:
            mods.add(n.module)
        elif isinstance(n, ast.Import):
            mods |= {a.name for a in n.names}
    vendors = [m for m in mods if any(v in m for v in ("yfinance", "polygon", "uw_api", "integrations", "httpx", "requests", "curl_cffi"))]
    assert vendors == [], vendors


def test_the_route_requires_sign_in(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import utils.pivot_auth as auth
    monkeypatch.setattr(auth, "PIVOT_API_KEY", "test-key-r1587")
    from api import board_state

    async def fake_read(ticker, now=None, pool=None):
        return {"ticker": ticker, "available": False}
    monkeypatch.setattr(P, "get_prior_day", fake_read)
    app = FastAPI()
    app.include_router(board_state.router, prefix="/api")
    c = TestClient(app)
    assert c.get("/api/board/prior-day/SPY").status_code == 401
    r = c.get("/api/board/prior-day/SPY", headers={"X-API-Key": "test-key-r1587"})
    assert r.status_code == 200 and r.json() == {"ticker": "SPY", "available": False}


def test_the_levels_route_beside_it_stays_open():
    """The new route's sign-in must not leak onto /levels, which the phone reads signed out."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import board_state
    import services.read_only.market_profile as mp

    async def fake_mp(ticker):
        return None
    orig = mp.get_market_profile
    mp.get_market_profile = fake_mp
    try:
        app = FastAPI()
        app.include_router(board_state.router, prefix="/api")
        assert TestClient(app).get("/api/board/levels/SPY").status_code == 200
    finally:
        mp.get_market_profile = orig
