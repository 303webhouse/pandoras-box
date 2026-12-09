"""Build 18 (R-IV.1611(c)): "overnight" is a session.

Every case is a fixed instant; no test reads the wall clock.
"""
from __future__ import annotations

import ast
import inspect
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from stable_engine import sessions

ET = ZoneInfo("America/New_York")


def et(y, mo, d, h, mi=0, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=ET)


# ------------------------------------------------------------------ 1. the five values
@pytest.mark.parametrize("when,expected", [
    (et(2026, 12, 6, 20, 59), sessions.CLOSED),        # Sun 20:59
    (et(2026, 12, 6, 21, 0), sessions.OVERNIGHT),      # Sun 21:00, Monday trades
    (et(2026, 12, 7, 2, 0), sessions.OVERNIGHT),       # Mon 02:00
    (et(2026, 12, 7, 3, 59, 59), sessions.OVERNIGHT),  # Mon 03:59:59
    (et(2026, 12, 7, 4, 0), sessions.PRE_MARKET),      # Mon 04:00
    (et(2026, 12, 7, 9, 30), sessions.REGULAR),
    (et(2026, 12, 7, 16, 0), sessions.AFTER_HOURS),
    (et(2026, 12, 7, 19, 59), sessions.AFTER_HOURS),
    (et(2026, 12, 7, 20, 0), sessions.CLOSED),         # 20:00-21:00 is closed
    (et(2026, 12, 7, 20, 30), sessions.CLOSED),
    (et(2026, 12, 7, 21, 0), sessions.OVERNIGHT),      # Mon night, Tuesday trades
    (et(2026, 12, 11, 21, 0), sessions.CLOSED),        # Fri 21:00, Saturday does not trade
    (et(2026, 12, 12, 2, 0), sessions.CLOSED),         # Sat 02:00
    (et(2026, 12, 13, 12, 0), sessions.CLOSED),        # Sun noon
    (et(2026, 11, 25, 22, 0), sessions.CLOSED),        # the eve of Thanksgiving
    (et(2026, 11, 26, 2, 0), sessions.CLOSED),         # Thanksgiving 02:00
    (et(2026, 11, 26, 21, 0), sessions.OVERNIGHT),     # Thanksgiving night, Friday trades
    (et(2026, 11, 27, 12, 59), sessions.REGULAR),      # half day
    (et(2026, 11, 27, 13, 0), sessions.AFTER_HOURS),   # half day closes at 13:00
])
def test_the_five_values(when, expected):
    assert sessions.session_at(when) == expected
    assert expected in sessions.SESSIONS


def test_a_utc_row_is_read_as_utc():
    # 02:00Z Tuesday is 21:00 ET Monday: overnight, leading into Tuesday.
    assert sessions.session_at(datetime(2026, 12, 8, 2, 0)) == sessions.OVERNIGHT


@pytest.mark.parametrize("when,date_", [
    (et(2026, 12, 9, 22, 0), "2026-12-10"),    # Wed night carries Thursday's date
    (et(2026, 12, 6, 21, 30), "2026-12-07"),   # Sunday night carries Monday's
    (et(2026, 12, 10, 1, 0), "2026-12-10"),    # the morning half carries its own date
    (et(2026, 12, 10, 10, 0), "2026-12-10"),
    (et(2026, 12, 10, 20, 30), None),          # closed has no trading date
    (et(2026, 12, 12, 12, 0), None),
])
def test_an_overnight_session_belongs_to_the_date_it_leads_into(when, date_):
    got = sessions.trade_date_of(when)
    assert (got.isoformat() if got else None) == date_


def test_past_the_calendar_horizon_it_does_not_guess():
    assert sessions.session_at(et(2027, 12, 31, 22, 0)) is None
    assert sessions.session_at(None) is None


def test_the_envelope_calls_overnight_closed_for_regular_hours_feeds():
    f = sessions.envelope_session_fields(et(2026, 12, 9, 23, 0))
    # Build 20 added the close's date and the next open beside these two (R-IV.1611(e)2).
    assert {k: f[k] for k in ("market_session", "session")} == {"market_session": "overnight", "session": "closed"}


# ------------------------------------------- 2. the three old clocks read the one function
from jobs.stable_jobs import is_rth as stable_is_rth          # noqa: E402
from stable_engine.job_status import is_market_hours          # noqa: E402
from webhooks.hermes_session import in_rth as hermes_in_rth   # noqa: E402


def _old_minute_clock(dt):
    """What stable_jobs.is_rth and job_status.is_market_hours answered before build 18."""
    if dt.weekday() >= 5:
        return False
    mins = dt.hour * 60 + dt.minute
    return 9 * 60 + 30 <= mins <= 16 * 60


def _old_hermes_clock(dt):
    e = dt.astimezone(ET)
    if e.weekday() >= 5:
        return False
    from datetime import time
    return time(9, 30) <= e.time() <= time(16, 0)


def test_their_decisions_do_not_change_on_an_ordinary_week():
    """Every minute (and the 30th second of every minute) of Mon 12-07 to Sun 12-13, a week
    with no holiday and no half day: all three answer exactly as their own clocks did."""
    start = et(2026, 12, 7, 0, 0)
    diffs = []
    for m in range(7 * 24 * 60):
        for sec in (0, 30):
            dt = start + timedelta(minutes=m, seconds=sec)
            if stable_is_rth(dt) != _old_minute_clock(dt):
                diffs.append(("stable_jobs", dt))
            if is_market_hours(dt) != _old_minute_clock(dt):
                diffs.append(("job_status", dt))
            if hermes_in_rth(dt) != _old_hermes_clock(dt):
                diffs.append(("hermes", dt))
    assert not diffs, diffs[:5]


