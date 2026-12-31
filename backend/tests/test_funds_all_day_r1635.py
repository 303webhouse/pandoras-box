"""R-IV.1635(e): the loop reads all day, the night's and yesterday's ranges, the back-off on a Yahoo
rate limit, and the hourly Yahoo count. The rows were futures until R-IV.1690; the funds took their places.

Every frame here is made up; no test reaches Yahoo (the fake below stands in for yfinance) or the database.
"""

import asyncio
import sys
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stable_engine import ext_hours as eh  # noqa: E402

ET = ZoneInfo("America/New_York")


def _et(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET)


def _ohlc(series: dict) -> pd.DataFrame:
    """A yfinance-shaped (ticker, field) frame from {symbol: {ET datetime: (high, low, close)}}
    -- or a bare float for high = low = close."""
    cols = {}
    for sym, pts in series.items():
        idx = pd.DatetimeIndex([pd.Timestamp(t).tz_convert("UTC") for t in pts])
        vals = [v if isinstance(v, tuple) else (v, v, v) for v in pts.values()]
        cols[(sym, "High")] = pd.Series([v[0] for v in vals], index=idx)
        cols[(sym, "Low")] = pd.Series([v[1] for v in vals], index=idx)
        cols[(sym, "Close")] = pd.Series([v[2] for v in vals], index=idx)
    df = pd.DataFrame(cols)
    df.columns = pd.MultiIndex.from_tuples(df.columns)
    return df


def _row(out, sym):
    return next(r for r in out["rows"] if r["symbol"] == sym)


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(eh, "night_reads", lambda session, now: {})     # no database here
    monkeypatch.setattr(eh, "_held", {"session": None, "read_at": None, "bars": {}})
    eh._levels.clear()
    eh._levels_at = None
    eh._backoff.update(level=0, until=None, last_hit=None)
    eh._daily_cache.update(session=None, frame=None, fetched_at=None)
    yield
    eh._backoff.update(level=0, until=None, last_hit=None)
    eh._daily_cache.update(session=None, frame=None, fetched_at=None)


class FakeYF:
    """Counts every yf.download call and every symbol in it (yfinance sends one chart request
    per symbol inside a call)."""

    def __init__(self, intra=None, daily=None, exc=None, errors=None):
        self.intra, self.daily, self.exc, self.errors = intra, daily, exc, errors
        self.calls = []
        self.shared = types.SimpleNamespace(_ERRORS={})

    def download(self, syms, **kw):
        self.calls.append((list(syms), kw.get("interval")))
        self.shared._ERRORS = {}
        if self.exc is not None:
            raise self.exc
        if self.errors:
            self.shared._ERRORS = dict(self.errors)
        return self._whole(syms) if kw.get("interval") == "5m" else self.daily

    def _whole(self, syms):
        """The bars given, and the first symbol's again for every other one asked for: an answer that
        lacks most of its symbols is a refusal (R-IV.1658(c))."""
        if self.intra is None or self.intra.empty:
            return self.intra
        have = list(dict.fromkeys(self.intra.columns.get_level_values(0)))
        return pd.concat({s: self.intra[s if s in have else have[0]] for s in {*syms, *have}}, axis=1)

    @property
    def symbol_requests(self):
        return sum(len(s) for s, _ in self.calls)


# ── 1. the loop reads in the regular session ─────────────────────────────────────────────────
def test_should_fetch_in_every_session_but_the_weekend(monkeypatch):
    monkeypatch.setitem(eh._held, "read_at", _et(2026, 9, 29, 9, 0))
    assert eh.should_fetch(_et(2026, 9, 29, 11, 0)) is True     # Tuesday, regular session
    assert eh.should_fetch(_et(2026, 9, 29, 9, 30)) is True     # the open itself
    assert eh.should_fetch(_et(2026, 9, 29, 22, 0)) is True     # Tuesday night
    assert eh.should_fetch(_et(2026, 10, 3, 12, 0)) is False    # Saturday


