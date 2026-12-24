"""Readers for the phone's VOL screen: EXIT COST, CHEAPEST AND DEAREST, and the chain rows behind
PUT MARKUP (R-IV.1641(d), build 35). The arithmetic is `models/phone_vol_cards.py`.

READ-ONLY. Every statement here is a SELECT. Nothing here calls a vendor by itself: `put_markup`
needs one options chain per fund, and its caller hands it the function that fetches one.

WHAT EACH ONE READS
  * EXIT COST: `option_quote_grid`, the bid and ask of the at-the-money call and put for SPY, QQQ
    and IWM, and nothing else. That table is TRITON-R2's, and this is the ONE exception R-IV.1642(d)
    names. No event, no direction and no outcome is read here, no change to that table or its job may
    ever be made for the phone's sake, and `test_phone_vol_cards_r1641.py` pins the columns.
  * CHEAPEST AND DEAREST: `iv_snapshots`, `stable_daily_bars` and `earnings_calendar`. The names
    come from the registered PUBLIC universe only. iv_snapshots also holds names that are there
    because of an open position; they are never selected.

Each function takes a connection and returns a card in the phone's shape. The background task that
builds the VOL screen owns the timing (EXIT COST every five minutes in the session; the list once,
after the nightly) and the memory copy; a request never runs these.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from models import phone_vol_cards as cards

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")

# ── EXIT COST ────────────────────────────────────────────────────────────────────────────────
EXIT_SLOTS_SQL = """
    SELECT DISTINCT slot_et
      FROM option_quote_grid
     WHERE session_date = $1 AND ticker = ANY($2::text[])
       AND leg_role IN ('atm_call', 'atm_put')
     ORDER BY slot_et DESC
     LIMIT $3
"""
EXIT_ROWS_SQL = """
    SELECT session_date, slot_et, ticker, dte, leg_role, bid, ask
      FROM option_quote_grid
     WHERE ticker = ANY($1::text[]) AND leg_role IN ('atm_call', 'atm_put')
       AND session_date = ANY($2::date[]) AND slot_et = ANY($3::text[])
"""


def _half_day(d: date) -> bool:
    from stable_engine.market_calendar import early_close_time
    return early_close_time(d) is not None


def earlier_full_sessions(session: date, n: int = cards.EXIT_SESSIONS) -> List[date]:
    """The `n` full trading days before `session`, newest first. Half days are left out."""
    from stable_engine.market_calendar import CalendarHorizonError, previous_trading_day
    out: List[date] = []
    d = session
    for _ in range(n + 10):
        try:
            d = previous_trading_day(d)
        except CalendarHorizonError:
            break
        if not _half_day(d):
            out.append(d)
        if len(out) >= n:
            break
    return out


async def exit_cost(conn, session: date) -> Dict[str, Any]:
    """The card for `session`. On a half day there is no normal to compare with, and it says so."""
    if _half_day(session):
        return cards._none("a half day has no ordinary session to compare with",
                           session=session.isoformat(), slot_et=None, by_ticker={})
    tickers = list(cards.EXIT_TICKERS)
    slots = [r["slot_et"] for r in await conn.fetch(EXIT_SLOTS_SQL, session, tickers,
                                                    cards.EXIT_SLOTS)]
    if not slots:
        return cards._none("no quotes stored for this session yet",
                           session=session.isoformat(), slot_et=None, by_ticker={})
    earlier = earlier_full_sessions(session)
    rows = await conn.fetch(EXIT_ROWS_SQL, tickers, [session, *earlier], slots)
    out = cards.exit_cost([dict(r) for r in rows], session, earlier)
    out["session"] = session.isoformat()
    if out.get("slot_et"):
        hh, mm = (int(x) for x in str(out["slot_et"]).split(":")[:2])
        out["as_of"] = datetime(session.year, session.month, session.day, hh, mm,
                                tzinfo=ET).isoformat()
    return out


# ── CHEAPEST AND DEAREST ─────────────────────────────────────────────────────────────────────
#: A session counts as stored when most of the universe has a row: a night cut short must not
#: become a list of whichever names came first in the alphabet.
IV_MIN_NAMES = 120
#: Daily bars may trail the volatility table by this many sessions (Yahoo is often a night late).
BARS_MAX_BEHIND = 2
OPTION_DAYS = 30

IV_SESSION_SQL = """
    SELECT session_date
      FROM iv_snapshots
     WHERE ticker = ANY($1::text[]) AND iv_30d IS NOT NULL
     GROUP BY session_date
    HAVING COUNT(*) >= $2
     ORDER BY session_date DESC
     LIMIT 1
"""
IV_ROWS_SQL = """
    SELECT ticker, iv_30d
      FROM iv_snapshots
     WHERE session_date = $1 AND ticker = ANY($2::text[])
"""
BARS_SQL = """
    SELECT ticker, date, c
      FROM stable_daily_bars
     WHERE ticker = ANY($1::text[]) AND date > $2 AND date <= $3
     ORDER BY ticker, date
"""
REPORTS_SQL = """
    SELECT ticker, MIN(report_date) AS report_date
      FROM earnings_calendar
     WHERE ticker = ANY($1::text[]) AND report_date > $2 AND report_date <= $3
     GROUP BY ticker
