"""R-IV.1648: the two market-wide cards on the phone's FLOW screen, from two endpoints of the plan
Nick already pays for (both answered 200 to the one-shot probe of R-IV.1638(j)).

  WHO MOVES THE TIDE   /api/market/top-net-impact, common stock and ADRs only: the five stocks with
                       the most money into calls over puts, and the five with the most into puts over
                       calls. Every five minutes in the regular session, once more after the close,
                       and once after a restart (the vendor then answers for the last market day).
                       It replaces the flow poller's 20 names, which stay as the fallback.
  BIG PRINTS           /api/market/oi-change, both ways round, in the morning: yesterday's largest
                       one-way contracts among those whose open interest moved most, and whether the
                       bet was still there this morning. A contract is one row; a spread is left out,
                       because "calls bought" would be false for half of it.

BUDGET. About 80 calls a session for the first and 2 a morning for the second, under one tag,
`phone_market`, 120 a day from the foreign reserve. BACKGROUND: shed first. A refusal or a failure
keeps what is held, with its own time; nothing is invented and nothing is stored.

A read never holds up the Home build: it runs as its own task and the build serves what is held.
Display only. Neither card says or knows which names Nick holds.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET, UTC = ZoneInfo("America/New_York"), timezone.utc
CALLER_TAG = "phone_market"
OK, STALE, CLOSED = "ok", "stale", "closed"

MOVERS_PATH, PRINTS_PATH = "/api/market/top-net-impact", "/api/market/oi-change"
MOVERS_PARAMS = {"limit": "20", "issue_types[]": ["Common Stock", "ADR"]}
MOVERS_EVERY = timedelta(minutes=5)
MOVERS_LATE = timedelta(minutes=15)
CLOSE_SETTLES = timedelta(minutes=5)       # one more read this long after the close
RETRY = timedelta(minutes=10)
MOVERS_N = 5

PRINTS_FROM = dtime(7, 30)                 # open interest is published overnight
PRINTS_GAP = timedelta(minutes=45)
PRINTS_TRIES = 4                           # a day, two calls each
PRINTS_N = 4
MIN_PREMIUM = 1e6
ONE_WAY = 0.60                             # this share of the volume on one side of the quote
SPREAD = 0.50                              # this share traded as a leg: not a one-way bet
OPENED_AT, CLOSED_AT = 0.50, -0.25         # open interest's change as a share of the day's volume

_OCC = re.compile(r"^[A-Z.]{1,6}\d{6}([CP])\d{8}$")
_state: Dict[str, Any] = {}
_task: Optional[asyncio.Task] = None


def reset_for_tests() -> None:
    global _task
    _task = None
    _state.update(movers=None, movers_at=None, movers_tried=None,
                  prints=None, prints_for=None, prints_tried=None, prints_day=None, prints_n=0)


reset_for_tests()


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _rows(payload: Any) -> List[dict]:
    data = payload.get("data") if isinstance(payload, dict) else payload
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


# ── the two cards (pure) ────────────────────────────────────────────────────

def movers_from(payload: Any) -> Optional[Dict[str, Any]]:
    """{up, down} from the vendor's rows ({ticker, net_premium}); None with fewer than four names."""
    got = [(str(r.get("ticker") or "").upper(), _f(r.get("net_premium"))) for r in _rows(payload)]
    got = [(t, n) for t, n in got if t and n]
    up = sorted((x for x in got if x[1] > 0), key=lambda x: -x[1])[:MOVERS_N]
    down = sorted((x for x in got if x[1] < 0), key=lambda x: x[1])[:MOVERS_N]
    if len(up) + len(down) < 4:
        return None
    conv = lambda xs: [{"symbol": t, "net": round(n)} for t, n in xs]   # noqa: E731
    return {"up": conv(up), "down": conv(down)}


def print_row(r: dict) -> Optional[Dict[str, Any]]:
    """One contract's day as {symbol, side, premium, status}, or None when it is not one clear
    one-way bet: too small, traded as part of a spread, or neither side of the quote."""
    m = _OCC.match(str(r.get("option_symbol") or "").upper())
    vol, prem, change = _f(r.get("volume")), _f(r.get("prev_total_premium")), _f(r.get("oi_diff_plain"))
    if not m or not vol or vol <= 0 or prem is None or prem < MIN_PREMIUM or change is None:
        return None
    if ((_f(r.get("prev_multi_leg_volume")) or 0) / vol >= SPREAD
            or (_f(r.get("prev_stock_multi_leg_volume")) or 0) / vol >= SPREAD):
        return None
    ask, bid = _f(r.get("prev_ask_volume")) or 0, _f(r.get("prev_bid_volume")) or 0
    way = "bought" if ask / vol >= ONE_WAY else "sold" if bid / vol >= ONE_WAY else None
    if way is None:
        return None
    share = change / vol
    return {"symbol": str(r.get("underlying_symbol") or "").upper(),
            "side": "%s_%s" % ("calls" if m.group(1) == "C" else "puts", way), "premium": round(prem),
            "status": "opened" if share >= OPENED_AT else "closed" if share <= CLOSED_AT else "unclear"}