def test_the_loop_tick_runs_the_read_in_the_regular_session(monkeypatch):
    from jobs import stable_jobs as sj
    from stable_engine import world_indexes as wi

    recorded = []

    async def fake_record(name, fn, session_date=None):
        recorded.append(name)

    monkeypatch.setattr(sj, "_record", fake_record)
    monkeypatch.setattr(wi, "fetch_due", lambda now, last: False)
    state = {}
    ran = asyncio.run(sj._ext_hours_tick(state, _et(2026, 9, 29, 11, 0).astimezone(timezone.utc), 0.0))
    assert ran["ext_hours"] is True and recorded == ["ext_hours"]
    # and not again before its 360 s are up
    ran = asyncio.run(sj._ext_hours_tick(state, _et(2026, 9, 29, 11, 5).astimezone(timezone.utc), 300.0))
    assert ran["ext_hours"] is False and recorded == ["ext_hours"]
    ran = asyncio.run(sj._ext_hours_tick(state, _et(2026, 9, 29, 11, 6).astimezone(timezone.utc), 360.0))
    assert ran["ext_hours"] is True and recorded == ["ext_hours", "ext_hours"]


def test_in_the_regular_session_a_fund_is_measured_from_yesterdays_close():
    frame = _ohlc({"SPY": {_et(2026, 9, 28, 15, 55): 700.0, _et(2026, 9, 29, 10, 50): 707.0}})
    spy = _row(eh.compute_rows(frame, None, _et(2026, 9, 29, 11, 0)), "SPY")
    assert spy["base"] == 700.0 and spy["base_session"] == date(2026, 9, 28)   # YESTERDAY's 4 PM
    assert spy["pct"] == 1.0 and spy["ext_session"] is None


# ── 2. the new symbols ─────────────────────────────────────────────────────────────────────
def test_every_market_has_its_fund_and_bitcoin_its_own_row():
    pts = {}
    for sym, base, last in (("USO", 80.0, 80.8), ("GLD", 400.0, 404.0), ("SLV", 50.0, 49.0), ("UNG", 3.0, 3.3), ("IEF", 90.0, 90.09)):
        pts[sym] = {_et(2026, 9, 29, 15, 55): base, _et(2026, 9, 29, 19, 50): last}
    out = eh.compute_rows(_ohlc(pts), None, _et(2026, 9, 29, 20, 5))
    assert [r["symbol"] for r in out["rows"]] == ["SPY", "QQQ", "IWM", "DIA", "USO", "IEF", "GLD", "SLV", "UNG", "BTC-USD"]
    for sym, label, pct in (("USO", "Crude oil", 1.0), ("GLD", "Gold", 1.0), ("SLV", "Silver", -2.0), ("UNG", "Natural gas", 10.0),
                            ("IEF", "10Y note", 0.1)):
        r = _row(out, sym)
        assert (r["label"], r["kind"], r["pct"], r["reason"]) == (label, "fund", pct, None)
    btc = _row(out, "BTC-USD")                     # not in this frame: a reason, never a zero
    assert btc["kind"] == "crypto" and btc["pct"] is None and btc["reason"]


def test_bitcoin_base_is_its_own_4pm_bar_on_the_last_us_session():
    """Monday pre-market: the base is FRIDAY's 15:55 ET bar, though bitcoin traded all weekend."""
    btc = {_et(2026, 9, 25, 15, 50): 99000.0, _et(2026, 9, 25, 15, 55): 100000.0,
           _et(2026, 9, 26, 12, 0): 95000.0, _et(2026, 9, 27, 15, 55): 97000.0,
           _et(2026, 9, 28, 6, 55): 102000.0}
    r = _row(eh.compute_rows(_ohlc({"BTC-USD": btc}), None, _et(2026, 9, 28, 7, 5)), "BTC-USD")
    assert r["base"] == 100000.0 and r["base_session"] == date(2026, 9, 25)
    assert r["pct"] == 2.0 and r["label"] == "Bitcoin"


