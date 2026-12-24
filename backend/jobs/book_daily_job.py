"""One Yahoo request a night for the names in the book (R-IV.1658(g)2, R-IV.1662).

BOOK's ladder needs a beta for every name held, and the hub stores daily bars for fewer than half
of them. This job asks Yahoo ONCE after the close for all of them together, and keeps one row a
name a day: the close, the close before it, the RAW beta to SPY and the three-month rate. It is the
only new vendor call on the BOOK screen; the screen itself only reads this table.

THE BETA. 60 daily returns against SPY's, matched BY DATE: a return counts only where the name and
SPY both have that day and SPY's day before. Fewer than 50 matched days give no beta, never 1.0.
Raw, not Blume's 0.67b + 0.33 (R-IV.1658(g)5): that rule would have a Treasury-bill fund fall a
third as much as SPY and an inverse fund move too little.

A NAME BOUGHT TODAY does not wait for tonight: the hourly run asks once for the names that have no
row for the last session (and SPY), and does nothing when every name has one.

A SHORT DAY IS NOT WRITTEN AS A WHOLE ONE. Each row carries the date of its OWN newest bar. When
SPY's newest bar is not the session asked for, nothing is written and the run is retried. That run
is recorded `degraded`, as the nightly's is: Yahoo being late is not this job being broken, and two
`error` runs in a row would raise the flatline alarm.

The table names what he holds, so it is read only behind the sign-in (services.read_only.phone_book).
The job's own record must not name it either: /health shows a job's last error to anyone.
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import date, datetime, time, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger("book_daily")

ET = ZoneInfo("America/New_York")
JOB_NAME = "book_daily"
RUN_AFTER = time(16, 40)
SESSIONS, MIN_SESSIONS = 60, 50
BENCH = "SPY"

DDL = """CREATE TABLE IF NOT EXISTS book_daily (
    ticker        TEXT NOT NULL,
    session_date  DATE NOT NULL,            -- ET date of the name's own newest daily bar
    close         NUMERIC NOT NULL,
    prev_close    NUMERIC,
    beta          NUMERIC,                  -- raw, to SPY; NULL below 50 matched days
    beta_days     INTEGER NOT NULL DEFAULT 0,
    rate          NUMERIC,                  -- the three-month Treasury that day, as a decimal
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (ticker, session_date)
)"""
UPSERT = """
    INSERT INTO book_daily (ticker, session_date, close, prev_close, beta, beta_days, rate, fetched_at)
    VALUES ($1, $2, $3, $4, $5, $6, $7, NOW())
    ON CONFLICT (ticker, session_date) DO UPDATE SET
        close = EXCLUDED.close, prev_close = EXCLUDED.prev_close, beta = EXCLUDED.beta,
        beta_days = EXCLUDED.beta_days, rate = COALESCE(EXCLUDED.rate, book_daily.rate), fetched_at = NOW()
"""
OPEN_NAMES = "SELECT DISTINCT UPPER(ticker) AS ticker FROM unified_positions WHERE status = 'OPEN'"
NEW_NAMES = """SELECT DISTINCT UPPER(p.ticker) AS ticker FROM unified_positions p WHERE p.status = 'OPEN'
               AND NOT EXISTS (SELECT 1 FROM book_daily b WHERE b.ticker = UPPER(p.ticker) AND b.session_date >= $1)"""
#: Asked for already, by session: a name Yahoo has nothing for is not asked for again every hour.
_asked: Dict[date, set] = {}

Closes = Dict[str, List[Tuple[date, float]]]


# ── pure ────────────────────────────────────────────────────────────────────────────────────

def raw_beta(name: Sequence[Tuple[date, float]], bench: Sequence[Tuple[date, float]]
             ) -> Tuple[Optional[float], int]:
    """(raw beta, matched days). A day is matched when both have it and both have SPY's day before."""
    a, b = dict(name), dict(bench)
    days = sorted(b)
    xs, ys = [], []
    for before, day in zip(days, days[1:]):
        if day in a and before in a and a[before] > 0 and b[before] > 0:
            xs.append(b[day] / b[before] - 1.0)
            ys.append(a[day] / a[before] - 1.0)
    xs, ys = xs[-SESSIONS:], ys[-SESSIONS:]
    n = len(xs)
    if n < MIN_SESSIONS:
        return None, n
    mx, my = sum(xs) / n, sum(ys) / n
    var = sum((x - mx) ** 2 for x in xs)
    if var <= 0:
        return None, n
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var, n


def rows_from(closes: Closes, session: date) -> List[Dict[str, Any]]:
    """One row a name. Empty when SPY's own newest bar is not `session`: the day is short."""
    bench = [r for r in closes.get(BENCH, []) if r[0] <= session]
    if not bench or bench[-1][0] != session:
        return []
    out = []
    for ticker in sorted(closes):
        series = [r for r in closes[ticker] if r[0] <= session]
        if not series:
            continue
        beta, n = (1.0, SESSIONS) if ticker == BENCH else raw_beta(series, bench)
        out.append({"ticker": ticker, "session_date": series[-1][0], "close": series[-1][1],
                    "prev_close": series[-2][1] if len(series) > 1 else None,
                    "beta": None if beta is None else round(beta, 4), "beta_days": n})
    return out


