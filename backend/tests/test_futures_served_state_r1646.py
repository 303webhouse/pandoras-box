"""R-IV.1646(c): what a futures row is at the moment it is SERVED. On 2026-12-24 at 08:19Z every
future's newest bar was 23:55 ET and every row and tile was still served "ok", 200 minutes late.
Made-up prices only; the clocks and holidays are the calendar's own."""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0])

from stable_engine import ext_hours as eh  # noqa: E402
from stable_engine import phone_home as ph  # noqa: E402
from stable_engine import phone_screens as ps  # noqa: E402

ET = ZoneInfo("America/New_York")


def et(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET)


# ── (c)2: ok, closed or stale ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("now,bar,want,why", [
    (et(2026, 12, 24, 3, 26), et(2026, 12, 23, 23, 55), "stale", "the night this was found"),
    (et(2026, 12, 16, 11, 0), et(2026, 12, 16, 10, 45), "ok", "the feed's normal ten minutes"),
    (et(2026, 12, 16, 11, 0), et(2026, 12, 16, 10, 25), "ok", "ended exactly 30 minutes ago"),
    (et(2026, 12, 16, 11, 1), et(2026, 12, 16, 10, 25), "stale", "31 minutes"),
    # the daily halt and the reopening
    (et(2026, 12, 16, 17, 29), et(2026, 12, 16, 16, 55), "ok", "the halt has just begun"),
    (et(2026, 12, 16, 17, 45), et(2026, 12, 16, 16, 55), "closed", "17:00 to 18:00 ET"),
    (et(2026, 12, 16, 18, 15), et(2026, 12, 16, 16, 55), "closed", "reopened, the first bar cannot be here yet"),
    (et(2026, 12, 16, 18, 21), et(2026, 12, 16, 16, 55), "stale", "it should be here by now"),
    # the weekend
    (et(2026, 12, 18, 17, 45), et(2026, 12, 18, 16, 55), "closed", "Friday after 17:00"),
    (et(2026, 12, 19, 12, 0), et(2026, 12, 18, 16, 55), "closed", "Saturday"),
    (et(2026, 12, 20, 17, 59), et(2026, 12, 18, 16, 55), "closed", "Sunday before 18:00"),
    (et(2026, 12, 20, 18, 30), et(2026, 12, 18, 16, 55), "stale", "Sunday night, no bar came"),
    # a full market holiday: closed, unless its short futures session is printing
    (et(2026, 1, 19, 11, 0), et(2026, 1, 19, 10, 45), "ok", "MLK Day, futures trade to 13:00"),
    (et(2026, 1, 19, 15, 0), et(2026, 1, 19, 12, 55), "closed", "MLK Day, after they stop"),
    (et(2026, 12, 25, 11, 0), et(2026, 12, 24, 13, 10), "closed", "Christmas Day"),
    # a half day, from 15 minutes after its 13:00 close
    (et(2026, 12, 24, 13, 14), et(2026, 12, 24, 12, 30), "stale", "one minute before"),
    (et(2026, 12, 24, 13, 50), et(2026, 12, 24, 13, 10), "closed", "after"),
    (et(2026, 12, 24, 19, 0), et(2026, 12, 24, 13, 10), "closed", "and that evening"),
    # the evenings futures do not reopen
    (et(2026, 12, 31, 19, 0), et(2026, 12, 31, 16, 55), "closed", "before 1 January"),
    (et(2026, 12, 31, 16, 30), et(2026, 12, 31, 15, 0), "stale", "but not that afternoon"),
    (et(2026, 4, 2, 19, 0), et(2026, 4, 2, 16, 55), "closed", "before Good Friday 2026"),
    (et(2027, 3, 25, 19, 0), et(2027, 3, 25, 16, 55), "closed", "before Good Friday 2027"),
    (et(2027, 12, 23, 19, 0), et(2027, 12, 23, 16, 55), "closed", "before Christmas as observed"),
    # and evenings before a holiday on which they do
    (et(2026, 1, 18, 19, 0), et(2026, 1, 16, 16, 55), "stale", "Sunday before MLK Day"),
    (et(2026, 11, 25, 19, 0), et(2026, 11, 25, 16, 55), "stale", "before Thanksgiving"),
])
def test_a_row_is_judged_as_it_is_served(now, bar, want, why):
    assert eh.row_state("ES=F", bar, now) == want, why


def test_bitcoin_never_closes():
    sat = et(2026, 12, 19, 12, 0)
    assert eh.row_state("BTC-USD", sat - timedelta(minutes=15), sat) == "ok"
    assert eh.row_state("BTC-USD", sat - timedelta(hours=3), sat) == "stale"


def test_a_price_with_no_time_is_never_current():
    assert eh.row_state("ES=F", None, et(2026, 12, 16, 11, 0)) == "stale"
    assert eh.row_state("ES=F", None, et(2026, 12, 19, 11, 0)) == "closed"


