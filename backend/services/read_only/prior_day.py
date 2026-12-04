"""The prior session's high and low for one ticker -- R-IV.1587(c), build 9. Read-only.

Backs GET /api/board/prior-day/{ticker}, beside /api/board/levels/{ticker}, and the phone's
"Prior day high and low" card on the Levels screen.

THE SOURCE is `stable_daily_bars`, the table the stable engine's nightly job already writes. No
vendor is called from here. Over 2026-11-24..12-01 its highs and lows matched the Polygon
settled series (`regime_daily_bars`) to the cent on SPY, QQQ and IWM; it is used rather than that
series because it holds all six index ETFs the Levels screen shows, and the Polygon one holds
three.

THE CALENDAR GUARD, because that feed is known to drop sessions. "The prior session" is the
market calendar's answer -- `last_settled_session`, the newest trading day whose close has
passed (mid-session: yesterday; after the close: today; a weekend: Friday) -- never the newest
row in the table:
  * the newest stored row on or before that session IS that session -> served current;
  * it is OLDER -> served with `degraded: true` and its own date, so a reader shows it dimmed
    with the date rather than as yesterday's;
  * no row at all -> `available: false`;
  * a row dated AFTER the prior session (a provisional bar for today's open session) is never
    read: today's own range would make every "above the prior high" trivially true;
  * a missing high or low is never served as zero.

A READ NEVER WAITS ON A WRITER (R-IV.1052(b)): the table is created only by the stable engine's
writers, so this read runs the table's own DDL (stable_engine.db.DAILY_BARS_DDL, one author)
before it selects.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, time, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from services.read_only.board import _envelope

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
SOURCE = "stable_daily_bars (the stable engine's nightly daily bars)"
_TICKER = re.compile(r"[A-Z][A-Z0-9.\-]{0,9}")


def _session_close(d: date) -> datetime:
    """The session's 16:00 ET close as a UTC instant: the moment its high and low were final."""
    return datetime.combine(d, time(16, 0), tzinfo=ET).astimezone(timezone.utc)


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None                                    # NaN is not a price


async def get_prior_day(ticker: str, *, now: Optional[datetime] = None, pool=None) -> Dict[str, Any]:
    tk = (ticker or "").strip().upper()
    if not _TICKER.fullmatch(tk):
        return _envelope(None, None, True, ticker=tk, available=False, source=SOURCE,
                         basis="not a ticker symbol")
    try:
        from stable_engine.market_calendar import last_settled_session
        expected = last_settled_session(now)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[prior_day] calendar could not answer: %s", type(exc).__name__)
        return _envelope(None, None, True, ticker=tk, available=False, source=SOURCE,
                         basis="the market calendar could not name the prior session (%s)"
                         % type(exc).__name__)
    try:
        from stable_engine.db import DAILY_BARS_DDL
        if pool is None:
            from database.postgres_client import get_postgres_client
            pool = await get_postgres_client()
        async with pool.acquire() as conn:
            await conn.execute(DAILY_BARS_DDL)
            row = await conn.fetchrow(
                "SELECT date, h, l, c FROM stable_daily_bars"
                " WHERE ticker = $1 AND date <= $2 ORDER BY date DESC LIMIT 1", tk, expected)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[prior_day] read failed for %s: %s", tk, type(exc).__name__)
        return _envelope(None, None, True, ticker=tk, available=False, source=SOURCE,
                         prior_session=expected.isoformat(), error=type(exc).__name__,
                         basis="the daily bars could not be read")
    if row is None:
        return _envelope(None, None, True, ticker=tk, available=False, source=SOURCE,
                         prior_session=expected.isoformat(),
                         basis="no daily bar stored for this ticker on or before %s" % expected)
    session = row["date"]
    high, low, close = _num(row["h"]), _num(row["l"]), _num(row["c"])
    if high is None or low is None:
        return _envelope(_session_close(session), "close", True, ticker=tk, available=False,
                         source=SOURCE, prior_session=expected.isoformat(),
                         session=session.isoformat(),
                         basis="the %s bar carries no high or low" % session)
    current = session == expected
    return _envelope(
        _session_close(session), "close", not current,
        ticker=tk, available=True, source=SOURCE,
        prior_session=expected.isoformat(), session=session.isoformat(),
        high=high, low=low, close=close,
        basis=("the prior session, %s" % session) if current else
              ("the newest stored bar is %s; the prior session %s is not stored yet"
               % (session, expected)),
    )