@pytest.mark.parametrize("fn", [stable_is_rth, is_market_hours, hermes_in_rth])
def test_they_now_know_the_holidays_and_the_half_days(fn):
    assert fn(et(2026, 11, 26, 12, 0)) is False     # Thanksgiving, a Thursday
    assert fn(et(2026, 12, 25, 12, 0)) is False     # Christmas, a Friday
    assert fn(et(2026, 11, 27, 12, 0)) is True      # half day, before 13:00
    assert fn(et(2026, 11, 27, 13, 30)) is False    # half day, after its close


def test_the_naive_readings_are_kept():
    # The two minute clocks were handed now_et(); a naive value is ET wall time to them.
    assert stable_is_rth(datetime(2026, 12, 9, 10, 0)) is True
    assert is_market_hours(datetime(2026, 12, 9, 16, 0, 30)) is True
    # Hermes refused a naive datetime and still does.
    assert hermes_in_rth(datetime(2026, 12, 9, 12, 0)) is False


def _code_only(fn):
    tree = ast.parse(inspect.getsource(fn).lstrip())
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.body and \
                isinstance(node.body[0], ast.Expr) and isinstance(getattr(node.body[0], "value", None), ast.Constant):
            node.body = node.body[1:] or [ast.Pass()]
    return ast.unparse(tree)


@pytest.mark.parametrize("fn", [stable_is_rth, is_market_hours, hermes_in_rth])
def test_none_of_them_keeps_its_own_weekday_clock(fn):
    code = _code_only(fn)
    assert "in_regular_minutes" in code
    assert "weekday" not in code and "16 * 60" not in code, code


# ------------------------------------------------------------------ 3. the drop/hold rule
def test_the_drop_and_hold_rule_is_unchanged_overnight():
    from signals import session_policy as sp

    fired = et(2026, 12, 9, 23, 0).astimezone(timezone.utc)
    action, release, reason = sp.decide("5m", fired, "t1")
    assert action == sp.DROP and "overnight" in reason
    action, release, reason = sp.decide("D", fired, "t2")
    assert action == sp.HOLD and release == et(2026, 12, 10, 9, 30).astimezone(timezone.utc)
    assert "overnight" in reason


# ------------------------------------------------------------------ 4. the quote tool
@pytest.mark.parametrize("when,state", [
    (et(2026, 12, 9, 23, 0), "overnight"),
    (et(2026, 12, 10, 2, 0), "overnight"),
    (et(2026, 12, 9, 20, 30), "closed"),
    (et(2026, 12, 11, 22, 0), "closed"),
    (et(2026, 12, 10, 5, 0), "pre_market"),
    (et(2026, 12, 10, 10, 0), "open"),
    (et(2026, 12, 10, 17, 0), "post_market"),
])
def test_market_state_speaks_the_five_values(when, state):
    from services.read_only.quote import calendar_market_state

    got = calendar_market_state(when.astimezone(timezone.utc))
    assert got["market_state"] == state
    if state == "overnight":
        assert got["next_open"] == et(2026, 12, 10, 9, 30).isoformat()


def test_a_night_trade_is_overnight_not_post_or_pre():
    from services.read_only.quote import _session_of

    assert _session_of(et(2026, 12, 9, 22, 0)) == "overnight"
    assert _session_of(et(2026, 12, 10, 2, 0)) == "overnight"
    assert _session_of(et(2026, 12, 9, 19, 0)) == "post"
    assert _session_of(et(2026, 12, 10, 7, 0)) == "pre"


def test_the_vendors_overnight_is_mapped_not_passed_through():
    from services.read_only.quote import _normalize_market_state

    assert _normalize_market_state("overnight") == "overnight"
    assert _normalize_market_state("OVERNIGHT") == "overnight"


def _payload(**kw):
    base = {"ticker": "SPY", "status": "live", "last_price": 100.0,
            "last_price_session": "overnight", "last_trade_at": "2026-12-10T07:14:00Z",
            "regular_close": 101.0, "regular_close_date": "2026-12-09",
            "previous_regular_close": 100.5, "previous_regular_close_date": "2026-12-08",
            "day_change_pct": 0.5, "market_state": "overnight",
            "next_open": "2026-12-10T09:30:00-05:00"}
    base.update(kw)
    return base


def test_the_overnight_summary_names_its_close_and_the_options():
    from hub_mcp.tools.quote import _summary

    s = _summary(_payload())
    assert s.startswith("SPY 100.00 overnight session (Thu 12-10 02:14 ET)"), s
    assert "Overnight session, measured from the Wed 12-09 regular close" in s
    assert "options closed until 09:30 ET" in s and "opens Thu 12-10 09:30 ET" in s


@pytest.mark.parametrize("trade", ["pre", "regular", "post", "overnight", "closed"])
@pytest.mark.parametrize("state", ["pre_market", "open", "post_market", "overnight", "closed"])
def test_no_line_says_a_session_and_market_closed(trade, state):
    from hub_mcp.tools.quote import _summary

    s = _summary(_payload(last_price_session=trade, market_state=state,
                          next_open=None if state == "open" else "2026-12-10T09:30:00-05:00"))
    assert "Market closed" not in s, s


def test_the_tool_description_lists_the_five_values():
    from hub_mcp.tools.quote import DESCRIPTION

    assert "pre_market / open / post_market / overnight / closed" in DESCRIPTION
    assert "post / overnight)" in DESCRIPTION and "OPTIONS DO NOT TRADE until 09:30 ET" in DESCRIPTION
