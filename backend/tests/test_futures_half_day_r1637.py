"""R-IV.1637(a): the half-day futures blank. Thu 2026-12-24 closes at 13:00 ET and index futures
stop early, so there is no 4 PM bar. The base is the bar ending at the session's REAL close
(market_calendar.session_close), base_session turns over at that close, and the words say
"1 PM ET". Fixed clocks, made-up bars only.
"""

import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stable_engine import ext_hours as eh  # noqa: E402

ET = ZoneInfo("America/New_York")
WED, THU = date(2026, 12, 23), date(2026, 12, 24)


def _et(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET)


def _frame(series: dict) -> pd.DataFrame:
    cols = {}
    for sym, pts in series.items():
        idx = pd.DatetimeIndex([pd.Timestamp(t).tz_convert("UTC") for t in pts])
        cols[(sym, "Close")] = pd.Series(list(pts.values()), index=idx)
    df = pd.DataFrame(cols)
    df.columns = pd.MultiIndex.from_tuples(df.columns)
    return df


def _es_week(include_1255=True):
    """ES across Wed 12-23 .. Mon 12-28: Wed's 4 PM bar 6000, Thu's 1 PM bar 6100 (12:50 bar 6090),
    a weekend gap, Sunday night and Monday morning."""
    es = {
        _et(2026, 12, 23, 15, 50): 5990.0, _et(2026, 12, 23, 15, 55): 6000.0,
        _et(2026, 12, 24, 12, 0): 6050.0, _et(2026, 12, 24, 12, 25): 6040.0,
        _et(2026, 12, 24, 12, 40): 6080.0, _et(2026, 12, 24, 12, 50): 6090.0,
        _et(2026, 12, 24, 13, 10): 6110.0,                 # futures trade a little past 13:00
        _et(2026, 12, 27, 18, 30): 6161.0,                 # Sunday night
        _et(2026, 12, 28, 7, 50): 6222.0,                  # Monday morning
    }
    if include_1255:
        es[_et(2026, 12, 24, 12, 55)] = 6100.0             # the bar ENDING 13:00
    return es


def _es_until(now, include_1255=True):
    """Only the bars Yahoo would have delivered by `now` (~10 minutes late)."""
    return _frame({"ES=F": {t: v for t, v in _es_week(include_1255).items()
                            if t <= now - timedelta(minutes=10)}})


def _es(out):
    return next(r for r in out["rows"] if r["symbol"] == "ES=F")


def test_half_day_close_words_and_bar():
    assert eh.close_time(THU).hour == 13 and eh.close_time(WED).hour == 16
    assert eh.base_bar_time(THU).strftime("%H:%M") == "12:55"
    assert eh.base_bar_time(WED).strftime("%H:%M") == "15:55"
    assert eh.close_words(THU) == "1 PM ET" and eh.close_words(WED) == "4 PM ET"
    assert eh.base_label(THU) == "since 1 PM ET Thu" and eh.base_label(WED) == "since 4 PM ET Wed"


@pytest.mark.parametrize("now,session,base,last,label", [
    # Thu 12:30: still in Thursday's (short) session -> Wednesday's 4 PM bar
    (_et(2026, 12, 24, 12, 30), WED, 6000.0, 6050.0, "since 4 PM ET Wed"),
    # Thu 13:30: the half day has closed -> Thursday's 13:00 bar, base_session turned over
    (_et(2026, 12, 24, 13, 30), THU, 6100.0, 6110.0, "since 1 PM ET Thu"),
    (_et(2026, 12, 24, 17, 0), THU, 6100.0, 6110.0, "since 1 PM ET Thu"),
    # Christmas Friday is shut; Sunday night and Monday pre-market still read Thursday 1 PM
    (_et(2026, 12, 27, 19, 0), THU, 6100.0, 6161.0, "since 1 PM ET Thu"),
    (_et(2026, 12, 28, 8, 0), THU, 6100.0, 6222.0, "since 1 PM ET Thu"),
])
def test_half_day_base(now, session, base, last, label):
    assert eh.base_session(now) == session
    out = eh.compute_rows(_es_until(now), None, now)
    es = _es(out)
    assert es["base_session"] == session and es["base"] == base and es["last"] == last
    assert es["pct"] == round((last / base - 1) * 100, 3) and es["reason"] is None
    assert out["base_label"] == label


