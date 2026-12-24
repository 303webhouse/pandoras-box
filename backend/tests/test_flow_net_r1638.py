"""R-IV.1638(i)5 -- the flow poller's buyer/seller net, and WHO MOVES THE TIDE's helper.

Made-up rows only. The vendor field names come from api_spec.yaml ("Flow per expiry").
"""
import asyncio
from unittest.mock import AsyncMock, patch

from jobs import uw_flow_poller as p


def _exp(cb, cs, pb, ps, **kw):
    r = {"call_premium": "100", "put_premium": "50", "call_volume": 10, "put_volume": 5,
         "call_premium_ask_side": str(cb), "call_premium_bid_side": str(cs),
         "put_premium_ask_side": str(pb), "put_premium_bid_side": str(ps)}
    r.update(kw)
    return r


def test_net_formula_and_legs_sum_across_expiries():
    out = p.sum_side_premiums([_exp(1000, 400, 300, 700), _exp(500, 100, 200, 100)])
    assert out == {"call_bought": 1500, "call_sold": 500, "put_bought": 500, "put_sold": 800,
                   "net_bought": (1500 - 500) - (500 - 800)}


def test_no_side_fields_is_none_not_zero():
    out = p.sum_side_premiums([{"call_premium": "5", "put_premium": "5"}])
    assert out == p.NO_SIDES and all(v is None for v in out.values())
    assert p.sum_side_premiums([]) == p.NO_SIDES
    assert p.sum_side_premiums(None) == p.NO_SIDES


def test_bad_values_skipped():
    out = p.sum_side_premiums([_exp("x", 0, 0, 0), _exp(10, 0, 0, 0)])
    assert out["call_bought"] == 10 and out["net_bought"] == 10


def _run(rows):
    async def fake(_t):
        return rows
    with patch("integrations.uw_api.get_flow_per_expiry", side_effect=fake), \
         patch("integrations.uw_api._get_regular_session_change", new=AsyncMock(return_value=None)):
        return asyncio.run(p.aggregate_ticker_flow("SPY"))


def test_existing_fields_unchanged_and_new_fields_added():
    base = _run([{"call_premium": "300", "put_premium": "100", "call_volume": 10, "put_volume": 5}])
    withsides = _run([_exp(1000, 400, 300, 700, call_premium="300", put_premium="100",
                           call_volume=10, put_volume=5)])
    new = {"call_bought", "call_sold", "put_bought", "put_sold", "net_bought"}
    assert new <= set(base) and all(base[k] is None for k in new)
    assert withsides["net_bought"] == 1000
    for k in set(base) - new:           # every pre-existing field is identical
        assert base[k] == withsides[k], k
    assert base["flow_sentiment"] == withsides["flow_sentiment"] == "BULLISH"


def test_build_flow_summary_is_untouched():
    row = _run([_exp(1000, 400, 300, 700)])
    assert "net_bought" not in p.build_flow_summary(row)


def _r(t, net):
    return {"ticker": t, "net_bought": net}


def test_tide_leaders_top_five_each_side_in_millions_and_covers():
    names = ["AAPL", "AMD", "AMZN", "AVGO", "FXI", "GOOGL", "HYG", "INTU", "ISRG", "IWM"]
    rows = [_r(t, (i - 5) * 1_000_000 + 500_000) for i, t in enumerate(names)]
    out = p.tide_leaders(rows)
    assert out["covers"] == 10 and out["label"] == "10 names"
    assert [x["ticker"] for x in out["bullish"]] == ["IWM", "ISRG", "INTU", "HYG", "GOOGL"]
    assert out["bullish"][0]["net_m"] == 4.5
    assert [x["ticker"] for x in out["bearish"]] == ["AAPL", "AMD", "AMZN", "AVGO", "FXI"]
    assert out["bearish"][0]["net_m"] == -4.5


def test_tide_leaders_side_never_crosses_and_none_not_counted():
    out = p.tide_leaders([_r("SPY", 2_000_000), _r("QQQ", None), _r("TLT", -1_000_000)])
    assert out["covers"] == 2
    assert [x["ticker"] for x in out["bullish"]] == ["SPY"]
    assert [x["ticker"] for x in out["bearish"]] == ["TLT"]


def test_tide_leaders_only_draws_from_the_fixed_public_universe():
    # a name outside the poller's universe (e.g. one that is only held) is dropped
    out = p.tide_leaders([_r("ZZZZ", 99_000_000), _r("SPY", 1_000_000)])
    assert out["covers"] == 1
    assert [x["ticker"] for x in out["bullish"]] == ["SPY"]
    # and the helper has no way to be handed positions: it imports none
    import inspect
    src = inspect.getsource(p.tide_leaders) + inspect.getsource(p.load_tide_rows)
    assert "position" not in src.replace("positions are never read", "")


def test_load_tide_rows_scopes_query_to_universe():
    seen = {}

    class Conn:
        async def fetch(self, sql, *a):
            seen["sql"], seen["args"] = sql, a
            return [{"ticker": "SPY", "net_bought": 1.0, "captured_at": None}]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Pool:
        def acquire(self):
            return Conn()

    rows = asyncio.run(p.load_tide_rows(Pool()))
    assert rows[0]["ticker"] == "SPY" and "ANY($2" in seen["sql"]
    assert set(seen["args"][1]) == set(p.FLOW_POLLER_TICKERS)
    assert asyncio.run(p.load_tide_rows(None)) == []
