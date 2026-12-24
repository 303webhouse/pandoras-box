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
from datetime import date, datetime, timedelta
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
    detail        JSONB NOT NULL           -- per call: state, word, lean, number, position, fact
)"""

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


def reset_for_tests() -> None:
    _done.update(session=None, retry_at=None)
