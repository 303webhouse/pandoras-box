"""R-IV.1595(b), build 11: hub_get_quote's labels cannot be misread after the close.

On Sat 12-05 TA read IBIT "-9.6%, market post_market": spot was Friday's post-market last,
prior_close was FRIDAY's regular close (UW rolls prev_close forward after 16:00 ET), so the
figure was the post-market move, on a day the market was shut. Each rule has a check:

  1. market_state comes from the hub calendar: closed on weekends, holidays and overnight,
     pre_market / open / post_market by the ET clock, with next_open whenever not open;
  2. last_price carries its session (pre / regular / post) and the trade time;
  3. regular_close and previous_regular_close are the two most recent COMPLETED regular
     sessions, each with its date -- an in-progress session's bar is never a close;
  4. day_change_pct = regular close vs previous; extended_change_pct = last vs regular close,
     null while the market is open;
  5. the old names stay, marked deprecated with what replaces each; spot is unchanged;
  6. only the hub tool asks for the labels -- the two spot-only callers do not pay for them;
  7. the summary reads like the proposal's line.
"""
from __future__ import annotations

import ast
import pathlib
from datetime import datetime, timezone

import pytest

_BACKEND = pathlib.Path(__file__).resolve().parents[1]


def _utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


# --------------------------------------------------------------------------------------------
# 1. the calendar's market state
# --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("now,state,next_open", [
    (_utc(2026, 12, 5, 6, 25), "closed", "2026-12-07T09:30:00-05:00"),       # Sat 01:25 ET
    (_utc(2026, 12, 7, 8, 0), "overnight", "2026-12-07T09:30:00-05:00"),     # Mon 03:00 ET (R-IV.1611)
    (_utc(2026, 12, 7, 12, 0), "pre_market", "2026-12-07T09:30:00-05:00"),   # Mon 07:00 ET
    (_utc(2026, 12, 7, 15, 0), "open", None),                                # Mon 10:00 ET
    (_utc(2026, 12, 7, 22, 0), "post_market", "2026-12-08T09:30:00-05:00"),  # Mon 17:00 ET
    (_utc(2026, 12, 8, 2, 0), "overnight", "2026-12-08T09:30:00-05:00"),     # Mon 21:00 ET (R-IV.1611)
    (_utc(2026, 12, 8, 1, 30), "closed", "2026-12-08T09:30:00-05:00"),       # Mon 20:30 ET
    (_utc(2026, 12, 25, 15, 0), "closed", "2026-12-28T09:30:00-05:00"),      # Christmas, Fri
    (_utc(2026, 12, 24, 19, 0), "post_market", "2026-12-28T09:30:00-05:00"), # half day, 14:00 ET
])
def test_market_state_is_the_calendars(now, state, next_open):
    from services.read_only.quote import calendar_market_state

    got = calendar_market_state(now)
    assert got == {"market_state": state, "next_open": next_open}, got


# --------------------------------------------------------------------------------------------
# 2-4. the labels, on the 12-05 shape
# --------------------------------------------------------------------------------------------
def _bars():
    """UW /ohlc/1d, session-split. 12-03 and 12-04 regular bars, plus pr/po partials."""
    return [
        {"date": "2026-12-02", "market_time": "r", "close": 28.10},
        {"date": "2026-12-03", "market_time": "pr", "close": 28.0},
        {"date": "2026-12-03", "market_time": "r", "close": 28.46},
        {"date": "2026-12-04", "market_time": "r", "close": 27.55},
        {"date": "2026-12-04", "market_time": "po", "close": 24.90},
    ]


def _wire(monkeypatch, bars):
    from integrations import uw_api

    async def ohlc(ticker, candle_size="1d", lookback_days=30, *, caller, **kw):
        # the existing path's cache key (no caller in it), under the quote tool's own tag (R-IV.1686)
        assert caller == "hub_quote" and lookback_days == 10
        return [dict(b) for b in bars]
    monkeypatch.setattr(uw_api, "get_ohlc", ohlc)


