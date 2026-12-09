"""Build 19 (R-IV.1611(d)): the Book tells the truth at night. Display only (#42).

Fixed instants only; made-up figures only.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

ET = ZoneInfo("America/New_York")


def et(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET)


# ------------------------------------------------------------------ 1. the Book's session
@pytest.mark.parametrize("when,session,finished,label", [
    (et(2026, 12, 10, 2, 14), "2026-12-09", True, "Wed 12/9 close"),    # overnight
    (et(2026, 12, 9, 20, 0), "2026-12-09", True, "Wed 12/9 close"),     # after the last mark
    (et(2026, 12, 10, 9, 1), "2026-12-09", True, "Wed 12/9 close"),     # before the first mark
    (et(2026, 12, 10, 9, 2), "2026-12-10", False, "Thu 12/10"),         # the first mark run
    (et(2026, 12, 10, 16, 47), "2026-12-10", False, "Thu 12/10"),       # the last mark run
    (et(2026, 12, 12, 12, 0), "2026-12-11", True, "Fri 12/11 close"),   # Saturday
    (et(2026, 12, 14, 3, 0), "2026-12-11", True, "Fri 12/11 close"),    # Monday 03:00
    (et(2026, 11, 26, 12, 0), "2026-11-25", True, "Wed 11/25 close"),   # Thanksgiving
])
def test_the_day_is_the_et_session(when, session, finished, label):
    from api.portfolio import book_session, session_label

    d, f = book_session(when)
    assert (d.isoformat(), f) == (session, finished)
    assert session_label(d, f) == label


class _Pool:
    def __init__(self):
        self.snapshot_dates = []

    async def fetch(self, sql, *args):
        if "FROM cash_flows" in sql:
            return []
        if "FROM balance_snapshots" in sql:
            self.snapshot_dates.append(args[0])
            # A made-up 1,000.00 for every comparison date.
            return [{"account_name": "ACCT_A", "balance": 1000.0}]
        raise AssertionError(sql)


def test_overnight_the_day_is_the_finished_session_with_its_label(monkeypatch):
    import api.portfolio as pf
    import services.read_only.balances as bal

    pool = _Pool()

    async def _client():
        return pool

    async def _balances():
        return [{"account_name": "ACCT_A", "balance": 1012.5, "balance_partial": False}]

    monkeypatch.setattr(pf, "get_postgres_client", _client)
    monkeypatch.setattr(bal, "get_account_balances", _balances)
    monkeypatch.setattr(pf, "book_session", lambda now=None: (date(2026, 12, 9), True))
    out = asyncio.run(pf.get_portfolio_pnl())
    d = out["daily"]
    # Wednesday's figure against Tuesday's close, never Wednesday against itself.
    assert pool.snapshot_dates[0] == date(2026, 12, 8)
    assert d["compare_date"] == "2026-12-08"
    assert (d["dollar"], d["session_date"], d["session_finished"], d["session_label"]) == (
        12.5, "2026-12-09", True, "Wed 12/9 close")


# ------------------------------------------------------------------ 2/4. the marks
def test_the_last_regular_close_is_a_half_day_aware_instant():
    from api.unified_positions import last_regular_close_at

    assert last_regular_close_at(et(2026, 12, 10, 2, 14)) == et(2026, 12, 9, 16, 0).astimezone(timezone.utc)
    assert last_regular_close_at(et(2026, 11, 27, 20, 0)) == et(2026, 11, 27, 13, 0).astimezone(timezone.utc)


@pytest.mark.parametrize("at,session,run,before", [
    ("2026-12-09T21:47:00Z", "after_hours", "post-close", False),   # 16:47 ET
    ("2026-12-09T21:02:00Z", "after_hours", "post-close", False),   # 16:02 ET
    ("2026-12-09T19:02:00Z", "regular", None, True),                # 14:02 ET, before the close
    ("2026-12-09T14:17:00Z", "pre_market", "pre-open", True),       # 09:17 ET
])
def test_each_mark_says_its_session_and_run(at, session, run, before):
    from api.unified_positions import mark_session_fields

    close = et(2026, 12, 9, 16, 0).astimezone(timezone.utc)
    f = mark_session_fields(at, close)
    assert f == {"mark_session": session, "mark_session_date": "2026-12-09", "mark_run": run,
                 "mark_before_last_close": before}


def test_a_mark_with_no_time_says_nothing():
    from api.unified_positions import mark_session_fields

    assert set(mark_session_fields(None, None).values()) == {None}
    assert set(mark_session_fields("not a time", None).values()) == {None}


# ------------------------------------------------------------------ 3. the greeks' as-of
def test_greeks_at_night_are_as_of_the_close_not_the_request():
    from api.unified_positions import greeks_chain_as_of

    as_of, basis = greeks_chain_as_of(et(2026, 12, 9, 23, 0).astimezone(timezone.utc))
    assert as_of == et(2026, 12, 9, 16, 0).astimezone(timezone.utc).isoformat()
    assert "regular close" in basis
    as_of, basis = greeks_chain_as_of(et(2026, 12, 12, 12, 0).astimezone(timezone.utc))   # Saturday
    assert as_of == et(2026, 12, 11, 16, 0).astimezone(timezone.utc).isoformat()


def test_greeks_in_the_session_are_as_of_their_computation():
    from api.unified_positions import greeks_chain_as_of

    at = et(2026, 12, 10, 10, 0).astimezone(timezone.utc)
    as_of, basis = greeks_chain_as_of(at)
    assert as_of == at.isoformat() and "regular session" in basis


def test_the_positions_route_attaches_the_mark_fields_and_writes_nothing():
    import inspect
    from api import unified_positions as up

    src = inspect.getsource(up._compute_positions)
    assert "mark_session_fields(" in src and "last_close_at" in src
    body = inspect.getsource(up.mark_session_fields) + inspect.getsource(up.last_regular_close_at)
    assert "UPDATE" not in body and "INSERT" not in body and "execute(" not in body


def test_the_served_greeks_as_of_is_the_chains():
    import inspect
    from api import unified_positions as up

    src = inspect.getsource(up._portfolio_greeks_inner)
    assert "_as_of, _basis = greeks_chain_as_of(" in src
    assert 'result["as_of"] = _as_of or result["computed_at"]' in src
    assert 'result["as_of_basis"] = _basis' in src