def session_due(now_et: datetime) -> date:
    """The newest settled session: today's from 40 minutes after its own close, else the last one."""
    from stable_engine.market_calendar import is_trading_day, previous_trading_day, session_close
    d = now_et.date()
    if is_trading_day(d):
        close = session_close(d) or time(16, 0)
        ready = min(datetime.combine(d, RUN_AFTER, tzinfo=ET),
                    datetime.combine(d, close, tzinfo=ET) + timedelta(minutes=40))
        if now_et >= ready:
            return d
    return previous_trading_day(d)


# ── the one request ─────────────────────────────────────────────────────────────────────────

def fetch(tickers: Sequence[str], yf=None) -> Closes:
    """{ticker: [(date, close)]} ascending, one batched request. A name Yahoo has nothing for is absent."""
    if yf is None:
        import yfinance as yf
    syms = sorted({str(t).upper() for t in tickers if str(t).strip()} | {BENCH})
    frame = yf.download(syms, period="6mo", interval="1d", auto_adjust=True, progress=False,
                        threads=False, group_by="ticker")
    out: Closes = {}
    if frame is None or getattr(frame, "empty", True):
        return out
    for sym in syms:
        try:
            sub = frame[sym]["Close"] if len(syms) > 1 else frame["Close"]
        except Exception:                                           # noqa: BLE001
            continue
        rows: Dict[date, float] = {}
        for idx, v in sub.items():
            try:
                c = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(c) and c > 0:
                rows[idx.date() if hasattr(idx, "date") else idx] = c
        if rows:
            out[sym] = sorted(rows.items())
    return out


def three_month_rate() -> Optional[float]:
    """The three-month Treasury as a decimal, from the hub's own FRED read. None when FRED is quiet."""
    try:
        from integrations import fred_series as fred
        _, level = fred.latest(fred.fetch_series("DGS3MO"))
        return None if level is None else level / 100.0
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[book_daily] no three-month rate: %s", type(exc).__name__)
        return None


# ── the run ─────────────────────────────────────────────────────────────────────────────────

async def write_session(conn, session: date, fetcher: Callable[[Sequence[str]], Closes] = fetch,
                        rate: Callable[[], Optional[float]] = three_month_rate,
                        names: Optional[List[str]] = None) -> Dict[str, Any]:
    if names is None:
        names = [r["ticker"] for r in await conn.fetch(OPEN_NAMES) if r["ticker"]]
    if not names:
        return {"rows_touched": 0, "names": 0}
    rows = rows_from(await asyncio.to_thread(fetcher, names), session)
    if not rows:
        from jobs.stable_jobs import NightlyDegraded
        raise NightlyDegraded("book_daily %s: Yahoo has no SPY bar for the session yet" % session)
    r = await asyncio.to_thread(rate)
    for x in rows:
        await conn.execute(UPSERT, x["ticker"], x["session_date"], x["close"], x["prev_close"],
                           x["beta"], x["beta_days"], r)
    return {"rows_touched": len(rows), "names": len(names),
            "no_beta": sum(1 for x in rows if x["beta"] is None)}


async def new_names(conn, session: date) -> List[str]:
    """The open names without a row for this session, each given once per session."""
    asked = _asked.setdefault(session, set())
    names = [r["ticker"] for r in await conn.fetch(NEW_NAMES, session) if r["ticker"] and r["ticker"] not in asked]
    asked.update(names)
    for old in [d for d in _asked if d < session]:
        del _asked[old]
    return names


async def run(now: Optional[datetime] = None) -> Dict[str, Any]:
    """The newest settled session, once, recorded in job_runs so that a restart does not repeat it;
    after that, only the names that came into the book since."""
    from database.postgres_client import get_postgres_client
    from jobs.job_runs import has_completed
    from jobs.stable_jobs import NightlyDegraded, _record

    session = session_due((now or datetime.now(ET)).astimezone(ET))
    if await has_completed(JOB_NAME, session) is True:
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            names = await new_names(conn, session)
            if not names:
                return {"session": session.isoformat(), "done": "already"}
            return {"session": session.isoformat(), "new": await write_session(conn, session, names=names)}

    async def _one():
        try:
            pool = await get_postgres_client()
            async with pool.acquire() as conn:
                return await write_session(conn, session)
        except NightlyDegraded:
            raise
        except Exception as exc:                                    # noqa: BLE001
            # A database error quotes the row it failed on, name and all. Only its kind is kept.
            raise RuntimeError("book_daily %s: %s" % (session, type(exc).__name__)) from None

    return {"session": session.isoformat(), "result": await _record(JOB_NAME, _one, session_date=session)}
