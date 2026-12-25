"""How far a stock usually moves on its own report (R-IV.1674), once an evening.

WHICH NAMES. The ten largest companies that report within the calendar's ten sessions, and the names
in the book that do. Each is asked for ONCE before its report: a row younger than 30 days is kept, so a
name costs one vendor call a quarter. At most 25 calls an evening (tag earnings_dates, 100 a day).

THE FIGURE. The vendor's post_earnings_move_1d, "the 1 day % move after the earnings report", sent as a
fraction ("0.0724" is 7.24%). `usual_pct` is the average of its SIZE over the last four reports, in
percent; three are enough, fewer give none. A value above 1 would be a move of more than 100%: then
the unit is in doubt and the name gets no figure, never a wrong one.

The table holds the size of a company's past moves and nothing else. It does not say which names came
from the book, no open answer lists it, and the job's record gives counts only.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from services.read_only import report_moves as rm

logger = logging.getLogger("report_moves")

JOB_NAME = "report_moves"
LARGEST, REPORTS, MIN_REPORTS = 10, 4, 3
KEEP_DAYS, KEEP_EMPTY_DAYS = 30, 7
MAX_CALLS = 25

DDL = """CREATE TABLE IF NOT EXISTS report_moves (
    ticker       TEXT PRIMARY KEY,
    usual_pct    NUMERIC,                  -- average size of the one-day move, percent; NULL below three reports
    reports      INTEGER NOT NULL DEFAULT 0,
    last_report  DATE,
    fetched_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
)"""
UPSERT = """
    INSERT INTO report_moves (ticker, usual_pct, reports, last_report, fetched_at)
    VALUES ($1, $2, $3, $4, NOW())
    ON CONFLICT (ticker) DO UPDATE SET usual_pct = EXCLUDED.usual_pct, reports = EXCLUDED.reports,
        last_report = EXCLUDED.last_report, fetched_at = NOW()
"""
HELD_SQL = """
    SELECT DISTINCT e.ticker FROM earnings_calendar e
      JOIN unified_positions p ON UPPER(p.ticker) = e.ticker AND p.status = 'OPEN'
     WHERE e.report_date BETWEEN $1 AND $2
"""
FRESH_SQL = """
    SELECT ticker FROM report_moves WHERE ticker = ANY($1::text[])
       AND fetched_at >= NOW() - make_interval(days => CASE WHEN usual_pct IS NULL THEN $3::int ELSE $2::int END)
"""


def usual_move(rows: Optional[Iterable[Dict[str, Any]]], today: date) -> Dict[str, Any]:
    """{"usual_pct", "reports", "last_report"} from the vendor's past reports of one name."""
    past = []
    for r in rows or []:
        try:
            day, v = date.fromisoformat(str(r.get("report_date"))[:10]), float(r.get("post_earnings_move_1d"))
        except (TypeError, ValueError, AttributeError):
            continue
        if day < today and v == v:
            past.append((day, abs(v)))
    past = sorted(past, reverse=True)[:REPORTS]
    out = {"usual_pct": None, "reports": len(past), "last_report": past[0][0] if past else None}
    if len(past) >= MIN_REPORTS and max(v for _, v in past) <= 1.0:
        out["usual_pct"] = round(sum(v for _, v in past) / len(past) * 100.0, 2)
    return out


async def wanted(conn, now: datetime) -> List[str]:
    """The names to ask for tonight: the largest first, then the book's, without those already known."""
    span = rm.window(now)
    names = [r["symbol"] for r in rm.pick(await conn.fetch(rm.LARGEST_SQL, *span), now, LARGEST)]
    names += sorted(r["ticker"] for r in await conn.fetch(HELD_SQL, *span))
    names = list(dict.fromkeys(names))
    if not names:
        return []
    fresh = {r["ticker"] for r in await conn.fetch(FRESH_SQL, names, KEEP_DAYS, KEEP_EMPTY_DAYS)}
    return [t for t in names if t not in fresh][:MAX_CALLS]


async def run(now: Optional[datetime] = None, get_past=None) -> Dict[str, Any]:
    """One evening's pass. A name whose call fails keeps what it has and is asked again tomorrow."""
    from database.postgres_client import get_postgres_client
    from jobs import job_runs
    if get_past is None:
        from integrations.uw_api import get_earnings_dates as get_past
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(rm.ET).date()
    pool = await get_postgres_client()
    run_id = await job_runs.start_run(JOB_NAME, today)          # a row every evening, also when nobody is asked
    names: List[str] = []
    written = failed = without = 0
    try:
        async with pool.acquire() as conn:
            names = await wanted(conn, now)
        for t in names:
            try:
                rows = await get_past(t)
            except Exception as exc:                                # noqa: BLE001
                logger.warning("[report_moves] a call failed: %s", type(exc).__name__)
                rows = None
            if not isinstance(rows, list):
                failed += 1
                continue
            got = usual_move(rows, today)
            without += got["usual_pct"] is None
            async with pool.acquire() as conn:
                await conn.execute(UPSERT, t, got["usual_pct"], got["reports"], got["last_report"])
            written += 1
    except Exception as exc:                                        # noqa: BLE001
        # A database error can quote the row it failed on. Only its kind is kept.
        await job_runs.finish_run(run_id, "error", rows_touched=written, error="report_moves: %s" % type(exc).__name__)
        return {"asked": len(names), "written": written, "failed": failed, "error": type(exc).__name__}
    await job_runs.finish_run(run_id, "partial" if failed else "ok", rows_touched=written,
                              skip_reason="%d asked, %d written, %d without a figure, %d calls failed" % (len(names), written, without, failed))
    return {"asked": len(names), "written": written, "failed": failed, "without": without}
