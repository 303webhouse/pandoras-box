"""R-IV.1686: the quote tool has an allowance of its own, says in words why there is no price, and asks
Unusual Whales once for a ticker it has just asked about.

Wed 2026-12-30: `hub_get_quote` stopped before 20:11Z with "UW /stock-state did not return data" and
`market_state` "closed" at 15:11 ET. UW was answering everybody else. The tool's reads carried no tag,
so they ran on what the governor leaves to unnamed code: 200 a day, 50 outside the session, three
calls a quote. The counter read `untagged` 200 of 200. Made-up prices only.
"""
from __future__ import annotations

import ast
import asyncio
import pathlib
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from integrations import uw_api, uw_governor as gov
from services.read_only import quote as q

BACKEND = pathlib.Path(__file__).resolve().parents[1]
ET = ZoneInfo("America/New_York")
IN_SESSION = datetime(2026, 12, 30, 15, 11, tzinfo=ET)
AT_NIGHT = datetime(2026, 12, 30, 23, 0, tzinfo=ET)
SUNDAY = datetime(2027, 1, 3, 3, 0, tzinfo=ET)


@pytest.fixture(autouse=True)
def _clean():
    q.reset_for_tests()
    yield
    q.reset_for_tests()


def ago(days):
    return (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()


def bars(hi=120.0, lo=80.0):
    return [{"date": ago(30), "market_time": "r", "high": hi, "low": lo, "close": 100.0}]


def wire(monkeypatch, *, spot=100.0, state="regular", rows=None, info=1_000_000):
    """UW as the quote tool sees it. Returns the list of reads made, as (what, tag)."""
    asked = []
    said = {"spot": spot, "state": state, "rows": bars() if rows is None else rows, "info": info}

    async def req(path, params=None, caller="untagged"):
        what = path.rsplit("/", 1)[-1] if "ohlc" not in path else "ohlc"
        asked.append((what, caller))
        if what == "stock-state":
            return {"data": {"close": said["spot"], "prev_close": 99.0, "open": 99.5, "high": 101.0,
                             "low": 98.0, "market_time": said["state"],
                             "tape_time": datetime.now(timezone.utc).isoformat()}}
        if what == "info":
            return {"data": {"avg30_volume": said["info"]}} if said["info"] else None
        return {"data": said["rows"]}
    monkeypatch.setattr(q, "_uw_request", req)
    return asked, said


def ask(ticker="SPY", **kw):
    return asyncio.run(q.get_quote(ticker, **kw))


# ── 1. every read has a name ─────────────────────────────────────────────────
def test_no_read_of_unusual_whales_is_without_a_tag():
    """The cause, as a class: a call without `caller` lands on the 200 a day left to unnamed code.
    An AST walk over backend/, tests aside; the quote tool's three were the only ones."""
    bare = []
    for p in BACKEND.rglob("*.py"):
        rel = p.relative_to(BACKEND).as_posix()
        if rel.startswith("tests/") or "node_modules" in rel:
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            name = getattr(n.func, "attr", None) or getattr(n.func, "id", None)
            if name == "_uw_request" and len(n.args) < 3 and not any(k.arg == "caller" for k in n.keywords):
                bare.append("%s:%d" % (rel, n.lineno))
    assert bare == []


def test_all_three_reads_of_a_quote_carry_the_tools_own_tag(monkeypatch):
    asked, _ = wire(monkeypatch)
    ask()
    assert asked == [("stock-state", "hub_quote"), ("info", "hub_quote"), ("ohlc", "hub_quote")]


# ── 2. the allowance ─────────────────────────────────────────────────────────
def test_the_allowance_is_1200_from_the_reserve_and_the_same_at_every_hour():
    assert gov.FOREIGN_RESERVE_QUOTAS[q.CALLER] == (1200, gov.TIER_FOREGROUND)
    assert q.CALLER not in gov.QUOTAS, "from the reserve: the hub table's exact sum is untouched"
    for at in (IN_SESSION, AT_NIGHT, SUNDAY):
        assert gov.effective_quota(q.CALLER, at) == (1200, gov.TIER_FOREGROUND)
    # What it ran on before, unchanged for code that really has no name.
    assert gov.effective_quota("untagged", IN_SESSION)[0] == 200
    assert gov.effective_quota("untagged", AT_NIGHT)[0] == 50


def test_the_day_that_broke_it_no_longer_does(monkeypatch):
    """The real gate at the count of 2026-12-30: 200 stops an unnamed call and not the quote tool."""
    async def spent(caller):
        return 200

    async def no_shed(tier):
        return None
    monkeypatch.setenv("UW_GOVERNOR_MODE", "enforce")
    monkeypatch.setattr(gov, "get_caller_count_or_none", spent)
    monkeypatch.setattr(gov, "account_shed", no_shed)
    refused = asyncio.run(gov.precheck("untagged"))
    assert gov.is_unavailable(refused) and refused.reason == gov.QUOTA_EXCEEDED
    assert asyncio.run(gov.precheck(q.CALLER)) is None


# ── 3. in words, and the market is not "closed" because a read failed ────────
def _refuse(monkeypatch, answer):
    async def req(path, params=None, caller="untagged"):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(q, "_uw_request", req)


@pytest.mark.parametrize("reason, says, never", [
    (gov.QUOTA_EXCEEDED, "the hub's OWN daily allowance for quotes is used up (1200/1200); it starts over at 20:00 ET", "did not return"),
    (gov.BREAKER_TRIPPED, "account has reached its daily limit", "OWN"),
    (gov.ACCOUNT_EXHAUSTED, "account is near its daily limit", "OWN"),
    (gov.RATE_LIMITED, "too many at once", "daily"),
    (gov.CIRCUIT_OPEN, "paused for a moment", "daily"),
    (gov.NO_API_KEY, "the call was not made (NO_API_KEY)", "daily"),
])
def test_a_refusal_says_whose_it_was(monkeypatch, reason, says, never):
    from hub_mcp.tools import quote as tool

    _refuse(monkeypatch, gov.UWUnavailable(reason, caller=q.CALLER, detail="1200/1200"))
    monkeypatch.setattr(q, "calendar_market_state", lambda now=None: {"market_state": "open", "next_open": None})
    env = asyncio.run(getattr(tool.hub_get_quote, "fn", tool.hub_get_quote)("SPY"))
    assert env["status"] == "unavailable" and says in env["error"] and never not in env["error"]
    assert env["summary"].startswith("SPY: quote unavailable: ") and says in env["summary"]
    assert env["data"]["market_state"] == "open", "a failed read said the market was shut at 15:11 ET"
    assert env["data"]["spot"] is None and not env["summary"].endswith("..")


def test_an_empty_answer_and_a_broken_read_keep_their_own_words(monkeypatch):
    _refuse(monkeypatch, None)
    assert ask(with_sessions=True)["error"] == "UW /stock-state did not return data."
    _refuse(monkeypatch, TimeoutError("secret detail"))
    assert ask(with_sessions=True)["error"] == "the read failed (TimeoutError)"


def test_the_calendar_answers_for_a_failed_quote_at_the_hour_it_happened():
    """The field's own source, at the minute the blind-pick check read "closed"."""
    assert q.calendar_market_state(IN_SESSION)["market_state"] == "open"
    assert q.calendar_market_state(AT_NIGHT)["market_state"] == "overnight"


# ── 4. one call for a ticker asked again ─────────────────────────────────────
def test_a_second_quote_costs_one_call_and_holds_the_slow_facts(monkeypatch):
    asked, said = wire(monkeypatch)
    first = ask()
    said["spot"], said["info"], said["rows"] = 101.0, 5, bars(500.0, 1.0)
    second = ask()
    assert [w for w, _ in asked] == ["stock-state", "info", "ohlc", "stock-state"]
    assert second["spot"] == 101.0, "the price is never held"
    assert second["avg_volume_30d"] == first["avg_volume_30d"] == 1_000_000
    assert (second["wk52_high"], second["wk52_low"]) == (120.0, 80.0)


def test_another_ticker_and_the_next_hour_ask_again(monkeypatch):
    asked, _ = wire(monkeypatch)
    ask("SPY")
    ask("QQQ")
    assert len(asked) == 6
    q._slow.update({k: (at - q.SLOW_FOR, v) for k, (at, v) in q._slow.items()})
    ask("SPY")
    assert len(asked) == 9


def test_the_close_reads_the_range_again(monkeypatch):
    asked, said = wire(monkeypatch)
    ask()
    said["state"], said["rows"] = "postmarket", bars(130.0, 80.0)
    assert ask()["wk52_high"] == 130.0
    assert [w for w, _ in asked][3:] == ["stock-state", "ohlc"]


def test_a_price_beyond_the_held_range_is_the_new_extreme_only_in_the_session(monkeypatch):
    _, said = wire(monkeypatch)
    ask()
    said["spot"] = 125.0
    assert ask()["wk52_high"] == 125.0
    said["spot"] = 100.0
    assert ask()["wk52_high"] == 120.0, "the held range itself was changed"
    said["state"], said["spot"] = "postmarket", 126.0
    assert ask()["wk52_high"] == 120.0, "an after-hours print is not a 52-week high"


def test_the_last_two_closes_come_from_the_year_just_read_and_never_from_the_marks_allowance(monkeypatch):
    """`ohlc_quote` pays for the day's change on every screen, and was at 84% with the quote tool dry.
    A new ticker costs three calls, not four; five minutes later the closes are asked for again, under
    the tool's own tag and the shared cache's own key."""
    rows = bars() + [{"date": ago(9), "market_time": "r", "high": 101.0, "low": 99.0, "close": 100.5},
                     {"date": ago(8), "market_time": "r", "high": 102.0, "low": 99.0, "close": 101.5},
                     {"date": ago(8), "market_time": "po", "high": 200.0, "low": 1.0, "close": 150.0}]
    asked, _ = wire(monkeypatch, rows=rows)
    later = []

    async def ohlc(ticker, candle_size="1d", lookback_days=30, *, caller, **kw):
        later.append((ticker, candle_size, lookback_days, caller))
        return [dict(r) for r in rows]
    monkeypatch.setattr(uw_api, "get_ohlc", ohlc)
    first = ask(with_sessions=True)
    assert (first["regular_close"], first["regular_close_date"]) == (101.5, ago(8))
    assert (first["previous_regular_close"], first["previous_regular_close_date"]) == (100.5, ago(9))
    assert len(asked) == 3 and later == []
    ask(with_sessions=True)
    assert len(asked) == 4 and later == []
    q._slow.update({k: (at - q.ROWS_FOR, v) for k, (at, v) in q._slow.items()})
    third = ask(with_sessions=True)
    assert later == [("SPY", "1d", 10, "hub_quote")] and len(asked) == 5
    assert (third["regular_close"], third["previous_regular_close"]) == (101.5, 100.5)


def test_the_overnight_line_keeps_paying_for_its_own_close(monkeypatch):
    from stable_engine import overnight_line as ol
    seen = []

    async def ohlc(ticker, candle_size="1d", lookback_days=30, *, caller, **kw):
        seen.append(caller)
        return []
    monkeypatch.setattr(uw_api, "get_ohlc", ohlc)
    monkeypatch.setattr(ol, "_CLOSES", {})
    asyncio.run(ol.regular_close("SPY", IN_SESSION))
    assert seen == ["ohlc_quote"]


def test_a_missing_slow_fact_is_not_held(monkeypatch):
    asked, said = wire(monkeypatch, info=None, rows=[])
    out = ask()
    assert out["avg_volume_30d"] is None and out["wk52_high"] is None and out["spot"] == 100.0
    said["info"], said["rows"] = 7, bars()
    out = ask()
    assert out["avg_volume_30d"] == 7 and out["wk52_high"] == 120.0 and len(asked) == 6


# ── 5. the page that shows who has run dry ───────────────────────────────────
def test_the_allowance_page_lists_every_caller_and_names_the_dry_one(monkeypatch):
    async def counts():
        return {"requests_by_caller": {"untagged": 200, "snapshot": 593, "a_new_job": 3}, "rate_limited_by_caller": {}}
    monkeypatch.setattr(gov, "get_counts_by_caller", counts)
    out = asyncio.run(gov.governor_status())
    rows = {r["caller"]: r for r in out["callers"]}
    assert out["callers_over_quota"] == ["untagged"]
    assert (rows["untagged"]["count"], rows["untagged"]["quota"]) == (200, 200)
    assert rows["untagged"]["limit_now"] in (50, 200)
    assert rows["hub_quote"]["quota"] == rows["hub_quote"]["limit_now"] == 1200
    assert rows["a_new_job"]["quota"] == gov.DEFAULT_QUOTA
    assert set(gov.QUOTAS) | set(gov.FOREIGN_RESERVE_QUOTAS) <= set(rows)
    assert out["total_quota_allocated"] == sum(v for v, _ in gov.QUOTAS.values())


def test_the_request_function_still_defaults_to_untagged():
    """The default stays, so a forgotten tag is counted and small rather than free."""
    import inspect
    assert inspect.signature(uw_api._uw_request).parameters["caller"].default == "untagged"
