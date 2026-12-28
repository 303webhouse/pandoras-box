"""R-IV.1647(b): the futures stay live when Yahoo's 5-minute bars stop at midnight ET. The loop's
real fetch() on synthetic frames; no network."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import ext_hours as eh
from stable_engine import futures_quote as fq

ET, UTC = ZoneInfo("America/New_York"), timezone.utc
FUTS = list(eh.FUTURES)


def _et(d, hh, mm):
    return datetime(2026, 12, d, hh, mm, tzinfo=ET)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    fq.reset_for_tests()
    eh.note_clear()
    monkeypatch.setattr(eh, "_levels", {})
    monkeypatch.setattr(eh, "_etf_levels", {})
    monkeypatch.setattr(eh, "_credit", {})
    monkeypatch.setattr(eh, "_daily_cache", {"session": None, "frame": None, "fetched_at": None})
    yield
    fq.reset_for_tests()
    eh.note_clear()


class YF:
    """Bars from 12-23 09:30 ET to `end` (bitcoin's and the ETFs' own ends apart), every 5 minutes."""

    def __init__(self, end, btc_end=None, limited=False):
        self.end, self.btc_end, self.calls, self.limited = end, btc_end, [], limited

    def frame(self, sym):
        stop = self.btc_end if sym == "BTC-USD" and self.btc_end else self.end
        if sym in eh.ETFS:
            stop = min(stop, _et(23, 19, 55))
        idx = pd.date_range(_et(23, 9, 30), stop, freq="5min").tz_convert("UTC")
        c = pd.Series(100.0, index=idx)
        return pd.DataFrame({"Close": c, "High": c + 0.5, "Low": c - 0.5})

    def download(self, syms, **kw):
        self.calls.append(list(syms))
        if self.limited:
            raise RuntimeError("Too Many Requests")
        if kw.get("interval") == "1d":
            return None
        return pd.concat({s: self.frame(s) for s in syms}, axis=1)


class Header:
    def __init__(self, price=101.0, late=10, fail=(), limit=None):
        self.price, self.late, self.asked, self.fail, self.limit = price, late, [], fail, limit
        self.now = None

    def __call__(self, sym):
        self.asked.append(sym)
        if self.limit and len(self.asked) >= self.limit:
            raise fq.RateLimited(sym)
        if sym in self.fail:
            return None
        return self.price, self.now - timedelta(minutes=self.late)


def _read(now, yf, head, monkeypatch):
    head.now = now
    monkeypatch.setattr(fq, "latest", head)
    out = eh.fetch(now, yf)
    return out, {r["symbol"]: r for r in out["rows"]}


def test_while_the_bars_are_fresh_nothing_is_asked(monkeypatch):
    head = Header()
    now = _et(23, 22, 0)
    out, rows = _read(now, YF(_et(23, 21, 45)), head, monkeypatch)
    assert head.asked == [] and rows["ES=F"]["last"] == 100.0 and "quoted" not in out


def test_when_they_stop_the_header_brings_every_future_up_to_date(monkeypatch):
    now, head = _et(24, 0, 40), Header(101.0)
    out, rows = _read(now, YF(_et(23, 23, 55), btc_end=_et(24, 0, 30)), head, monkeypatch)
    assert "BTC-USD" not in head.asked and len(head.asked) == len(FUTS) - 1 == out["quoted"]
    es = rows["ES=F"]
    assert (es["last"], es["pct"], es["spark"][-1]) == (101.0, 1.0, 1.0)
    assert eh.minutes_late(es["bar_ts"], now) == 10.0                           # the header's own time
    lv = out["levels"]["ES=F"]
    assert (lv["overnight_high"], lv["overnight_low"], lv["overnight_mid"]) == (101.0, 99.5, 100.25)


def test_between_half_hours_the_bars_are_not_asked_for_and_the_load_stays_the_same(monkeypatch):
    yf, head = YF(_et(23, 23, 55), btc_end=_et(24, 0, 30)), Header(101.0)
    _read(_et(24, 0, 40), yf, head, monkeypatch)
    yf.calls.clear(), head.asked.clear()
    head.price = 98.0
    out, rows = _read(_et(24, 0, 46), yf, head, monkeypatch)
    intraday = [c for c in yf.calls if len(c) > 1 or c[0] not in eh.ETFS][0]
    assert intraday == eh.ETFS and head.asked == FUTS                            # 4 + 11, the usual 15
    assert rows["ES=F"]["last"] == 98.0 and rows["BTC-USD"]["last"] == 98.0
    assert rows["SPY"]["symbol"] == "SPY" and len(out["rows"]) == len(FUTS) + 4
    assert (out["levels"]["ES=F"]["overnight_high"], out["levels"]["ES=F"]["overnight_low"]) == (101.0, 98.0)
    assert eh._levels["ES=F"]["overnight_low"] == 98.0                           # what the route serves
    # half an hour after the bars were last asked for, they are asked for again
    yf.calls.clear()
    head.price = 99.0
    out, rows = _read(_et(24, 1, 11), yf, head, monkeypatch)
    assert any("ES=F" in c for c in yf.calls)
    assert (rows["ES=F"]["last"], out["levels"]["ES=F"]["overnight_low"]) == (99.0, 98.0)
    assert out["levels"]["ES=F"]["overnight_high"] == 101.0                      # what was seen is kept


def test_when_the_bars_return_everything_comes_from_them(monkeypatch):
    yf, head = YF(_et(23, 23, 55), btc_end=_et(24, 3, 10)), Header(101.0)
    _read(_et(24, 3, 20), yf, head, monkeypatch)
    yf.end = yf.btc_end = _et(24, 3, 40)
    head.asked.clear()
    out, rows = _read(_et(24, 3, 51), yf, head, monkeypatch)
    assert head.asked == [] and rows["ES=F"]["last"] == 100.0
    assert out["levels"]["ES=F"]["overnight_high"] == 100.5 and not fq._held["on"]


def test_a_shut_market_costs_one_header(monkeypatch):
    """Christmas Day: the bars are old because nothing trades. The first header is no newer."""
    head = Header(100.0)
    now = _et(25, 11, 0)
    yf = YF(_et(24, 13, 10), btc_end=_et(25, 10, 50))
    head.late = (now - _et(24, 13, 14)).total_seconds() / 60
    out, rows = _read(now, yf, head, monkeypatch)
    assert head.asked == ["ES=F"] and out["quoted"] == 0
    assert rows["ES=F"]["bar_ts"] == _et(24, 13, 10).astimezone(UTC)
    assert not fq.resting(now + timedelta(minutes=6), out["base_session"])


def test_the_weekend_and_the_daily_halt_ask_for_nothing(monkeypatch):
    head = Header()
    _read(_et(23, 17, 50), YF(_et(23, 16, 55)), head, monkeypatch)
    assert head.asked == []


def test_a_rate_limit_stops_the_read_and_starts_the_loops_back_off(monkeypatch):
    head, now = Header(limit=3), _et(24, 3, 20)
    out, rows = _read(now, YF(_et(23, 23, 55), btc_end=_et(24, 3, 10)), head, monkeypatch)
    assert len(head.asked) == 3 and out["quoted"] == 2 and eh.backoff_active(now)
    assert rows["CL=F"]["last"] == 100.0                                         # kept, with its own age


def test_one_symbol_without_a_header_keeps_its_bar(monkeypatch):
    head = Header(fail=("GC=F",))
    out, rows = _read(_et(24, 3, 20), YF(_et(23, 23, 55), btc_end=_et(24, 3, 10)), head, monkeypatch)
    assert rows["GC=F"]["last"] == 100.0 and rows["SI=F"]["last"] == 101.0


def test_an_hour_of_stopped_bars_costs_little_more_than_an_ordinary_hour(monkeypatch):
    """An ordinary hour outside the session is ten reads of 15 symbols (R-IV.1635(e)3)."""
    yf, head = YF(_et(23, 23, 55), btc_end=_et(24, 3, 40)), Header()
    for i in range(10):
        head.price = 100 + i
        _read(_et(24, 2, 40) + timedelta(seconds=360 * i), yf, head, monkeypatch)
    bars = sum(len(c) for c in yf.calls if set(c) != set(eh.ETFS) or len(c) == 4)
    assert sum("ES=F" in c for c in yf.calls) == 2                               # every half hour
    five_minute = sum(len(c) for c in yf.calls if "ES=F" in c) + 4 * 8
    assert five_minute + len(head.asked) <= 172, (five_minute, len(head.asked), bars)


def test_in_the_regular_session_credit_keeps_its_two_symbols(monkeypatch):
    yf, head = YF(_et(24, 9, 0)), Header()
    _read(_et(24, 10, 0), yf, head, monkeypatch)
    yf.calls.clear()
    out, rows = _read(_et(24, 10, 6), yf, Header(102.0), monkeypatch)
    assert yf.calls == [list(eh.CREDIT_SYMBOLS) + [eh.VIX]] and rows["ES=F"]["last"] == 102.0
    assert "SPY" not in rows


def test_a_new_base_session_starts_from_the_bars(monkeypatch):
    yf, head = YF(_et(23, 23, 55), btc_end=_et(24, 3, 10)), Header()
    out, _ = _read(_et(24, 3, 20), yf, head, monkeypatch)
    assert fq.resting(_et(24, 3, 26), out["base_session"])
    assert not fq.resting(_et(24, 3, 26), "another session")


def test_the_header_is_read_only_for_the_symbol_that_was_asked():
    body = {"chart": {"result": [{"meta": {"symbol": "ES=F", "regularMarketPrice": 7454.75,
                                           "regularMarketTime": 1798100160}}]}}
    assert fq.parse(body, "ES=F") == (7454.75, datetime.fromtimestamp(1798100160, UTC))
    assert fq.parse(body, "NQ=F") is None
    assert fq.parse({"chart": {"result": None}}, "ES=F") is None
    body["chart"]["result"][0]["meta"]["regularMarketPrice"] = 0
    assert fq.parse(body, "ES=F") is None


def test_the_spark_never_outgrows_its_limit(monkeypatch):
    yf, head = YF(_et(23, 23, 55), btc_end=_et(24, 3, 10)), Header()
    now = _et(24, 0, 40)
    for i in range(60):
        head.price = 100 + i / 100
        out, rows = _read(now + timedelta(minutes=31 * i), yf, head, monkeypatch)
        if now + timedelta(minutes=31 * i) > _et(24, 9, 0):
            break
        assert 0 < len(rows["ES=F"]["spark"]) <= fq.SPARK_MAX
    assert rows["ES=F"]["spark"][-1] == rows["ES=F"]["pct"]


def test_the_module_calls_no_paid_vendor():
    code = (Path(fq.__file__)).read_text(encoding="utf-8")
    assert "uw_api" not in code and "polygon" not in code.lower()
