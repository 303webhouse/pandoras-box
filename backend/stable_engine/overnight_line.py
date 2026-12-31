"""The overnight line (build 23, R-IV.1613(c)): SPY, QQQ and IWM outside the regular session.

WHAT IT IS. One line per name: the last price, the percent against the last REGULAR close, the
session (build 18's value) and the Eastern time of the price, e.g.

    Overnight · SPY 100.00 · −0.4% vs Wed close · 2:14 AM ET

drawn in every session that is not regular and not closed. When closed it says so, with the next
session's start. DISPLAY ONLY (#42): nothing reads these rows to size, mark, alert or decide.

SOURCE. The existing quote path -- UW /stock-state, the call `services.read_only.quote.get_quote`
makes first -- under its own caller tag (`overnight_line`), which the governor treats with the
off-hours rules like every other tag. ONE call per name per read, every 5 minutes, only while the
session is pre-market, after hours or overnight. The regular close comes from the quote path's
`_regular_closes` (UW /ohlc/1d, caller `ohlc_quote`), asked once per name per settled session.

STORAGE. One row per read in `stable_ext_quote_reads`, kept (no purge). NOT `stable_ext_quotes`:
that table is keyed one row per symbol and is upserted by the yfinance strip every tick, so a
row per read there would overwrite itself. Same family, its own history table beside it.

STALE / FAILED. A price whose own time is more than 15 minutes old is served `stale` with its
age (the page dims it). A read that produced no price is served `no_reading` with the reason.

FOUR MORE FUNDS AT NIGHT (R-IV.1690). DIA, USO, GLD and IEF are read here too, in the overnight session
alone (21:00-04:00 ET) and every ten minutes, under a tag of their own (`overnight_funds`, 168 calls a
night): Yahoo has bars of them from 4:00 to 20:00 and none at night, and its futures are gone. They are
stored beside the three and never drawn on this line; ext_hours puts them into its rows (reads_since).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import sessions
from .sessions import AFTER_HOURS, CLOSED, OVERNIGHT, PRE_MARKET, REGULAR

logger = logging.getLogger(__name__)

NAMES = ("SPY", "QQQ", "IWM")
CALLER = "overnight_line"
READ_EVERY_SECONDS = 300
NIGHT_ONLY = ("DIA", "USO", "GLD", "IEF")
NIGHT_NAMES = NAMES + NIGHT_ONLY
NIGHT_ONLY_CALLER = "overnight_funds"
NIGHT_ONLY_EVERY = timedelta(minutes=9)      # every second read of the five-minute loop
STALE_AFTER_SECONDS = 15 * 60
LIVE_SESSIONS = (PRE_MARKET, AFTER_HOURS, OVERNIGHT)

SESSION_WORD = {PRE_MARKET: "Pre-market", AFTER_HOURS: "After hours", OVERNIGHT: "Overnight",
                REGULAR: "Regular session", CLOSED: "Closed"}
_DOW = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


# ------------------------------------------------------------------ words
def et_clock(instant: datetime) -> str:
    """'2:14 AM ET' -- the exchange's clock, never UTC."""
    t = sessions.to_et(instant)
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'} ET"


def day_words(d: date) -> str:
    """'Wed 12/9'."""
    return f"{_DOW[d.weekday()]} {d.month}/{d.day}"


def signed_pct(p: float) -> str:
    """'−0.4%' / '+1.2%', one decimal, a true minus sign."""
    return ("+" if p >= 0 else "−") + f"{abs(p):.1f}%"


