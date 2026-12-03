"""R-IV.1577(d) -- build 6: three false alarms on what the hub says about itself.

1. Regime freshness: the run stores one session back, so from the close until that night's
   `regime_v1` finishes the newest bar is two sessions behind. Allowed then; nowhere else.
2. signals_freshness: tradingview and server_scanner are judged on market-open age, so the
   09:30 ET open is not an 18-hour flatline. The 4-hour limit does not change.
3. slots_missed: 30 seconds after a slot comes due before it is listed missed.

Each has a test that the REAL fault still reports: a missed regime night, a silent feed, a
missed slot.
"""
import datetime as _dt
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest

ET = ZoneInfo("America/New_York")
UTC = timezone.utc


def _et(y, mo, d, h, mi, s=0):
    return _dt.datetime(y, mo, d, h, mi, s, tzinfo=ET)


# ── 1 · regime freshness ─────────────────────────────────────────────────────────────────

class _Conn:
    def __init__(self, newest, done):
        self.newest, self.done, self.asked = newest, done, []

    async def fetchrow(self, *a):
        return {"newest": self.newest}

    async def fetchval(self, sql, *args):
        self.asked.append(args)
        if self.done is None:
            raise RuntimeError("job_runs unreadable")
        return 1 if self.done else None


def _regime(monkeypatch, now_et, settled, lag):
    from jobs import regime_job as rj
    monkeypatch.setattr(rj, "_now_market", lambda: now_et)
    monkeypatch.setattr("stable_engine.market_calendar.last_settled_session", lambda: settled)
    monkeypatch.setattr("stable_engine.market_calendar.trading_days_between", lambda a, b: lag)
    return rj


@pytest.mark.asyncio
async def test_the_evening_two_session_lag_is_not_stale_before_the_run(monkeypatch):
    """12-02 at 17:06 ET: newest bar 11-30, settled 12-02, tonight's run not done. Expected."""
    rj = _regime(monkeypatch, _et(2026, 12, 2, 17, 6), _dt.date(2026, 12, 2), 2)
    conn = _Conn(_dt.date(2026, 11, 30), done=False)
    out = await rj.bar_freshness(conn)
    assert out["stale"] is False and out["headline"] is None
    assert out["threshold_sessions"] == 2
    assert "inside the 2-session allowance" in out["reason"]
    from jobs.job_runs import JOB_REGIME
    assert conn.asked and conn.asked[0][0] == JOB_REGIME and conn.asked[0][1] == _dt.date(2026, 12, 2)


@pytest.mark.asyncio
async def test_a_missed_regime_night_is_stale_the_next_morning(monkeypatch):
    """THE REAL FAULT STILL REPORTS. 12-03 at 09:00 ET: the 12-02 night's run never stored 12-01,
    so the newest bar is still 11-30, two behind the settled 12-02. Not the evening: stale."""
    rj = _regime(monkeypatch, _et(2026, 12, 3, 9, 0), _dt.date(2026, 12, 2), 2)
    conn = _Conn(_dt.date(2026, 11, 30), done=False)
    out = await rj.bar_freshness(conn)
    assert out["stale"] is True and out["threshold_sessions"] == 1
    assert out["headline"] == "DATA STALE · last settled 2026-11-30"
    assert conn.asked == [], "outside the evening the job ledger is not even consulted"


@pytest.mark.asyncio
async def test_a_completed_run_that_left_the_bar_two_behind_is_stale_that_evening(monkeypatch):
    """The run finished and the bar still did not arrive: the allowance is gone."""
    rj = _regime(monkeypatch, _et(2026, 12, 2, 22, 0), _dt.date(2026, 12, 2), 2)
    out = await rj.bar_freshness(_Conn(_dt.date(2026, 11, 30), done=True))
    assert out["stale"] is True and out["threshold_sessions"] == 1


@pytest.mark.asyncio
async def test_three_behind_is_stale_even_on_the_evening(monkeypatch):
    rj = _regime(monkeypatch, _et(2026, 12, 2, 17, 6), _dt.date(2026, 12, 2), 3)
    out = await rj.bar_freshness(_Conn(_dt.date(2026, 11, 27), done=False))
    assert out["stale"] is True and out["threshold_sessions"] == 2


@pytest.mark.asyncio
async def test_an_unreadable_ledger_on_the_evening_allows_two_and_only_until_midnight(monkeypatch):
    rj = _regime(monkeypatch, _et(2026, 12, 2, 23, 59), _dt.date(2026, 12, 2), 2)
    out = await rj.bar_freshness(_Conn(_dt.date(2026, 11, 30), done=None))
    assert out["stale"] is False and out["threshold_sessions"] == 2
    rj = _regime(monkeypatch, _et(2026, 12, 3, 0, 1), _dt.date(2026, 12, 2), 2)
    out = await rj.bar_freshness(_Conn(_dt.date(2026, 11, 30), done=None))
    assert out["stale"] is True


def test_the_comment_describes_the_one_session_back_design():
    import inspect
    from jobs import regime_job as rj
    src = inspect.getsource(rj)
    i = src.index("DATA_STALE_LAG = 1")
    above = src[max(0, i - 1500):i]
    assert "ONE SESSION BACK" in above and "R-IV.1423(h)2" in above
    assert "ALWAYS one session old" not in above, "the old design's reasoning is gone"
    assert rj.DATA_STALE_LAG == 1 and rj.DATA_STALE_LAG_EVENING == 2