# ── 3. the night's range and yesterday's regular-hours range ──────────────────────────────────
def _reads(*pts):
    """The overnight line's reads: each made a minute after its trade."""
    return [(t + timedelta(minutes=1), t, p) for t, p in pts]


def _levels(pts, now, reads=()):
    return eh.compute_levels(eh.with_reads(eh._bars(_ohlc({"SPY": pts}), "SPY"), list(reads)), now, list(reads))


def _night(evening, price=100.0, every=30):
    """A read every `every` minutes of the overnight session that begins on `evening`."""
    start = datetime.combine(evening, eh.OVERNIGHT_FROM, tzinfo=ET)
    return [(start + timedelta(minutes=m), price) for m in range(1, 7 * 60, every)]


def test_the_nights_range_spans_midnight_and_yesterdays_its_regular_hours():
    """Tuesday 11:00 ET: the night is Mon 16:00 -> Tue 9:30, by closes; yesterday is Mon 9:30-16:00, by
    highs and lows."""
    spy = {
        _et(2026, 9, 28, 9, 25): (200.0, 1.0, 100.0),    # Monday pre-open: outside both windows
        _et(2026, 9, 28, 9, 30): (110.0, 104.0, 105.0),  # first RTH bar
        _et(2026, 9, 28, 12, 0): (120.0, 101.0, 102.0),  # RTH high 120
        _et(2026, 9, 28, 15, 55): (103.0, 90.0, 100.0),  # RTH low 90; also the 4 PM base bar
        _et(2026, 9, 28, 16, 0): (300.0, 0.5, 100.0),    # odd prints after the close: a range by closes leaves them out
        _et(2026, 9, 28, 19, 55): (100.5, 97.0, 98.0),
        _et(2026, 9, 29, 4, 5): (98.0, 95.0, 96.5),
        _et(2026, 9, 29, 9, 25): (103.0, 99.5, 102.0),   # the night's last bar: 102
        _et(2026, 9, 29, 9, 30): (110.0, 80.0, 105.0),   # the regular open: outside the night
        _et(2026, 9, 29, 10, 45): (106.0, 104.0, 105.0),
    }
    reads = _reads(*_night(date(2026, 9, 28), 98.0), (_et(2026, 9, 29, 0, 14), 95.0))      # after midnight: 95
    now = _et(2026, 9, 29, 11, 0)
    lv = _levels(spy, now, reads)
    assert lv["overnight_from"] == _et(2026, 9, 28, 16, 0).isoformat()
    assert lv["overnight_to"] == _et(2026, 9, 29, 9, 30).isoformat()
    assert (lv["overnight_high"], lv["overnight_low"], lv["overnight_mid"]) == (102.0, 95.0, 98.5)
    assert lv["overnight_bars"] == 4 + 15 and lv["overnight_complete"] is True and lv["overnight_reason"] is None
    assert lv["prior_rth_session"] == "2026-09-28"
    assert (lv["prior_rth_high"], lv["prior_rth_low"], lv["prior_rth_bars"]) == (120.0, 90.0, 3)
    assert (lv["today_rth_high"], lv["today_rth_low"], lv["today_rth_bars"]) == (110.0, 80.0, 2)
    # the same figures ride compute_rows for the four index funds
    out = eh.compute_rows(_ohlc({s: spy for s in eh.FUNDS}), None, now, reads={"SPY": reads})
    assert set(out["levels"]) == {"SPY", "QQQ", "IWM", "DIA"}
    assert out["levels"]["SPY"]["overnight_mid"] == 98.5 and out["levels"]["SPY"]["prior_rth_close"] == 100.0


