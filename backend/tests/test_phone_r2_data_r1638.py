"""Build 34 (R-IV.1638(f)-(i), R-IV.1637(b)4): the phone's levels, NEXT, the big-move alarm and the
seven screens. Made-up numbers only; no network, no database."""
import asyncio
import math
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from stable_engine import phone_levels as pl
from stable_engine import phone_screens as ps
from stable_engine import phone_home as ph

ET = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _clean():
    ph.reset_for_tests()
    yield
    ph.reset_for_tests()


def _et(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


# ── the word ─────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("p,word", [
    (106, "GAP UP"), (104, "ABOVE VALUE"), (102, "IN VALUE"), (100.5, "BELOW VALUE"), (98, "GAP DOWN"),
])
def test_where_word_with_value(p, word):
    assert pl.where_word(p, 99, 105, 101, 103) == word


@pytest.mark.parametrize("p,word", [(106, "ABOVE YESTERDAY"), (102, "INSIDE YESTERDAY"), (98, "BELOW YESTERDAY")])
def test_where_word_without_value(p, word):
    assert pl.where_word(p, 99, 105) == word


def test_no_price_no_word():
    assert pl.where_word(None, 99, 105) is None


# ── yesterday, value, bracket ───────────────────────────────────────────────────────────────

def test_yesterday_prefers_the_stored_bar_then_the_etf_bars():
    s = date(2026, 12, 22)
    bars = [{"date": s, "h": 105.0, "l": 99.0, "c": 104.0}]
    assert pl.yesterday_bar(s, bars, None)["source"] == "regime_daily_bars"
    lv = {"prior_rth_session": "2026-12-22", "prior_rth_high": 106.0, "prior_rth_low": 98.0,
          "prior_rth_close": 103.0}
    y = pl.yesterday_bar(s, [], lv)
    assert (y["high"], y["low"], y["close"]) == (106.0, 98.0, 103.0)
    assert pl.yesterday_bar(date(2026, 12, 23), [], lv) is None      # a different session is not used


def test_value_area_is_that_sessions_eod_snapshot_so_it_survives_the_bell():
    s = date(2026, 12, 22)
    ev = [{"alert_type": "eod_snapshot", "timestamp": _et(2026, 12, 22, 16, 0), "vah": 103, "val": 101, "poc": 102},
          {"alert_type": "vah_cross_above", "timestamp": _et(2026, 12, 23, 10, 0), "vah": 109, "val": 107, "poc": 108}]
    va = pl.value_area(ev, s)
    assert {k: va[k] for k in ("vah", "val", "poc", "late")} == {"vah": 103.0, "val": 101.0, "poc": 102.0, "late": False}
    # a session with no snapshot takes its newest reading, amber when long before the close
    va = pl.value_area(ev, date(2026, 12, 23))
    assert va["vah"] == 109.0 and va["late"] is True
    assert pl.value_area(ev, date(2026, 12, 21)) is None


def test_the_night_bracket_is_the_funds_own():
    fund = {"base": 700.0, "levels": {"overnight_low": 693.004, "overnight_high": 703.5, "overnight_mid": 698.252}}
    assert pl.night_bracket(fund) == {"on_low": 693.0, "on_high": 703.5, "on_mid": 698.25}
    assert set(pl.night_bracket({"base": 700.0, "levels": None}).values()) == set(pl.night_bracket(None).values()) == {None}


# ── range used, first hour ──────────────────────────────────────────────────────────────────

def _bars(n=16, c=100.0, tr=2.0):
    from datetime import timedelta
    d0 = date(2026, 11, 20)
    return [{"date": d0 + timedelta(days=i), "h": c + tr / 2, "l": c - tr / 2, "c": c} for i in range(n)]


def test_atr_needs_fourteen_true_ranges():
    assert pl.atr_pct(_bars(14)) is None
    assert pl.atr_pct(_bars(16)) == pytest.approx(2.0)


