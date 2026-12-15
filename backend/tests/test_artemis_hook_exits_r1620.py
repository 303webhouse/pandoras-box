"""R-IV.1620(b)2: Artemis's four silent exits are counted on /health.

On 12-14 the Artemis alerts were absent until 20:14Z and the tables could not say whether they
never arrived or arrived and were turned away: the model's rejection, the 60-second duplicate
check, the 2-hour dedup and the ADX filter each leave only a log line. Each now adds one count
to signals_freshness's hook_exits for the tradingview class, beside `received`.

Counts only. The counts are kept APART from the persistence counters, because any `rejected`
there turns the class flatline -- and the ADX filter turning away a choppy alert is correct
behaviour, not a failed write.
"""
from __future__ import annotations

import ast
import asyncio
import inspect

import pytest

from stable_engine import signals_freshness as sf
from webhooks import tradingview as tv


@pytest.fixture(autouse=True)
def clean_counters():
    sf._HOOK_EXITS.clear()
    sf._COUNTERS.clear()
    yield
    sf._HOOK_EXITS.clear()
    sf._COUNTERS.clear()


class _Req:
    def __init__(self, payload):
        self.headers = {}
        self._payload = payload

    async def json(self):
        return self._payload


class _Redis:
    def __init__(self, hit):
        self.hit = hit

    async def get(self, key):
        return "1" if self.hit else None

    async def set(self, *a, **k):
        return True


def _exits():
    return sf.hook_exits_snapshot().get("tradingview", {})


def _alert(adx):
    return tv.TradingViewAlert(ticker="SPY", strategy="Artemis", direction="LONG", adx=adx,
                               entry_price=100.0, stop_loss=99.0, target_1=102.0, timeframe="15")


def _patch_redis(monkeypatch, hit):
    import database.redis_client as rc

    async def get_client():
        return _Redis(hit)
    monkeypatch.setattr(rc, "get_redis_client", get_client)


def _patch_dedup(monkeypatch, dup):
    import utils.signal_dedup as sd

    async def is_dup(**kw):
        return dup
    monkeypatch.setattr(sd, "is_duplicate_signal", is_dup)


# ---------------------------------------------------------------- the counter itself

def test_counts_add_up_and_an_unknown_name_is_ignored():
    for name in ("received", "received", "adx_filtered", "no_such_exit"):
        sf.record_hook_exit("tradingview", name)
    assert _exits() == {"received": 2, "model_rejected": 0, "duplicate_60s": 0,
                        "dedup_2h": 0, "adx_filtered": 1}


def test_hook_exits_never_touch_the_persistence_counters():
    for name in sf.HOOK_EXITS:
        sf.record_hook_exit("tradingview", name)
    assert sf.counters_snapshot() == {}


def test_the_status_never_reads_the_hook_exits():
    src = inspect.getsource(sf._class_status)
    assert "hook_exit" not in src and "_HOOK_EXITS" not in src
    fn = next(n for n in ast.walk(ast.parse(inspect.getsource(sf)))
              if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef)
              and "hook_exits = hook_exits_snapshot()" in ast.unparse(n))
    body = ast.unparse(fn)
    # the only use of the snapshot is the report line beside the class
    assert body.count("hook_exits[cls]") == 1
    assert "classes[cls]['hook_exits'] = hook_exits[cls]" in body


# ---------------------------------------------------------------- the four exits

def test_the_model_rejection_is_counted_and_still_raises():
    with pytest.raises(Exception):
        asyncio.run(tv.receive_tradingview_alert(_Req({"strategy": "Artemis", "ticker": "SPY"})))
    assert _exits()["received"] == 1 and _exits()["model_rejected"] == 1


def test_the_60s_duplicate_is_counted(monkeypatch):
    _patch_redis(monkeypatch, hit=True)
    out = asyncio.run(tv.receive_tradingview_alert(
        _Req({"strategy": "Artemis", "ticker": "SPY", "direction": "LONG"})))
    assert out["status"] == "duplicate"
    assert _exits()["received"] == 1 and _exits()["duplicate_60s"] == 1


def test_the_2h_dedup_is_counted(monkeypatch):
    _patch_dedup(monkeypatch, dup=True)
    out = asyncio.run(tv.process_artemis_signal(_alert(30.0), None))
    assert out["reason"] == "duplicate_within_cooldown"
    assert _exits()["dedup_2h"] == 1 and _exits()["adx_filtered"] == 0


def test_the_adx_filter_is_counted_and_still_turns_the_alert_away(monkeypatch):
    _patch_dedup(monkeypatch, dup=False)
    out = asyncio.run(tv.process_artemis_signal(_alert(10.0), None))
    assert out["reason"] == "low_adx_choppy_regime"
    assert _exits()["adx_filtered"] == 1 and _exits()["dedup_2h"] == 0
    assert sf.counters_snapshot() == {}


def test_a_passing_alert_counts_no_exit(monkeypatch):
    _patch_dedup(monkeypatch, dup=False)
    sent = []

    async def stub(signal_data, source=None):
        sent.append(source)
    monkeypatch.setattr(tv, "_process_with_market_structure", stub)

    async def go():
        r = await tv.process_artemis_signal(_alert(30.0), None)
        await asyncio.sleep(0)
        return r
    asyncio.run(go())
    assert sent == ["tradingview"]
    assert not any(v for k, v in _exits().items())


def test_a_received_artemis_alert_still_reaches_its_handler(monkeypatch):
    _patch_redis(monkeypatch, hit=False)
    seen = []

    async def stub(alert, start_time):
        seen.append(alert.ticker)
        return {"status": "accepted"}
    monkeypatch.setattr(tv, "process_artemis_signal", stub)
    out = asyncio.run(tv.receive_tradingview_alert(
        _Req({"strategy": "Artemis", "ticker": "SPY", "direction": "LONG"})))
    assert out == {"status": "accepted"} and seen == ["SPY"]
    assert _exits()["received"] == 1
    assert sum(v for k, v in _exits().items() if k != "received") == 0


# ---------------------------------------------------------------- only Artemis is counted

@pytest.mark.parametrize("name,expected", [
    ("Artemis", True), ("artemis_flush", True), ("hub_sniper", True), ("HubSniper", True),
    ("sniper", True), ("Scout", False), ("artemis_scout", False), ("Holy_Grail", False),
    ("exhaustion", False), ("Phalanx", False), ("", False),
])
def test_only_alerts_routed_to_artemis_are_counted(name, expected):
    assert tv._routes_to_artemis(name.lower()) is expected


def test_another_strategy_counts_nothing(monkeypatch):
    _patch_redis(monkeypatch, hit=True)
    asyncio.run(tv.receive_tradingview_alert(
        _Req({"strategy": "Holy_Grail", "ticker": "SPY", "direction": "LONG"})))
    assert _exits() == {}