"""


def public_universe() -> Tuple[str, ...]:
    """The names iv_snapshots holds whether or not Nick owns them: both lists are in the repo."""
    from jobs.iv_snapshot import TRITON_CENSUS
    from strategies.registered_shadow import UNIVERSE
    return tuple(dict.fromkeys((*TRITON_CENSUS, *UNIVERSE)))


def fresh_closes(rows: Iterable[Any], session: date,
                 max_behind: int = BARS_MAX_BEHIND) -> Tuple[Dict[str, List[Any]], Optional[date]]:
    """({ticker: closes}, the oldest newest-bar used). A series that stopped long ago is dropped."""
    from stable_engine.market_calendar import trading_days_between
    series: Dict[str, List[Any]] = {}
    newest: Dict[str, date] = {}
    for r in rows:
        series.setdefault(r["ticker"], []).append(r["c"])
        newest[r["ticker"]] = r["date"]
    keep = {t: s for t, s in series.items()
            if trading_days_between(newest[t], session) <= max_behind}
    return keep, (min(newest[t] for t in keep) if keep else None)


async def cheap_and_dear(conn, universe: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    names = list(universe or public_universe())
    session = await conn.fetchval(IV_SESSION_SQL, names, IV_MIN_NAMES)
    if session is None:
        return {"state": cards.NO_READING, "universe": 0, "cheap": [], "dear": [],
                "reason": "no session holds %d of the universe's volatilities" % IV_MIN_NAMES}
    ivs = {r["ticker"]: r["iv_30d"] for r in await conn.fetch(IV_ROWS_SQL, session, names)}
    bars = await conn.fetch(BARS_SQL, names, session - timedelta(days=60), session)
    closes, bar_date = fresh_closes(bars, session)
    try:
        reports = {r["ticker"]: r["report_date"]
                   for r in await conn.fetch(REPORTS_SQL, names, session,
                                             session + timedelta(days=OPTION_DAYS))}
    except Exception as exc:                                        # noqa: BLE001
        # The list stands without the marks. A missing mark is a missing mark, not a missing list.
        logger.warning("[phone_vol] earnings dates unreadable: %s", type(exc).__name__)
        reports = {}
    out = cards.cheap_and_dear(ivs, closes, names, reports)
    out.update(session=session.isoformat(), bars_through=bar_date.isoformat() if bar_date else None)
    return out


# ── PUT MARKUP ───────────────────────────────────────────────────────────────────────────────
def markup_expiry(session: date, expiries: Iterable[date], target: int = OPTION_DAYS) -> Optional[date]:
    """The listed expiry nearest `target` days out, between 21 and 45. The nearer one on a tie."""
    ok = [(abs((e - session).days - target), e) for e in expiries if 21 <= (e - session).days <= 45]
    return min(ok)[1] if ok else None


def contract_rows(snapshot: Optional[Iterable[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """`integrations.uw_api.get_options_snapshot()` rows, reduced to what `put_markup` reads."""
    out: List[Dict[str, Any]] = []
    for c in snapshot or []:
        if not isinstance(c, dict):
            continue
        out.append({"type": (c.get("details") or {}).get("contract_type"),
                    "strike": (c.get("details") or {}).get("strike_price"),
                    "iv": c.get("implied_volatility"),
                    "delta": (c.get("greeks") or {}).get("delta")})
    return out


TERM_SQL = """
    SELECT term_structure
      FROM iv_snapshots
     WHERE ticker = $1 AND session_date = $2
"""

#: fetch(ticker, expiry as YYYY-MM-DD, "put" or "call") -> get_options_snapshot() rows, or None.
FetchChain = Callable[[str, str, str], Awaitable[Optional[List[Dict[str, Any]]]]]


def stored_expiries(term_structure: Any, session: date) -> List[date]:
    """Every expiry in one stored term structure. The list is free: iv_snapshot already has it."""
    body = json.loads(term_structure) if isinstance(term_structure, str) else term_structure
    out = set()
    for r in (body or {}).get("data") or [] if isinstance(body, dict) else []:
        try:
            e = date.fromisoformat(str(r.get("expiry"))[:10])
        except (AttributeError, TypeError, ValueError):
            continue
        if e > session:
            out.add(e)
    return sorted(out)


async def put_markup(conn, session: date, fetch: FetchChain, earlier: Sequence[Any] = (),
                     tickers: Sequence[str] = cards.EXIT_TICKERS) -> Dict[str, Any]:
    """SPY, QQQ and IWM averaged: six chain calls, meant for ONCE a day after the iv snapshot.

    Puts and calls are asked for separately because the vendor's answer stops at 500 contracts and
    a monthly SPY expiry can carry more than that. `earlier` is this card's own stored values,
    newest first; without eight of them the number is served and `usual` is None. One fund that
    fails is left out and named; it does not lose the other two.
    """
    got: Dict[str, Dict[str, Any]] = {}
    used: Dict[str, str] = {}
    for t in tickers:
        try:
            expiry = markup_expiry(session, stored_expiries(
                await conn.fetchval(TERM_SQL, t, session), session))
            if expiry is None:
                got[t] = cards._none("no expiry between 21 and 45 days is stored for this session")
                continue
            rows: List[Dict[str, Any]] = []
            for kind in ("put", "call"):
                rows += contract_rows(await fetch(t, expiry.isoformat(), kind))
            got[t] = cards.put_markup(rows)
            used[t] = expiry.isoformat()
        except Exception as exc:                                    # noqa: BLE001
            logger.warning("[phone_vol] put markup failed for %s: %s", t, type(exc).__name__)
            got[t] = cards._none("the read failed: %s" % type(exc).__name__)
    out = cards.average_markup(got)
    if out["state"] == cards.OK:
        out = cards.with_usual(out, earlier)
    out.update(session=session.isoformat(), expiries=used)
    return out