def test_range_used_counts_the_prior_close():
    fut = {"base": 100.0, "levels": {"today_rth_high": 100.5, "today_rth_low": 99.5}}
    assert pl.range_used_pct(fut, 2.0) == 50
    gap = {"base": 100.0, "levels": {"today_rth_high": 102.0, "today_rth_low": 101.0}}
    assert pl.range_used_pct(gap, 2.0) == 100                         # 100 -> 102 counts the gap


@pytest.mark.parametrize("now,alerts,word", [
    (_et(2026, 12, 23, 9, 0), [], None),
    (_et(2026, 12, 23, 10, 0), [], "FORMING"),
    (_et(2026, 12, 23, 11, 0), [], "INSIDE"),
    (_et(2026, 12, 23, 11, 0), ["ib_break_up"], "BROKE UP"),
    (_et(2026, 12, 23, 11, 0), ["ib_break_down"], "BROKE DOWN"),
    (_et(2026, 12, 23, 11, 0), ["ib_break_up", "ib_break_down"], "BOTH"),
])
def test_first_hour(now, alerts, word):
    ev = [{"alert_type": a, "timestamp": _et(2026, 12, 23, 10, 45)} for a in alerts]
    ev.append({"alert_type": "ib_break_down", "timestamp": _et(2026, 12, 22, 10, 45)})   # yesterday: ignored
    assert pl.first_hour(ev, now) == word


# ── NEXT ─────────────────────────────────────────────────────────────────────────────────────

# QUERY's term structure (SPY, iv_snapshots session 2026-12-23; file 20261224-0222Z) and its nine
# calendar-time figures. There is no 01-07 expiry, so 01-07 and 01-08 are one bar (R-IV.1641(c)3).
QUERY_IV = {"2026-12-24": 0.1073364266105835, "2026-12-28": 0.0716266128672581,
            "2026-12-29": 0.0832115403030135, "2026-12-30": 0.0929749860333479,
            "2026-12-31": 0.1062202335011523, "2027-01-04": 0.0985843027409004,
            "2027-01-05": 0.1030116088350612, "2027-01-06": 0.1065869641255326,
            "2027-01-08": 0.1153675860564433}       # full precision; QUERY's file prints 4 places
QUERY_SESSIONS = [date(2026, 12, 24), date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30),
                  date(2026, 12, 31), date(2027, 1, 4), date(2027, 1, 5), date(2027, 1, 6),
                  date(2027, 1, 7), date(2027, 1, 8)]
QUERY_CALENDAR = [0.562, 0.622, 0.660, 0.721, 0.903, 0.850, 0.764, 0.760, 1.215]


def test_session_bars_match_querys_nine_calendar_figures():
    term = [{"expiry": "2026-12-23", "volatility": 0.5}]               # expired: ignored
    term += [{"expiry": e, "volatility": v} for e, v in QUERY_IV.items()]
    bars = pl.session_bars(term, date(2026, 12, 23), QUERY_SESSIONS)
    assert len(bars) == 9
    assert [b["size_pct"] for b in bars] == pytest.approx(QUERY_CALENDAR, abs=0.001)
    assert bars[-1]["date"] == date(2027, 1, 7) and bars[-1]["joint_to"] == date(2027, 1, 8)
    assert all(b["joint_to"] is None for b in bars[:-1])


def test_a_negative_difference_is_a_dash_and_the_next_bar_still_draws():
    asof = date(2026, 12, 23)
    sess = [date(2026, 12, 24), date(2026, 12, 28), date(2026, 12, 29)]
    term = [{"expiry": "2026-12-24", "volatility": 0.30}, {"expiry": "2026-12-28", "volatility": 0.10},
            {"expiry": "2026-12-29", "volatility": 0.16}]
    z = [b["size_pct"] for b in pl.session_bars(term, asof, sess)]
    assert z[1] is None and z[2] is not None


def test_sessions_past_the_last_expiry_are_rows_without_a_figure():
    asof = date(2026, 12, 23)
    sess = [date(2026, 12, 24), date(2026, 12, 28)]
    bars = pl.session_bars([{"expiry": "2026-12-24", "volatility": 0.16}], asof, sess)
    assert bars[1] == {"date": date(2026, 12, 28), "joint_to": None, "size_pct": None}


