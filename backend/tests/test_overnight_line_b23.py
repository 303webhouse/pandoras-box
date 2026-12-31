"""Build 23 (R-IV.1613(c)): the overnight line. Display only (#42). Made-up prices only."""
from __future__ import annotations

import asyncio
import inspect
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import overnight_line as ol

ET = ZoneInfo("America/New_York")


def et(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET).astimezone(timezone.utc)


# ------------------------------------------------------------------ when it reads
@pytest.mark.parametrize("when,reads", [
    (et(2026, 12, 10, 2, 14), True),     # overnight
    (et(2026, 12, 10, 5, 0), True),      # pre-market
    (et(2026, 12, 10, 10, 0), False),    # regular
    (et(2026, 12, 10, 17, 0), True),     # after hours
    (et(2026, 12, 10, 20, 30), False),   # closed 20:00-21:00
    (et(2026, 12, 12, 12, 0), False),    # Saturday
    (et(2026, 12, 13, 21, 30), True),    # Sunday night leads Monday
])
def test_it_reads_only_in_the_three_sessions_the_line_is_drawn_in(when, reads):
    assert ol.should_read(when) is reads


def test_the_calls_per_night_are_594_and_the_quota_covers_them():
    """Every 5-minute slot of a weekday's 24 hours where should_read is true, x 3 names."""
    start = et(2026, 12, 9, 9, 30)
    slots = sum(ol.should_read(start + timedelta(minutes=5 * i)) for i in range(24 * 12))
    assert slots * len(ol.NAMES) == 594
    from integrations import uw_governor as g
    assert g.QUOTAS[ol.CALLER] == (720, g.TIER_STANDARD)
    assert g.OFF_HOURS_FACTOR_BY_CALLER[ol.CALLER] == 1.0
    assert g.effective_quota(ol.CALLER, datetime(2026, 12, 10, 2, 14, tzinfo=ET))[0] >= 594
    assert g.QUOTA_SAFETY_BUFFER >= 1000


@pytest.mark.parametrize("when,words", [
    (et(2026, 12, 9, 20, 30), "overnight opens Wed 12/9 9:00 PM ET"),
    (et(2026, 12, 11, 21, 0), "overnight opens Sun 12/13 9:00 PM ET"),    # Friday night: closed
    (et(2026, 12, 12, 9, 0), "overnight opens Sun 12/13 9:00 PM ET"),
    (et(2026, 11, 25, 22, 0), "overnight opens Thu 11/26 9:00 PM ET"),    # Thanksgiving eve
])
def test_closed_names_the_next_sessions_start(when, words):
    nxt = ol.next_session_start(when)
    assert nxt["words"] == words


# ------------------------------------------------------------------ one read
NOW = et(2026, 12, 10, 2, 14)


def test_a_reading_becomes_a_row_with_build_18s_session():
    resp = {"data": {"close": "99.60", "tape_time": "2026-12-10T07:13:30Z", "market_time": "overnight",
                     "total_volume": 12345}}
    r = ol.build_row("SPY", resp, NOW, 100.0, "2026-12-09")
    assert (r["session"], r["trade_date"], r["last"], r["pct"], r["volume"], r["reason"]) == (
        "overnight", date(2026, 12, 10), 99.6, -0.4, 12345, None)
    assert r["vendor_session"] == "overnight" and r["base_date"] == date(2026, 12, 9)


@pytest.mark.parametrize("resp,why", [
    (None, "the vendor sent no reading"),
    ({"data": {"close": None}}, "the vendor's reading carried no price"),
])
def test_a_failed_read_is_a_row_that_says_why(resp, why):
    r = ol.build_row("QQQ", resp, NOW, 100.0, "2026-12-09")
    assert r["last"] is None and r["reason"].startswith(why)


def test_no_close_is_said_not_guessed():
    r = ol.build_row("IWM", {"data": {"close": 50}}, NOW, None, None)
    assert r["pct"] is None and r["reason"] == "no regular close to measure from"


def test_read_all_makes_one_tagged_call_per_name(monkeypatch):
    calls = []

    async def req(path, caller):
        calls.append((path, caller))
        return {"data": {"close": 101, "tape_time": "2026-12-10T07:10:00Z"}}

    async def close(tkr, now):
        return 100.0, "2026-12-09"

    monkeypatch.setattr(ol, "regular_close", close)
    monkeypatch.setitem(ol._night_only, "at", NOW - timedelta(minutes=5))       # the four of R-IV.1690 are not due
    rows = asyncio.run(ol.read_all(NOW, request=req))
    assert calls == [(f"/api/stock/{t}/stock-state", "overnight_line") for t in ("SPY", "QQQ", "IWM")]
    assert [r["pct"] for r in rows] == [1.0, 1.0, 1.0]


