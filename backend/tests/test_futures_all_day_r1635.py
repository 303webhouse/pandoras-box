"""R-IV.1635(e): the futures loop all day, metals/natgas/bitcoin, the night's and yesterday's
ranges for ES/NQ/RTY, the back-off on a Yahoo rate limit, and the hourly Yahoo count.

Every frame here is made up; no test reaches Yahoo (the fake below stands in for yfinance).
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
from stable_engine import futures_quote as fq  # noqa: E402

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
    # R-IV.1647(b): an old bar makes the loop read a header; no test here may reach Yahoo.
    fq.reset_for_tests()
    monkeypatch.setattr(fq, "latest", lambda symbol: None)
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
def test_should_fetch_in_every_session_but_the_weekend():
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


def test_regular_session_read_leaves_the_etfs_out_and_keeps_their_rows():
    assert eh.include_etfs(_et(2026, 9, 29, 11, 0)) is False
    assert eh.include_etfs(_et(2026, 9, 29, 7, 0)) is True
    frame = _ohlc({"ES=F": {_et(2026, 9, 28, 15, 55): 7700.0, _et(2026, 9, 29, 10, 50): 7777.0},
                   "SPY": {_et(2026, 9, 29, 10, 50): 770.0}})
    out = eh.compute_rows(frame, None, _et(2026, 9, 29, 11, 0), with_etfs=False)
    assert not [r for r in out["rows"] if r["kind"] == "etf"]   # store() leaves those rows alone
    es = _row(out, "ES=F")
    assert es["base"] == 7700.0 and es["base_session"] == date(2026, 9, 28)   # YESTERDAY's 4 PM
    assert es["pct"] == round((7777.0 / 7700.0 - 1) * 100, 3)


# ── 2. the new symbols ─────────────────────────────────────────────────────────────────────
def test_metals_natgas_and_bitcoin_appear_in_compute_rows():
    pts = {}
    for sym, base, last in (("GC=F", 4000.0, 4040.0), ("SI=F", 50.0, 49.0), ("HG=F", 5.0, 5.05),
                            ("NG=F", 3.0, 3.3)):
        pts[sym] = {_et(2026, 9, 29, 15, 55): base, _et(2026, 9, 29, 22, 0): last}
    out = eh.compute_rows(_ohlc(pts), None, _et(2026, 9, 29, 22, 10))
    for sym, label in (("GC=F", "Gold"), ("SI=F", "Silver"), ("HG=F", "Copper"),
                       ("NG=F", "Natural gas")):
        r = _row(out, sym)
        assert r["label"] == label and r["kind"] == "future" and r["reason"] is None
    assert _row(out, "GC=F")["pct"] == 1.0 and _row(out, "NG=F")["pct"] == 10.0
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
def test_overnight_range_spans_midnight_and_prior_rth_from_synthetic_bars():
    """Tuesday 11:00 ET: the night is Mon 18:00 -> Tue 09:30; yesterday's RTH is Mon 09:30-16:00."""
    es = {
        _et(2026, 9, 28, 9, 25): (200.0, 1.0, 100.0),   # Monday pre-open: outside both windows
        _et(2026, 9, 28, 9, 30): (110.0, 104.0, 105.0),  # first RTH bar
        _et(2026, 9, 28, 12, 0): (120.0, 101.0, 102.0),  # RTH high 120
        _et(2026, 9, 28, 15, 55): (103.0, 90.0, 100.0),  # RTH low 90; also the 4 PM base bar
        _et(2026, 9, 28, 16, 0): (300.0, 0.5, 100.0),    # after the close: outside both
        _et(2026, 9, 28, 17, 55): (400.0, 0.1, 100.0),   # before 18:00: outside the night
        _et(2026, 9, 28, 18, 0): (101.0, 99.0, 100.0),   # the night's first bar
        _et(2026, 9, 28, 23, 55): (100.5, 97.0, 98.0),
        _et(2026, 9, 29, 0, 5): (98.0, 95.0, 96.0),      # after midnight: low 95
        _et(2026, 9, 29, 9, 25): (103.0, 99.5, 102.0),   # the night's last bar: high 103
        _et(2026, 9, 29, 9, 30): (110.0, 80.0, 105.0),   # the regular open: outside the night
        _et(2026, 9, 29, 10, 45): (106.0, 104.0, 105.0),
    }
    now = _et(2026, 9, 29, 11, 0)
    lv = eh.compute_levels(_ohlc({"ES=F": es}), "ES=F", now)
    assert lv["overnight_from"] == _et(2026, 9, 28, 18, 0).isoformat()
    assert lv["overnight_to"] == _et(2026, 9, 29, 9, 30).isoformat()
    assert (lv["overnight_high"], lv["overnight_low"], lv["overnight_mid"]) == (103.0, 95.0, 99.0)
    assert lv["overnight_bars"] == 4 and lv["overnight_complete"] is True
    assert lv["prior_rth_session"] == "2026-09-28"
    assert (lv["prior_rth_high"], lv["prior_rth_low"], lv["prior_rth_bars"]) == (120.0, 90.0, 3)
    # the same figures ride compute_rows for ES, NQ, RTY and (R-IV.1646(c)5) YM
    out = eh.compute_rows(_ohlc({"ES=F": es}), None, now)
    assert set(out["levels"]) == {"ES=F", "NQ=F", "RTY=F", "YM=F"}
    assert out["levels"]["ES=F"]["overnight_mid"] == 99.0
    assert out["levels"]["NQ=F"]["overnight_high"] is None and out["levels"]["NQ=F"]["overnight_reason"]