def test_the_next_screen_carries_the_joint_bar():
    from datetime import datetime as _dtm, timezone as _tz
    term = {"session_date": date(2026, 12, 23),
            "rows": [{"expiry": e, "volatility": v} for e, v in QUERY_IV.items()]}
    out = ps.next_screen({"levels_in": {"term": term}}, {"events": []},
                         _dtm(2026, 12, 24, 3, 0, tzinfo=_tz.utc))
    days = out["days"]
    assert days[0]["kind"] == "half_day"
    joint = [d for d in days if "joint_to" in d]
    assert joint == [dict(joint[0], date="2027-01-07", joint_to="2027-01-08")]
    assert "2027-01-08" not in [d["date"] for d in days]


def test_usual_day_falls_back_to_the_prior_vix_close_and_says_so():
    hist = {"VIX": {"prior_close": 16.0, "prior_date": "2026-12-22", "size": 1.1, "unit": "points"}}
    t = ph.attach_usual({"name": "S&P", "pct": -0.5}, {}, hist)
    assert t["usual"]["rule"] == "vix"
    assert t["usual"]["size"] == pytest.approx(16.0 / math.sqrt(252), abs=1e-3)
    assert t["ud"] == pytest.approx(round(-0.5 / (16.0 / math.sqrt(252)), 2))
    t = ph.attach_usual({"name": "S&P", "pct": -0.5}, {"SPY": {"iv_30d": 0.16, "session_date": "2026-12-22"}}, hist)
    assert t["usual"]["rule"] == "options"
    t = ph.attach_usual({"name": "S&P", "pct": -0.5}, {}, {})
    assert t["usual"]["size"] is None and "ud" not in t


def test_notable_is_one_and_a_half_times_the_neighbours_middle():
    assert pl.notable_flags([0.5, 0.5, 0.8, 0.5]) == [False, False, True, False]
    assert pl.notable_flags([0.5, None, 0.5]) == [False, False, False]


# ── the alarm ────────────────────────────────────────────────────────────────────────────────

def test_alarm_needs_two_reads_on_and_two_off():
    assert ps.alarm_decide("regular", -1.0, -2.6) is False
    assert ps.alarm_decide("regular", -1.0, -2.6) is True
    assert ps.alarm_decide("regular", -1.0, -1.9) is True              # one read under 2.0
    assert ps.alarm_decide("regular", -1.0, -2.1) is True              # between: the run breaks
    assert ps.alarm_decide("regular", -1.0, -1.9) is True
    assert ps.alarm_decide("regular", -1.0, -1.9) is False


def test_alarm_fires_at_four_percent_whatever_a_usual_day_is_and_clears_at_a_session_change():
    ps.alarm_decide("overnight", 4.2, 0.9)
    assert ps.alarm_decide("overnight", 4.1, 0.9) is True
    assert ps.alarm_decide("regular", 4.1, 0.9) is False               # session change: off, run restarts


def test_alarm_outside_the_session_uses_one_and_a_half():
    ps.alarm_decide("overnight", -1.0, -1.6)
    assert ps.alarm_decide("overnight", -1.0, -1.6) is True


def test_alarm_block_words():
    ps.reset_for_tests()
    tiles = [{"key": "spx", "pct": -3.0, "ud": -3.5}, {"key": "vix", "curve_ratio": 1.04}]
    tape = {"sectors": {"rows": [{"pct": -0.8}] * 10 + [{"pct": 0.1}]}}
    src = {"index_strip": {"market_session": "regular"},
           "yields": {"intraday": {"tenors": {"30Y": {"change_bp": -6.0}}}}}
    ps.alarm_block(src, tiles, tape)
    a = ps.alarm_block(src, tiles, tape)
    assert a["on"] and a["side"] == "down" and a["what"] == "S&P" and a["usual_x"] == 3.5
    assert a["curve"]["word"] == "STRESS" and a["sectors"]["word"] == "ONE TRADE"
    assert a["bonds"]["word"] == "CUSHION"


# ── screens and the Home additions, end to end on made-up sources ────────────────────────────