# ── Home's tiles and FUTURES' rows follow it ─────────────────────────────────────────────────
LATE_NIGHT = et(2026, 12, 24, 3, 26)
MIDNIGHT_BAR = et(2026, 12, 23, 23, 55).astimezone(timezone.utc).isoformat()
FRESH_BAR = et(2026, 12, 24, 3, 10).astimezone(timezone.utc).isoformat()


def _fut(bar=MIDNIGHT_BAR, **levels):
    rows = [{"symbol": s, "last": p, "base": b, "pct": pc, "bar_ts": bar, "base_session": "2026-12-23", "spark": [0.0, 0.1]}
            for s, p, b, pc in (("ES=F", 6012.0, 6000.0, 0.2), ("NQ=F", 25010.0, 25000.0, 0.04), ("RTY=F", 2503.0, 2500.0, 0.12),
                                ("YM=F", 45100.0, 45000.0, 0.222), ("CL=F", 61.0, 61.5, -0.813), ("GC=F", 2410.0, 2400.0, 0.417),
                                ("BTC-USD", 91000.0, 90000.0, 1.111))]
    for r in rows:
        if r["symbol"] in levels:
            r["levels"] = levels[r["symbol"]]
    return {"futures": rows, "etfs": [], "data_delay_minutes": 10, "market_session": "overnight"}


def _line(sym="SPY", state="ok", **kw):
    return dict({"symbol": sym, "state": state, "last": 601.3, "pct": 0.2173, "base": 600.0, "base_date": "2026-12-23",
                 "price_at": et(2026, 12, 24, 3, 24).astimezone(timezone.utc).isoformat(), "session": "overnight"}, **kw)


NIGHT_STRIP = {"market_session": "overnight", "indices": []}


def test_a_late_future_gives_its_tile_to_the_etfs_live_overnight_price():
    t = ph.index_tile("S&P", "SPY", "ES=F", NIGHT_STRIP, _fut(), {"lines": [_line()]}, LATE_NIGHT)
    assert (t["state"], t["symbol"], t["last"], t["pct"]) == ("ok", "SPY", 601.3, 0.217)
    assert t["from"] == "the 2026-12-23 close" and t["minutes_late"] == 2 and t["instead_of"] == "ES=F"
    assert datetime.fromisoformat(t["as_of"]) == et(2026, 12, 24, 3, 24)


@pytest.mark.parametrize("line", [_line(state="stale"), _line(state="no_reading", last=None), None])
def test_with_no_current_etf_price_the_late_future_stays_and_says_so(line):
    t = ph.index_tile("S&P", "SPY", "ES=F", NIGHT_STRIP, _fut(), {"lines": [line] if line else []}, LATE_NIGHT)
    assert (t["state"], t["symbol"], t["last"]) == ("stale", "ES=F", 6012.0)


def _gone():
    """Not one bar of any future, as Yahoo had it on 2026-12-31 from 0:05 ET; bitcoin came."""
    fut = _fut()
    for r in fut["futures"]:
        if r["symbol"] != "BTC-USD":
            r.update(last=None, base=None, pct=None, bar_ts=None, spark=[], reason="the vendor returned no bars")
    return fut


@pytest.mark.parametrize("fut", [_gone(), {"futures": [], "etfs": []}, None])
def test_a_future_without_a_single_bar_gives_its_tile_to_the_etf_too(fut):
    t = ph.index_tile("S&P", "SPY", "ES=F", NIGHT_STRIP, fut, {"lines": [_line()]}, LATE_NIGHT)
    assert (t["state"], t["symbol"], t["last"], t["pct"], t["instead_of"]) == ("ok", "SPY", 601.3, 0.217, "ES=F")
    assert datetime.fromisoformat(t["as_of"]) == et(2026, 12, 24, 3, 24)


@pytest.mark.parametrize("line", [_line(state="stale"), _line(state="closed"), _line(state="no_reading", last=None), None])
def test_with_no_current_etf_price_a_missing_future_says_no_reading(line):
    t = ph.index_tile("S&P", "SPY", "ES=F", NIGHT_STRIP, _gone(), {"lines": [line] if line else []}, LATE_NIGHT)
    assert t["state"] == "no_reading" and t.get("last") is None and t["reason"] == "the vendor returned no bars"


def test_the_three_tiles_move_and_oil_and_gold_stay_without_a_reading():
    src = {"index_strip": NIGHT_STRIP, "futures": _gone(),
           "overnight": {"lines": [_line("SPY"), _line("QQQ"), _line("IWM")]}}
    by = {t["name"]: (t["state"], t.get("symbol")) for t in ph.tiles(src, {}, LATE_NIGHT)}
    assert (by["S&P"], by["Nasdaq"], by["Russell"]) == (("ok", "SPY"), ("ok", "QQQ"), ("ok", "IWM"))
    assert (by["Crude"][0], by["Gold"][0]) == ("no_reading", "no_reading")