def test_monday_night_starts_sunday_18_00():
    nq = {
        _et(2026, 9, 24, 22, 0): (500.0, 1.0, 250.0),    # Thursday night: an older night
        _et(2026, 9, 25, 9, 30): (210.0, 200.0, 205.0),  # Friday RTH
        _et(2026, 9, 25, 15, 55): (215.0, 195.0, 210.0),
        _et(2026, 9, 27, 18, 0): (212.0, 208.0, 210.0),  # Sunday 18:00: the night opens
        _et(2026, 9, 28, 2, 0): (220.0, 209.0, 219.0),   # Monday 02:00: high 220
        _et(2026, 9, 28, 7, 50): (218.0, 205.0, 206.0),  # Monday 07:50: low 205
    }
    now = _et(2026, 9, 28, 8, 0)
    lv = eh.compute_levels(_ohlc({"NQ=F": nq}), "NQ=F", now)
    assert lv["overnight_from"] == _et(2026, 9, 27, 18, 0).isoformat()   # SUNDAY 18:00
    assert (lv["overnight_high"], lv["overnight_low"], lv["overnight_mid"]) == (220.0, 205.0, 212.5)
    assert lv["overnight_bars"] == 3 and lv["overnight_complete"] is False
    assert lv["prior_rth_session"] == "2026-09-25"                       # Friday
    assert (lv["prior_rth_high"], lv["prior_rth_low"]) == (215.0, 195.0)


@pytest.mark.parametrize("now,start", [
    (_et(2026, 9, 29, 20, 0), _et(2026, 9, 29, 18, 0)),    # Tuesday evening: tonight, in progress
    (_et(2026, 9, 29, 17, 30), _et(2026, 9, 28, 18, 0)),   # Tuesday 17:30: last night (ended 09:30)
    (_et(2026, 10, 2, 19, 0), _et(2026, 10, 1, 18, 0)),    # Friday evening: Thursday's night
    (_et(2026, 10, 3, 12, 0), _et(2026, 10, 1, 18, 0)),    # Saturday: Thursday's night
    (_et(2026, 10, 4, 17, 59), _et(2026, 10, 1, 18, 0)),   # Sunday before the open: Thursday's
    (_et(2026, 10, 4, 18, 0), _et(2026, 10, 4, 18, 0)),    # Sunday 18:00: the new night
])
def test_night_window(now, start):
    s, e = eh.night_window(now)
    assert s == start and e == datetime.combine(start.date() + timedelta(days=1),
                                                eh.RTH_OPEN, tzinfo=ET)


