"""R-IV.1595(c), build 12: a failed chart-indicators call says "not ready, pull again".

On 12-05 TA's hub_get_chart_indicators answered "no bars" twice minutes apart for a ticker UW
has years of bars for. "No bars" read as a fact about the ticker, while the code could not tell
a failed call from an empty answer, and an empty answer was cached for five minutes.

  1. a failed call (an HTTP error or timeout, an answer without a data list, an exception, or
     any governor sentinel) says "not ready: <why>; pull again", with not_ready, retry_after_s
     and process_uptime_s -- and the sentinel's own reason travels with it;
  2. "no bars" only for a real empty list, worded as what the source said;
  3. an empty list is not cached; a real one still is;
  4. get_ohlc names failures only for the caller that asks (name_failures); every other
     caller still gets None, so the sector refresh and get_daily_bars_uw are unchanged;
  5. the daily-limit breaker's wait runs to UW's 20:00 ET reset;
  6. the governor's comment no longer says a restart keeps the breaker.
"""
from __future__ import annotations

import ast
import inspect
import pathlib
from datetime import datetime, timezone

import pytest

_BACKEND = pathlib.Path(__file__).resolve().parents[1]


def _wire(monkeypatch, resp=None, raises=None):
    """`_uw_request` answers `resp` (or raises); the cache starts empty and records writes."""
    from integrations import uw_api

    writes = []

    async def cache_get(cat, key):
        return None

    async def cache_set(cat, key, value):
        writes.append((cat, key, value))

    async def req(path, params=None, caller="untagged"):
        if raises:
            raise raises
        return resp

    monkeypatch.setattr(uw_api, "cache_get", cache_get)
    monkeypatch.setattr(uw_api, "cache_set", cache_set)
    monkeypatch.setattr(uw_api, "_uw_request", req)
    return writes


def _bars(n=260):
    out = []
    for i in range(n):
        d = datetime(2025, 1, 1, tzinfo=timezone.utc).toordinal() + i
        day = datetime.fromordinal(d).date().isoformat()
        c = 100 + i * 0.1
        out.append({"date": day, "market_time": "r", "open": c, "high": c + 1, "low": c - 1,
                    "close": c, "volume": 1000, "total_volume": 1000})
    return list(reversed(out))         # UW serves newest-first


# --------------------------------------------------------------------------------------------
# 1 and 2: what the tool says
# --------------------------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("resp,code", [(None, "UPSTREAM_ERROR"), ({"nodata": 1}, "NO_DATA_KEY"),
                                       ({"data": {"x": 1}}, "NO_DATA_KEY")])
async def test_a_failed_call_is_not_ready_with_its_reason_and_a_retry(monkeypatch, resp, code):
    from services.read_only import chart_indicators as ci

    _wire(monkeypatch, resp=resp)
    out = await ci.get_chart_indicators("IBIT")
    d = out["data"]
    assert out["status"] == "unavailable"
    assert d["warnings"][0].startswith("not ready: the bar source did not answer (%s" % code)
    assert d["warnings"][0].endswith("; pull again")
    assert d["not_ready"] is True and d["retry_after_s"] == ci.RETRY_AFTER_S == 30
    assert isinstance(d["process_uptime_s"], int) and d["process_uptime_s"] >= 0
    assert "no bars" not in d["warnings"][0] and "no daily bars" not in d["warnings"][0]