@pytest.mark.asyncio
async def test_the_saturday_after_a_post_market_drop(monkeypatch):
    from services.read_only.quote import session_labels

    _wire(monkeypatch, _bars())
    got = await session_labels("IBIT", 24.90, "2026-12-05T00:59:00Z", now=_utc(2026, 12, 5, 6, 25))
    assert got["last_price"] == 24.90
    assert got["last_price_session"] == "post"          # 19:59 ET Friday
    assert got["last_trade_at"] == "2026-12-05T00:59:00Z"
    assert (got["regular_close"], got["regular_close_date"]) == (27.55, "2026-12-04")
    assert (got["previous_regular_close"], got["previous_regular_close_date"]) == (28.46, "2026-12-03")
    assert got["day_change_pct"] == round((27.55 - 28.46) / 28.46 * 100, 4)
    assert got["extended_change_pct"] == round((24.90 - 27.55) / 27.55 * 100, 4)
    assert got["market_state"] == "closed" and got["next_open"] == "2026-12-07T09:30:00-05:00"


@pytest.mark.asyncio
async def test_during_the_session_todays_bar_is_not_a_close_and_extended_is_null(monkeypatch):
    from services.read_only.quote import session_labels

    bars = _bars() + [{"date": "2026-12-07", "market_time": "r", "close": 26.00}]   # in progress
    _wire(monkeypatch, bars)
    got = await session_labels("IBIT", 26.00, "2026-12-07T15:00:00Z", now=_utc(2026, 12, 7, 15, 1))
    assert got["last_price_session"] == "regular"
    assert got["regular_close_date"] == "2026-12-04" and got["regular_close"] == 27.55
    assert got["previous_regular_close_date"] == "2026-12-03"
    assert got["extended_change_pct"] is None
    assert got["market_state"] == "open" and got["next_open"] is None


@pytest.mark.asyncio
async def test_after_monday_close_monday_is_the_regular_close(monkeypatch):
    from services.read_only.quote import session_labels

    bars = _bars() + [{"date": "2026-12-07", "market_time": "r", "close": 26.00}]
    _wire(monkeypatch, bars)
    got = await session_labels("IBIT", 25.80, "2026-12-07T22:30:00Z", now=_utc(2026, 12, 7, 22, 31))
    assert got["regular_close_date"] == "2026-12-07" and got["previous_regular_close_date"] == "2026-12-04"
    assert got["last_price_session"] == "post" and got["market_state"] == "post_market"


@pytest.mark.asyncio
async def test_pre_market_trade_is_labelled_pre(monkeypatch):
    from services.read_only.quote import session_labels

    _wire(monkeypatch, _bars())
    got = await session_labels("IBIT", 25.10, "2026-12-07T12:30:00Z", now=_utc(2026, 12, 7, 12, 31))
    assert got["last_price_session"] == "pre" and got["market_state"] == "pre_market"
    assert got["regular_close_date"] == "2026-12-04"


@pytest.mark.asyncio
async def test_no_bars_leaves_the_closes_null_never_invented(monkeypatch):
    from services.read_only.quote import session_labels

    _wire(monkeypatch, [])
    got = await session_labels("IBIT", 24.90, None, now=_utc(2026, 12, 5, 6, 25))
    for k in ("regular_close", "regular_close_date", "previous_regular_close",
              "previous_regular_close_date", "day_change_pct", "extended_change_pct",
              "last_price_session"):
        assert got[k] is None, k
    assert got["market_state"] == "closed"


# --------------------------------------------------------------------------------------------
# 5-6. get_quote itself
# --------------------------------------------------------------------------------------------
def _wire_quote(monkeypatch):
    from services.read_only import quote as q

    async def req(path, params=None, caller="untagged"):
        if path.endswith("/stock-state"):
            return {"data": {"close": "24.90", "prev_close": "27.55", "open": "27.55",
                             "market_time": "postmarket", "tape_time": "2026-12-05T00:59:00Z"}}
        return None

    async def wk52(tkr):
        return {"high": None, "low": None}
    monkeypatch.setattr(q, "_uw_request", req)
    monkeypatch.setattr(q, "_compute_52w", wk52)


