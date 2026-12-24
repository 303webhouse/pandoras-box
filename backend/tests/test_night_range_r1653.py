"""R-IV.1653(d): a night's high and low are served only for a whole night.

On 2026-12-24 Yahoo's futures bars stopped at midnight ET and came back at 9:45 AM without the hours
between. The range was rebuilt from 72 of the night's 186 bars and called complete. The loop's real
fetch() on made-up frames of that shape; no network.
"""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import ext_hours as eh
from stable_engine import futures_quote as fq
from tests.test_futures_quote_r1647 import Header, _clean, _read  # noqa: F401

ET = ZoneInfo("America/New_York")


def _et(d, hh, mm):
    return datetime(2026, 12, d, hh, mm, tzinfo=ET)


class Bars:
    """Five-minute bars at 100 (99.5 to 100.5) from the 22nd's open to `end`, but for the `holes`."""

    def __init__(self, end, holes=()):
        self.end, self.holes = end, list(holes)

    def frame(self, sym):
        idx = pd.date_range(_et(22, 9, 30), self.end, freq="5min")
        if sym != "BTC-USD":
            idx = [t for t in idx if not any(a <= t < b for a, b in self.holes)]
        c = pd.Series(100.0, index=pd.DatetimeIndex(idx).tz_convert("UTC"))
        return pd.DataFrame({"Close": c, "High": c + 0.5, "Low": c - 0.5})

    def download(self, syms, **kw):
        return None if kw.get("interval") == "1d" else pd.concat({s: self.frame(s) for s in syms}, axis=1)


def _range(out, sym="ES=F"):
    lv = out["levels"][sym]
    return lv["overnight_low"], lv["overnight_high"], lv["overnight_complete"]


NIGHT_GAP = (_et(24, 0, 0), _et(24, 9, 30))              # what Yahoo left out on 12-24


def _through_the_night(monkeypatch, start, prices=None):
    """The loop's reads every six minutes from `start` to 9:40 AM, the bars stopped at 11:55 PM."""
    yf, head, now = Bars(_et(23, 23, 55)), Header(100.0), start
    while now < _et(24, 9, 42):
        head.price = (prices or {}).get(now.strftime("%H"), 100.0)
        out, _ = _read(now, yf, head, monkeypatch)
        now += timedelta(minutes=6)
    return out


def test_the_prices_seen_in_the_night_outlive_the_bars_return(monkeypatch):
    seen = {"03": 103.0, "07": 97.0}
    assert _range(_through_the_night(monkeypatch, _et(24, 0, 30), seen)) == (97.0, 103.0, True)
    back = Bars(_et(24, 9, 55), [NIGHT_GAP])                                     # 10:10: the bars are back, the hours are not
    out, rows = _read(_et(24, 10, 10), back, Header(), monkeypatch)
    assert not fq._held["on"] and rows["ES=F"]["last"] == 100.0
    assert _range(out) == (97.0, 103.0, True) and out["levels"]["ES=F"]["overnight_mid"] == 100.0
    out, _ = _read(_et(24, 13, 0), Bars(_et(24, 12, 45), [NIGHT_GAP]), Header(), monkeypatch)
    assert _range(out) == (97.0, 103.0, True)                                    # and all day


def test_a_restart_in_the_night_leaves_the_range_out_and_says_which_hours(monkeypatch):
    out = _through_the_night(monkeypatch, _et(24, 3, 20))                        # nothing seen from midnight to 3:10
    lv = out["levels"]["ES=F"]
    assert _range(out) == (None, None, False) and lv["overnight_mid"] is None
    assert lv["overnight_reason"] == "no prices from 12:00 AM to 3:10 AM ET"
    out, _ = _read(_et(24, 9, 52), Bars(_et(24, 9, 40), [NIGHT_GAP]), Header(), monkeypatch)
    assert _range(out) == (None, None, False)


def test_a_start_after_the_night_does_not_call_six_hours_a_night(monkeypatch):
    """What the live page said on 12-24: 72 bars, complete."""
    out, _ = _read(_et(24, 9, 52), Bars(_et(24, 9, 40), [NIGHT_GAP]), Header(), monkeypatch)
    lv = out["levels"]["ES=F"]
    assert lv["overnight_bars"] == 72 and _range(out) == (None, None, False)
    assert lv["overnight_reason"] == "no prices from 12:00 AM to 9:30 AM ET"


def test_when_yahoo_fills_the_hours_in_the_range_comes_from_the_bars(monkeypatch):
    _through_the_night(monkeypatch, _et(24, 3, 20), {"05": 104.0})
    out, _ = _read(_et(24, 15, 0), Bars(_et(24, 12, 55)), Header(), monkeypatch)
    lv = out["levels"]["ES=F"]
    assert lv["overnight_bars"] == 186 and _range(out) == (99.5, 100.5, True) and lv["overnight_reason"] is None


def test_an_ordinary_evening_is_as_before(monkeypatch):
    out, _ = _read(_et(23, 22, 0), Bars(_et(23, 21, 45)), Header(), monkeypatch)
    assert _range(out) == (99.5, 100.5, False) and out["levels"]["ES=F"]["overnight_reason"] is None


def test_a_hole_of_an_hour_or_less_is_still_a_night(monkeypatch):
    for minutes, whole in ((55, True), (70, False)):
        gap = (_et(24, 2, 0), _et(24, 2, 0) + timedelta(minutes=minutes))
        out, _ = _read(_et(24, 10, 0), Bars(_et(24, 9, 45), [gap]), Header(), monkeypatch)
        assert (_range(out)[1] is not None) == whole, minutes


def test_the_next_night_starts_without_the_last_ones_prices(monkeypatch):
    fq._seen["ES=F"] = [(_et(23, 3, 0), 150.0), (_et(23, 20, 0), 101.0)]
    out, _ = _read(_et(23, 22, 0), Bars(_et(23, 21, 45), [(_et(23, 19, 50), _et(23, 20, 10))]), Header(), monkeypatch)
    assert _range(out) == (99.5, 101.0, False) and len(fq._seen["ES=F"]) == 1


def test_what_is_served_is_plain_and_the_etfs_carry_no_list(monkeypatch):
    out, _ = _read(_et(23, 20, 30), Bars(_et(23, 20, 15)), Header(), monkeypatch)
    json.dumps(out["levels"])
    json.dumps(eh._levels)
    assert eh._etf_levels and all(fq.NIGHT_AT not in lv for lv in [*eh._etf_levels.values(), *out["levels"].values()])


def test_the_phone_draws_no_bracket_for_a_night_that_is_not_whole(monkeypatch):
    from stable_engine import phone_levels, phone_screens
    out, rows = _read(_et(24, 9, 52), Bars(_et(24, 9, 40), [NIGHT_GAP]), Header(), monkeypatch)
    row = dict(rows["ES=F"], levels=eh.levels_for("ES=F"), bar_ts=rows["ES=F"]["bar_ts"].isoformat())
    assert set(phone_levels.night_bracket(700.0, row).values()) == {None}
    drawn = phone_screens.futures_screen({"futures": {"futures": [row]}}, _et(24, 9, 52).astimezone(timezone.utc))
    es = drawn["indexes"]["rows"][0]
    assert es["night_low"] is None and es["night_high"] is None and es["y_high"] is not None and es["last"] == 100.0
