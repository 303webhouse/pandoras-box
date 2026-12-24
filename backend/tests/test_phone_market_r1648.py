"""R-IV.1648: FLOW's two market-wide cards. Rows are made up in the vendor's own documented shape
(api_spec.yaml); no network."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from stable_engine import phone_market as pm
from stable_engine import phone_screens as ps

ET, UTC = ZoneInfo("America/New_York"), timezone.utc


def _et(d, hh, mm, m=12, y=2026):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


@pytest.fixture(autouse=True)
def _clean():
    pm.reset_for_tests()
    ps.reset_for_tests()
    yield
    pm.reset_for_tests()


NET = {"data": [{"ticker": "AAA", "net_premium": "2.5e6"}, {"ticker": "BBB", "net_premium": 41e6},
                {"ticker": "CCC", "net_premium": "-1.8e6"}, {"ticker": "DDD", "net_premium": -33e6},
                {"ticker": "EEE", "net_premium": None}, {"ticker": "", "net_premium": 5e6}]}


def test_movers_are_the_five_and_five_furthest_from_zero():
    mv = pm.movers_from(NET)
    assert mv["up"] == [{"symbol": "BBB", "net": 41_000_000}, {"symbol": "AAA", "net": 2_500_000}]
    assert mv["down"] == [{"symbol": "DDD", "net": -33_000_000}, {"symbol": "CCC", "net": -1_800_000}]
    many = {"data": [{"ticker": "U%d" % i, "net_premium": i * 1e6} for i in range(1, 11)]
            + [{"ticker": "D%d" % i, "net_premium": -i * 1e6} for i in range(1, 11)]}
    mv = pm.movers_from(many)
    assert [r["symbol"] for r in mv["up"]] == ["U10", "U9", "U8", "U7", "U6"] and len(mv["down"]) == 5


@pytest.mark.parametrize("payload", [None, {}, {"data": []}, {"data": NET["data"][:2]}, {"data": "x"}])
def test_too_little_is_no_card(payload):
    assert pm.movers_from(payload) is None


def _c(sym="AAA", cp="C", vol=10_000, ask=9_000, bid=500, prem=4.1e6, change=8_000, legs=0, stock=0, strike=100,
       last="2026-12-23", curr="2026-12-24"):
    return {"option_symbol": "%s270115%s%08d" % (sym, cp, strike * 1000), "underlying_symbol": sym,
            "volume": vol, "prev_ask_volume": ask, "prev_bid_volume": bid, "prev_total_premium": str(prem),
            "oi_diff_plain": change, "prev_multi_leg_volume": legs, "prev_stock_multi_leg_volume": stock,
            "last_date": last, "curr_date": curr}


@pytest.mark.parametrize("kw,side,status", [
    ({}, "calls_bought", "opened"),
    ({"cp": "P", "ask": 500, "bid": 9_000}, "puts_sold", "opened"),
    ({"change": -4_000}, "calls_bought", "closed"),
    ({"cp": "P", "change": 1_000}, "puts_bought", "unclear"),
    ({"ask": 500, "bid": 9_000, "change": -9_000}, "calls_sold", "closed"),
])
def test_a_contract_in_words(kw, side, status):
    r = pm.print_row(_c(**kw))
    assert (r["side"], r["status"], r["premium"]) == (side, status, 4_100_000)


@pytest.mark.parametrize("kw", [{"legs": 9_000}, {"stock": 6_000}, {"ask": 5_000, "bid": 5_000}, {"prem": 4e5},
                                {"vol": 0}])
def test_what_is_not_one_clear_bet_is_left_out(kw):
    """The vendor's own documented example is a spread (32,762 of 33,177 as legs): never "calls bought"."""
    assert pm.print_row(_c(**kw)) is None


def test_the_four_largest_one_row_a_name_and_side():
    up = {"data": [_c("AAA", prem=4e6), _c("AAA", prem=9e6, strike=110), _c("BBB", cp="P", prem=3e6), _c("CCC", prem=2e6)]}
    down = {"data": [_c("DDD", prem=8e6, change=-9_000), _c("EEE", prem=1.5e6, change=-9_000), _c("AAA", prem=4e6)]}
    p = pm.prints_from(up, down)
    assert p["day"] == "2026-12-23" and p["for_day"] == "2026-12-24"
    assert [(r["symbol"], r["premium"], r["status"]) for r in p["rows"]] == [
        ("AAA", 9_000_000, "opened"), ("DDD", 8_000_000, "closed"), ("BBB", 3_000_000, "opened"), ("CCC", 2_000_000, "opened")]
    assert pm.prints_from(None, {"data": []}) is None


# ── when it reads ────────────────────────────────────────────────────────────

class Vendor:
    def __init__(self, curr="2026-12-24", last="2026-12-23", net=NET):
        self.calls, self.curr, self.last, self.net = [], curr, last, net

    async def __call__(self, path, params):
        self.calls.append((path, params.get("order")))
        if path == pm.MOVERS_PATH:
            return self.net
        return {"data": [_c("AAA", curr=self.curr, last=self.last)]}


def _go(v, start, end, step=timedelta(seconds=60)):
    """The Home loop's kick, minute by minute, with each read finishing before the next."""
    from stable_engine.sessions import REGULAR, session_at

    async def run():
        t = start
        while t <= end:
            now = t.astimezone(UTC)
            if pm.kick(now, session_at(now) == REGULAR):
                await pm._task
            t += step
    old, pm._get = pm._get, v
    try:
        asyncio.run(run())
    finally:
        pm._get = old


