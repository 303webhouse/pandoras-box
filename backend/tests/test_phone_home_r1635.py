"""Build 30 (R-IV.1635(d)) -- the phone's one Home read -- and the two defects of (g).

The REAL builder and section functions; the sources are fakes standing in for the route handlers
(made-up payloads in the handlers' own shapes). Every clock is fixed.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone

import pytest

from stable_engine import phone_home as ph

UTC = timezone.utc
NOW = datetime(2026, 12, 23, 18, 0, tzinfo=UTC)          # Wed, regular session
NIGHT = datetime(2026, 12, 24, 3, 0, tzinfo=UTC)         # Wed evening ET, closed


@pytest.fixture(autouse=True)
def _clean():
    ph.reset_for_tests()
    yield
    ph.reset_for_tests()


def _series(vals):
    return [{"ts": "2026-12-23T15:%02d:00+00:00" % i, "value": v} for i, v in enumerate(vals)]


def _payloads(session="regular"):
    strip_rows = [{"symbol": s, "value": v, "extra": px, "as_of": "2026-12-23T17:59:00+00:00",
                   "prior_close": pc, "reason": None}
                  for s, v, px, pc in (("SPY", 0.5, 734.2, 730.5), ("QQQ", 1.1, 677.0, 669.6),
                                       ("IWM", -0.2, 266.7, 267.2))]
    fut = [{"symbol": s, "last": l, "pct": p, "base_session": "2026-12-22",
            # ten minutes old at NOW, and at NIGHT: a late row is another tile (R-IV.1646(c)2-3)
            "bar_ts": "2026-12-23T17:45:00+00:00" if session == "regular" else "2026-12-24T02:45:00+00:00",
            "spark": list(range(40)), "reason": None}
           for s, l, p in (("SPY", 734.9, 0.09), ("QQQ", 675.0, 0.9), ("IWM", 266.0, -0.1),
                           ("USO", 78.12, -1.0))]
    return {
        "index_strip": {"indices": strip_rows, "as_of": "2026-12-23T17:59:00+00:00",
                        "market_session": session, "incoherent": []},
        "futures": {"futures": fut, "etfs": [], "session": "open", "data_delay_minutes": 0},
        "overnight": {"session": session, "lines": [{"symbol": "SPY", "state": "ok", "last": 735.0,
                                                     "pct": 0.1, "session": "overnight"}]},
        "fx": {"fx": [{"symbol": "DXY", "level": 106.3, "day_change_pct": 0.07,
                       "as_of": "2026-12-23T17:58:00+00:00", "series": _series([106.4, 106.3])}],
               "market_session": session},
        "breadth": {"breadth": {"pct_above_50dma": 45.8}, "metrics_date": "2026-12-21",
                    "regime_scope": "themed watchlist (249 names)", "flatline": False},
        "regime_strategy": {"available": True, "regime_key": "breakdown", "regime_label": "BREAKDOWN",
                            "held_sessions": 2, "settled_close": "2026-12-22", "as_of": "2026-12-22",
                            "data_freshness": {"stale": False},
                            "ma200_row": {"ma": 730.0, "pct": -1.0},
                            "ribbon": {"sessions": [{"label": "correction"}] * 38
                                       + [{"label": "breakdown"}] * 2}},
        "sectors": {"sectors": [{"symbol": "XL%d" % i, "series": _series([0.0, 0.5 + i * 0.01])}
                                for i in range(11)],
                    "as_of": "2026-12-23T17:59:00+00:00", "market_session": session},
        "tide": {"tide": {"net_call_premium": 150e6, "net_put_premium": -40e6},
                 "as_of": "2026-12-23T17:55:00+00:00", "market_session": session},
        "kill": {"kill_switch": {"active": False, "display_state": "CLEAR"},
                 "as_of": "2026-12-23T17:00:00+00:00"},
        "premium": {"headline": "PREMIUM CHEAP", "headline_lean": "notable",
                    "gaps": [{"ticker": "SPY", "pts": -5.1, "implied": 16.2, "realized": 21.3},
                             {"ticker": "QQQ", "pts": -9.2}, {"ticker": "IWM", "pts": None}],
                    "curve": {"tenors": ["9D", "1M", "3M", "6M"], "values": [12.7, 16.2, 18.4, 20.6]},
                    "settled_close": "2026-12-22", "as_of": "2026-12-23T17:00:00+00:00"},
        "crowd": {"headline": "CROWD BULLS CROWDED", "headline_lean": "notable",
                  "headline_basis": "1 at an extreme",
                  "rows": [{"key": "PUT/CALL", "pct": 3, "extreme": True},
                           {"key": "FUTURES", "pct": 60, "extreme": False}]},
        "yields": {"tenors": [{"tenor": "10Y", "series": "DGS10", "level_pct": 4.12,
                               "change_bp": -2.0, "as_of": "2026-12-22"}],
                   "intraday": {"tenors": {"10Y": {"bars": [{"t": i, "pct": 4.1 + i / 1000} for i in range(30)]}}}},
        "bias": {"bias_level": "TORO_MINOR", "composite_score": 0.257,
                 "factors": {"f%d" % i: {} for i in range(20)}, "active_factors": ["f%d" % i for i in range(16)],
                 "timestamp": "2026-12-23T17:30:00"},
        "trend": _trend_series(),
        "macro": [{"date": date(2026, 12, 23), "name": "old"},
                  {"date": date(2027, 1, 8), "name": "Nonfarm Payrolls"},
                  {"date": date(2027, 1, 27), "name": "FOMC Rate Decision"}],
    }


def _trend_series():
    from models.regime_inputs import Bar
    out = {}
    for t, prev, last in (("SPY", 100.0, 120.0), ("QQQ", 101.0, 80.0), ("IWM", 100.0, 100.5)):
        cs = [100.0] * 238 + [prev, last]     # flat at 100, then two closes away from it
        out[t] = [Bar(date(2026, 1, 1), c, c, c, c, 1) for c in cs]
    return out


def _sources(p, calls=None, fail=()):
    def mk(name):
        async def f():
            if calls is not None:
                calls.append(name)
            if name in fail:
                raise RuntimeError("boom")
            return p[name]
        return f
    return {n: mk(n) for n in p}


def _build(now=NOW, session="regular", **kw):
    return asyncio.run(ph.build(now=now, sources=_sources(_payloads(session), **kw)))


# ── the read itself ──────────────────────────────────────────────────────────────────────────

def test_before_the_first_build_it_answers_warming_never_a_figure():
    out = ph.current()
    assert out["state"] == "warming" and "calls" not in out and "tiles" not in out


def test_the_request_returns_the_held_copy_and_reads_nothing(monkeypatch):
    ph._snapshot = {"state": "ok", "built_at": NOW.isoformat(), "calls": {}}
    monkeypatch.setattr(ph, "_sources", lambda: (_ for _ in ()).throw(AssertionError("read")))
    from api.phone_home import get_phone_home
    out = asyncio.run(get_phone_home())
    assert out["state"] == "ok" and out["age_s"] is not None


def test_the_payload_is_small_and_has_every_section():
    out = _build()
    assert set(out) >= {"calls", "tiles", "tape", "next", "kill_switch", "built_at"}
    assert set(out["calls"]) == {"market_mix", "regime", "crowd", "premium"}
    assert len(out["tiles"]) == 9
    assert len(json.dumps(out).encode()) < 12 * 1024


def test_every_value_carries_a_state():
    out = _build()
    for c in out["calls"].values():
        assert c["state"] in (ph.OK, ph.STALE, ph.CLOSED, ph.NO_READING)
    for t in out["tiles"]:
        assert t["state"] in (ph.OK, ph.STALE, ph.CLOSED, ph.NO_READING)
        if t["state"] == ph.NO_READING:
            assert t["reason"]


def test_no_book_figure_and_no_book_source():
    assert not ({"positions", "balances", "book", "event_strip_full"} & set(ph._sources()))
    text = json.dumps(_build()).lower()
    for word in ("account", "unified_positions", "cost_basis", "pnl"):
        assert word not in text


# ── the four calls ───────────────────────────────────────────────────────────────────────────

def test_market_mix_is_the_desktop_dial():
    mm = _build()["calls"]["market_mix"]
    assert mm["word"] == "TORO MINOR" and mm["lean"] == "bull"
    assert mm["position"] == round((0.257 + 1) * 50)


def test_regime_has_word_run_settled_and_a_40_ribbon():
    rg = _build()["calls"]["regime"]
    assert rg["word"] == "BREAKDOWN" and rg["number"] == 2 and rg["settled"] == "2026-12-22"
    # R-IV.1638(f)1: the last 40 sessions (was 30 under R-IV.1635(d)3).
    assert len(rg["ribbon"]) == 40 and rg["ribbon"][-1] == "breakdown"
    assert rg["position"] == 20 and rg["lean"] == "bear" and rg["key"] == "breakdown"


def test_crowd_drops_the_prefix_and_uses_the_desktop_axis():
    cr = _build()["calls"]["crowd"]
    assert cr["word"] == "BULLS CROWDED"
    assert cr["positions"] == {"PUT/CALL": 97, "FUTURES": 60}
    assert cr["position"] == 97                        # the extreme row leads


def test_premium_uses_the_headlines_own_average():
    from models.fear_price_b5 import average_gap, headline
    pr = _build()["calls"]["premium"]
    avg, n, of = average_gap([-5.1, -9.2, None])
    assert pr["number"] == round(avg, 1) and (n, of) == (2, 3)
    assert ("%.1f points, 2 of 3" % -avg) in headline([-5.1, -9.2, None])[2]   # the same number
    assert pr["position"] == round(50 + 50 * avg / 10)


# ── tiles ────────────────────────────────────────────────────────────────────────────────────

def test_in_session_the_index_tiles_are_the_etfs():
    t = {x["name"]: x for x in _build()["tiles"]}
    assert t["S&P"]["symbol"] == "SPY" and t["S&P"]["pct"] == 0.5 and t["S&P"]["last"] == 734.2


def test_outside_the_session_they_are_the_same_funds_by_the_newest_read():
    t = {x["name"]: x for x in _build(now=NIGHT, session="closed")["tiles"]}
    assert (t["S&P"]["symbol"], t["S&P"]["last"], t["S&P"]["pct"]) == ("SPY", 735.0, 0.1)      # the overnight line's
    assert (t["Nasdaq"]["symbol"], t["Nasdaq"]["last"]) == ("QQQ", 675.0)                       # no read of it: the loop's
    assert len(t["S&P"]["spark"]) == len(t["Nasdaq"]["spark"]) == ph.SPARK_POINTS
    assert (t["Crude"]["symbol"], t["Crude"]["last"], t["Crude"]["pct"]) == ("USO", 78.12, -1.0)


def test_gold_and_bitcoin_say_why_when_missing():
    t = {x["name"]: x for x in _build()["tiles"]}
    assert t["Gold"]["state"] == ph.NO_READING and "not among the funds that were read" in t["Gold"]["reason"]
    # R-IV.1637(b)2: in the session credit takes bitcoin's tile; bitcoin has it outside.
    assert t["Credit"]["state"] == ph.NO_READING and "Bitcoin" not in t
    night = {x["name"]: x for x in _build(now=NIGHT, session="closed")["tiles"]}
    assert night["Bitcoin"]["state"] == ph.NO_READING and "Credit" not in night


def test_vix_10y_and_dollar():
    t = {x["name"]: x for x in _build()["tiles"]}
    assert t["VIX"]["last"] == 16.2
    assert t["10-year yield"]["last"] == 4.12 and t["10-year yield"]["change_bp"] == -2.0
    assert len(t["10-year yield"]["spark"]) == ph.SPARK_POINTS
    assert t["Dollar index"]["last"] == 106.3


# ── the tape ─────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("nc, np_, want", [
    (10e6, -10e6, "TWO-WAY"), (150e6, -40e6, "BULL FLOW"), (-40e6, 150e6, "BEAR FLOW"),
    (-40e6, -40e6, "PREMIUM SELLING"), (150e6, 10e6, "BULL FLOW"), (60e6, 10e6, "TWO-WAY"),
])
def test_the_tide_word_is_the_desktop_rule(nc, np_, want):
    assert ph.tide_word(nc, np_) == want


def test_the_tape():
    tp = _build()["tape"]
    assert tp["tide"]["word"] == "BULL FLOW" and tp["tide"]["net"] == 190000000
    assert tp["above_50dma"]["pct"] == 45.8 and tp["above_50dma"]["date"] == "2026-12-21"
    assert tp["sectors"]["of"] == 11


def test_sectors_beating_counts_strictly_above_spy():
    p = _payloads()
    got = ph.sectors_beating(p["sectors"], p["index_strip"])
    assert got["beating"] == 10 and got["of"] == 11     # XL0 ends at exactly SPY's 0.5


# ── next ─────────────────────────────────────────────────────────────────────────────────────

def test_next_macro_fed_and_opex():
    nx = _build()["next"]
    assert nx["macro"]["date"] == "2027-01-08" and nx["fed"]["date"] == "2027-01-27"
    assert nx["opex"]["date"] == "2027-01-15"


def test_the_half_day_and_the_holiday_in_words():
    early = ph.next_block([], None, datetime(2026, 12, 24, 14, 0, tzinfo=UTC))
    assert early["today"]["words"] == "closes 1:00 PM ET today"
    hol = ph.next_block([], None, datetime(2026, 12, 25, 14, 0, tzinfo=UTC))
    assert "holiday" in hol["today"]["words"]
    plain = ph.next_block([], None, NOW)
    assert plain["today"]["words"] is None


def test_the_kill_switch():
    assert _build()["kill_switch"]["display_state"] == "CLEAR"


# ── failure and load ─────────────────────────────────────────────────────────────────────────

def test_a_failed_source_says_so_and_the_rest_still_draw():
    out = _build(fail=("bias",))
    assert out["calls"]["market_mix"]["state"] == ph.NO_READING
    assert "bias" in out["calls"]["market_mix"]["reason"]
    assert out["calls"]["regime"]["state"] == ph.OK
    assert "bias" in out["source_errors"]


def test_slow_sources_are_not_re_read_inside_their_ttl():
    calls = []
    p = _payloads()
    asyncio.run(ph.build(now=NOW, sources=_sources(p, calls=calls)))
    first = list(calls)
    calls.clear()
    asyncio.run(ph.build(now=NOW, sources=_sources(p, calls=calls)))
    assert "macro" in first and "macro" not in calls and "regime_strategy" not in calls
    assert "index_strip" in calls and "futures" in calls      # the fast tiles every cycle


def test_the_route_is_registered_without_sign_in():
    from tests._srcscan import code_of_file
    import main
    code = code_of_file(main.__file__)
    assert "phone_home_router" in code and "_phone_home.loop()" in code
    from api import phone_home as route
    assert "Depends" not in code_of_file(route.__file__)


# ── (g)1: the weekly expiry from the calendar ────────────────────────────────────────────────

@pytest.mark.parametrize("d, want", [
    (date(2026, 12, 14), date(2026, 12, 18)),   # an ordinary week: its Friday
    (date(2026, 12, 21), date(2026, 12, 24)),   # Fri 12-25 is a holiday: Thu 12-24
    (date(2026, 12, 24), date(2026, 12, 24)),
    (date(2026, 12, 25), date(2026, 12, 31)),   # past this week's expiry; next week's Fri 01-01 is too
    (date(2026, 12, 28), date(2026, 12, 31)),
    (date(2027, 1, 4), date(2027, 1, 8)),
])
def test_the_weekly_expiry_skips_a_holiday_friday(d, want):
    from api.fear_price import _next_friday_on_or_after
    assert _next_friday_on_or_after(d) == want


# ── (g)2: the kill lamp reads the kill switch's own handler ─────────────────────────────────

def test_the_kill_lamp_is_read_through_the_kill_switch_handler():
    from tests._srcscan import code_of_file
    from api import regime_sections
    code = code_of_file(regime_sections.__file__)
    assert "from api.board_state import get_kill_switch" in code
    assert "lamps_block(kill_state=kill_state)" in code
    assert "lamps_block(kill_state=None)" not in code


def test_the_lamp_lights_with_a_state():
    from models import regime_sections_b8 as rs
    lamp = rs.lamps_block(kill_state="CLEAR")["kill"]
    assert lamp["available"] is True and lamp["state"] == "CLEAR"


# ── R-IV.1637(d): PREMIUM CHEAP is notable (teal), never bull ───────────────────────────────

def test_premium_cheap_and_rich_are_tagged_notable():
    from models.fear_price_b5 import headline
    word, lean, _ = headline([-6.0, -4.0])
    assert word == "PREMIUM CHEAP" and lean == "notable"
    assert headline([6.0, 4.0])[1] == "notable"         # RICH too (R-IV.1638(i)6)


# ── R-IV.1637(c): the small facts ──────────────────────────────────────────────────────────

def test_the_four_small_facts():
    c = _build()["calls"]
    assert c["market_mix"]["fact"]["words"] == "16 of 20 factors live"
    assert c["regime"]["fact"]["pct"] == round((734.2 / 730.0 - 1) * 100, 2)
    assert c["regime"]["fact"]["basis"].startswith("SPY now")
    assert c["crowd"]["fact"]["words"] == "1 of 2 gauges at the extreme"
    assert c["premium"]["fact"] == {"implied": 16.2, "realized": 21.3, "words": "SPY implied 16.2, realized 21.3"}


def test_premium_copies_the_served_headline_average():
    p = _payloads()
    p["premium"]["average_gap_pts"] = -7.2
    out = asyncio.run(ph.build(now=NOW, sources=_sources(p)))
    assert out["calls"]["premium"]["number"] == -7.2


def test_the_200_day_fact_without_a_live_price_names_the_close():
    p = _payloads()
    got = ph._ma200_fact(p["regime_strategy"], {"indices": []})
    assert got["pct"] == -1.0 and "settled close" in got["basis"]


# ── R-IV.1637(b)5 and (b)3 ─────────────────────────────────────────────────────────────────

def test_sector_rows_are_each_sectors_own_percent_and_spys():
    sec = _build()["tape"]["sectors"]
    assert sec["spy"] == 0.5 and len(sec["rows"]) == 11
    assert sec["rows"][0] == {"symbol": "XL10", "pct": 0.6}


def test_trend_squares_from_the_regime_cards_own_function():
    tr = _build()["trend"]
    spy, qqq = tr["rows"]["SPY"], tr["rows"]["QQQ"]
    assert spy["200"]["above"] is True and spy["200"]["changed"] is True
    assert qqq["20"]["above"] is False and qqq["20"]["changed"] is True
    from indicators.moving_averages import latest_moving_averages
    cs = [b.c for b in _trend_series()["SPY"]]
    assert spy["200"]["ma"] == round(latest_moving_averages(cs)["sma"]["200"], 2)


def test_trend_squares_say_why_when_short():
    from models.regime_inputs import Bar
    got = ph.trend_squares({"SPY": [Bar(date(2026, 1, 1), 1, 1, 1, 1, 1)] * 50}, None)
    assert got["rows"]["SPY"]["state"] == ph.NO_READING
    assert ph.trend_squares(None, "boom")["state"] == ph.NO_READING


def test_fear_price_serves_implied_realized_and_its_average():
    from tests._srcscan import code_of_file
    from api import fear_price
    code = code_of_file(fear_price.__file__)
    assert "'implied'" in code and "'realized'" in code and "'average_gap_pts'" in code


def test_a_funds_tile_names_its_base_from_the_feed():
    row = {"symbol": "SPY", "last": 1.0, "pct": 0.1, "base_session": "2026-12-24",
           "base_close_words": "1 PM ET", "minutes_late": 12, "bar_ts": "2026-12-24T19:00:00+00:00"}
    t = ph._tile_from_row("S&P", row, {}, NOW)
    assert t["from"] == "the 2026-12-24 1 PM ET close" and t["minutes_late"] == 12
    assert "4 PM" not in json.dumps(t)


# ── the vendor-backed read is not called every cycle (fear-price's uncached Yahoo download) ──

def _counting_sources(session, fail_premium=False):
    import asyncio as _a
    calls = {"premium": 0}

    async def v(x):
        return x

    async def premium():
        calls["premium"] += 1
        if fail_premium:
            raise RuntimeError("yahoo refused")
        return {"curve": {}, "gaps": []}

    src = {"index_strip": lambda: v({"market_session": session, "indices": []}), "premium": premium}
    return src, calls


@pytest.mark.parametrize("session,ttl", [("regular", 900), ("closed", 3600)])
def test_fear_price_is_read_at_most_once_per_ttl(monkeypatch, session, ttl):
    import asyncio as _a
    from stable_engine import phone_home as ph
    ph.reset_for_tests()
    src, calls = _counting_sources(session)
    clock = {"t": 1000.0}
    monkeypatch.setattr(ph.time, "monotonic", lambda: clock["t"])
    for _ in range(int(ttl / 15) - 1):            # one TTL's worth of 15-second cycles
        _a.run(ph.build(sources=src))
        clock["t"] += 15
    assert calls["premium"] == 1
    clock["t"] += 30
    _a.run(ph.build(sources=src))
    assert calls["premium"] == 2
    ph.reset_for_tests()


def test_a_failed_fear_price_read_waits_five_minutes_not_its_hour(monkeypatch):
    """With a reading held, a failure is asked again at five minutes, not at the end of its TTL (an
    hour outside the session). With nothing held it is sooner: test_phone_quick_retry_r1660."""
    import asyncio as _a
    from stable_engine import phone_home as ph
    ph.reset_for_tests()
    good, calls = _counting_sources("regular")
    clock = {"t": 1000.0}
    monkeypatch.setattr(ph.time, "monotonic", lambda: clock["t"])
    _a.run(ph.build(sources=good))                                  # one reading is held
    bad, calls = _counting_sources("regular", fail_premium=True)
    t0 = clock["t"] = 1000.0 + ph.PREMIUM_TTL_REGULAR_S + 1
    for _ in range(10):
        out = _a.run(ph.build(sources=bad))
        clock["t"] += 15
    assert calls["premium"] == 1 and "premium" in out["source_errors"]
    clock["t"] = t0 + ph.FAIL_RETRY_S - 1
    _a.run(ph.build(sources=bad))
    assert calls["premium"] == 1                                    # not a second early
    clock["t"] = t0 + ph.FAIL_RETRY_S
    _a.run(ph.build(sources=bad))
    assert calls["premium"] == 2                                    # asked again at five minutes
    ph.reset_for_tests()