@pytest.mark.asyncio
async def test_an_exception_is_not_ready_and_names_the_exception(monkeypatch):
    from services.read_only import chart_indicators as ci

    _wire(monkeypatch, raises=TimeoutError())
    d = (await ci.get_chart_indicators("IBIT"))["data"]
    assert d["warnings"][0] == "not ready: the bar fetch raised TimeoutError; pull again"
    assert d["not_ready"] is True and d["retry_after_s"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("reason,detail", [("RATE_LIMITED", None), ("CIRCUIT_OPEN", None),
                                           ("QUOTA_BLOCKED", "chart_indicators over its share")])
async def test_a_governor_sentinel_keeps_its_own_reason(monkeypatch, reason, detail):
    from integrations.uw_governor import UWUnavailable
    from services.read_only import chart_indicators as ci

    _wire(monkeypatch, resp=UWUnavailable(reason, caller="chart_indicators", detail=detail))
    w = (await ci.get_chart_indicators("IBIT"))["data"]["warnings"][0]
    assert w == "not ready: the bar source did not answer (%s%s); pull again" % (
        reason, ": " + detail if detail else "")
    assert "quota/circuit/rate-limit" not in w


@pytest.mark.asyncio
async def test_no_bars_only_for_a_real_empty_list(monkeypatch):
    from services.read_only import chart_indicators as ci

    _wire(monkeypatch, resp={"data": []})
    d = (await ci.get_chart_indicators("IBIT"))["data"]
    assert d["warnings"] == ["the source returned no daily bars for IBIT"]
    assert "not_ready" not in d and "retry_after_s" not in d


@pytest.mark.asyncio
async def test_real_bars_still_compute(monkeypatch):
    from services.read_only import chart_indicators as ci

    _wire(monkeypatch, resp={"data": _bars()})
    out = await ci.get_chart_indicators("IBIT")
    assert out["data"]["bar_count"] == 260 and "not_ready" not in out["data"]


def test_the_hub_summary_says_not_ready_and_when():
    from hub_mcp.tools.chart_indicators import _summary

    s = _summary({"ticker": "IBIT", "bar_count": 0, "not_ready": True, "retry_after_s": 30,
                  "warnings": ["not ready: the bar source did not answer (UPSTREAM_ERROR: the "
                               "call failed: an HTTP error or a timeout); pull again"]})
    assert s == ("IBIT daily: not ready, pull again in 30 s (the bar source did not answer "
                 "(UPSTREAM_ERROR: the call failed: an HTTP error or a timeout)).")
    assert _summary({"ticker": "IBIT", "bar_count": 0,
                     "warnings": ["the source returned no daily bars for IBIT"]}) \
        == "IBIT daily: unavailable (the source returned no daily bars for IBIT)."


# --------------------------------------------------------------------------------------------
# 3. the cache
# --------------------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_an_empty_list_is_not_cached_and_real_bars_are(monkeypatch):
    from integrations import uw_api

    writes = _wire(monkeypatch, resp={"data": []})
    assert await uw_api.get_ohlc("IBIT", "1d", 420, caller="chart_indicators") == []
    assert writes == []
    writes = _wire(monkeypatch, resp={"data": _bars(5)})
    out = await uw_api.get_ohlc("IBIT", "1d", 420, caller="chart_indicators")
    assert len(writes) == 1 and writes[0][0] == "ohlc"
    assert [b["date"] for b in out] == sorted(b["date"] for b in out)


# --------------------------------------------------------------------------------------------
# 4. only the asking caller sees a named failure
# --------------------------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("resp", [None, {"nodata": 1}, {"data": {"x": 1}}])
async def test_other_callers_still_get_none_for_a_failure(monkeypatch, resp):
    from integrations import uw_api
    from integrations.uw_governor import is_unavailable

    _wire(monkeypatch, resp=resp)
    assert await uw_api.get_ohlc("IBIT", "1d", 35, caller="ohlc_sector") is None
    named = await uw_api.get_ohlc("IBIT", "1d", 35, caller="chart_indicators", name_failures=True)
    assert is_unavailable(named) and not named


def test_only_the_chart_indicators_ask_for_named_failures():
    """A LOCATOR on code (AST, so prose cannot satisfy it): across backend/, the one call
    passing name_failures is chart_indicators' own."""
    found = []
    for py in _BACKEND.rglob("*.py"):
        if "tests" in py.parts:
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and any(k.arg == "name_failures" for k in n.keywords):
                found.append(py.relative_to(_BACKEND).as_posix())
    assert found == ["services/read_only/chart_indicators.py"], found


# --------------------------------------------------------------------------------------------
# 5. the breaker's wait
# --------------------------------------------------------------------------------------------
def test_the_breaker_waits_to_the_20_et_reset():
    from integrations.uw_governor import BREAKER_TRIPPED
    from services.read_only import chart_indicators as ci

    # 2026-12-07 14:00 ET (EST, UTC-5) -> 6 h to 20:00 ET.
    assert ci._retry_after_s(BREAKER_TRIPPED, datetime(2026, 12, 7, 19, 0, tzinfo=timezone.utc)) == 6 * 3600
    # 21:00 ET -> the NEXT day's 20:00, 23 h away.
    assert ci._retry_after_s(BREAKER_TRIPPED, datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc)) == 23 * 3600
    assert ci._retry_after_s("RATE_LIMITED") == 30 and ci._retry_after_s(None) == 30


@pytest.mark.asyncio
async def test_a_tripped_breaker_carries_the_long_wait(monkeypatch):
    from integrations.uw_governor import BREAKER_TRIPPED, UWUnavailable
    from services.read_only import chart_indicators as ci

    _wire(monkeypatch, resp=UWUnavailable(BREAKER_TRIPPED, caller="chart_indicators"))
    d = (await ci.get_chart_indicators("IBIT"))["data"]
    assert d["not_ready"] is True and d["retry_after_s"] > 30


# --------------------------------------------------------------------------------------------
# 6. the comment
# --------------------------------------------------------------------------------------------
def test_the_governor_no_longer_claims_a_restart_keeps_the_breaker():
    src = (_BACKEND / "integrations" / "uw_governor.py").read_text(encoding="utf-8")
    assert "a restart does not forget it" not in src
    assert "A RESTART DOES FORGET IT" in src
    from integrations import uw_governor
    assert isinstance(uw_governor._BREAKER, dict)      # still in-process, as the comment says