def test_a_whole_day_stays_far_under_its_budget():
    from integrations.uw_governor import FOREIGN_RESERVE_QUOTAS, TIER_BACKGROUND, effective_quota
    v = Vendor(curr="2026-12-22", last="2026-12-21")
    _go(v, _et(22, 0, 0), _et(22, 23, 59))
    movers = sum(p == pm.MOVERS_PATH for p, _ in v.calls)
    assert 78 <= movers <= 82 and sum(p == pm.PRINTS_PATH for p, _ in v.calls) == 2
    assert FOREIGN_RESERVE_QUOTAS[pm.CALLER_TAG] == (120, TIER_BACKGROUND)
    assert effective_quota(pm.CALLER_TAG, _et(22, 7, 30))[0] == 120                    # before the bell too


def test_after_the_close_it_is_read_once_more_and_then_rests():
    v = Vendor()
    _go(v, _et(23, 15, 50), _et(23, 23, 0))
    assert pm._state["movers_at"].astimezone(ET).strftime("%H:%M") == "16:05"
    n = len(v.calls)
    _go(v, _et(23, 23, 0), _et(24, 7, 0))
    assert len(v.calls) == n                                                            # nothing all night


def test_a_half_day_closes_at_one():
    v = Vendor()
    _go(v, _et(24, 12, 50), _et(24, 20, 0))
    assert pm._state["movers_at"].astimezone(ET).strftime("%H:%M") == "13:05"


def test_a_restart_at_night_reads_each_once():
    v = Vendor()
    _go(v, _et(24, 2, 0), _et(24, 6, 0))
    assert [p for p, _ in v.calls] == [pm.MOVERS_PATH, pm.PRINTS_PATH, pm.PRINTS_PATH]
    assert pm.current(_et(24, 6, 0), False)["movers"]["state"] == "closed"


def test_the_morning_is_asked_until_todays_open_interest_is_there_but_only_four_times():
    v = Vendor(curr="2026-12-23", last="2026-12-22")                                    # yesterday's still
    _go(v, _et(24, 7, 0), _et(24, 12, 0))
    assert sum(p == pm.PRINTS_PATH for p, _ in v.calls) == 2 * pm.PRINTS_TRIES
    assert pm.current(_et(24, 12, 0), True)["prints"]["day"] == "2026-12-22"            # held, with its own day


def test_a_refusal_keeps_what_is_held():
    _go(Vendor(), _et(23, 10, 0), _et(23, 10, 1))

    async def none(path, params):
        return None
    _go(none, _et(23, 10, 6), _et(23, 10, 40))
    cur = pm.current(_et(23, 10, 40).astimezone(UTC), True)
    assert cur["movers"]["state"] == "stale" and cur["movers"]["up"][0]["symbol"] == "BBB"


def test_a_raising_vendor_never_reaches_the_build():
    async def boom(path, params):
        raise RuntimeError("x")
    _go(boom, _et(23, 10, 0), _et(23, 10, 20))
    assert pm.current(_et(23, 10, 20), True) == {}


def test_a_running_read_is_not_started_twice():
    async def run():
        gate = asyncio.Event()

        async def slow(path, params):
            await gate.wait()
        old, pm._get = pm._get, slow
        try:
            now = _et(23, 10, 0).astimezone(UTC)
            assert pm.kick(now, True) is True
            await asyncio.sleep(0)
            assert pm.kick(now + timedelta(minutes=30), True) is False
            gate.set()
            await pm._task
        finally:
            pm._get = old
    asyncio.run(run())


# ── on the screen ────────────────────────────────────────────────────────────

def test_flow_prefers_the_whole_market_and_falls_back_to_the_twenty():
    rows = [{"ticker": "SPY", "net_bought": 30e6}, {"ticker": "NVDA", "net_bought": -40e6}]
    assert ps.flow_screen({}, rows, market={})["movers"]["universe"] == 2
    _go(Vendor(), _et(23, 10, 0), _et(23, 10, 0))
    held = pm.current(_et(23, 10, 1).astimezone(UTC), True)
    s = ps.flow_screen({}, rows, market=held)
    assert s["movers"]["up"][0]["symbol"] == "BBB" and "universe" not in s["movers"]
    assert s["prints"] == {"state": "ok", "day": "2026-12-23", "rows": [
        {"symbol": "AAA", "side": "calls_bought", "premium": 4_100_000, "status": "opened"}]}


@pytest.mark.parametrize("pct,ch,word", [
    (-3.0, -9.0, "CUSHION"), (-3.0, 6.0, "FALLING TOO"), (3.0, -4.0, "RISING TOO"), (3.0, 5.0, "FALLING"),
    (-3.0, 0.4, "FLAT"), (3.0, -0.9, "FLAT"), (-3.0, None, None),
])
def test_bonds_beside_a_big_move_down_and_up(pct, ch, word):
    assert ps.bonds_word(pct, ch) == word


def test_the_request_is_the_vendors_documented_one():
    import yaml
    spec = yaml.safe_load((Path(__file__).resolve().parents[2] / "api_spec.yaml").read_text(encoding="utf-8"))
    names = {p["name"] for p in spec["paths"][pm.MOVERS_PATH]["get"]["parameters"]}
    assert set(pm.MOVERS_PARAMS) <= names
    assert {"limit", "order"} <= {p["name"] for p in spec["paths"][pm.PRINTS_PATH]["get"]["parameters"]}
    kinds = spec["components"]["schemas"]["Single issue type"]["enum"]
    assert set(pm.MOVERS_PARAMS["issue_types[]"]) <= set(kinds)


def test_it_reads_no_table_and_no_book():
    from tests._srcscan import code_of_file
    code = code_of_file(Path(pm.__file__)).lower()
    for t in ("unified_positions", "triton_flow_shadow", "darkpool", "dark_pool", "option_quote", "select "):
        assert t not in code, t