@pytest.mark.asyncio
async def test_the_old_names_stay_and_say_what_replaces_them(monkeypatch):
    from services.read_only import quote as q

    _wire_quote(monkeypatch)
    _wire(monkeypatch, _bars())
    # A fixed calendar answer, so the served market_state can only be the calendar's.
    monkeypatch.setattr(q, "calendar_market_state",
                        lambda now=None: {"market_state": "closed",
                                          "next_open": "2026-12-07T09:30:00-05:00"})
    out = await q.get_quote("IBIT", with_sessions=True)
    assert out["spot"] == 24.90 and out["prior_close"] == 27.55 and out["pct_change"] is not None
    assert set(out["deprecated"]) == {"spot", "prior_close", "pct_change"}
    assert "last_price" in out["deprecated"]["spot"]
    assert out["uw_market_state"] == "post_market"          # UW's own reading, kept
    assert out["market_state"] == "closed"                  # the calendar's, served
    assert out["next_open"] == "2026-12-07T09:30:00-05:00"
    assert out["last_price"] == 24.90 and out["regular_close_date"] == "2026-12-04"


@pytest.mark.asyncio
async def test_without_the_flag_the_payload_is_exactly_as_before(monkeypatch):
    from services.read_only import quote as q

    _wire_quote(monkeypatch)
    calls = []

    async def ohlc(*a, **k):
        calls.append(1)
        return []
    from integrations import uw_api
    monkeypatch.setattr(uw_api, "get_ohlc", ohlc)
    out = await q.get_quote("IBIT")
    assert set(out) == {"ticker", "spot", "prior_close", "open", "high", "low", "volume",
                        "avg_volume_30d", "pct_change", "wk52_high", "wk52_low", "market_state",
                        "source", "uw_timestamp", "status"}
    assert out["market_state"] == "post_market"   # UW's, unchanged for the spot-only callers
    assert not calls, "a spot-only caller paid for a bar fetch"


def test_only_the_hub_tool_asks_for_the_labels():
    """A LOCATOR on code (AST): across backend/, the one call passing with_sessions is the hub's."""
    found = []
    for py in _BACKEND.rglob("*.py"):
        if "tests" in py.parts:
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and any(k.arg == "with_sessions" for k in n.keywords):
                found.append(py.relative_to(_BACKEND).as_posix())
    assert found == ["hub_mcp/tools/quote.py"], found


# --------------------------------------------------------------------------------------------
# 7. the summary
# --------------------------------------------------------------------------------------------
def test_the_summary_line():
    from hub_mcp.tools.quote import _summary

    s = _summary({"ticker": "IBIT", "status": "live", "last_price": 24.90,
                  "last_price_session": "post", "last_trade_at": "2026-12-05T00:59:00Z",
                  "regular_close": 27.55, "regular_close_date": "2026-12-04",
                  "previous_regular_close": 28.46, "previous_regular_close_date": "2026-12-03",
                  "day_change_pct": -3.1975, "market_state": "closed",
                  "next_open": "2026-12-07T09:30:00-05:00"})
    assert s == ("IBIT 24.90 post-market (Fri 12-04 19:59 ET); regular close Fri 12-04 27.55 "
                 "(-3.20% on the day); previous close Thu 12-03 28.46. "
                 "Regular session closed, opens Mon 12-07 09:30 ET."), s


def test_the_summary_while_open():
    from hub_mcp.tools.quote import _summary

    s = _summary({"ticker": "SPY", "status": "live", "last_price": 739.18,
                  "last_price_session": "regular", "last_trade_at": "2026-12-07T15:00:00Z",
                  "regular_close": 735.0, "regular_close_date": "2026-12-04",
                  "previous_regular_close": None, "previous_regular_close_date": None,
                  "day_change_pct": None, "market_state": "open", "next_open": None})
    assert s == ("SPY 739.18 regular session (Mon 12-07 10:00 ET); regular close Fri 12-04 "
                 "735.00. Market open."), s


def test_the_old_summary_still_serves_a_payload_without_labels():
    from hub_mcp.tools.quote import _summary

    s = _summary({"ticker": "IBIT", "status": "live", "spot": 24.9, "pct_change": -9.6,
                  "market_state": "post_market", "uw_timestamp": "x"})
    assert s.startswith("IBIT: $24.90 (-9.60%)")