def test_a_current_future_keeps_its_tile():
    t = ph.index_tile("S&P", "SPY", "ES=F", NIGHT_STRIP, _fut(FRESH_BAR), {"lines": [_line()]}, LATE_NIGHT)
    assert (t["state"], t["symbol"]) == ("ok", "ES=F") and t["etf_overnight"]["last"] == 601.3


def test_in_the_halt_the_tile_is_closed_and_not_replaced():
    now = et(2026, 12, 16, 17, 45)
    fut = _fut(et(2026, 12, 16, 16, 55).astimezone(timezone.utc).isoformat())
    t = ph.index_tile("S&P", "SPY", "ES=F", {"market_session": "after_hours", "indices": []}, fut, {"lines": [_line()]}, now)
    assert (t["state"], t["symbol"]) == ("closed", "ES=F")


def test_oil_and_gold_are_late_too_and_bitcoin_by_its_own_bar():
    fut = _fut()
    fut["futures"][-1]["bar_ts"] = FRESH_BAR
    src = {"index_strip": NIGHT_STRIP, "futures": fut, "overnight": {"lines": []}}
    by = {t["name"]: t["state"] for t in ph.tiles(src, {}, LATE_NIGHT)}
    assert (by["Crude"], by["Gold"], by["Bitcoin"]) == ("stale", "stale", "ok")


def test_the_futures_screen_uses_the_same_rule_and_the_dow_has_its_bar():
    lv = {"overnight_low": 44900.0, "overnight_high": 45200.0, "prior_rth_low": 44800.0, "prior_rth_high": 45300.0}
    out = ps.futures_screen({"futures": _fut(**{"YM=F": lv})}, LATE_NIGHT)
    rows = {r["symbol"]: r for r in out["indexes"]["rows"] + out["others"]["rows"]}
    assert {rows[s]["state"] for s in ("ES", "NQ", "RTY", "YM", "CL", "GC", "BTC")} == {"stale"}
    assert rows["SI"]["state"] == "no_reading"                             # not in this read
    assert (rows["YM"]["night_low"], rows["YM"]["y_high"]) == (44900.0, 45300.0)
    fresh = ps.futures_screen({"futures": _fut(FRESH_BAR)}, LATE_NIGHT)
    assert {r["state"] for r in fresh["indexes"]["rows"]} == {"ok"}
    assert "YM=F" in eh.LEVEL_SYMBOLS


# ── LEVELS and the open map: a price taken from a future is as late as that future ───────────
def _levels_src(fut, lines):
    return {"index_strip": NIGHT_STRIP, "futures": fut, "overnight": {"lines": lines},
            "levels_in": {"bars": {"SPY": [{"date": date(2026, 12, 23), "h": 605.0, "l": 595.0, "c": 600.0}]}, "pythia": {}, "term": {}}}


def test_levels_say_late_when_now_came_from_a_late_future():
    spy = ps.levels_rows(_levels_src(_fut(), []), LATE_NIGHT)[0]
    assert (spy["state"], spy["now"], spy["as_of"]) == ("stale", 601.2, MIDNIGHT_BAR)
    om = ps.open_map([spy])
    assert om["state"] == "stale" and om["as_of"] == MIDNIGHT_BAR and om["y_high"] == 605.0


def test_levels_stay_current_on_the_etfs_own_price():
    spy = ps.levels_rows(_levels_src(_fut(), [_line()]), LATE_NIGHT)[0]
    assert (spy["state"], spy["now"]) == ("ok", 601.3) and ps.open_map([spy])["state"] == "ok"


# ── (c)4: the alarm ──────────────────────────────────────────────────────────────────────────
@pytest.fixture
def alarm():
    ps.reset_for_tests()
    yield lambda **t: ps.alarm_block({"index_strip": NIGHT_STRIP}, [dict({"key": "spx", "pct": -4.5, "ud": -3.0}, **t)], {})
    ps.reset_for_tests()


@pytest.mark.parametrize("state", ["stale", "closed", "no_reading"])
def test_the_alarm_never_switches_on_from_a_tile_that_is_not_ok(alarm, state):
    assert [alarm(state=state)["on"] for _ in range(4)] == [False] * 4


def test_it_switches_on_from_a_current_tile_and_off_when_the_tile_goes_late(alarm):
    assert [alarm(state="ok", symbol="ES=F")["on"] for _ in range(2)] == [False, True]
    assert [alarm(state="stale")["on"] for _ in range(2)] == [True, False]


def test_the_alarm_names_what_it_read(alarm):
    alarm(state="ok", symbol="SPY")
    assert alarm(state="ok", symbol="SPY")["what"] == "S&P"
    assert alarm(state="ok", symbol="ES=F")["what"] == "ES"
