"""The funds outside the regular session (stable_engine/ext_hours.py; futures until R-IV.1690).

The load-bearing assertions:
  * every percent is measured from the price AT 16:00 ET of the right session
    (Tue night -> Tue; Mon pre-market -> Fri; the day after a holiday skips it);
  * that price is the official daily close, read by DATE (not shifted through UTC), or the bar that ENDS
    at 16:00 (stamped 15:55); a base from an hour earlier is refused rather than used;
  * until the first trade after the close the price is the close, zero percent;
  * the flatline check is quiet only while nothing but bitcoin trades.
"""

import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stable_engine import ext_hours as eh  # noqa: E402

ET = ZoneInfo("America/New_York")


def _et(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET)


def _frame(series: dict) -> pd.DataFrame:
    """A yfinance-shaped (ticker, field) frame from {symbol: {ET datetime: close}}."""
    cols = {}
    for sym, pts in series.items():
        idx = pd.DatetimeIndex([pd.Timestamp(t).tz_convert("UTC") for t in pts])
        cols[(sym, "Close")] = pd.Series(list(pts.values()), index=idx)
    df = pd.DataFrame(cols)
    df.columns = pd.MultiIndex.from_tuples(df.columns)
    return df


def _daily(closes: dict) -> pd.DataFrame:
    """{symbol: {date: close}} with a naive date index, as Yahoo serves /1d."""
    cols = {}
    for sym, pts in closes.items():
        idx = pd.DatetimeIndex([pd.Timestamp(d) for d in pts])
        cols[(sym, "Close")] = pd.Series(list(pts.values()), index=idx)
    df = pd.DataFrame(cols)
    df.columns = pd.MultiIndex.from_tuples(df.columns)
    return df


# ── base_session ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("now,expected", [
    (_et(2026, 9, 29, 22, 0), date(2026, 9, 29)),   # Tue night -> Tue close
    (_et(2026, 9, 29, 16, 0), date(2026, 9, 29)),   # 16:00:00 is after the close
    (_et(2026, 9, 29, 15, 59), date(2026, 9, 28)),  # still in session -> Mon
    (_et(2026, 9, 28, 7, 0), date(2026, 9, 25)),    # Mon pre-market -> Fri
    (_et(2026, 9, 27, 19, 0), date(2026, 9, 25)),   # Sunday evening -> Fri
    (_et(2026, 9, 8, 7, 0), date(2026, 9, 4)),      # day after Labor Day -> Fri
    (_et(2026, 9, 7, 20, 0), date(2026, 9, 4)),     # on the holiday itself -> Fri
])
def test_base_session(now, expected):
    assert eh.base_session(now) == expected


def test_base_session_refuses_naive():
    with pytest.raises(ValueError):
        eh.base_session(datetime(2026, 9, 29, 22, 0))


# ── windows ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("now,trades", [
    (_et(2026, 9, 29, 22, 0), True),     # Tue night, the overnight session
    (_et(2026, 9, 29, 11, 0), True),     # the regular session
    (_et(2026, 9, 29, 17, 30), True),    # after hours
    (_et(2026, 9, 29, 20, 5), True),     # one more read, for the evening's last bars
    (_et(2026, 9, 29, 20, 15), False),   # 20:10-21:00: nothing trades but bitcoin
    (_et(2026, 10, 2, 20, 30), False),   # Fri night
    (_et(2026, 10, 3, 12, 0), False),    # Saturday
    (_et(2026, 10, 4, 18, 5), False),    # Sunday evening, before the night opens
    (_et(2026, 10, 4, 21, 0), True),     # Sunday 21:00
    (_et(2026, 12, 25, 11, 0), False),   # Christmas
    (_et(2026, 12, 24, 22, 0), False),   # and the night before it
])
def test_windows(now, trades, monkeypatch):
    monkeypatch.setitem(eh._held, "read_at", _et(2026, 9, 29, 9, 0))      # not the first read after a restart
    assert eh.window_open(now) is trades and eh.should_fetch(now) is trades


