"""R-IV.1644 -- an SPY +2% alert is RECORDED, NOT ACTED ON. Nick, 2026-12-23: "Yes, kill the kill
switch" (read by SPINE as yes to that one rule). Every other trigger is unchanged, compared field
by field with the branch it came from. Made-up states only; Redis and the vendors are fakes."""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0])

from webhooks import circuit_breaker as CB  # noqa: E402
from bias_engine import composite as C  # noqa: E402

TIME_FIELDS = ("triggered_at",)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class FakeRedis:
    def __init__(self):
        self.kv = {}

    async def set(self, k, v):
        self.kv[k] = v

    async def setex(self, k, ttl, v):
        self.kv[k] = v

    async def get(self, k):
        return self.kv.get(k)


@pytest.fixture
def redis():
    r = FakeRedis()
    with patch("database.redis_client.get_redis_client", new=AsyncMock(return_value=r)):
        CB.reset_circuit_breaker()
        CB._LAST_RECORDED_ONLY.clear()
        yield r
    CB.reset_circuit_breaker()
    CB._LAST_RECORDED_ONLY.clear()


def _no_time(st):
    return {k: v for k, v in st.items() if k not in TIME_FIELDS}


def test_an_up_alert_with_nothing_armed_leaves_the_state_untouched_and_is_recorded(redis):
    before = CB.get_circuit_breaker_state()
    out = _run(CB.apply_circuit_breaker("spy_up_2pct"))
    assert CB.get_circuit_breaker_state() == before == out
    assert out["active"] is False and out["bias_floor"] is None and out["scoring_modifier"] == 1.0
    rec = CB.last_recorded_only()
    assert rec["trigger"] == "spy_up_2pct" and rec["note"] == "received, no action (R-IV.1644)"
    assert CB.REDIS_RECORDED_ONLY_KEY in redis.kv
    assert CB.REDIS_CIRCUIT_BREAKER_KEY not in redis.kv          # the state was not re-written


def test_an_up_alert_while_spy_down_1pct_is_armed_leaves_that_one_armed(redis):
    _run(CB.apply_circuit_breaker("spy_down_1pct"))
    armed = CB.get_circuit_breaker_state()
    _run(CB.apply_circuit_breaker("SPY_UP_2PCT"))
    assert CB.get_circuit_breaker_state() == armed
    assert armed["trigger"] == "spy_down_1pct" and armed["bias_cap"] == "MINOR_TORO"


# The four other triggers, field by field, as the branch this change sits on sets them.
EXPECTED = {
    "spy_down_1pct": {"active": True, "trigger": "spy_down_1pct", "bias_cap": "MINOR_TORO", "bias_floor": None,
                      "scoring_modifier": 0.9, "pending_reset": False, "pending_since": None, "decay_fade": 1.0,
                      "description": "SPY -1% intraday: Minor caution, cap bullish bias"},
    "spy_down_2pct": {"active": True, "trigger": "spy_down_2pct", "bias_cap": "LEAN_TORO", "bias_floor": "LEAN_URSA",
                      "scoring_modifier": 0.75, "pending_reset": False, "pending_since": None, "decay_fade": 1.0,
                      "description": "SPY -2% intraday: Major caution, force bearish lean"},
    "vix_spike": {"active": True, "trigger": "vix_spike", "bias_cap": "MINOR_TORO", "bias_floor": None,
                  "scoring_modifier": 0.85, "pending_reset": False, "pending_since": None, "decay_fade": 1.0,
                  "description": "VIX +15%: Heightened volatility, reduce bullish exposure"},
    "vix_extreme": {"active": True, "trigger": "vix_extreme", "bias_cap": "LEAN_TORO", "bias_floor": "MINOR_URSA",
                    "scoring_modifier": 0.7, "pending_reset": False, "pending_since": None, "decay_fade": 1.0,
                    "description": "VIX > 30: Extreme fear, force bearish stance"},
}


@pytest.mark.parametrize("trigger", sorted(EXPECTED))
def test_each_other_trigger_sets_the_same_state_as_before(redis, trigger):
    with patch.object(CB, "_send_discord_notification", new=AsyncMock()):
        st = _run(CB.apply_circuit_breaker(trigger))
    assert _no_time(st) == EXPECTED[trigger]
    assert st["triggered_at"]
    assert CB.REDIS_CIRCUIT_BREAKER_KEY in redis.kv