def prints_from(*payloads: Any) -> Optional[Dict[str, Any]]:
    """{day, for_day, rows}: the four largest, one row a contract, one row a name and side."""
    seen, by_key, days, fors = set(), {}, [], []
    for r in (row for p in payloads for row in _rows(p)):
        if r.get("option_symbol") in seen:
            continue
        seen.add(r.get("option_symbol"))
        if r.get("last_date"):
            days.append(str(r["last_date"])[:10])
        if r.get("curr_date"):
            fors.append(str(r["curr_date"])[:10])
        row = print_row(r)
        if row and row["symbol"]:
            k = (row["symbol"], row["side"])
            if k not in by_key or row["premium"] > by_key[k]["premium"]:
                by_key[k] = row
    if not days or not fors:
        return None
    rows = sorted(by_key.values(), key=lambda x: -x["premium"])[:PRINTS_N]
    return {"day": max(days), "for_day": max(fors), "rows": rows}


# ── when to read ────────────────────────────────────────────────────────────

def last_close(now: datetime) -> Optional[datetime]:
    """The newest regular close that has passed (13:00 ET on a half day)."""
    from stable_engine import market_calendar as mc
    d = now.astimezone(ET).date()
    for _ in range(10):
        try:
            t = mc.session_close(d) if mc.is_trading_day(d) else None
        except Exception:                                           # noqa: BLE001
            return None
        if t is not None and now >= datetime.combine(d, t, tzinfo=ET):
            return datetime.combine(d, t, tzinfo=ET)
        d -= timedelta(days=1)
    return None


def movers_due(now: datetime, regular: bool) -> bool:
    tried, held = _state["movers_tried"], _state["movers_at"]
    if regular:
        return tried is None or now - tried >= MOVERS_EVERY
    if tried is not None and now - tried < RETRY:
        return False
    if held is None:
        return True
    shut = last_close(now)
    return shut is not None and held < shut + CLOSE_SETTLES <= now


def prints_due(now: datetime) -> bool:
    et = now.astimezone(ET)
    if _state["prints_day"] != et.date():
        _state.update(prints_day=et.date(), prints_n=0)
    if _state["prints_n"] >= PRINTS_TRIES:
        return False
    if _state["prints_tried"] is not None and now - _state["prints_tried"] < PRINTS_GAP:
        return False
    if _state["prints"] is None:
        return True
    try:
        from stable_engine.market_calendar import is_trading_day
        trading = is_trading_day(et.date())
    except Exception:                                               # noqa: BLE001
        trading = False
    return trading and et.time() >= PRINTS_FROM and _state["prints_for"] != et.date().isoformat()


# ── reading ─────────────────────────────────────────────────────────────────

async def _get(path: str, params: Dict[str, Any]) -> Any:
    from integrations import uw_api
    from integrations.uw_governor import is_unavailable
    out = await uw_api._uw_request(path, params=params, caller=CALLER_TAG)
    return None if out is None or is_unavailable(out) else out


async def refresh(now: datetime, regular: bool) -> None:
    """Read whatever is due. A failure keeps what is held."""
    if movers_due(now, regular):
        _state["movers_tried"] = now
        try:
            got = movers_from(await _get(MOVERS_PATH, MOVERS_PARAMS))
            if got:
                _state.update(movers=got, movers_at=now)
        except Exception as exc:                                    # noqa: BLE001
            logger.warning("[phone_market] movers: %s", type(exc).__name__)
    if prints_due(now):
        _state.update(prints_tried=now, prints_n=_state["prints_n"] + 1)
        try:
            got = prints_from(await _get(PRINTS_PATH, {"limit": "200", "order": "desc"}),
                              await _get(PRINTS_PATH, {"limit": "200", "order": "asc"}))
            if got and (_state["prints_for"] is None or got["for_day"] >= _state["prints_for"]):
                _state.update(prints={"day": got["day"], "rows": got["rows"]}, prints_for=got["for_day"])
        except Exception as exc:                                    # noqa: BLE001
            logger.warning("[phone_market] prints: %s", type(exc).__name__)


def kick(now: datetime, regular: bool) -> bool:
    """Start a read if one is due and none is running. Never waits for it."""
    global _task
    if _task is not None and not _task.done():
        return False
    if not (movers_due(now, regular) or prints_due(now)):
        return False
    _task = asyncio.get_running_loop().create_task(refresh(now, regular))
    return True


def current(now: datetime, regular: bool) -> Dict[str, Any]:
    """The held cards in the phone's own shape. A card with nothing to show is left out."""
    out: Dict[str, Any] = {}
    mv, at = _state["movers"], _state["movers_at"]
    if mv:
        state = CLOSED if not regular else STALE if now - at > MOVERS_LATE else OK
        out["movers"] = dict(mv, state=state, as_of=at.isoformat())
    pr = _state["prints"]
    if pr and pr["rows"]:
        out["prints"] = dict(pr, state=OK)
    return out
