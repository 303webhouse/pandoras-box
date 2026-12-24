"""
Chronos Earnings Calendar API

Endpoints:
- GET /chronos/calendar          — Earnings for date range
- GET /chronos/book-impact       — Earnings affecting current positions
- GET /chronos/this-week         — This week's earnings summary
- GET /chronos/market-movers     — Top 15 by market cap reporting this week
- POST /chronos/refresh          — Manually trigger earnings refresh
"""
import logging
from datetime import date, timedelta
from typing import Optional

from fastapi import Depends, APIRouter, Query, HTTPException, Request

from database.postgres_client import get_postgres_client
from utils.position_overlap import ETF_COMPONENTS
from utils.pivot_auth import require_api_key

logger = logging.getLogger("chronos_api")
router = APIRouter(prefix="/chronos")


#: The market's own facts about a report. A caller without the key or a session gets these and nothing
#: else: the table also marks the names Nick holds or watches (in_position_book, in_watchlist,
#: position_overlap_details), and no open answer may say that (R-IV.1638(h), R-IV.1653(e)3). A list of
#: what is public, not of what is private, so a column added tomorrow is not served by accident.
PUBLIC_FIELDS = frozenset({
    "id", "ticker", "company_name", "report_date", "timing", "fiscal_period", "fiscal_year",
    "eps_estimate", "eps_actual", "revenue_estimate", "revenue_actual", "market_cap", "is_sp500",
    "expected_move", "expected_move_perc", "reaction", "last_updated",
})


def _rows_for(request: Request, rows) -> list:
    """The rows as dicts: whole for a signed-in caller, the public fields for anyone else."""
    from utils.write_guard import classify_credential
    if classify_credential("GET", request.headers, request.cookies) in ("key", "session"):
        return [dict(r) for r in rows]
    return [{k: v for k, v in dict(r).items() if k in PUBLIC_FIELDS} for r in rows]


def _monday_friday(ref: date = None):
    """Return (Monday, Friday) of the week containing ref (default: today)."""
    d = ref or date.today()
    monday = d - timedelta(days=d.weekday())
    friday = monday + timedelta(days=4)
    return monday, friday