def test_spy_recovery_is_unchanged(redis):
    # Left exactly as it is (R-IV.1644(c)): with nothing armed it writes the all-clear words; while a
    # breaker is armed the no-downgrade guard keeps that breaker armed, as on the branch before.
    st = _run(CB.apply_circuit_breaker("spy_recovery"))
    assert st["active"] is False and st["description"] == "SPY back above prior close: All-clear signal"
    _run(CB.apply_circuit_breaker("spy_down_1pct"))
    st = _run(CB.apply_circuit_breaker("spy_recovery"))
    assert st["active"] is True and st["trigger"] == "spy_down_1pct"


def test_a_state_armed_by_spy_up_2pct_is_cleared_at_start_up(redis):
    import json
    redis.kv[CB.REDIS_CIRCUIT_BREAKER_KEY] = json.dumps({
        "active": True, "trigger": "spy_up_2pct", "triggered_at": "2026-12-01T15:00:00+00:00",
        "bias_cap": None, "bias_floor": "LEAN_URSA", "scoring_modifier": 1.1, "description": "old"})
    assert _run(CB.restore_circuit_breaker_state()) is True
    st = CB.get_circuit_breaker_state()
    assert st["active"] is False and st["bias_floor"] is None and "R-IV.1644" in st["description"]
    assert json.loads(redis.kv[CB.REDIS_CIRCUIT_BREAKER_KEY])["active"] is False


def test_a_state_armed_by_another_trigger_is_restored_as_before(redis):
    import json
    redis.kv[CB.REDIS_CIRCUIT_BREAKER_KEY] = json.dumps({
        "active": True, "trigger": "spy_down_2pct", "bias_cap": "LEAN_TORO", "bias_floor": "LEAN_URSA",
        "scoring_modifier": 0.75, "description": "kept"})
    assert _run(CB.restore_circuit_breaker_state()) is True
    st = CB.get_circuit_breaker_state()
    assert st["active"] is True and st["trigger"] == "spy_down_2pct" and st["description"] == "kept"


def test_the_word_stays_known_so_old_rows_still_read():
    assert CB.TRIGGER_SEVERITY["spy_up_2pct"] == 1
    assert "spy_up_2pct" in CB.TRIGGER_CLAIMS


def test_the_webhook_answers_and_schedules_no_rescore(redis):
    from fastapi import BackgroundTasks
    bt = BackgroundTasks()
    alert = CB.CircuitBreakerTrigger(trigger="spy_up_2pct", secret=None)
    with patch.object(CB, "validate_webhook_secret", return_value=None):
        res = _run(CB.receive_circuit_breaker_alert(alert, bt))
    assert res["status"] == "success" and res["action"] == "none"
    assert res["note"] == "received, no action (R-IV.1644)"
    assert bt.tasks == []                                       # no re-score, no recompute, no broadcast


def test_market_mix_keeps_its_word_with_every_factor_bullish_after_an_up_alert(redis):
    """compute_composite with every factor at +1.0 and the breaker untouched: the level is the
    same as with no alert at all, and the trail has no circuit_breaker stage."""
    now = datetime.utcnow()

    async def reading(fid):
        return C.FactorReading(factor_id=fid, score=1.0, signal="BULLISH", timestamp=now, source="test")

    def run():
        with patch.object(C, "get_latest_reading", new=reading), \
             patch.object(C, "count_bearish_shifts", new=AsyncMock(return_value=0)), \
             patch.object(C, "compute_rvol_modifier", new=AsyncMock(return_value=(1.0, {}))), \
             patch.object(C, "get_active_override", new=AsyncMock(return_value=None)), \
             patch.object(C, "get_cached_composite", new=AsyncMock(return_value=None)), \
             patch.object(C, "cache_composite", new=AsyncMock()), \
             patch.object(C, "log_composite", new=AsyncMock()), \
             patch.object(C, "send_alert", new=AsyncMock(), create=True), \
             patch.object(C, "broadcast_bias_update", new=AsyncMock(), create=True):
            return _run(C.compute_composite())

    plain = run()
    _run(CB.apply_circuit_breaker("spy_up_2pct"))
    after = run()
    assert after.bias_level == plain.bias_level
    assert after.composite_score == plain.composite_score
    assert plain.circuit_breaker is None and after.circuit_breaker is None
