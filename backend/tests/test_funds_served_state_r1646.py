"""R-IV.1646(c): what a row is at the moment it is SERVED. On 2026-12-24 at 08:19Z every future's newest
bar was 23:55 ET and every row and tile was still served "ok", 200 minutes late. The funds that took the
futures' places (R-IV.1690) are judged the same way.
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
@pytest.mark.parametrize("sym,now,bar,want,why", [
    ("SPY", et(2026, 12, 16, 11, 0), et(2026, 12, 16, 10, 50), "ok", "an ordinary read"),
    ("SPY", et(2026, 12, 16, 11, 0), et(2026, 12, 16, 10, 25), "ok", "ended exactly 30 minutes ago"),
    ("SPY", et(2026, 12, 16, 11, 1), et(2026, 12, 16, 10, 25), "stale", "31 minutes"),
    ("SPY", et(2026, 12, 16, 16, 20), et(2026, 12, 16, 15, 55), "ok", "nothing traded since the bell"),
    # the hour in which nothing trades, and the reopening
    ("SPY", et(2026, 12, 16, 20, 20), et(2026, 12, 16, 19, 55), "ok", "the hour has just begun"),
    ("SPY", et(2026, 12, 16, 20, 45), et(2026, 12, 16, 19, 55), "closed", "8 to 9 PM ET"),
    ("SPY", et(2026, 12, 16, 21, 15), et(2026, 12, 16, 19, 55), "closed", "the first price cannot be here yet"),
    ("SPY", et(2026, 12, 16, 21, 21), et(2026, 12, 16, 19, 55), "stale", "it should be here by now"),
    # overnight: seven funds are read, silver and natural gas are not
    ("GLD", et(2026, 12, 17, 2, 0), et(2026, 12, 17, 1, 40), "ok", "read ten minutes ago"),
    ("GLD", et(2026, 12, 17, 2, 0), et(2026, 12, 16, 19, 55), "stale", "gold is read at night"),
    ("SLV", et(2026, 12, 17, 2, 0), et(2026, 12, 16, 19, 55), "closed", "silver is not"),
    ("UNG", et(2026, 12, 17, 4, 15), et(2026, 12, 16, 19, 55), "closed", "nor is gas, and its first bar needs time"),
    ("UNG", et(2026, 12, 17, 4, 21), et(2026, 12, 16, 19, 55), "stale", "it should be here by now"),
    # the weekend
    ("SPY", et(2026, 12, 18, 21, 30), et(2026, 12, 18, 19, 55), "closed", "Friday night"),
    ("SPY", et(2026, 12, 19, 12, 0), et(2026, 12, 18, 19, 55), "closed", "Saturday"),
    ("SPY", et(2026, 12, 20, 20, 59), et(2026, 12, 18, 19, 55), "closed", "Sunday before 9 PM"),
    ("SPY", et(2026, 12, 20, 21, 30), et(2026, 12, 18, 19, 55), "stale", "Sunday night, no price came"),
    # a holiday, a half day, and the evening before a holiday
    ("SPY", et(2026, 12, 25, 11, 0), et(2026, 12, 24, 16, 50), "closed", "Christmas Day"),
    ("SPY", et(2026, 12, 24, 13, 50), et(2026, 12, 24, 13, 25), "ok", "after the half day's bell"),
    ("SPY", et(2026, 12, 24, 13, 50), et(2026, 12, 24, 12, 55), "stale", "they trade on after it"),
    ("SPY", et(2026, 12, 24, 22, 0), et(2026, 12, 24, 19, 55), "closed", "and not that night"),
    ("SPY", et(2026, 12, 31, 22, 0), et(2026, 12, 31, 19, 55), "closed", "before 1 January"),
    ("SPY", et(2026, 11, 26, 21, 30), et(2026, 11, 25, 19, 55), "stale", "Thanksgiving night leads into Friday"),
])
def test_a_row_is_judged_as_it_is_served(sym, now, bar, want, why):
    assert eh.row_state(sym, bar, now) == want, why


def test_bitcoin_never_closes():
    sat = et(2026, 12, 19, 12, 0)
    assert eh.row_state("BTC-USD", sat - timedelta(minutes=15), sat) == "ok"
    assert eh.row_state("BTC-USD", sat - timedelta(hours=3), sat) == "stale"


def test_a_price_with_no_time_is_never_current():
    assert eh.row_state("SPY", None, et(2026, 12, 16, 11, 0)) == "stale"
    assert eh.row_state("SPY", None, et(2026, 12, 19, 11, 0)) == "closed"


# ── Home's tiles and MARKETS' rows follow it ─────────────────────────────────────────────────
LATE_NIGHT = et(2026, 12, 24, 3, 26)
MIDNIGHT_BAR = et(2026, 12, 23, 23, 55).astimezone(timezone.utc).isoformat()
FRESH_BAR = et(2026, 12, 24, 3, 10).astimezone(timezone.utc).isoformat()


def _fut(bar=MIDNIGHT_BAR, **levels):
    rows = [{"symbol": s, "last": p, "base": b, "pct": pc, "bar_ts": bar, "base_session": "2026-12-23", "spark": [0.0, 0.1]}
            for s, p, b, pc in (("SPY", 601.2, 600.0, 0.2), ("QQQ", 500.2, 500.0, 0.04), ("IWM", 250.3, 250.0, 0.12),
                                ("DIA", 451.0, 450.0, 0.222), ("USO", 79.35, 80.0, -0.813), ("GLD", 401.7, 400.0, 0.417),
                                ("BTC-USD", 91000.0, 90000.0, 1.111))]
    for r in rows:
        if r["symbol"] in levels:
            r["levels"] = levels[r["symbol"]]
    return {"futures": rows, "etfs": [], "data_delay_minutes": 0, "market_session": "overnight"}


def _line(sym="SPY", state="ok", **kw):
    return dict({"symbol": sym, "state": state, "last": 601.3, "pct": 0.2173, "base": 600.0, "base_date": "2026-12-23",
                 "price_at": et(2026, 12, 24, 3, 24).astimezone(timezone.utc).isoformat(), "session": "overnight"}, **kw)


NIGHT_STRIP = {"market_session": "overnight", "indices": []}


@pytest.mark.parametrize("fut,spark", [(_fut(), [0.0, 0.1]), (_fut(FRESH_BAR), [0.0, 0.1]), ({"futures": []}, []), (None, [])])
def test_the_newest_read_is_the_tile_with_the_path_since_the_close(fut, spark):
    t = ph.index_tile("S&P", "SPY", NIGHT_STRIP, fut, {"lines": [_line()]}, LATE_NIGHT)
    assert (t["state"], t["symbol"], t["last"], t["pct"], t["spark"]) == ("ok", "SPY", 601.3, 0.217, spark)
    assert t["from"] == "the 2026-12-23 close" and t["minutes_late"] == 2
    assert datetime.fromisoformat(t["as_of"]) == et(2026, 12, 24, 3, 24)


@pytest.mark.parametrize("line", [_line(state="stale"), _line(state="closed"), _line(state="no_reading", last=None), None])
def test_without_a_current_read_the_loops_own_row_stays_and_says_how_old_it_is(line):
    lines = {"lines": [line] if line else []}
    t = ph.index_tile("S&P", "SPY", NIGHT_STRIP, _fut(), lines, LATE_NIGHT)
    assert (t["state"], t["symbol"], t["last"]) == ("stale", "SPY", 601.2)
    assert ph.index_tile("S&P", "SPY", NIGHT_STRIP, _fut(FRESH_BAR), lines, LATE_NIGHT)["state"] == "ok"
    gone = {"futures": [dict(_fut()["futures"][0], last=None, base=None, pct=None, bar_ts=None, reason="the vendor returned no bars")]}
    t = ph.index_tile("S&P", "SPY", NIGHT_STRIP, gone, lines, LATE_NIGHT)
    assert t["state"] == "no_reading" and t.get("last") is None and t["reason"] == "the vendor returned no bars"


def test_while_nothing_trades_the_tile_is_closed():
    now = et(2026, 12, 16, 20, 45)
    fut = _fut(et(2026, 12, 16, 19, 55).astimezone(timezone.utc).isoformat())
    t = ph.index_tile("S&P", "SPY", {"market_session": "closed", "indices": []}, fut, {"lines": []}, now)
    assert (t["state"], t["symbol"]) == ("closed", "SPY")


def test_oil_and_gold_carry_their_funds_name_and_are_late_too_and_bitcoin_by_its_own_bar():
    fut = _fut()
    fut["futures"][-1]["bar_ts"] = FRESH_BAR
    src = {"index_strip": NIGHT_STRIP, "futures": fut, "overnight": {"lines": []}}
    by = {t["name"]: t for t in ph.tiles(src, {}, LATE_NIGHT)}
    assert [by[n]["state"] for n in ("Crude", "Gold", "Bitcoin")] == ["stale", "stale", "ok"]
    assert (by["Crude"]["symbol"], by["Crude"]["pct"], by["Gold"]["symbol"], by["Gold"]["pct"]) == ("USO", -0.813, "GLD", 0.417)


def test_the_markets_screen_uses_the_same_rule_and_the_dow_has_its_bar():
    lv = {"overnight_low": 449.0, "overnight_high": 452.0, "prior_rth_low": 448.0, "prior_rth_high": 453.0}
    out = ps.futures_screen({"futures": _fut(**{"DIA": lv})}, LATE_NIGHT)
    rows = {r["symbol"]: r for r in out["indexes"]["rows"] + out["others"]["rows"]}
    assert list(rows) == ["SPY", "QQQ", "IWM", "DIA", "USO", "GLD", "SLV", "UNG", "IEF", "BTC"]
    assert {rows[s]["state"] for s in ("SPY", "QQQ", "IWM", "DIA", "USO", "GLD", "BTC")} == {"stale"}
    assert rows["SLV"]["state"] == "no_reading"                            # not in this read
    assert (rows["DIA"]["night_low"], rows["DIA"]["y_high"]) == (449.0, 453.0)
    fresh = ps.futures_screen({"futures": _fut(FRESH_BAR)}, LATE_NIGHT)
    assert {r["state"] for r in fresh["indexes"]["rows"]} == {"ok"}
    assert "DIA" in eh.LEVEL_SYMBOLS and "minutes_late" not in out


# ── LEVELS and the open map: a price from the loop's row is as late as that row ─────────────
def _levels_src(fut, lines):
    return {"index_strip": NIGHT_STRIP, "futures": fut, "overnight": {"lines": lines},
            "levels_in": {"bars": {"SPY": [{"date": date(2026, 12, 23), "h": 605.0, "l": 595.0, "c": 600.0}]}, "pythia": {}, "term": {}}}


def test_levels_say_late_when_now_came_from_a_late_row():
    spy = ps.levels_rows(_levels_src(_fut(), []), LATE_NIGHT)[0]
    assert (spy["state"], spy["now"], spy["as_of"]) == ("stale", 601.2, MIDNIGHT_BAR)
    om = ps.open_map([spy])
    assert om["state"] == "stale" and om["as_of"] == MIDNIGHT_BAR and om["y_high"] == 605.0


def test_levels_stay_current_on_the_newest_read():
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
    assert [alarm(state="ok", symbol="SPY")["on"] for _ in range(2)] == [False, True]
    assert [alarm(state="stale")["on"] for _ in range(2)] == [True, False]


def test_the_alarm_names_what_it_read(alarm):
    alarm(state="ok", symbol="SPY")
    assert alarm(state="ok", symbol="SPY")["what"] == "S&P"