# ------------------------------------------------------------------ the line
def _row(**k):
    r = {"symbol": "SPY", "read_at": NOW, "last": 100.0, "pct": -0.4, "base": 100.4,
         "base_date": date(2026, 12, 9), "last_trade_at": NOW, "reason": None}
    r.update(k)
    return r


def test_the_line_reads_as_the_ruling_wrote_it():
    l = ol.line_for(_row(), "SPY", "overnight", NOW)
    assert l["text"] == "Overnight · SPY 100.00 · −0.4% vs Wed close · 2:14 AM ET"
    assert l["state"] == "ok"


def test_a_price_older_than_15_minutes_is_stale_with_its_age():
    l = ol.line_for(_row(last_trade_at=NOW - timedelta(minutes=22)), "SPY", "overnight", NOW)
    assert l["state"] == "stale" and l["text"].endswith("1:52 AM ET · 22 min old")
    l = ol.line_for(_row(last_trade_at=NOW - timedelta(minutes=15)), "SPY", "overnight", NOW)
    assert l["state"] == "ok"


def test_a_failed_or_missing_read_says_no_reading():
    assert ol.line_for(None, "QQQ", "pre_market", NOW)["text"] == "Pre-market · QQQ NO READING"
    l = ol.line_for(_row(last=None, reason="the vendor sent no reading"), "SPY", "overnight", NOW)
    assert l["state"] == "no_reading" and l["reason"] == "the vendor sent no reading"
    old = ol.line_for(_row(read_at=NOW - timedelta(minutes=30)), "SPY", "overnight", NOW)
    assert old["state"] == "no_reading" and "none since" in old["reason"]


def test_the_payload_per_session():
    assert ol.payload(et(2026, 12, 10, 10, 0), rows=[])["drawn"] is False
    c = ol.payload(et(2026, 12, 12, 12, 0), rows=[])
    assert c["closed_text"] == "Closed · overnight opens Sun 12/13 9:00 PM ET" and c["lines"] == []
    p = ol.payload(NOW, rows=[_row()])
    assert [x["symbol"] for x in p["lines"]] == ["SPY", "QQQ", "IWM"]
    assert [x["state"] for x in p["lines"]] == ["ok", "no_reading", "no_reading"]
    assert p["display_only"] is True


# ------------------------------------------------------------------ storage and the label fix
def test_storage_appends_and_never_rewrites():
    src = inspect.getsource(ol.store)
    assert "INSERT INTO stable_ext_quote_reads" in src
    assert "UPDATE" not in src and "DELETE" not in src and "ON CONFLICT" not in src
    from stable_engine import db
    assert "CREATE TABLE IF NOT EXISTS stable_ext_quote_reads" in db.SCHEMA_SQL
    assert "session        TEXT NOT NULL" in db.SCHEMA_SQL


@pytest.mark.parametrize("bar_et,want", [
    ((2026, 12, 10, 2, 10), "overnight"),     # was "pre_market"
    ((2026, 12, 9, 21, 5), "overnight"),
    ((2026, 12, 10, 5, 0), "pre_market"),
    ((2026, 12, 9, 17, 0), "after_hours"),
    ((2026, 12, 9, 11, 0), None),
])
def test_the_strip_labels_overnight_bars_overnight(bar_et, want):
    from stable_engine.ext_hours import _ext_session
    ts = pd.Timestamp(datetime(*bar_et, tzinfo=ET))
    assert _ext_session(ts, date(2026, 12, 9)) == want


def test_nothing_downstream_reads_the_line():
    """#42: the rows are read by the API route and, since R-IV.1690, by the funds' rows; both only show."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1]
    users = [p for p in root.rglob("*.py") if "tests" not in p.parts
             and "overnight_line" in p.read_text(encoding="utf-8", errors="ignore")]
    assert sorted(p.relative_to(root).as_posix() for p in users) == [
        "api/stable.py", "integrations/uw_governor.py", "jobs/stable_jobs.py", "main.py", "stable_engine/db.py",
        # Build 30 (R-IV.1635(d)4): the phone's Home read calls the ROUTE handler
        # (api.stable.get_overnight_line) for display; it reads no row itself. R-IV.1690: ext_hours puts
        # the night's reads into the funds' rows, which are display only too.
        "stable_engine/ext_hours.py", "stable_engine/overnight_line.py", "stable_engine/phone_home.py"]
