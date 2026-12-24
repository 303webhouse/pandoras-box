"""SPY's overnight volume, a RECORD and not an alert (R-IV.1655(a), rule D of the 12-24 proposal).

THE RULE. When SPY's shares in the last half hour are at least 4 times the usual for that same half
hour of the night, and at least the floor (60,000 shares before 4 AM ET, 200,000 after), one row is
written for that night. The usual is the middle of the last ten nights at the same clock time; with
fewer than five there is no usual and no row. A night is everything measured from one regular close, so
it is once per close, a weekend included.

NOTHING IS SENT. The row says when, how many shares, the usual, and SPY's move then and at the open.
When 30 nights exist SPINE decides whether it ever came before a move. Display only (#42): nothing
reads these rows to size, mark, alert or decide.

WHAT IT READS. stable_ext_quote_reads, the overnight line's own rows (one every five minutes, from
9 PM ET to the open). No vendor call. The vendor's count is cumulative and starts again at 8 PM ET, so
a half hour is one read less the read thirty minutes before it, both of the same night.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import sessions
from .sessions import OVERNIGHT, PRE_MARKET

logger = logging.getLogger(__name__)

SYMBOL = "SPY"
TIMES_USUAL = 4.0
NIGHTS_BACK = 10
NIGHTS_NEEDED = 5
HALF_HOUR = timedelta(minutes=30)
#: How far from the exact minute a read may be and still stand for it (the reads are five minutes apart).
NEAR = timedelta(minutes=4)
FLOOR_NIGHT, FLOOR_MORNING = 60_000, 200_000       # shares in the half hour, before and from 4 AM ET
SESSIONS = (OVERNIGHT, PRE_MARKET)

DDL = """CREATE TABLE IF NOT EXISTS stable_overnight_volume (
    base_date    DATE PRIMARY KEY,          -- the regular close the night is measured from: once a night
    symbol       TEXT NOT NULL,
    read_at      TIMESTAMPTZ NOT NULL,      -- the read that fired it
    session      TEXT NOT NULL,             -- overnight | pre_market
    shares       BIGINT NOT NULL,           -- in the half hour to read_at
    usual        DOUBLE PRECISION NOT NULL, -- the middle of the earlier nights' same half hour
    nights       INTEGER NOT NULL,          -- how many earlier nights that is
    pct_then     DOUBLE PRECISION,          -- SPY against that close when it fired
    pct_open     DOUBLE PRECISION           -- and at the last read before the open
)"""

Read = Tuple[date, datetime, int]           # (base_date, read_at, the vendor's cumulative volume)


def clock_minutes(at: datetime) -> int:
    """Minutes since 8 PM ET, when the vendor's count starts again. 9 PM is 60, 4 AM is 480."""
    et = sessions.to_et(at)
    return ((et.hour * 60 + et.minute) - 20 * 60) % (24 * 60)


def half_hour(night: List[Tuple[datetime, int]], at_minute: int) -> Optional[int]:
    """Shares in the 30 minutes that end at `at_minute` of the night's clock, or None when either end
    has no read near it. A count that went down is not a half hour (the vendor corrected itself)."""
    def near(minute: int) -> Optional[int]:
        best = min(night, key=lambda r: abs(clock_minutes(r[0]) - minute), default=None)
        if best is None or abs(clock_minutes(best[0]) - minute) > NEAR.total_seconds() / 60:
            return None
        return best[1]

    now, before = near(at_minute), near(at_minute - 30)
    return now - before if now is not None and before is not None and now >= before else None


def decide(reads: Iterable[Read], base_date: date, at: datetime) -> Optional[Dict[str, Any]]:
    """The night's event at `at`, or None. Pure: only the reads it is given."""
    minute = clock_minutes(at)
    if minute < 90 or minute >= 810:                    # the first half hour ends at 9:30 PM; the open is 9:30 AM
        return None
    nights: Dict[date, List[Tuple[datetime, int]]] = {}
    for night, read_at, volume in reads:
        if volume is not None and read_at <= at:
            nights.setdefault(night, []).append((read_at, int(volume)))
    shares = half_hour(nights.get(base_date, []), minute)
    if shares is None or shares < (FLOOR_NIGHT if minute < 480 else FLOOR_MORNING):
        return None
    earlier = [half_hour(nights[n], minute) for n in sorted(nights, reverse=True) if n < base_date]
    earlier = [v for v in earlier if v is not None][:NIGHTS_BACK]
    if len(earlier) < NIGHTS_NEEDED:
        return None
    usual = float(median(earlier))
    if usual <= 0 or shares < TIMES_USUAL * usual:
        return None
    return {"shares": shares, "usual": usual, "nights": len(earlier)}


# ------------------------------------------------------------------ storage
def reads_since(since: datetime) -> List[Read]:
    from . import db

    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT base_date, read_at, volume FROM stable_ext_quote_reads
                           WHERE symbol = %s AND read_at >= %s AND session = ANY(%s)
                             AND volume IS NOT NULL AND base_date IS NOT NULL
                           ORDER BY read_at""", (SYMBOL, since, list(SESSIONS)))
            return [(b, r, int(v)) for b, r, v in cur.fetchall()]


def record(event: Dict[str, Any]) -> bool:
    """One row a night. False when the night already has one."""
    from . import db

    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(DDL)
            cur.execute(
                """INSERT INTO stable_overnight_volume
                       (base_date, symbol, read_at, session, shares, usual, nights, pct_then)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (base_date) DO NOTHING RETURNING base_date""",
                (event["base_date"], SYMBOL, event["read_at"], event["session"], event["shares"],
                 event["usual"], event["nights"], event["pct_then"]))
            return cur.fetchone() is not None


def note_open(base_date: date, pct: float) -> None:
    """The night's row, if it has one, learns where SPY stood at the last read before the open."""
    from . import db

    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(DDL)
            cur.execute("UPDATE stable_overnight_volume SET pct_open = %s WHERE base_date = %s",
                        (pct, base_date))


async def check(rows: Iterable[Dict[str, Any]], now: Optional[datetime] = None, *,
                history: Callable[[datetime], List[Read]] = reads_since,
                write: Callable[[Dict[str, Any]], bool] = record,
                at_open: Callable[[date, float], None] = note_open) -> Optional[Dict[str, Any]]:
    """After the overnight line has stored a tick's reads. Never raises; returns the event it wrote."""
    import asyncio

    now = now or datetime.now(timezone.utc)
    try:
        row = next((r for r in rows if r.get("symbol") == SYMBOL), None)
        if (row is None or row.get("base_date") is None or row.get("volume") is None
                or row.get("session") not in SESSIONS):
            return None
        at = row.get("read_at") or now
        if clock_minutes(at) >= 800 and row.get("pct") is not None:                   # from 9:20 AM ET
            await asyncio.to_thread(at_open, row["base_date"], float(row["pct"]))
        reads = await asyncio.to_thread(history, at - timedelta(days=24))
        found = decide(reads, row["base_date"], at)
        if found is None:
            return None
        event = dict(found, base_date=row["base_date"], read_at=at, session=row["session"], pct_then=row.get("pct"))
        if not await asyncio.to_thread(write, event):
            return None                                 # once a night means once
        logger.info("[overnight_volume] %s %d shares in the half hour, %.1f times usual (%d nights): recorded, not sent",
                    SYMBOL, event["shares"], event["shares"] / event["usual"], event["nights"])
        return event
    except Exception as exc:                            # noqa: BLE001 -- the line's reads must stand
        logger.warning("[overnight_volume] check failed: %s", type(exc).__name__)
        return None