async def init_chronos_table():
    """Create earnings_calendar table if it doesn't exist."""
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS earnings_calendar (
                id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
                ticker TEXT NOT NULL,
                company_name TEXT,
                report_date DATE NOT NULL,
                fiscal_period TEXT,
                fiscal_year INTEGER,
                timing TEXT CHECK (timing IN ('BMO', 'AMC', 'TNS', NULL)),
                eps_estimate NUMERIC(10,4),
                eps_actual NUMERIC(10,4),
                revenue_estimate BIGINT,
                revenue_actual BIGINT,
                market_cap BIGINT,
                in_position_book BOOLEAN DEFAULT FALSE,
                in_watchlist BOOLEAN DEFAULT FALSE,
                position_overlap_details JSONB,
                last_updated TIMESTAMPTZ DEFAULT NOW(),
                CONSTRAINT uq_earnings_ticker_date UNIQUE (ticker, report_date)
            )
        """)
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_earnings_date ON earnings_calendar (report_date)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_earnings_book ON earnings_calendar (in_position_book) WHERE in_position_book = TRUE")
    # R-IV.1461(f)2's four additive columns are added in main.py's boot block, right after
    # this call (R-IV.1052: a first-boot database has every column a reader selects).
    logger.info("earnings_calendar table ready")


# ── GET /chronos/calendar ──────────────────────────────────────────
@router.get("/calendar")
async def get_earnings_calendar(
    request: Request,
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    ticker: Optional[str] = Query(None),
):
    """Earnings for date range (default: today + 14 days)."""
    today = date.today()
    d_from = date.fromisoformat(date_from) if date_from else today
    d_to = date.fromisoformat(date_to) if date_to else today + timedelta(days=14)

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        if ticker:
            rows = await conn.fetch(
                "SELECT * FROM earnings_calendar WHERE report_date BETWEEN $1 AND $2 AND ticker = $3 ORDER BY report_date ASC",
                d_from, d_to, ticker.upper()
            )
        else:
            rows = await conn.fetch(
                "SELECT * FROM earnings_calendar WHERE report_date BETWEEN $1 AND $2 ORDER BY report_date ASC",
                d_from, d_to
            )

    return {"count": len(rows), "earnings": _rows_for(request, rows)}


# ── GET /chronos/book-impact ───────────────────────────────────────
@router.get("/book-impact")
async def get_book_impact(_=Depends(require_api_key)):
    """Earnings affecting current positions (next 14 days)."""
    today = date.today()
    d_to = today + timedelta(days=14)

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM earnings_calendar WHERE in_position_book = TRUE AND report_date BETWEEN $1 AND $2 ORDER BY report_date ASC",
            today, d_to
        )

        # Get position tickers for grouping
        pos_rows = await conn.fetch(
            "SELECT ticker FROM unified_positions WHERE status = 'OPEN'"
        )
    position_tickers = set(r["ticker"] for r in pos_rows)

    # Group by position ticker
    grouped = {}
    for row in rows:
        r = dict(row)
        ticker = r["ticker"]
        # Find which position(s) this earnings ticker maps to
        if ticker in position_tickers:
            grouped.setdefault(ticker, []).append(r)
        else:
            # Check ETF component mapping
            for pos_ticker in position_tickers:
                if ticker in ETF_COMPONENTS.get(pos_ticker, []):
                    grouped.setdefault(pos_ticker, []).append(r)

    # Calculate earnings_density per position
    result = {}
    for pos_ticker, earnings_list in grouped.items():
        total_components = len(ETF_COMPONENTS.get(pos_ticker, []))
        reporting_count = len(earnings_list)
        density = round(reporting_count / max(total_components, 1), 2)
        result[pos_ticker] = {
            "earnings": earnings_list,
            "reporting_count": reporting_count,
            "total_components": total_components,
            "earnings_density": density,
        }

    return {"positions_affected": len(result), "impact": result}


# ── GET /chronos/this-week ─────────────────────────────────────────
@router.get("/this-week")
async def get_this_week(request: Request):
    """This week's earnings summary."""
    monday, friday = _monday_friday()

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM earnings_calendar WHERE report_date BETWEEN $1 AND $2 ORDER BY report_date ASC",
            monday, friday
        )

    all_entries = _rows_for(request, rows)
    book_impact = [e for e in all_entries if e.get("in_position_book")]
    watchlist = [e for e in all_entries if e.get("in_watchlist")]
    # Top 15 by market cap
    by_mcap = sorted(all_entries, key=lambda e: e.get("market_cap") or 0, reverse=True)
    market_movers = by_mcap[:15]

    return {
        "week": f"{monday.isoformat()} to {friday.isoformat()}",
        "total_earnings": len(all_entries),
        "book_impact": book_impact,
        "watchlist": watchlist,
        "market_movers": market_movers,
    }


# ── GET /chronos/market-movers ─────────────────────────────────────
@router.get("/market-movers")
async def get_market_movers(
    request: Request,
    period: str = Query("this_week", regex="^(this_week|next_week)$"),
):
    """Top 15 earnings by market cap for the period."""
    today = date.today()
    if period == "next_week":
        next_monday = today + timedelta(days=(7 - today.weekday()))
        monday, friday = _monday_friday(next_monday)
    else:
        monday, friday = _monday_friday()

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM earnings_calendar WHERE report_date BETWEEN $1 AND $2 AND market_cap IS NOT NULL ORDER BY market_cap DESC LIMIT 15",
            monday, friday
        )

    return {"period": period, "movers": _rows_for(request, rows)}