# ── 2 · signals age in market-open time ──────────────────────────────────────────────────

def test_market_open_seconds_skips_nights_weekends_holidays_and_half_days():
    from stable_engine.market_calendar import market_open_seconds as m
    # 12-02 15:59 ET -> 12-03 10:05:13 ET: one minute, then 35m13s.
    assert m(_et(2026, 12, 2, 15, 59), _et(2026, 12, 3, 10, 5, 13)) == 60 + 35 * 60 + 13
    # Fri 15:00 -> Mon 10:00: one hour Friday, 30 minutes Monday.
    assert m(_et(2026, 12, 4, 15, 0), _et(2026, 12, 7, 10, 0)) == 90 * 60
    # Wed 11-25 15:00 -> Fri 11-27 14:00: Wed one hour, Thanksgiving none, the half day 3.5h.
    assert m(_et(2026, 11, 25, 15, 0), _et(2026, 11, 27, 14, 0)) == 4.5 * 3600
    assert m(_et(2026, 12, 3, 10, 0), _et(2026, 12, 3, 9, 0)) == 0.0


def _sf(monkeypatch):
    from stable_engine import signals_freshness as sf
    monkeypatch.setattr(sf, "is_market_hours", lambda *a: True)
    return sf


def test_the_open_is_not_a_flatline(monkeypatch):
    """12-03 10:05 ET: tradingview last persisted 15:59 ET the day before. 18 wall-clock hours,
    36 market minutes: ok."""
    sf = _sf(monkeypatch)
    now = _et(2026, 12, 3, 10, 5, 13).astimezone(UTC)
    age = (now - _et(2026, 12, 2, 15, 59).astimezone(UTC)).total_seconds()
    assert age > 18 * 3600
    assert sf._class_status("tradingview", age, 0, now=now) == "ok"
    assert sf._class_status("server_scanner", age, 0, now=now) == "ok"


def test_a_feed_silent_for_four_market_hours_still_flatlines(monkeypatch):
    """THE REAL FAULT STILL REPORTS: 4h31m of session with nothing, inside one day..."""
    sf = _sf(monkeypatch)
    now = _et(2026, 12, 3, 14, 31).astimezone(UTC)
    age = (now - _et(2026, 12, 3, 10, 0).astimezone(UTC)).total_seconds()
    assert sf._class_status("tradingview", age, 0, now=now) == "flatline"
    # ...and across a night: 2h yesterday + 3h today = 5h of session.
    now = _et(2026, 12, 3, 12, 30).astimezone(UTC)
    age = (now - _et(2026, 12, 2, 14, 0).astimezone(UTC)).total_seconds()
    assert sf._class_status("tradingview", age, 0, now=now) == "flatline"


def test_the_four_hour_limit_did_not_change_and_wall_clock_bounds_stay_wall_clock():
    from stable_engine import signals_freshness as sf
    assert sf.SLO_SECONDS["tradingview"] == 4 * 3600 and sf.SLO_SECONDS["server_scanner"] == 4 * 3600
    assert sf.MARKET_TIME_AGE_CLASSES == {"tradingview", "server_scanner"}
    assert sf.MARKET_TIME_AGE_CLASSES <= sf.RTH_ONLY_CLASSES
    # footprint's 96h and STRIKE_IB_BREAK's 5 days were measured on the wall clock.
    assert sf.market_age_seconds("footprint", 100 * 3600) == 100 * 3600
    assert sf.market_age_seconds("STRIKE_IB_BREAK", 1234.0) == 1234.0
    assert sf.market_age_seconds("tradingview", None) is None


# ── 3 · the 30-second grace on missed slots ──────────────────────────────────────────────

@pytest.mark.parametrize("mod", ["jobs.option_quote_capture", "jobs.option_quote_grid"])
def test_a_slot_read_on_the_minute_is_pending_not_missed(mod):
    import importlib
    m = importlib.import_module(mod)
    assert m.MISSED_GRACE_S == 30
    expected = ["10:00", "10:05"]
    missed, pending = m._split_missed(expected, {"10:00"}, _et(2026, 12, 3, 10, 5, 1))
    assert missed == [] and pending == ["10:05"]


@pytest.mark.parametrize("mod", ["jobs.option_quote_capture", "jobs.option_quote_grid"])
def test_a_slot_still_absent_after_thirty_seconds_is_missed(mod):
    """THE REAL FAULT STILL REPORTS."""
    import importlib
    m = importlib.import_module(mod)
    expected = ["09:45", "09:50", "09:55", "10:00", "10:05"]
    missed, pending = m._split_missed(expected, {"09:45", "10:00"}, _et(2026, 12, 3, 10, 5, 30))
    assert missed == ["09:50", "09:55", "10:05"] and pending == []


@pytest.mark.parametrize("mod", ["jobs.option_quote_capture", "jobs.option_quote_grid"])
def test_capture_status_uses_the_grace_and_shows_the_pending_slot(mod):
    import importlib
    import inspect
    m = importlib.import_module(mod)
    src = inspect.getsource(m.capture_status)
    assert "_split_missed(expected, captured, now_et)" in src
    assert '"slots_missed": missed,' in src and '"slots_pending": pending,' in src