def test_a_calendar_that_cannot_answer_reads_rather_than_goes_dark(monkeypatch):
    from stable_engine import sessions
    monkeypatch.setattr(sessions, "session_at", lambda now: None)
    assert eh.window_open(_et(2026, 10, 3, 12, 0)) is True


# ── compute_rows ──────────────────────────────────────────────────────────────
def _tuesday_frame(spy_1555=764.29, include_1555=True, last=(19, 55, 766.07)):
    spy = {_et(2026, 9, 29, 15, 50): 764.0}
    if include_1555:
        spy[_et(2026, 9, 29, 15, 55)] = spy_1555
    spy[_et(2026, 9, 29, 16, 0)] = 765.5
    spy[_et(2026, 9, 29, last[0], last[1])] = last[2]
    return _frame({"SPY": spy, "BTC-USD": {_et(2026, 9, 29, 15, 55): 100.0, _et(2026, 9, 29, 22, 0): 101.0}})


def _row(out, sym):
    return next(r for r in out["rows"] if r["symbol"] == sym)


def test_a_fund_is_measured_from_the_bar_ending_at_4pm_when_its_day_is_not_there_yet():
    r = _row(eh.compute_rows(_tuesday_frame(), None, _et(2026, 9, 29, 20, 5)), "SPY")
    assert r["base"] == 764.29             # the 15:55 bar's close, NOT the 16:00 bar's
    assert r["pct"] == round((766.07 / 764.29 - 1) * 100, 3)
    assert r["bar_ts"] == _et(2026, 9, 29, 19, 55).astimezone(timezone.utc)
    assert r["kind"] == "fund" and r["label"] == "S&P 500" and r["leads"] is None and r["reason"] is None
    assert r["spark"] and r["spark"][-1] == r["pct"]


def test_the_base_falls_back_only_within_the_last_quarter_hour():
    out = eh.compute_rows(_tuesday_frame(include_1555=False), None, _et(2026, 9, 29, 20, 5))
    assert _row(out, "SPY")["base"] == 764.0     # the 15:50 bar

    early = _frame({"SPY": {_et(2026, 9, 29, 15, 0): 760.0, _et(2026, 9, 29, 19, 0): 766.0}})
    r = _row(eh.compute_rows(early, None, _et(2026, 9, 29, 20, 5)), "SPY")
    assert r["pct"] is None and "4 PM" in r["reason"] and r["last"] == 766.0


def test_until_the_first_trade_after_the_close_the_price_is_the_close():
    """No blank and no "waiting" in the minutes after the bell: nothing has moved yet."""
    frame = _frame({"SPY": {_et(2026, 9, 29, 15, 50): 764.0, _et(2026, 9, 29, 15, 55): 764.29}})
    r = _row(eh.compute_rows(frame, None, _et(2026, 9, 29, 16, 3)), "SPY")
    assert (r["last"], r["base"], r["pct"], r["ext_session"], r["reason"]) == (764.29, 764.29, 0.0, None, None)
    assert r["bar_ts"] == _et(2026, 9, 29, 15, 55).astimezone(timezone.utc)
    assert eh.row_state("SPY", r["bar_ts"], _et(2026, 9, 29, 16, 3)) == "ok"


def test_the_official_close_of_the_day_is_the_base():
    daily = _daily({"SPY": {date(2026, 9, 28): 760.0, date(2026, 9, 29): 764.2}})
    spy = _row(eh.compute_rows(_tuesday_frame(), daily, _et(2026, 9, 29, 20, 5)), "SPY")
    assert spy["base"] == 764.2                  # not 760.0 (a UTC-shifted date) nor 764.29
    assert spy["ext_session"] == "after_hours"
    assert spy["pct"] == round((766.07 / 764.2 - 1) * 100, 3)