def age_words(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 60:
        return f"{m} min old"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m old"


# ------------------------------------------------------------------ sessions
def should_read(now: datetime) -> bool:
    """Read only in the three sessions the line is drawn in. An unknown session reads nothing."""
    return sessions.session_at(now) in LIVE_SESSIONS


def next_session_start(now: datetime, horizon_days: int = 6) -> Optional[Dict[str, Any]]:
    """The next instant the session stops being closed, and which session opens then.

    Every boundary (04:00, 09:30, 13:00, 16:00, 20:00, 21:00 ET) falls on a half hour, so a walk
    in 30-minute steps from the next half hour finds it exactly. None past the horizon or when
    the calendar cannot answer."""
    et = sessions.to_et(now)
    # the first half hour strictly after now
    t = et.replace(minute=(et.minute // 30) * 30, second=0, microsecond=0) + timedelta(minutes=30)
    end = et + timedelta(days=horizon_days)
    while t <= end:
        s = sessions.session_at(t)
        if s is None:
            return None
        if s != CLOSED:
            return {"session": s, "starts_at": t.astimezone(timezone.utc).isoformat(),
                    "words": f"{SESSION_WORD[s].lower()} opens {day_words(t.date())} {et_clock(t)}"}
        t = t + timedelta(minutes=30)
    return None


# ------------------------------------------------------------------ the read
def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _i(v) -> Optional[int]:
    x = _f(v)
    return int(x) if x is not None else None


def _ts(v) -> Optional[datetime]:
    if not v:
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


_CLOSES: Dict[tuple, tuple] = {}
_night_only: Dict[str, Optional[datetime]] = {"at": None}


def names_now(now: datetime) -> List[tuple]:
    """[(name, caller tag)] of this read. The four more funds join in the overnight session, when their
    last read is ten minutes old."""
    out = [(t, CALLER) for t in NAMES]
    at = _night_only["at"]
    if sessions.session_at(now) == OVERNIGHT and (at is None or now - at >= NIGHT_ONLY_EVERY):
        _night_only["at"] = now
        out += [(t, NIGHT_ONLY_CALLER) for t in NIGHT_ONLY]
    return out


async def regular_close(tkr: str, now: datetime) -> tuple:
    """(close, date) of the last settled regular session, asked once per name per session."""
    from .market_calendar import last_settled_session
    from services.read_only.quote import _regular_closes

    try:
        key = (tkr, last_settled_session(now))
    except Exception:  # noqa: BLE001 -- no calendar: no base, said so on the line
        return None, None
    if key in _CLOSES:
        return _CLOSES[key]
    c = await _regular_closes(tkr, now)
    out = (c.get("regular_close"), c.get("regular_close_date"))
    if out[0] is not None:
        if len(_CLOSES) > 30:
            _CLOSES.clear()
        _CLOSES[key] = out
    return out


def build_row(tkr: str, resp: Any, now: datetime, base: Optional[float], base_date) -> Dict[str, Any]:
    """One stored row from one /stock-state answer. Never raises."""
    session = sessions.session_at(now)
    td = sessions.trade_date_of(now)
    row = {"symbol": tkr, "read_at": now, "session": session or "unknown",
           "trade_date": td, "last": None, "last_trade_at": None, "vendor_session": None,
           "base": base, "base_date": (date.fromisoformat(str(base_date)[:10]) if base_date else None),
           "pct": None, "volume": None, "reason": None}
    data = resp.get("data") if isinstance(resp, dict) else None
    if not isinstance(data, dict):
        row["reason"] = "the vendor sent no reading" + (
            f" ({getattr(resp, 'reason', None) or type(resp).__name__})" if resp is not None else "")
        return row
    row["last"] = _f(data.get("close"))
    row["last_trade_at"] = _ts(data.get("tape_time"))
    row["vendor_session"] = (str(data.get("market_time")).lower() if data.get("market_time") else None)
    # Cumulative volume as the vendor serves it (build 24(d)2 reads it after ten nights).
    row["volume"] = _i(data.get("total_volume") if data.get("total_volume") is not None else data.get("volume"))
    if row["last"] is None:
        row["reason"] = "the vendor's reading carried no price"
    elif base:
        row["pct"] = round((row["last"] / base - 1.0) * 100, 4)
    else:
        row["reason"] = "no regular close to measure from"
    return row


async def read_all(now: datetime, request: Optional[Callable[..., Awaitable[Any]]] = None) -> List[Dict[str, Any]]:
    """One /stock-state call per name. The caller decides WHEN (should_read)."""
    if request is None:
        from integrations.uw_api import _uw_request as request
    rows = []
    for tkr, caller in names_now(now):
        try:
            resp = await request(f"/api/stock/{tkr}/stock-state", caller=caller)
        except Exception as exc:  # noqa: BLE001 -- a failed read is a row that says so
            resp = None
            logger.warning("[overnight_line] %s read failed: %s", tkr, type(exc).__name__)
        base, base_date = await regular_close(tkr, now)
        rows.append(build_row(tkr, resp, now, base, base_date))
    return rows


# ------------------------------------------------------------------ storage
COLUMNS = ("symbol", "read_at", "session", "trade_date", "last", "last_trade_at", "vendor_session",
           "base", "base_date", "pct", "volume", "reason")


def store(rows: List[Dict[str, Any]]) -> int:
    """Append one row per read. Never updates, never deletes."""
    if not rows:
        return 0
    from psycopg2.extras import execute_values
    from . import db

    db.init_schema()
    with db.connect() as conn:
        with conn.cursor() as cur:
            execute_values(
                cur,
                f"INSERT INTO stable_ext_quote_reads ({', '.join(COLUMNS)}) VALUES %s",
                [tuple(r[c] for c in COLUMNS) for r in rows],
            )
    return len(rows)


def latest_rows() -> List[Dict[str, Any]]:
    from psycopg2.extras import RealDictCursor
    from . import db

    with db.connect() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""SELECT DISTINCT ON (symbol) {', '.join(COLUMNS)} FROM stable_ext_quote_reads
                    WHERE symbol = ANY(%s) AND read_at > now() - interval '3 days'
                    ORDER BY symbol, read_at DESC""",
                (list(NAMES),),
            )
            return [dict(r) for r in cur.fetchall()]


def reads_since(start: datetime) -> Dict[str, List[tuple]]:
    """{fund: [(read_at, traded_at, price)]} of every read since `start`, oldest first (R-IV.1690)."""
    from . import db

    out: Dict[str, List[tuple]] = {}
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT symbol, read_at, last_trade_at, last FROM stable_ext_quote_reads
                    WHERE symbol = ANY(%s) AND read_at >= %s AND last IS NOT NULL AND last_trade_at >= %s
                    ORDER BY symbol, read_at""",
                (list(NIGHT_NAMES), start, start),
            )
            for sym, read_at, traded_at, last in cur.fetchall():
                out.setdefault(sym, []).append((read_at, traded_at, float(last)))
    return out


# ------------------------------------------------------------------ what the pages draw
def line_for(row: Optional[Dict[str, Any]], tkr: str, session: str, now: datetime) -> Dict[str, Any]:
    """One name's line, as served. The pages draw `text`; `state` picks the style."""
    word = SESSION_WORD.get(session, "Session unknown")
    out = {"symbol": tkr, "state": "no_reading", "last": None, "pct": None, "base": None,
           "base_date": None, "price_at": None, "age_seconds": None, "reason": None}
    fresh_enough = row is not None and row.get("read_at") is not None and \
        (now - row["read_at"]).total_seconds() <= 2 * READ_EVERY_SECONDS + 60
    if row is None or not fresh_enough:
        out["reason"] = "no read in this session yet" if row is None else \
            f"the last read was at {et_clock(row['read_at'])}; none since"
        out["text"] = f"{word} · {tkr} NO READING"
        return out
    if row.get("last") is None:
        out["reason"] = row.get("reason") or "no price"
        out["text"] = f"{word} · {tkr} NO READING"
        return out
    at = row.get("last_trade_at") or row["read_at"]
    age = max(0.0, (now - at).total_seconds())
    bd = row.get("base_date")
    vs = (f" · {signed_pct(row['pct'])} vs {_DOW[bd.weekday()]} close" if (row.get("pct") is not None and bd)
          else " · no close to measure from")
    text = f"{word} · {tkr} {row['last']:.2f}{vs} · {et_clock(at)}"
    stale = age > STALE_AFTER_SECONDS
    if stale:
        text += f" · {age_words(age)}"
    out.update({"state": "stale" if stale else "ok", "last": row["last"], "pct": row.get("pct"),
                "base": row.get("base"), "base_date": bd.isoformat() if bd else None,
                "price_at": at.isoformat(), "age_seconds": round(age), "text": text,
                "reason": row.get("reason")})
    return out


def payload(now: Optional[datetime] = None, rows: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The whole served answer: the session, and a line per name or the closed line."""
    now = now or datetime.now(timezone.utc)
    session = sessions.session_at(now)
    out: Dict[str, Any] = {"session": session, "as_of": now.isoformat(), "display_only": True,
                           "lines": [], "closed_text": None, "next_session": None,
                           "stale_after_seconds": STALE_AFTER_SECONDS}
    if session == REGULAR:
        out["drawn"] = False   # the regular strip is the read in session
        return out
    if session in (CLOSED, None):
        nxt = next_session_start(now) if session == CLOSED else None
        out["drawn"] = True
        out["next_session"] = nxt
        out["closed_text"] = ("Closed · " + nxt["words"]) if nxt else (
            "Closed" if session == CLOSED else "Session unknown: the calendar cannot answer")
        return out
    if rows is None:
        rows = latest_rows()
    by = {r["symbol"]: r for r in rows}
    out["drawn"] = True
    out["lines"] = [line_for(by.get(t), t, session, now) for t in NAMES]
    return out


async def run_once(now: Optional[datetime] = None) -> Dict[str, Any]:
    import asyncio

    now = now or datetime.now(timezone.utc)
    if not should_read(now):
        return {"read": 0, "session": sessions.session_at(now)}
    rows = await read_all(now)
    n = await asyncio.to_thread(store, rows)
    return {"read": n, "session": rows[0]["session"] if rows else None,
            "no_price": [r["symbol"] for r in rows if r["last"] is None]}
