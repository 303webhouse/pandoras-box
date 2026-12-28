"""R-IV.1678: the VIX's own bars from 3:15 ET, so the phone's tile moves before the open. ALL FIGURES MADE UP; no network."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from api import fear_price as fpr
from stable_engine import ext_hours as eh
from stable_engine import phone_home as ph

ET, UTC = ZoneInfo("America/New_York"), timezone.utc


def at(h, m=0, day=28):
    return datetime(2026, 12, day, h, m, tzinfo=ET)


@pytest.fixture(autouse=True)
def _clean():
    eh._vix.clear()
    eh.note_clear()
    ph.reset_for_tests()
    yield
    eh._vix.clear()
    eh.note_clear()
    ph.reset_for_tests()


# ── the read ────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("now,on", [
    (at(3, 14), False), (at(3, 15), True), (at(8), True), (at(12), True), (at(16, 44), True), (at(16, 45), False), (at(20), False),
    (at(8, 0, 25), False), (at(8, 0, 26), False), (at(13, 44, 24), True), (at(13, 45, 24), False)])      # Christmas, a Saturday, a half day
def test_it_rides_the_one_read_while_it_is_published(now, on):
    assert eh.vix_hours(now) is on and (eh.VIX in eh.request_plan(now)["intraday"]) is on
    assert eh.request_plan(now)["intraday"].count(eh.VIX) == int(on)


def frame(syms, end, vix=17.27, bars=6):
    idx = pd.DatetimeIndex([end - timedelta(minutes=5 * i) for i in range(bars)][::-1])
    out = pd.DataFrame({(s, "Close"): [100.0] * (bars - 1) + [vix if s == eh.VIX else 101.0] for s in syms}, index=idx)
    for s in syms:
        out[(s, "High")], out[(s, "Low")] = out[(s, "Close")], out[(s, "Close")]
    out.columns = pd.MultiIndex.from_tuples(out.columns)
    return out


class Yahoo:
    shared = type("S", (), {"_ERRORS": {}})

    def __init__(self, make):
        self.make, self.asked = make, []

    def download(self, syms, **kw):
        self.asked.append(list(syms))
        return self.make(syms) if kw["interval"] == "5m" else pd.DataFrame()


def test_the_loop_keeps_the_newest_bar_and_stores_no_row_for_it():
    now, end = at(8, 3).astimezone(UTC), at(7, 45)
    y = Yahoo(lambda syms: frame(syms, end))
    out = eh.fetch(now, y)
    assert len(y.asked[0]) == 16 and eh.VIX in y.asked[0]
    assert eh.vix_now() == {"last": 17.27, "day": "2026-12-28", "bar_ts": end.astimezone(UTC).isoformat(), "fetched_at": now.isoformat()}
    assert eh.VIX not in [r["symbol"] for r in out["rows"]]


def test_a_read_without_it_keeps_the_last_one_with_its_own_time():
    eh.fetch(at(8, 3).astimezone(UTC), Yahoo(lambda syms: frame(syms, at(7, 45))))
    eh.fetch(at(8, 9).astimezone(UTC), Yahoo(lambda syms: frame([s for s in syms if s != eh.VIX], at(7, 50))))
    assert eh.vix_now()["bar_ts"] == at(7, 45).astimezone(UTC).isoformat()
    assert eh.compute_vix(None, at(8)) is None and eh.compute_vix(pd.DataFrame(), at(8)) is None


# ── the tile ────────────────────────────────────────────────────────────────────────────────

HIST = {"VIX": {"prior_close": 14.82, "prior_date": "2026-12-24", "size": 1.0, "unit": "pts"}}


def fear(last=14.82, day="2026-12-24", read=None):
    return {"curve": {"tenors": ["9D", "1M", "3M", "6M"], "values": [11.7, last, 18.7, 21.1], "date": day}, "settled_close": day,
            "series_read_at": (read or at(16, 40, 24)).astimezone(UTC).isoformat(), "as_of": at(8).isoformat()}


def live(last=17.27, bar=None):
    bar = bar or at(7, 45)
    return {"last": last, "day": bar.date().isoformat(), "bar_ts": bar.astimezone(UTC).isoformat()}


def tile(now, fp=None, lv=None, regular=False):
    return ph.attach_usual(ph.vix_tile(fp if fp is not None else fear(), None, now.astimezone(UTC), lv, regular), {}, HIST)


def test_before_the_open_it_is_the_index_itself():
    t = tile(at(8, 3), lv=live())
    assert (t["state"], t["live"], t["last"], t["change_pts"], t["pct"]) == ("ok", True, 17.27, 2.45, 16.5)
    assert t["as_of"] == at(7, 45).astimezone(UTC).isoformat() and t["ud"] == 2.45 and t["key"] == "vix"
    assert t["curve"] is None and "curve_ratio" not in t                  # VIX3M is still Thursday's: no word from two days


def test_in_the_session_the_word_comes_back_with_the_newer_figure():
    t = tile(at(11), fear(17.0, "2026-12-28", at(10, 50)), live(18.9, at(10, 45)), regular=True)
    assert t["last"] == 18.9 and t["curve"]["word"] == "STRESS" and t["curve_ratio"] == round(18.9 / 18.7, 3)
    assert t["curve"]["values"] == [11.7, 18.9, 18.7, 21.1]


@pytest.mark.parametrize("now", [at(2), at(8), at(19), at(12, 0, 27)])
def test_without_a_fresh_bar_a_close_is_a_close(now):
    t = tile(now, lv=live(17.0, now - timedelta(minutes=46)))
    assert (t["state"], t["live"], t["last"]) == ("closed", False, 14.82) and t["curve"]["word"] == "CALM"
    assert "change_pts" not in t and t["pct"] is None and "ud" not in t   # never "0.0": a close is not measured against itself


def test_the_rest_before_the_open_is_no_gap_on_the_tile():
    t = tile(at(9, 50), lv=live(17.3, at(9, 10)), regular=True)           # Yahoo's first bar of the session comes at about 9:46
    assert (t["state"], t["live"], t["last"]) == ("ok", True, 17.3)


def test_after_the_close_the_days_change_stays():
    t = tile(at(19), fear(17.5, "2026-12-28", at(16, 40)))
    assert (t["state"], t["last"], t["change_pts"]) == ("closed", 17.5, 2.68)


def test_after_a_restart_before_the_open_the_curve_is_still_the_last_closes():
    # ^VIX has its daily row from 3:15 ET, so settled_close is already today; the curve is Thursday's.
    fp = dict(fear(), settled_close="2026-12-28")
    t = tile(at(8, 3), fp, live())
    assert t["last"] == 17.27 and t["curve"] is None
    t = tile(at(9, 40), fp, live(17.4, at(9, 20)), regular=True)
    assert t["last"] == 17.4 and t["curve"] is None                       # ten minutes after the open: no word from two days
    t = tile(at(8, 3), fp)
    assert (t["state"], t["last"], t["day"], t["as_of"]) == ("closed", 14.82, "2026-12-24", "2026-12-24")


def test_in_the_session_a_daily_read_must_be_of_today_and_fresh():
    t = tile(at(9, 32), fear(), regular=True)
    assert t["state"] == "stale" and t["as_of"] == "2026-12-24"                                              # Thursday's close, and it says THU
    assert tile(at(11), fear(17.0, "2026-12-28", at(10, 50)), regular=True)["state"] == "ok"
    assert tile(at(11), fear(17.0, "2026-12-28", at(10, 10)), regular=True)["state"] == "stale"


# ── the curve is one day's curve ─────────────────────────────────────────────────────────────

SERIES = {"^VIX9D": [12.8, 11.7, None], "^VIX": [15.3, 14.82, 17.27], "^VIX3M": [19.2, 18.7, None], "^VIX6M": [21.6, 21.1, None]}


@pytest.mark.parametrize("series,days,want", [
    (SERIES, ["2026-12-24", "2026-12-28"], ([11.7, 14.82, 18.7, 21.1], "2026-12-24")),                       # before the open
    ({k: v[:2] + [v[1] + 2] for k, v in SERIES.items()}, ["2026-12-24", "2026-12-28"], ([13.7, 16.82, 20.7, 23.1], "2026-12-28")),
    ({k: v[:2] for k, v in SERIES.items()}, ["2026-12-23", "2026-12-24"], ([11.7, 14.82, 18.7, 21.1], "2026-12-24")),
    (dict(SERIES, **{"^VIX6M": [21.6, None, None]}), ["2026-12-24", "2026-12-28"], ([11.7, 17.27, 18.7, 21.6], None)),      # never older than two rows
    (dict(SERIES, **{"^VIX6M": [21.6]}), ["2026-12-24", "2026-12-28"], ([11.7, 17.27, 18.7, 21.6], None)),
    (SERIES, [], ([11.7, 17.27, 18.7, 21.1], None)), ({}, [], ([None] * 4, None))])
def test_two_days_never_make_one_curve(series, days, want):
    assert fpr.curve_of_one_day(series, days) == want


def test_the_download_keeps_its_last_two_days(monkeypatch):
    import asyncio
    import sys
    import types
    idx = pd.to_datetime(["2026-12-23", "2026-12-24", "2026-12-28"])
    made = {(s, "Close"): SERIES.get(s, [100.0, 101.0, None]) for s in
            [i for _, i in fpr.fp.PAIRS] + [s for _, s in fpr.fp.CURVE] + ["^SKEW"] + [u for u, _ in fpr.fp.PAIRS]}
    made = pd.DataFrame(made, index=idx)
    made.columns = pd.MultiIndex.from_tuples(made.columns)
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=lambda *a, **k: made))

    async def none(_):
        return {}
    monkeypatch.setattr(fpr, "_straddle", none)
    fpr.reset_hold_for_tests()
    try:
        got = asyncio.run(fpr.get_fear_price())
        assert got["curve"]["date"] == "2026-12-24" and got["curve"]["values"] == [11.7, 14.82, 18.7, 21.1]
        assert got["settled_close"] == "2026-12-28" and got["gaps"][0]["implied"] == 17.3                    # those stay the newest
    finally:
        fpr.reset_hold_for_tests()
        fpr._LAST_DATES.clear()
        fpr._LAST_DAYS.clear()


def test_nothing_at_all_is_no_reading_and_the_bars_alone_are_enough():
    assert tile(at(8), {}, None)["state"] == "no_reading"
    t = tile(at(8, 3), {}, live())
    assert t["state"] == "ok" and t["last"] == 17.27 and t["curve"] is None


def test_the_build_asks_for_it():
    assert "vix_live" in ph._sources()
    src = {"index_strip": {"market_session": "pre_market", "indices": []}, "premium": fear(), "vix_live": live(), "usual": HIST}
    got = next(t for t in ph.tiles(src, {}, at(8, 3).astimezone(UTC)) if t.get("key") == "vix")
    assert got["live"] is True and got["change_pts"] == 2.45