def test_the_pre_market_is_named():
    frame = _frame({"SPY": {_et(2026, 9, 25, 15, 55): 700.0, _et(2026, 9, 28, 7, 0): 707.0}})
    spy = _row(eh.compute_rows(frame, None, _et(2026, 9, 28, 7, 5)), "SPY")
    assert spy["base"] == 700.0 and spy["ext_session"] == "pre_market" and spy["pct"] == 1.0


def test_no_bars_is_a_reason_never_a_zero():
    out = eh.compute_rows(_frame({"SPY": {_et(2026, 9, 29, 15, 55): 764.0}}), None, _et(2026, 9, 29, 22, 0))
    for sym in ("QQQ", "USO", "BTC-USD"):
        r = _row(out, sym)
        assert r["pct"] is None and r["last"] is None and r["reason"] == "the vendor returned no bars"


# ── flatline ──────────────────────────────────────────────────────────────────
def test_the_feed_is_quiet_only_while_nothing_trades(monkeypatch):
    """R-IV.1635(e) changed this: the feed reads in the regular session too, so quiet in RTH (and across
    the 16:00 close) is a dead feed, not an expected pause. Only the hours in which nothing but bitcoin
    trades and the minutes after a reopening stay exempt."""
    from stable_engine import job_status as js

    class _Fixed(datetime):
        now_value = None

        @classmethod
        def now(cls, tz=None):
            return cls.now_value.astimezone(tz) if tz else cls.now_value

    monkeypatch.setattr(js, "datetime", _Fixed)
    _Fixed.now_value = _et(2026, 9, 29, 11, 0)             # regular session, quiet for a day
    assert js.feed_flatline("ext_hours", 99999) is True
    assert js.feed_flatline("ext_hours", 300) is False
    _Fixed.now_value = _et(2026, 10, 3, 12, 0)             # Saturday
    assert js.feed_flatline("ext_hours", 99999) is False
    _Fixed.now_value = _et(2026, 10, 4, 21, 15)            # 15 min after the Sunday window opened
    assert js.feed_flatline("ext_hours", 99999) is False
    _Fixed.now_value = _et(2026, 9, 29, 16, 10)            # 10 min after the close, quiet a day
    assert js.feed_flatline("ext_hours", 99999) is True
    _Fixed.now_value = _et(2026, 9, 29, 23, 0)             # overnight, quiet 1h
    assert js.feed_flatline("ext_hours", 3600) is True
    assert js.feed_flatline("ext_hours", 300) is False


# ─────────── the bar-order assumption, made explicit (CC-BUILD, R-IV.615)

def test_the_close_series_is_sorted_so_iloc_minus_one_is_the_newest_bar():
    """`_series` never sorted, and every `iloc[-1]` below it means "the newest bar" — which is
    only true of an ascending index.

    yfinance returns ascending today, so this changed no behaviour. It is here because this repo
    has already shipped exactly this assumption and been wrong: `fetch_crypto_ohlc` returns
    vendor-order bars (UW and OKX descending, Binance ascending) and positional slices read the
    oldest bar as the newest. Unsorted here would take an overnight percent from a bar hours old
    and report it as current, with nothing raising.
    """
    import pandas as pd

    from stable_engine import ext_hours

    ts = pd.to_datetime(["2026-09-30 19:55", "2026-09-30 20:25", "2026-09-30 20:10"],
                        utc=True)
    frame = pd.DataFrame({"Close": [100.0, 103.0, 101.0]}, index=ts)
    out = ext_hours._series(frame, "SPY", single=True)

    assert list(out.index) == sorted(out.index), "the series came back unsorted"
    assert float(out.iloc[-1]) == 103.0, "iloc[-1] did not return the newest bar"
    # POSITIVE CONTROL: the shuffled input really was out of order, so a pass here is the sort
    # working rather than the fixture already being sorted.
    assert list(ts) != sorted(ts)