@pytest.mark.parametrize("now,start,end", [
    (_et(2026, 9, 29, 11, 0), _et(2026, 9, 28, 16, 0), _et(2026, 9, 29, 9, 30)),    # Tuesday: last night
    (_et(2026, 9, 29, 16, 0), _et(2026, 9, 29, 16, 0), _et(2026, 9, 30, 9, 30)),    # its close: tonight begins
    (_et(2026, 9, 30, 2, 0), _et(2026, 9, 29, 16, 0), _et(2026, 9, 30, 9, 30)),
    (_et(2026, 10, 2, 19, 0), _et(2026, 10, 2, 16, 0), _et(2026, 10, 5, 9, 30)),    # Friday evening, to Monday
    (_et(2026, 10, 4, 22, 0), _et(2026, 10, 2, 16, 0), _et(2026, 10, 5, 9, 30)),    # Sunday night
    (_et(2026, 12, 28, 8, 0), _et(2026, 12, 24, 13, 0), _et(2026, 12, 28, 9, 30)),  # over Christmas, from 1 PM
])
def test_night_window(now, start, end):
    assert eh.night_window(now) == (start, end)


def test_the_evening_reads_tonight_and_todays_session():
    spy = {_et(2026, 9, 29, 9, 30): (251.0, 249.0, 250.0), _et(2026, 9, 29, 15, 55): (250.5, 248.0, 250.0),
           _et(2026, 9, 29, 18, 0): (250.2, 249.8, 250.0), _et(2026, 9, 29, 19, 45): (252.0, 249.9, 251.9)}
    lv = _levels(spy, _et(2026, 9, 29, 20, 0))
    assert (lv["overnight_high"], lv["overnight_low"], lv["overnight_mid"]) == (251.9, 250.0, 250.95)
    assert lv["overnight_complete"] is False
    assert lv["prior_rth_session"] == "2026-09-29"            # the session that just closed
    assert (lv["prior_rth_high"], lv["prior_rth_low"]) == (251.0, 248.0)
    assert lv["today_rth_high"] is None


def test_half_day_regular_hours_end_at_13_00():
    spy = {_et(2026, 11, 27, 9, 30): (600.0, 599.0, 599.5), _et(2026, 11, 27, 12, 55): (601.0, 598.0, 600.0),
           _et(2026, 11, 27, 13, 0): (999.0, 1.0, 600.0)}   # after the half-day close: outside
    lv = _levels(spy, _et(2026, 11, 30, 10, 0))
    assert lv["prior_rth_session"] == "2026-11-27"
    assert lv["prior_rth_to"] == _et(2026, 11, 27, 13, 0).isoformat()
    assert (lv["prior_rth_high"], lv["prior_rth_low"]) == (601.0, 598.0)


def test_no_bars_is_a_reason_never_a_zero():
    lv = eh.compute_levels(eh._bars(None, "SPY"), _et(2026, 9, 29, 11, 0))
    assert lv["overnight_high"] is None and lv["overnight_reason"]
    assert lv["prior_rth_low"] is None and lv["prior_rth_reason"]


def test_fetch_holds_the_levels_for_the_route(monkeypatch):
    spy = {_et(2026, 9, 28, 15, 55): (101.0, 99.0, 100.0), _et(2026, 9, 29, 10, 50): (104.0, 103.0, 104.0),
           _et(2026, 9, 28, 18, 0): (102.0, 98.0, 101.5), _et(2026, 9, 29, 9, 0): (100.5, 99.5, 98.5)}
    monkeypatch.setattr(eh, "night_reads", lambda session, now: {"SPY": _reads(*_night(date(2026, 9, 28)))})
    yf = FakeYF(intra=_ohlc({"SPY": spy}))
    now = _et(2026, 9, 29, 11, 0).astimezone(timezone.utc)
    assert eh.levels_for("SPY") is None
    eh.fetch(now=now, yf=yf)
    lv = eh.levels_for("SPY")
    assert lv["overnight_high"] == 101.5 and lv["overnight_low"] == 98.5 and lv["overnight_mid"] == 100.0
    assert lv["computed_at"] == now.isoformat()