def test_evening_reads_tonight_and_todays_session():
    rty = {_et(2026, 9, 29, 9, 30): (2510.0, 2490.0, 2500.0), _et(2026, 9, 29, 15, 55): (2505.0, 2480.0, 2500.0),
           _et(2026, 9, 29, 18, 0): (2502.0, 2498.0, 2500.0), _et(2026, 9, 29, 19, 45): (2520.0, 2499.0, 2519.0)}
    lv = eh.compute_levels(_ohlc({"RTY=F": rty}), "RTY=F", _et(2026, 9, 29, 20, 0))
    assert (lv["overnight_high"], lv["overnight_low"], lv["overnight_mid"]) == (2520.0, 2498.0, 2509.0)
    assert lv["overnight_complete"] is False
    assert lv["prior_rth_session"] == "2026-09-29"            # the session that just closed
    assert (lv["prior_rth_high"], lv["prior_rth_low"]) == (2510.0, 2480.0)


def test_half_day_regular_hours_end_at_13_00():
    es = {_et(2026, 11, 27, 9, 30): (6000.0, 5990.0, 5995.0), _et(2026, 11, 27, 12, 55): (6010.0, 5980.0, 6000.0),
          _et(2026, 11, 27, 13, 0): (9999.0, 1.0, 6000.0)}   # after the half-day close: outside
    lv = eh.compute_levels(_ohlc({"ES=F": es}), "ES=F", _et(2026, 11, 30, 10, 0))
    assert lv["prior_rth_session"] == "2026-11-27"
    assert lv["prior_rth_to"] == _et(2026, 11, 27, 13, 0).isoformat()
    assert (lv["prior_rth_high"], lv["prior_rth_low"]) == (6010.0, 5980.0)


def test_no_bars_is_a_reason_never_a_zero():
    lv = eh.compute_levels(None, "ES=F", _et(2026, 9, 29, 11, 0))
    assert lv["overnight_high"] is None and lv["overnight_reason"]
    assert lv["prior_rth_low"] is None and lv["prior_rth_reason"]


def test_fetch_holds_the_levels_for_the_route():
    es = {_et(2026, 9, 28, 15, 55): (101.0, 99.0, 100.0), _et(2026, 9, 29, 10, 50): (104.0, 103.0, 104.0)}
    # a whole night: a range is served for no other (R-IV.1653(d))
    es.update({_et(2026, 9, 28, 18, 0) + timedelta(minutes=30 * i): (100.5, 99.5, 100.0) for i in range(31)})
    es[_et(2026, 9, 28, 18, 0)] = (102.0, 98.0, 100.0)
    yf = FakeYF(intra=_ohlc({"ES=F": es}))
    now = _et(2026, 9, 29, 11, 0).astimezone(timezone.utc)
    assert eh.levels_for("ES=F") is None
    eh.fetch(now=now, yf=yf)
    lv = eh.levels_for("ES=F")
    assert lv["overnight_high"] == 102.0 and lv["overnight_low"] == 98.0 and lv["overnight_mid"] == 100.0
    assert lv["computed_at"] == now.isoformat()


