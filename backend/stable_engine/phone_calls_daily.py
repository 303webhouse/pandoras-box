"""ONE ROW A DAY (R-IV.1641(g)): the four Home calls -- MARKET MIX, REGIME, CROWD, PREMIUM --
as the phone showed them after the close, one row per session, so how often each word changes
can be counted. About 250 rows a year.

Written from the Home loop's own payload (no extra read), once, from WRITE_FROM after the
session's own close (a half day's 13:00 ET included) until WRITE_UNTIL; 40 minutes in, the
fear-price hold already carries the settled closes. ON CONFLICT DO NOTHING: a restart never
writes a second row. Market-wide words only: nothing here reads or names a holding.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, Optional

logger = logging.getLogger("phone_calls_daily")

WRITE_FROM = timedelta(minutes=40)
WRITE_UNTIL = timedelta(hours=4)
RETRY_S = 300
CALLS = ("market_mix", "regime", "crowd", "premium")
KEEP = ("state", "word", "lean", "number", "position", "fact")

DDL = """CREATE TABLE IF NOT EXISTS phone_calls_daily (
    session_date  DATE PRIMARY KEY,        -- ET date of the session
    taken_at      TIMESTAMPTZ NOT NULL,
    market_mix    TEXT,                    -- the word as shown; NULL when the call had none
    regime        TEXT,
    crowd         TEXT,
    premium       TEXT,
    detail        JSONB NOT NULL,          -- per call: state, word, lean, number, position, fact
    put_markup    JSONB                    -- VOL's PUT MARKUP card for the session (build 35)
)"""
#: A table made before build 35 has no put_markup column; this adds it, once, and is a no-op after.
ADD_MARKUP = "ALTER TABLE phone_calls_daily ADD COLUMN IF NOT EXISTS put_markup JSONB"

_done: Dict[str, Any] = {"session": None, "retry_at": None}


def window(now: datetime) -> Optional[date]:
    """The session whose row is due at `now`, or None. Pure apart from the calendar."""
    from stable_engine import sessions
    from stable_engine.market_calendar import is_trading_day, session_close
    et = sessions.to_et(now)
    d = et.date()
    try:
        if not is_trading_day(d):
            return None
        close = session_close(d)
    except Exception:                                               # noqa: BLE001
        return None
    if close is None:
        return None
    closed_at = datetime.combine(d, close, tzinfo=sessions.ET)
    return d if closed_at + WRITE_FROM <= et < closed_at + WRITE_UNTIL else None


def row_from(payload: Dict[str, Any]) -> Dict[str, Any]:
    calls = (payload or {}).get("calls") or {}
    detail = {k: {f: (calls.get(k) or {}).get(f) for f in KEEP} for k in CALLS}
    words = {k: (detail[k]["word"] if detail[k]["state"] == "ok" else None) for k in CALLS}
    return {"words": words, "detail": detail}


def _insert(session: date, now: datetime, row: Dict[str, Any]) -> bool:
    from stable_engine import db
    w = row["words"]
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(DDL)
            cur.execute(ADD_MARKUP)
            cur.execute(
                """INSERT INTO phone_calls_daily
                       (session_date, taken_at, market_mix, regime, crowd, premium, detail)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (session_date) DO NOTHING RETURNING session_date""",
                (session, now, w["market_mix"], w["regime"], w["crowd"], w["premium"],
                 json.dumps(row["detail"], default=str)))
            return cur.fetchone() is not None


async def maybe_write(now: datetime, payload: Optional[Dict[str, Any]], insert=_insert) -> Optional[bool]:
    """Called each Home cycle. None when nothing was due; True/False from the insert."""
    import asyncio
    session = window(now)
    if session is None or payload is None or _done["session"] == session:
        return None
    if _done["retry_at"] and now < _done["retry_at"]:
        return None
    try:
        wrote = await asyncio.to_thread(insert, session, now, row_from(payload))
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_calls_daily] write failed: %s", type(exc).__name__)
        _done["retry_at"] = now + timedelta(seconds=RETRY_S)
        return None
    _done.update(session=session, retry_at=None)
    return wrote


# ── PUT MARKUP, once a day (R-IV.1641(d), build 35) ─────────────────────────────────────────
# Six option-chain calls (SPY, QQQ, IWM; puts and calls apart), on the option_contracts tag, after
# the 16:45 ET iv snapshot has stored the session's expiries. Written into the session's own row,
# which the close write above has already made; the card's last twenty stored values are its
# "usual". It never makes a row of its own, so the close write's ON CONFLICT DO NOTHING is never
# beaten to the row.
MARKUP_FROM = time(16, 50)
MARKUP_UNTIL = time(20, 0)
MARKUP_TRIES = 3
MARKUP_RETRY_S = 1800
MARKUP_EARLIER = 20
_mk: Dict[str, Any] = {"session": None, "tries": 0, "retry_at": None, "running": False,
                       "column": False}


def markup_window(now: datetime) -> Optional[date]:
    from stable_engine import sessions
    from stable_engine.market_calendar import is_trading_day
    et = sessions.to_et(now)
    try:
        if not is_trading_day(et.date()):
            return None
    except Exception:                                               # noqa: BLE001
        return None
    return et.date() if MARKUP_FROM <= et.time() < MARKUP_UNTIL else None


#: Where each contract's delta comes from; stored on the card.
DELTA_FROM = "computed by the hub from each contract's implied volatility (Black-Scholes, no dividends)"


def chain_with_deltas(session: date):
    """fetch(ticker, expiry, kind) for `phone_vol.put_markup`, with every contract's delta filled in.

    The vendor's option-contracts route returns each contract's implied volatility but NO delta: the
    spec lists none, and a live probe on 2026-05-24 found it null on every contract
    (docs/codex-briefs/hub-get-options-chain-task1-spec-2026-05-24.md). PUT MARKUP is read AT 25
    delta, so without this it could never show a number. The delta is computed the way the hub's own
    option-chain service computes it: `bs_greeks_from_iv` on the vendor's volatility, the current
    share price and calendar days / 365. A delta the vendor does send is kept.

    Per day: six chain calls and three share prices, one per fund."""
    spots: Dict[str, Optional[float]] = {}

    async def fetch(ticker: str, expiry: str, kind: str):
        from integrations.risk_free_rate import RISK_FREE_RATE_3M
        from integrations.spot_price import spot_now
        from integrations.uw_api import get_options_snapshot
        from utils.options_math import bs_greeks_from_iv
        rows = await get_options_snapshot(ticker, expiration_date=expiry, contract_type=kind)
        if not rows:
            return rows
        if ticker not in spots:
            spots[ticker] = (await spot_now(ticker))[0]
        years = (date.fromisoformat(expiry) - session).days / 365.0
        out = []
        for c in rows:
            greeks = dict(c.get("greeks") or {})
            if greeks.get("delta") is None:
                greeks["delta"] = bs_greeks_from_iv(
                    spots[ticker], (c.get("details") or {}).get("strike_price"), years,
                    RISK_FREE_RATE_3M, c.get("implied_volatility"), kind)["delta"]
            out.append({**c, "greeks": greeks})
        return out
    return fetch


async def write_markup(conn, session: date, now: datetime, fetch=None) -> Optional[bool]:
    """One attempt. None: not due yet (no row, or no stored expiries). True: written. False: a
    reading without a number, kept for another try unless the tries are spent."""
    from services.read_only import phone_vol
    if not _mk["column"]:
        await conn.execute(ADD_MARKUP)
        _mk["column"] = True
    empty = await conn.fetchval(
        "SELECT put_markup IS NULL FROM phone_calls_daily WHERE session_date = $1", session)
    if empty is None:
        return None                                                 # the close row is not written yet
    if empty is False:
        _mk.update(session=session)
        return True
    stored = await conn.fetchval(
        """SELECT 1 FROM iv_snapshots WHERE ticker = 'SPY' AND session_date = $1
             AND term_structure IS NOT NULL""", session)
    if not stored:
        return None                                                 # the iv snapshot has not run
    earlier = [r["v"] for r in await conn.fetch(
        """SELECT (put_markup->>'value')::float AS v FROM phone_calls_daily
            WHERE session_date < $1 AND put_markup->>'state' = 'ok'
            ORDER BY session_date DESC LIMIT $2""", session, MARKUP_EARLIER)]
    card = await phone_vol.put_markup(conn, session, fetch or chain_with_deltas(session), earlier)
    card.update(as_of=now.isoformat(), delta_from=DELTA_FROM)
    _mk["tries"] += 1
    if card.get("state") != "ok" and _mk["tries"] < MARKUP_TRIES:
        return False
    await conn.execute(
        """UPDATE phone_calls_daily SET put_markup = $2::jsonb
            WHERE session_date = $1 AND put_markup IS NULL""", session, json.dumps(card, default=str))
    _mk.update(session=session)
    return card.get("state") == "ok"


async def maybe_write_markup(now: datetime, pool=None, fetch=None) -> Optional[bool]:
    """Called each Home cycle; cheap when nothing is due."""
    session = markup_window(now)
    if session is None or _mk["session"] == session or _mk["running"]:
        return None
    if _mk.get("for") != session:
        _mk.update(tries=0, retry_at=None)
        _mk["for"] = session
    if _mk["retry_at"] and now < _mk["retry_at"]:
        return None
    _mk["running"] = True
    try:
        if pool is None:
            from database.postgres_client import get_postgres_client
            pool = await get_postgres_client()
        async with pool.acquire() as conn:
            got = await write_markup(conn, session, now, fetch)
        if got is False:
            _mk["retry_at"] = now + timedelta(seconds=MARKUP_RETRY_S)
        return got
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_calls_daily] put markup write failed: %s", type(exc).__name__)
        _mk["retry_at"] = now + timedelta(seconds=RETRY_S)
        return None
    finally:
        _mk["running"] = False


def reset_for_tests() -> None:
    _done.update(session=None, retry_at=None)
    _mk.update(session=None, tries=0, retry_at=None, running=False, column=False)
    _mk.pop("for", None)
