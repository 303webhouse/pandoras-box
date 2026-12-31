"""R-IV.1649(c)1 and 3: bitcoin stays live at the weekend, and IWM's premium row is left out while
its index has no value.

Bitcoin never closes, but the loop rests while nothing else trades (from Friday 20:10 to Sunday 21:00
ET, since R-IV.1690), so its tile read late all weekend. In those hours it is read ALONE: one request on
the same 360 s clock. Nothing else in the rest hours changes. Every number here is made up; no test reaches Yahoo.
"""

import asyncio
import sys
import types
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stable_engine import ext_hours as eh  # noqa: E402

ET = ZoneInfo("America/New_York")


def et(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET)


SATURDAY = et(2026, 12, 19, 12, 0).astimezone(timezone.utc)
BARS = {et(2026, 12, 18, 15, 55): 100.0, et(2026, 12, 18, 20, 0): 101.0, et(2026, 12, 19, 11, 45): 104.0}


def frame(flat=False):
    idx = pd.DatetimeIndex([pd.Timestamp(t).tz_convert("UTC") for t in BARS])
    vals = list(BARS.values())
    one = pd.DataFrame({"High": vals, "Low": vals, "Close": vals}, index=idx)
    if flat:
        return one
    one.columns = pd.MultiIndex.from_tuples([("BTC-USD", c) for c in one.columns])
    return one


class FakeYF:
    def __init__(self, intra=None, exc=None):
        self.intra, self.exc, self.calls = intra, exc, []
        self.shared = types.SimpleNamespace(_ERRORS={})

    def download(self, syms, **kw):
        self.calls.append((list(syms), kw.get("interval")))
        if self.exc is not None:
            raise self.exc
        return self.intra


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(eh, "night_reads", lambda *a: pytest.fail("the night's reads were asked for"))
    monkeypatch.setattr(eh, "_levels", {"SPY": {"overnight_high": 5.0}})
    monkeypatch.setattr(eh, "_held", {"session": "x", "read_at": "y", "bars": {"SPY": "kept"}})
    monkeypatch.setattr(eh, "_levels_at", et(2026, 12, 18, 20, 0))
    monkeypatch.setattr(eh, "_credit", {"state": "ok"})
    monkeypatch.setattr(eh, "_daily_cache", {"session": None, "frame": None, "fetched_at": None})
    eh._backoff.update(level=0, until=None, last_hit=None)
    yield
    eh._backoff.update(level=0, until=None, last_hit=None)


# ── the read ─────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("flat", [False, True])
def test_bitcoin_alone_in_one_request(flat):
    yf = FakeYF(frame(flat))
    out = eh.fetch_crypto(now=SATURDAY, yf=yf)
    assert yf.calls == [(["BTC-USD"], "5m")]                         # one call, one symbol, no daily frame
    assert [r["symbol"] for r in out["rows"]] == ["BTC-USD"]         # store() leaves every other row alone
    r = out["rows"][0]
    assert r["kind"] == "crypto" and r["last"] == 104.0
    assert r["base"] == 100.0 and r["pct"] == 4.0 and r["base_session"] == date(2026, 12, 18)
    assert r["bar_ts"] == et(2026, 12, 19, 11, 45).astimezone(timezone.utc) and r["spark"] == [1.0, 4.0]
    assert out["fetched_at"] == SATURDAY


def test_nothing_else_the_module_holds_is_touched():
    eh.fetch_crypto(now=SATURDAY, yf=FakeYF(frame()))
    assert eh._levels == {"SPY": {"overnight_high": 5.0}} and eh._levels_at == et(2026, 12, 18, 20, 0)
    assert eh._credit == {"state": "ok"} and eh._daily_cache["fetched_at"] is None
    assert eh._held == {"session": "x", "read_at": "y", "bars": {"SPY": "kept"}}


def test_the_row_is_current_on_a_saturday_and_the_funds_are_closed():
    r = eh.fetch_crypto(now=SATURDAY, yf=FakeYF(frame()))["rows"][0]
    assert eh.row_state("BTC-USD", r["bar_ts"], SATURDAY) == "ok"
    assert eh.row_state("SPY", et(2026, 12, 18, 19, 55).astimezone(timezone.utc), SATURDAY) == "closed"