def test_minutes_late_is_fetch_time_minus_the_bar_end():
    bar = datetime(2026, 9, 30, 2, 28, tzinfo=timezone.utc)
    assert eh.minutes_late(bar, datetime(2026, 9, 30, 2, 43, tzinfo=timezone.utc)) == 10.0
    assert eh.minutes_late(None, bar) is None
    assert eh.DATA_DELAY_MINUTES == 10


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
    yf.intra = _ohlc({"ES=F": {_et(2026, 9, 29, 15, 55): 100.0, _et(2026, 9, 29, 21, 0): 101.0}})
    t = eh._backoff["until"]
    res = eh.fetch(now=t, yf=yf)
    assert res.get("rate_limited") is None and _row(res, "ES=F")["pct"] == 1.0
    assert eh._backoff["level"] == 0 and not eh.backoff_active(t)


def test_back_off_on_a_rate_limit_yfinance_recorded_rather_than_raised():
    t0 = _et(2026, 9, 29, 22, 0).astimezone(timezone.utc)
    yf = FakeYF(intra=pd.DataFrame(), errors={"ES=F": "YFRateLimitError('Too Many Requests. Rate limited.')"})
    res = eh.fetch(now=t0, yf=yf)
    assert res["rate_limited"] is True and eh.backoff_active(t0)
    # a recorded failure that is NOT a rate limit does not back off
    eh._backoff.update(level=0, until=None)
    yf2 = FakeYF(intra=pd.DataFrame(), errors={"ES=F": "YFPricesMissingError('no data')"})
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
    (_et(2026, 9, 29, 20, 0), 158, 12),   # outside the regular session: 10 x 15 + 2 x 4 daily
    # regular session: 10 x 13 -- the 11 futures plus HYG and IEI for live credit, the two extra
    # Yahoo symbols R-IV.1637(b) allows (was 10 x 11 = 110), and the VIX (R-IV.1678: 10 more an
    # hour from 3:15 ET to 16:45); no ETFs, no daily frame.
    (_et(2026, 9, 29, 10, 0), 140, 10),
    (_et(2026, 9, 29, 6, 0), 168, 12),    # before the open: 10 x 16 + 2 x 4 daily, no more than the first loop asked
])
def test_requests_per_hour_not_increased(start, max_symbols, max_calls):
    # A daily frame with only half the ETFs is the worst case: it is never "settled", so it is
    # re-asked for as often as DAILY_MIN_GAP allows (with fewer it is a refusal, R-IV.1658(c)).
    yf = FakeYF(daily=_ohlc({s: {start - timedelta(days=1): 100.0} for s in eh.ETFS[:2]}))
    for s in _reads_in_an_hour():
        now = start + timedelta(seconds=s)
        yf.intra = _ohlc({"ES=F": {now - timedelta(minutes=15): 100.0}})     # bars that keep coming
        eh.fetch(now=now.astimezone(timezone.utc), yf=yf)
    n_calls, n_syms = len(yf.calls), yf.symbol_requests
    assert n_syms <= max_symbols and n_calls <= max_calls, (n_syms, n_calls)
    assert n_syms <= BEFORE_SYMBOLS_PER_HOUR and n_calls <= BEFORE_CALLS_PER_HOUR
    # every 5-minute read is ONE call carrying every symbol
    intra_calls = [syms for syms, iv in yf.calls if iv == "5m"]
    assert len(intra_calls) == 10
    assert all(set(eh.FUTURES) <= set(syms) for syms in intra_calls)


def test_a_settled_daily_frame_is_not_asked_for_again():
    daily_idx = pd.DatetimeIndex([pd.Timestamp(date(2026, 9, 29))])
    cols = {(s, "Close"): pd.Series([700.0], index=daily_idx) for s in eh.ETFS}
    daily = pd.DataFrame(cols)
    daily.columns = pd.MultiIndex.from_tuples(daily.columns)
    yf = FakeYF(intra=_ohlc({"ES=F": {_et(2026, 9, 29, 15, 55): 100.0}}), daily=daily)
    start = _et(2026, 9, 29, 20, 0)
    for s in _reads_in_an_hour():
        eh.fetch(now=(start + timedelta(seconds=s)).astimezone(timezone.utc), yf=yf)
    assert [iv for _, iv in yf.calls].count("1d") == 1