# ── POST /chronos/refresh ─────────────────────────────────────────
@router.post("/refresh")
async def refresh_earnings(request: Request):
    """Manually trigger earnings refresh."""
    api_key = request.headers.get("X-API-Key") or request.query_params.get("api_key")
    import os
    expected = os.getenv("PIVOT_API_KEY") or ""
    if not api_key or api_key != expected:
        raise HTTPException(status_code=401, detail="Unauthorized")

    from jobs.chronos_ingest import run_chronos_earnings_ingest
    await run_chronos_earnings_ingest()
    return {"status": "ok", "message": "Earnings refresh complete"}


# ── GET /chronos/next-earnings/{ticker} ────────────────────────────
@router.get("/next-earnings/{ticker}")
async def get_next_earnings(ticker: str):
    """Get the next upcoming earnings date for a ticker."""
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT report_date, timing FROM earnings_calendar WHERE ticker = $1 AND report_date >= CURRENT_DATE ORDER BY report_date ASC LIMIT 1",
            ticker.upper()
        )
    if row:
        return {"ticker": ticker.upper(), "next_date": row["report_date"].isoformat(), "timing": row["timing"]}
    return {"ticker": ticker.upper(), "next_date": None, "timing": None}


# ── GET /chronos/next-earnings-batch ───────────────────────────────
@router.get("/next-earnings-batch")
async def get_next_earnings_batch(tickers: str = Query(..., description="Comma-separated tickers")):
    """Batch fetch next earnings dates for multiple tickers.
    For ETF tickers, resolves component holdings and returns earliest component earnings.
    """
    ticker_list = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    if not ticker_list:
        return {"earnings": {}}

    pool = await get_postgres_client()
    result = {}

    # Separate direct tickers from ETF tickers
    direct_tickers = []
    etf_tickers = {}
    for t in ticker_list:
        components = ETF_COMPONENTS.get(t, [])
        if components:
            etf_tickers[t] = components
        else:
            direct_tickers.append(t)

    async with pool.acquire() as conn:
        # 1. Direct ticker lookups (individual stocks)
        if direct_tickers:
            rows = await conn.fetch(
                """SELECT DISTINCT ON (ticker) ticker, report_date, timing
                   FROM earnings_calendar
                   WHERE ticker = ANY($1) AND report_date >= CURRENT_DATE
                   ORDER BY ticker, report_date ASC""",
                direct_tickers
            )
            for r in rows:
                result[r["ticker"]] = {
                    "date": r["report_date"].isoformat(),
                    "timing": r["timing"]
                }

        # 2. ETF component lookups — find earliest component earnings for each ETF
        for etf_ticker, components in etf_tickers.items():
            if not components:
                continue
            comp_rows = await conn.fetch(
                """SELECT ticker, report_date, timing
                   FROM earnings_calendar
                   WHERE ticker = ANY($1) AND report_date >= CURRENT_DATE
                   ORDER BY report_date ASC
                   LIMIT 10""",
                components
            )
            if comp_rows:
                first = comp_rows[0]
                result[etf_ticker] = {
                    "date": first["report_date"].isoformat(),
                    "timing": first["timing"],
                    "component": first["ticker"],
                    "components_reporting": len(comp_rows),
                    "is_etf": True
                }

    return {"earnings": result}


# ── GET /chronos/upcoming ──────────────────────────────────────────
@router.get("/upcoming")
async def get_upcoming_earnings(request: Request, days: int = Query(14, ge=1, le=30)):
    """Upcoming earnings for the next N days; the position and watchlist flags for a signed-in caller."""
    today = date.today()
    d_to = today + timedelta(days=days)

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT ticker, company_name, report_date, timing,
                      eps_estimate, in_position_book, in_watchlist,
                      position_overlap_details
               FROM earnings_calendar
               WHERE report_date BETWEEN $1 AND $2
               ORDER BY report_date ASC, ticker ASC""",
            today, d_to
        )

    entries = _rows_for(request, rows)
    book_impact = [e for e in entries if e.get("in_position_book")]

    return {
        "range": f"{today.isoformat()} to {d_to.isoformat()}",
        "total": len(entries),
        "book_impact": book_impact,
        "all_earnings": entries,
    }