def test_ordinary_day_unchanged_4pm_base():
    frame = _frame({"ES=F": {_et(2026, 9, 29, 15, 50): 7735.0, _et(2026, 9, 29, 15, 55): 7732.5,
                             _et(2026, 9, 29, 16, 0): 7736.25, _et(2026, 9, 29, 22, 0): 7742.5}})
    now = _et(2026, 9, 29, 22, 10)
    out = eh.compute_rows(frame, None, now)
    assert eh.base_session(_et(2026, 9, 29, 15, 59)) == date(2026, 9, 28)
    assert eh.base_session(_et(2026, 9, 29, 16, 0)) == date(2026, 9, 29)
    assert _es(out)["base"] == 7732.5 and out["base_label"] == "since 4 PM ET Tue"


def test_missing_1pm_bar_falls_back_within_the_15_minutes_before_the_close():
    now = _et(2026, 12, 24, 13, 30)
    es = _es(eh.compute_rows(_es_until(now, include_1255=False), None, now))
    assert es["base"] == 6090.0            # the 12:50 bar (ends 12:55), not the 12:40 or the 13:10
    # and nothing earlier than 12:45: with only the 12:40 bar there is no base, in 1 PM words
    only_early = _frame({"ES=F": {_et(2026, 12, 24, 12, 40): 6080.0, _et(2026, 12, 24, 13, 10): 6110.0}})
    es = _es(eh.compute_rows(only_early, None, now))
    assert es["pct"] is None and "1 PM ET" in es["reason"] and "4 PM" not in es["reason"]


def test_waiting_for_the_1pm_bar_says_1pm():
    frame = _frame({"ES=F": {_et(2026, 12, 24, 12, 45): 6085.0, _et(2026, 12, 24, 12, 50): 6090.0}})
    es = _es(eh.compute_rows(frame, None, _et(2026, 12, 24, 13, 3)))
    assert es["pct"] is None and es["reason"].startswith(eh.WAITING)
    assert "1 PM ET" in es["reason"] and "4 PM" not in es["reason"]


def test_etf_fallback_and_after_hours_start_at_the_half_day_close():
    spy = {_et(2026, 12, 24, 12, 55): 700.0, _et(2026, 12, 24, 13, 30): 707.0}
    out = eh.compute_rows(_frame({"SPY": spy}), None, _et(2026, 12, 24, 13, 40))
    r = next(x for x in out["rows"] if x["symbol"] == "SPY")
    assert r["base"] == 700.0 and r["pct"] == 1.0 and r["ext_session"] == "after_hours"


def test_half_day_regular_hours_window_and_daily_settle():
    s, a, b = eh.prior_rth_window(_et(2026, 12, 24, 13, 30))
    assert s == THU and b == _et(2026, 12, 24, 13, 0)
    cols = {(sym, "Close"): pd.Series([700.0], index=pd.DatetimeIndex([pd.Timestamp(THU)]))
            for sym in eh.ETFS}
    daily = pd.DataFrame(cols)
    daily.columns = pd.MultiIndex.from_tuples(daily.columns)
    cache = {"session": THU, "frame": daily, "fetched_at": _et(2026, 12, 24, 13, 35)}
    # read after 13:30 ET on the half day: settled, never asked for again
    assert eh.daily_due(_et(2026, 12, 24, 20, 0), THU, cache) is False
    cache["fetched_at"] = _et(2026, 12, 24, 13, 20)
    assert eh.daily_due(_et(2026, 12, 24, 20, 0), THU, cache) is True