def _sources():
    async def v(x):
        return x

    fut = {"futures": [
        {"symbol": "SPY", "last": 735.23, "base": 734.0, "pct": 0.167, "bar_ts": "2026-12-24T02:00:00+00:00",
         "minutes_late": 5.2, "spark": [0.0, 0.1, 0.2],
         "levels": {"overnight_low": 732.8, "overnight_high": 736.4, "overnight_mid": 734.6,
                    "prior_rth_low": 727.0, "prior_rth_high": 737.0}},
        {"symbol": "GLD", "last": 401.7, "base": 400.0, "pct": 0.418, "spark": list(range(100))},
    ], "etfs": [], "data_delay_minutes": 0, "market_session": "closed"}
    src = {
        "index_strip": {"market_session": "closed", "indices": [], "last_close_date": "2026-12-23"},
        "futures": fut, "overnight": {"lines": []}, "fx": {"fx": [{"symbol": "USDJPY", "level": 150.0,
                                                                   "day_change_pct": 0.1}]},
        "breadth": {"breadth": {"pct_above_20dma": 70.0, "pct_above_50dma": 45.0, "pct_above_200dma": 31.0},
                    "metrics_date": "2026-12-22"},
        "regime_strategy": None, "sectors": None, "tide": {"tide": None}, "kill": None,
        "premium": {"gaps": [{"ticker": "SPY", "implied": 16.2, "realized": 21.3}],
                    "curve": {"tenors": ["9D", "1M", "3M", "6M"], "values": [12.0, 15.0, 19.0, 21.0]}},
        "crowd": None, "yields": {"tenors": [{"tenor": "10Y", "level_pct": 5.0, "month_ago_pct": 4.9,
                                             "change_bp": 1.0, "as_of": "2026-12-22"}],
                                 "spreads": {"2s10s": {"bp": 17.0}}},
        "bias": None, "macro": [], "trend": None, "iv": {}, "usual": {}, "credit": None,
        "sections": {"credit": {"available": True, "bp": 347.0, "change_20d_bp": -5.0},
                     "rates": {"rows": [{"key": "real_10y", "available": True, "pct": 2.71, "change_20d_bp": 9.0}]},
                     "leadership": {"available": True, "rows": [{"name": "IWM/SPY", "available": True,
                                                                 "change_pct": -0.9}]}},
        "world": {"lines": [{"symbol": "^N225", "status": "open", "state": "ok", "pct": 0.5}]},
        "levels_in": {"bars": {"SPY": [{"date": date(2026, 12, 23), "h": 737.0, "l": 727.0, "c": 734.0}]},
                      "pythia": {"SPY": [{"alert_type": "eod_snapshot", "timestamp": _et(2026, 12, 23, 16, 0),
                                          "vah": 734.8, "val": 730.3, "poc": 733.0}]},
                      "term": {}},
    }
    return {k: (lambda x=x: v(x)) for k, x in src.items()}


def test_build_serves_the_screens_and_home_additions():
    now = datetime(2026, 12, 24, 2, 10, tzinfo=timezone.utc)          # Wed 21:10 ET
    payload = asyncio.run(ph.build(now=now, sources=_sources()))
    assert "r2" not in payload["source_errors"], payload["source_errors"]
    om = payload["open_map"]
    assert om["state"] == "ok" and om["y_date"] == "2026-12-23"
    assert om["now"] == 735.23                                         # the loop's own price of SPY
    assert om["word"] == "ABOVE VALUE" and om["on_low"] == 732.8
    assert payload["world"]["rows"][0] == {"name": "NIKKEI", "city": "Tokyo", "pct": 0.5, "open": True, "state": "ok"}
    assert payload["alarm"] == {"on": False}
    assert payload["tape"]["breadth"]["d20"] == 70.0
    for name in ph.SCREENS:
        s = ph.screen(name, now)
        assert s["state"] == "ok" and s["session"] == "closed"
        import json
        assert len(json.dumps(s)) < 20_000, name
    fut = ph.screen("futures", now)
    spy = fut["indexes"]["rows"][0]
    assert spy["symbol"] == "SPY" and spy["y_high"] == 737.0 and spy["night_low"] == 732.8
    gold = next(r for r in fut["others"]["rows"] if r["symbol"] == "GLD")
    assert len(gold["spark"]) == 40
    assert ph.screen("rates", now)["credit"]["bp"] == 347.0
    assert ph.screen("rates", now)["s2s10"]["word"] == "flat"
    assert ph.screen("sectors", now)["leads"]["rows"] == [{"key": "small", "value": -0.9}]
    assert ph.screen("vol", now)["premium"]["rows"][0]["implied"] == 16.2
    assert "movers" not in ph.screen("flow", now)
    # Build 35's three cards are on the screen; with no source read they say so, never a number.
    vol = ph.screen("vol", now)
    assert {k: vol[k]["state"] for k in ("exit_cost", "put_markup", "cheap_dear")} == {
        "exit_cost": "no_reading", "put_markup": "no_reading", "cheap_dear": "no_reading"}