def test_a_rate_limit_backs_the_loop_off_and_an_empty_answer_stores_nothing():
    yf = FakeYF(exc=RuntimeError("Too Many Requests. Rate limited."))
    out = eh.fetch_crypto(now=SATURDAY, yf=yf)
    assert out["rows"] == [] and out["rate_limited"] is True and eh.backoff_active(SATURDAY)
    out = eh.fetch_crypto(now=SATURDAY, yf=yf)
    assert len(yf.calls) == 1 and out["backing_off"] is True         # nothing asked while backing off
    eh._backoff.update(level=0, until=None)
    assert eh.fetch_crypto(now=SATURDAY, yf=FakeYF(pd.DataFrame()))["rows"] == []


# ── the loop ─────────────────────────────────────────────────────────────────────────────────

def _tick(monkeypatch, now, state, mono):
    from jobs import stable_jobs as sj
    from stable_engine import world_indexes as wi
    seen = []

    async def record(name, fn, session_date=None):
        seen.append((name, fn.__name__))

    monkeypatch.setattr(sj, "_record", record)
    monkeypatch.setattr(wi, "fetch_due", lambda now, last: False)
    return asyncio.run(sj._ext_hours_tick(state, now, mono)), seen


def test_the_loop_reads_bitcoin_at_the_weekend_and_everything_in_the_week(monkeypatch):
    ran, seen = _tick(monkeypatch, SATURDAY, {}, 0.0)
    assert seen == [("ext_hours", "run_weekend_crypto")] and ran["crypto"] and not ran["ext_hours"]
    tuesday = et(2026, 12, 15, 11, 0).astimezone(timezone.utc)
    ran, seen = _tick(monkeypatch, tuesday, {}, 0.0)
    assert seen == [("ext_hours", "run_ext_hours")] and ran["ext_hours"] and not ran["crypto"]
    eh._backoff.update(level=1, until=et(2026, 12, 19, 13, 0).astimezone(timezone.utc))
    ran, seen = _tick(monkeypatch, SATURDAY, {}, 0.0)
    assert ran["held"] and seen == []


def test_the_rest_hours_edges():
    for t, everything in ((et(2026, 12, 18, 20, 9), True), (et(2026, 12, 18, 20, 10), False),
                          (et(2026, 12, 20, 20, 59), False), (et(2026, 12, 20, 21, 0), True)):
        assert eh.should_fetch(t) is everything, t


def test_ten_requests_an_hour(monkeypatch):
    state, n = {}, 0
    for minute in range(60):
        _, seen = _tick(monkeypatch, SATURDAY, state, minute * 60.0)
        n += len(seen)
    assert n == 10


def test_the_weekend_work_stores_what_the_bitcoin_read_returned(monkeypatch):
    from jobs import stable_jobs as sj
    stored = []
    monkeypatch.setattr(eh, "fetch_crypto", lambda: {"rows": [{"symbol": "BTC-USD", "pct": 4.0}], "base_session": "x"})
    monkeypatch.setattr(eh, "fetch", lambda *a, **k: pytest.fail("the whole read ran at the weekend"))
    monkeypatch.setattr(eh, "store", lambda result: stored.append([r["symbol"] for r in result["rows"]]) or 1)
    assert sj._weekend_crypto_work()["stored"] == 1 and stored == [["BTC-USD"]]


# ── (c)3: IWM's premium row ──────────────────────────────────────────────────────────────────

def _premium(**implied):
    from stable_engine import phone_screens as ps
    gaps = [{"ticker": t, "implied": implied[t], "realized": 20.0} for t in ("SPY", "QQQ", "IWM")]
    src = {"premium": {"gaps": gaps, "curve": {"tenors": ["1M"], "values": [15.0]}}}
    rows = ps.vol_screen(src, {"premium": {"state": "ok", "word": "PREMIUM CHEAP"}})["premium"]["rows"]
    return [(r["symbol"], r["state"]) for r in rows]


def test_iwm_is_left_out_while_its_index_has_no_value_and_comes_back_with_one():
    assert _premium(SPY=15.0, QQQ=21.0, IWM=None) == [("SPY", "ok"), ("QQQ", "ok")]
    assert _premium(SPY=15.0, QQQ=21.0, IWM=19.0) == [("SPY", "ok"), ("QQQ", "ok"), ("IWM", "ok")]


def test_spy_and_qqq_still_say_they_have_no_reading():
    assert _premium(SPY=None, QQQ=None, IWM=None) == [("SPY", "no_reading"), ("QQQ", "no_reading")]
