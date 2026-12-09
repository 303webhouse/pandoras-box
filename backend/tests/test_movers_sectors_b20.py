"""Build 20 (R-IV.1611(e)): the Movers false alarm, the sectors' "today", and whose change the
08:00 pull holds. Fixed instants, made-up rows only."""
from __future__ import annotations

import asyncio
import inspect
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

ET = ZoneInfo("America/New_York")


def et(mo, d, h, mi=0):
    return datetime(2026, mo, d, h, mi, tzinfo=ET).astimezone(timezone.utc)


# ------------------------------------------------------------------ the dates the pages are served
@pytest.mark.parametrize("when,close,reopen", [
    (et(12, 10, 2, 14), "2026-12-09", "2026-12-10T09:30:00-05:00"),   # overnight
    (et(12, 10, 8, 0), "2026-12-09", "2026-12-10T09:30:00-05:00"),    # pre-market
    (et(12, 9, 17, 0), "2026-12-09", "2026-12-10T09:30:00-05:00"),    # after hours
    (et(12, 12, 12, 0), "2026-12-11", "2026-12-14T09:30:00-05:00"),   # Saturday
    (et(11, 26, 12, 0), "2026-11-25", "2026-11-27T09:30:00-05:00"),   # Thanksgiving
])
def test_outside_the_session_the_envelope_names_the_close_and_the_next_open(when, close, reopen):
    from stable_engine.sessions import envelope_session_fields
    f = envelope_session_fields(when)
    assert (f["last_close_date"], f["next_regular_open"]) == (close, reopen)


def test_in_the_session_the_envelope_is_unchanged():
    from stable_engine.sessions import envelope_session_fields
    assert envelope_session_fields(et(12, 10, 10, 0)) == {"market_session": "regular", "session": "open"}


# ------------------------------------------------------------------ (e)1 movers: closed before degraded
class _Conn:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, sql, *a):
        assert "FROM stable_movers" in sql
        return self.rows


class _Pool:
    def __init__(self, rows):
        self.c = _Conn(rows)

    def acquire(self):
        pool = self

        class Ctx:
            async def __aenter__(self):
                return pool.c

            async def __aexit__(self, *a):
                return False
        return Ctx()


def _movers(monkeypatch, at, rows):
    import services.read_only.stable as st
    import stable_engine.sessions as ss

    async def client():
        return _Pool(rows)
    monkeypatch.setattr(st, "get_postgres_client", client)
    monkeypatch.setattr(ss, "session_at", lambda instant: ss.__dict__["_real_session_at"](at))
    return asyncio.run(st.get_movers())


@pytest.fixture(autouse=True)
def _keep_real(monkeypatch):
    import stable_engine.sessions as ss
    monkeypatch.setitem(ss.__dict__, "_real_session_at", ss.session_at)


def _row(side, rank, age_h, quote_at=None):
    return {"side": side, "rank": rank, "ticker": "TKR%d" % rank, "pct": 5.0, "price": 10.0, "theme": None,
            "as_of": datetime.now(timezone.utc) - timedelta(hours=age_h), "quote_at": quote_at}


def test_an_old_list_after_the_close_is_not_degraded(monkeypatch):
    out = _movers(monkeypatch, et(12, 9, 21, 0), [_row("gainer", 1, 5), _row("loser", 1, 5)])
    assert out["degraded"] is False


def test_an_old_list_in_the_session_is_still_degraded(monkeypatch):
    out = _movers(monkeypatch, et(12, 10, 11, 0), [_row("gainer", 1, 1)])
    assert out["degraded"] is True


def test_an_empty_list_is_degraded_at_any_hour(monkeypatch):
    assert _movers(monkeypatch, et(12, 9, 21, 0), [])["degraded"] is True


# ------------------------------------------------------------------ (e)3 whose change the 08:00 pull holds
def test_the_8am_pull_is_dated_as_the_previous_sessions_change():
    from services.read_only.stable import _movers_change_words
    rows = [{"quote_at": et(12, 9, 16, 0)}, {"quote_at": et(12, 9, 15, 59)}]
    w = _movers_change_words(rows, "pre_market", now=et(12, 10, 8, 2))
    assert w == {"change_date": "2026-12-09", "change_words": "on Wed 12/9"}


def test_in_the_session_todays_quotes_are_today():
    from services.read_only.stable import _movers_change_words
    w = _movers_change_words([{"quote_at": et(12, 10, 10, 55)}], "regular", now=et(12, 10, 11, 0))
    assert w["change_words"] == "today"


def test_rows_from_before_build_20_say_nothing():
    from services.read_only.stable import _movers_change_words
    assert _movers_change_words([{"quote_at": None}], "pre_market") == {"change_date": None, "change_words": None}


def test_the_screener_keeps_the_vendors_quote_time():
    from stable_engine.movers import _clean
    q = {"symbol": "abc", "regularMarketPrice": 12.0, "regularMarketChangePercent": 7.5,
         "averageDailyVolume3Month": 2_000_000, "regularMarketTime": int(et(12, 9, 16, 0).timestamp())}
    assert _clean([q], 2.0, 500_000)[0]["quote_at"] == et(12, 9, 16, 0)
    q.pop("regularMarketTime")
    assert _clean([q], 2.0, 500_000)[0]["quote_at"] is None


def test_the_column_is_added_and_stored():
    from stable_engine import db, movers
    assert "ALTER TABLE stable_movers ADD COLUMN IF NOT EXISTS quote_at TIMESTAMPTZ" in db.SCHEMA_SQL
    assert "as_of, quote_at) VALUES" in inspect.getsource(movers.store_movers)