def test_an_unknown_screen_and_a_cold_start():
    assert ph.screen("nope")["state"] == "unknown"
    assert ph.screen("futures")["state"] == "warming"


def test_the_screen_route_answers_from_memory():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.phone_home import router
    app = FastAPI()
    app.include_router(router, prefix="/api")
    r = TestClient(app).get("/api/phone/screen/levels")
    assert r.status_code == 200 and r.json()["state"] == "warming"


def test_no_phone_module_reads_a_registered_test_table():
    """R-IV.1638(k): nothing on this phone reads triton_flow_shadow, the dark-pool tables or the
    option-quote grids."""
    from pathlib import Path
    from tests._srcscan import code_of_file
    here = Path(__file__).resolve().parents[1] / "stable_engine"
    for f in ("phone_home.py", "phone_screens.py", "phone_levels.py", "usual_day.py"):
        code = code_of_file(here / f).lower()
        for t in ("triton_flow_shadow", "darkpool", "dark_pool", "option_quote_grid", "option_quote_capture"):
            assert t not in code, (f, t)


def test_movers_left_out_until_a_row_carries_the_net_then_five_and_five():
    assert "movers" not in ps.flow_screen({}, [])
    assert "movers" not in ps.flow_screen({}, [{"ticker": "SPY", "net_bought": None}])
    rows = [{"ticker": t, "net_bought": v} for t, v in
            [("SPY", 30e6), ("QQQ", 20e6), ("NVDA", -40e6), ("AAPL", -1e6), ("ZZZZ", 99e6)]]
    mv = ps.flow_screen({}, rows)["movers"]
    assert mv["up"][0] == {"symbol": "SPY", "net": 30_000_000}
    assert mv["down"][0]["symbol"] == "NVDA"
    assert all(r["symbol"] != "ZZZZ" for r in mv["up"])          # outside the public universe
    assert mv["universe"] == 4


def _ev(kind, y, m, d, hh, mm, vah=741.0, val=733.0):
    return {"alert_type": kind, "timestamp": _et(y, m, d, hh, mm), "vah": vah, "val": val, "poc": 737.0}


def test_value_area_prefers_the_close_snapshot_and_is_not_late():
    ev = [_ev("vah_cross_above", 2026, 12, 22, 15, 50, vah=1.0), _ev("eod_snapshot", 2026, 12, 22, 16, 0)]
    va = pl.value_area(ev, date(2026, 12, 22))
    assert va["vah"] == 741.0 and va["late"] is False


def test_half_day_takes_the_newest_reading_and_marks_it_late_past_30_minutes():
    # Thu 12-24 closes 13:00 ET. No snapshot at the close (as on 11-27).
    early = [_ev("ib_break_up", 2026, 12, 24, 10, 45), _ev("vah_cross_above", 2026, 12, 24, 11, 34, vah=742.0)]
    va = pl.value_area(early, date(2026, 12, 24))
    assert va["vah"] == 742.0 and va["late"] is True
    near = early + [_ev("val_cross_below", 2026, 12, 24, 12, 45, vah=743.0)]
    va = pl.value_area(near, date(2026, 12, 24))
    assert va["vah"] == 743.0 and va["late"] is False
