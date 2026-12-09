"""Off-hours SPY alerts (build 24, R-IV.1613(d)1/4/5/6).

THE RULE. Outside the regular session, when SPY is 1% or more from the last regular close, one
alert per direction per night; then one more at each further whole percent (2%, 3%, ...). A "night"
is everything measured from ONE regular close -- after hours, overnight and the next pre-market
(and a whole weekend) -- so the key is the close's date. A jump from 0.5% to 2.3% between two reads
is ONE alert, at 2%.

WHAT IT READS. The overnight line's own SPY read (build 23, every 5 minutes), never a second vendor
call. A read whose price is more than 15 minutes old does not alert: the move would be old news.

WHAT IT SAYS. The move, the session, the Eastern time, the close it is measured from (by DATE,
never by price), and "options closed until 9:30 ET". No advice, no level, no book figure. It goes
through ntfy_push, whose money guard refuses a figure to the cent and whose payload never carries
the topic.

QUIET IN RTH (d)4: it acts only in pre-market, after hours and overnight, which is when the line
reads. The kill switch (webhooks/circuit_breaker.py) is not read, written or imported.

RECORDED (d)5: every fired alert is a row in stable_offhours_alerts, written BEFORE the push. The
row's unique key is what makes "once" hold across restarts: a row that already exists means the
alert already fired, and nothing is sent.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

from . import sessions
from .sessions import AFTER_HOURS, OVERNIGHT, PRE_MARKET

logger = logging.getLogger(__name__)

SYMBOL = "SPY"
FIRST_LEVEL = 1            # percent
STALE_AFTER_SECONDS = 15 * 60
ALERT_SESSIONS = (PRE_MARKET, AFTER_HOURS, OVERNIGHT)
SESSION_WORDS = {PRE_MARKET: "pre-market", AFTER_HOURS: "after hours", OVERNIGHT: "overnight session"}
_DOW = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def level_of(pct: float) -> int:
    """Whole percent reached, 0 under 1%. Floating noise at the edge rounds toward the level."""
    return int(math.floor(abs(pct) + 1e-9))


def decide(row: Dict[str, Any], fired_max: Dict[str, int], now: datetime) -> Optional[Dict[str, Any]]:
    """The alert this read earns, or None. `fired_max` is {direction: highest level fired} for
    this row's night. Pure: no clock but `now`, no I/O."""
    if row.get("symbol") != SYMBOL or row.get("pct") is None or row.get("base_date") is None:
        return None
    session = sessions.session_at(now)
    if session not in ALERT_SESSIONS or row.get("session") not in ALERT_SESSIONS:
        return None
    at = row.get("last_trade_at") or row.get("read_at")
    if at is None or (now - at).total_seconds() > STALE_AFTER_SECONDS:
        return None
    pct = float(row["pct"])
    level = level_of(pct)
    if level < FIRST_LEVEL:
        return None
    direction = "down" if pct < 0 else "up"
    if level <= fired_max.get(direction, 0):
        return None
    return {"symbol": SYMBOL, "base_date": row["base_date"], "direction": direction, "level": level,
            "pct": round(pct, 4), "session": row["session"], "price_at": at, "fired_at": now,
            "text": alert_text(pct, row["session"], at, row["base_date"])}


def alert_text(pct: float, session: str, at: datetime, base_date) -> str:
    """'SPY −1.2% vs Wed 12/9 regular close · overnight session · 2:14 AM ET · options closed until 9:30 ET'"""
    t = sessions.to_et(at)
    h = t.hour % 12 or 12
    clock = f"{h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'} ET"
    move = ("+" if pct >= 0 else "\u2212") + f"{abs(pct):.1f}%"
    close = f"{_DOW[base_date.weekday()]} {base_date.month}/{base_date.day} regular close"
    return f"{SYMBOL} {move} vs {close} \u00b7 {SESSION_WORDS.get(session, session)} \u00b7 {clock} \u00b7 options closed until 9:30 ET"


# ------------------------------------------------------------------ storage
def fired_for_night(base_date) -> Dict[str, int]:
    from . import db

    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT direction, max(level) FROM stable_offhours_alerts
                           WHERE symbol = %s AND base_date = %s GROUP BY direction""", (SYMBOL, base_date))
            return {d: int(m) for d, m in cur.fetchall()}


def record(alert: Dict[str, Any]) -> bool:
    """Insert the alert. False when that (night, direction, level) already fired."""
    from . import db

    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO stable_offhours_alerts
                       (symbol, base_date, direction, level, pct, session, price_at, fired_at, text)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (symbol, base_date, direction, level) DO NOTHING
                   RETURNING id""",
                (alert["symbol"], alert["base_date"], alert["direction"], alert["level"], alert["pct"],
                 alert["session"], alert["price_at"], alert["fired_at"], alert["text"]))
            return cur.fetchone() is not None


def mark_push(alert: Dict[str, Any], result: Dict[str, Any]) -> None:
    from . import db

    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""UPDATE stable_offhours_alerts SET push_sent = %s, push_reason = %s
                           WHERE symbol = %s AND base_date = %s AND direction = %s AND level = %s""",
                        (bool(result.get("sent")), (result.get("reason") or None),
                         alert["symbol"], alert["base_date"], alert["direction"], alert["level"]))


async def _push(alert: Dict[str, Any]) -> Dict[str, Any]:
    from integrations import ntfy_push

    kind = alert["text"].split(" \u00b7 ")[0][len(SYMBOL) + 1:]
    action = " \u00b7 ".join(alert["text"].split(" \u00b7 ")[1:])
    return await ntfy_push.send(SYMBOL, kind, action, title=f"Pandora: {SYMBOL} off-hours")


async def check(rows: Iterable[Dict[str, Any]], now: Optional[datetime] = None, *,
                fired: Callable[[Any], Dict[str, int]] = fired_for_night,
                write: Callable[[Dict[str, Any]], bool] = record,
                push: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]] = _push,
                note: Callable[[Dict[str, Any], Dict[str, Any]], None] = mark_push) -> List[Dict[str, Any]]:
    """Run the rule over one tick's reads. Never raises; returns the alerts that fired."""
    import asyncio

    now = now or datetime.now(timezone.utc)
    out = []
    for row in rows:
        try:
            if row.get("symbol") != SYMBOL or row.get("base_date") is None:
                continue
            fm = await asyncio.to_thread(fired, row["base_date"])
            alert = decide(row, fm, now)
            if alert is None:
                continue
            if not await asyncio.to_thread(write, alert):
                continue          # already fired: once means once
            try:
                result = await push(alert)
            except Exception as exc:  # noqa: BLE001 -- the row stands; the push failure is noted
                result = {"sent": False, "reason": type(exc).__name__}
            await asyncio.to_thread(note, alert, result)
            alert["push"] = result
            out.append(alert)
            logger.info("[offhours_alerts] %s %s %d%% (%s) push sent=%s", SYMBOL, alert["direction"],
                        alert["level"], alert["session"], result.get("sent"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[offhours_alerts] check failed: %s", type(exc).__name__)
    return out