def test_minutes_late_is_fetch_time_minus_the_bar_end():
    bar = datetime(2026, 9, 30, 2, 28, tzinfo=timezone.utc)
    assert eh.minutes_late(bar, datetime(2026, 9, 30, 2, 43, tzinfo=timezone.utc)) == 10.0
    assert eh.minutes_late(None, bar) is None
    assert eh.minutes_late(bar, bar + timedelta(minutes=2)) == 0.0          # its bar is still running
    assert eh.DATA_DELAY_MINUTES == 0


# ── 4. the back-off on a rate-limit answer ───────────────────────────────────────────────────
def _rate_limit_exc():
    try:
        from yfinance.exceptions import YFRateLimitError
        return YFRateLimitError()
    except Exception:  # noqa: BLE001
        return RuntimeError("Too Many Requests. Rate limited. Try after a while.")


def test_back_off_on_a_raised_rate_limit_then_clears():
    t0 = _et(2026, 9, 29, 22, 0).astimezone(timezone.utc)
    yf = FakeYF(exc=_rate_limit_exc())
    res = eh.fetch(now=t0, yf=yf)
    assert res["rate_limited"] is True and res["rows"] == []
    assert len(yf.calls) == 1                         # the daily frame is not asked for after a 429
    assert eh.backoff_active(t0 + timedelta(seconds=719))
    # inside the back-off: no request at all
    res = eh.fetch(now=t0 + timedelta(seconds=360), yf=yf)
    assert res.get("backing_off") is True and len(yf.calls) == 1
    # each consecutive answer doubles the wait, capped at an hour
    t = t0
    waits = []
    for _ in range(5):
        t = eh._backoff["until"]
        eh.fetch(now=t, yf=yf)
        waits.append((eh._backoff["until"] - t).total_seconds())
    assert waits == [1440.0, 2880.0, 3600.0, 3600.0, 3600.0]
    # a clean read clears it
    yf.exc = None
    yf.intra = _ohlc({"SPY": {_et(2026, 9, 29, 15, 55): 100.0, _et(2026, 9, 29, 19, 55): 101.0}})
    t = eh._backoff["until"]
    res = eh.fetch(now=t, yf=yf)
    assert res.get("rate_limited") is None and _row(res, "SPY")["pct"] == 1.0
    assert eh._backoff["level"] == 0 and not eh.backoff_active(t)


def test_back_off_on_a_rate_limit_yfinance_recorded_rather_than_raised():
    t0 = _et(2026, 9, 29, 22, 0).astimezone(timezone.utc)
    yf = FakeYF(intra=pd.DataFrame(), errors={"SPY": "YFRateLimitError('Too Many Requests. Rate limited.')"})
    res = eh.fetch(now=t0, yf=yf)
    assert res["rate_limited"] is True and eh.backoff_active(t0)
    # a recorded failure that is NOT a rate limit does not back off
    eh._backoff.update(level=0, until=None)
    yf2 = FakeYF(intra=pd.DataFrame(), errors={"SPY": "YFPricesMissingError('no data')"})
    eh.fetch(now=t0, yf=yf2)
    assert not eh.backoff_active(t0)


def test_the_back_off_also_holds_the_world_indexes_on_the_same_loop(monkeypatch):
    from jobs import stable_jobs as sj
    from stable_engine import world_indexes as wi

    recorded = []

    async def fake_record(name, fn, session_date=None):
        recorded.append(name)

    monkeypatch.setattr(sj, "_record", fake_record)
    monkeypatch.setattr(wi, "fetch_due", lambda now, last: True)
    now = datetime.now(timezone.utc)
    eh._backoff.update(level=1, until=now + timedelta(hours=1))
    ran = asyncio.run(sj._ext_hours_tick({}, now, 0.0))
    assert ran["held"] is True and recorded == []


# ── 5. Yahoo requests per hour: not more than before ──────────────────────────────────────────
# BEFORE (b3871f1b): every 300 s, outside the regular session only, two yf.download calls --
# 5-minute bars for 6 futures + 4 ETFs, and the daily frame for the 4 ETFs.
BEFORE_CYCLES_PER_HOUR = 3600 // 300                              # 12
BEFORE_CALLS_PER_HOUR = 2 * BEFORE_CYCLES_PER_HOUR               # 24
BEFORE_SYMBOLS_PER_HOUR = (6 + 4 + 4) * BEFORE_CYCLES_PER_HOUR   # 168 chart requests


def _reads_in_an_hour():
    """The loop's own schedule on a fake clock: 60 s ticks for an hour; when ext_hours is due."""
    from jobs import stable_jobs as sj

    state, due = {}, []
    for mono in range(0, 3600, sj.EXT_LOOP_TICK_SECONDS):
        if sj._ext_loop_due(state, "ext_hours", float(mono), sj.EXT_HOURS_REFRESH_SECONDS):
            due.append(mono)
    return due


def test_the_schedule_reads_at_most_ten_times_an_hour():
    due = _reads_in_an_hour()
    assert len(due) == 10 and all(b - a >= 360 for a, b in zip(due, due[1:]))


@pytest.mark.parametrize("start,max_symbols,max_calls", [
    (_et(2026, 9, 29, 17, 0), 118, 12),   # the evening: 10 x 10 (nine funds, bitcoin) + 2 x 9 daily
    (_et(2026, 9, 29, 10, 0), 148, 12),   # the regular session: 10 x 13 (HYG, IEI and the VIX) + 2 x 9 daily
    (_et(2026, 9, 29, 6, 0), 128, 12),    # before the open: 10 x 11 (the VIX) + 2 x 9 daily
    (_et(2026, 9, 29, 22, 0), 37, 12),    # at night: all of it once, then bitcoin alone, + 2 x 9 daily
])
def test_requests_per_hour_not_increased(start, max_symbols, max_calls):
    # A daily frame that never holds this session's close is the worst case: it is never "settled", so it is
    # re-asked for as often as DAILY_MIN_GAP allows.
    yf = FakeYF(daily=_ohlc({s: {start - timedelta(days=9): 100.0} for s in eh.FUNDS}))
    for s in _reads_in_an_hour():
        now = start + timedelta(seconds=s)
        yf.intra = _ohlc({"SPY": {now - timedelta(minutes=15): 100.0}})     # bars that keep coming
        eh.fetch(now=now.astimezone(timezone.utc), yf=yf)
    n_calls, n_syms = len(yf.calls), yf.symbol_requests
    assert n_syms <= max_symbols and n_calls <= max_calls, (n_syms, n_calls)
    assert n_syms <= BEFORE_SYMBOLS_PER_HOUR and n_calls <= BEFORE_CALLS_PER_HOUR
    # every 5-minute read is ONE call carrying every symbol
    intra_calls = [syms for syms, iv in yf.calls if iv == "5m"]
    assert len(intra_calls) == 10 and all("BTC-USD" in syms for syms in intra_calls)


def test_a_settled_daily_frame_is_not_asked_for_again():
    daily_idx = pd.DatetimeIndex([pd.Timestamp(date(2026, 9, 29))])
    cols = {(s, "Close"): pd.Series([700.0], index=daily_idx) for s in eh.FUNDS}
    daily = pd.DataFrame(cols)
    daily.columns = pd.MultiIndex.from_tuples(daily.columns)
    yf = FakeYF(intra=_ohlc({"SPY": {_et(2026, 9, 29, 15, 55): 100.0}}), daily=daily)
    start = _et(2026, 9, 29, 20, 0)
    for s in _reads_in_an_hour():
        eh.fetch(now=(start + timedelta(seconds=s)).astimezone(timezone.utc), yf=yf)
    assert [iv for _, iv in yf.calls].count("1d") == 1
