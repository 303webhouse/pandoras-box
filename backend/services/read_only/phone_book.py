"""BOOK's reads (R-IV.1662): what models.phone_book needs, from the database and from prices the hub
already holds. NO VENDOR CALL HAPPENS HERE and nothing is written.

  * money and sizes ...... services.read_only.positions (the lots, through position_economics);
  * account values ....... services.read_only.balances, the figure the balances screen shows;
  * a name's price now ... Position Watch's own 15-minute bars, kept in memory by note_bars();
                           outside the session, or after a restart, last night's close (book_daily);
  * betas, the rate ...... book_daily, one Yahoo request a night (jobs.book_daily_job);
  * volatility ........... iv_snapshots, last night's, each expiry's own;
  * reports .............. the hub's calendar files; earnings from earnings_calendar, with the move
                           the options charge for and the stock's usual one (R-IV.1674, report_moves);
  * the plan ............. phone_plan, one private row an account (R-IV.1674), with SPY as LEVELS has it.

The answer names what he holds. It is built on a signed-in request, kept in this process for the
next one, and never logged. It is not part of the open phone reads (stable_engine.phone_home).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from models import phone_book as pb

logger = logging.getLogger("phone_book")

ET = ZoneInfo("America/New_York")
#: Younger than this is served as it is. Up to SERVE_S it is served and a new one is built behind it.
FRESH_S, SERVE_S = 15.0, 900.0
HISTORY_DAYS = 60
#: The calendar's words for the reports BOOK marks. The others do not move a whole book.
REPORT_WORDS = {"FOMC 2pm": "FOMC", "CPI": "CPI", "Jobs report": "JOBS"}

_held: Dict[str, Any] = {"payload": None, "mono": None, "task": None}
_prices: Dict[str, Dict[str, Any]] = {}


# ── prices already in the hub ───────────────────────────────────────────────────────────────

def note_bars(bars: Dict[str, List[Dict[str, Any]]], now: datetime) -> int:
    """Keep the last price of every name in Position Watch's bars, and the close before its day."""
    n = 0
    for ticker, series in (bars or {}).items():
        if not series:
            continue
        last = series[-1]
        day = last["start"].date()
        earlier = [b for b in series if b["start"].date() < day]
        _prices[str(ticker).upper()] = {
            "price": last["close"], "day": day, "at": min(now, last["start"] + timedelta(minutes=15)).astimezone(timezone.utc),
            "prev": earlier[-1]["close"] if earlier else None, "prev_day": earlier[-1]["start"].date() if earlier else None}
        n += 1
    return n


def _before(d: date) -> date:
    """The session before `d`; past the calendar's horizon, the weekday before it."""
    from stable_engine.market_calendar import previous_trading_day
    try:
        return previous_trading_day(d)
    except Exception:                                               # noqa: BLE001
        return pb._weekday_before(d)


def _close_of(d: date) -> datetime:
    from stable_engine.market_calendar import MARKET_TZ, session_close
    try:
        t = session_close(d)
    except Exception:                                               # noqa: BLE001
        t = None
    return datetime.combine(d, t or time(16), tzinfo=MARKET_TZ).astimezone(timezone.utc)


def quote_for(held: Optional[Dict[str, Any]], daily: Optional[Dict[str, Any]], now: datetime) -> Optional[Dict[str, Any]]:
    """The stock of one name: {price, at, day, day_pct, kind, closes}. The 15-minute price while its day
    has no stored close yet, else the stored close. `closes` holds the last closes known by day, the
    OFFICIAL one where it is stored; the day's change is from the one before. `kind` is "close" for the
    last price of a finished session, "now", or "late" when a newer one should have come."""
    closes: Dict[date, float] = {}
    if held and held["prev"] and held["prev_day"]:
        closes[held["prev_day"]] = held["prev"]
    if daily:
        closes[daily["session_date"]] = daily["close"]
        if daily["prev_close"]:
            closes[_before(daily["session_date"])] = daily["prev_close"]
    if held and (daily is None or held["day"] > daily["session_date"]):
        price, day, at = held["price"], held["day"], held["at"]
        kind = "close" if at >= _close_of(day) else "late" if now - at > timedelta(minutes=pb.LATE_AFTER_MIN) else "now"
        if kind == "close":
            closes[day] = price
    elif daily:
        price, day, kind = daily["close"], daily["session_date"], "close"
        at = _close_of(day)
    else:
        return None
    prev = closes.get(_before(day))
    return {"price": price, "at": at.isoformat(), "day": day, "kind": kind, "closes": closes,
            "day_pct": round((price / prev - 1.0) * 100, 2) if prev else None}


# ── the database ────────────────────────────────────────────────────────────────────────────

LEGS_SQL = """SELECT position_id, leg_seq, option_type, side, strike, expiry, qty FROM position_legs
              WHERE position_id = ANY($1::text[]) ORDER BY position_id, leg_seq"""
VOL_SQL = """SELECT DISTINCT ON (ticker) ticker, session_date, iv_30d, term_structure FROM iv_snapshots
             WHERE ticker = ANY($1::text[]) AND session_date >= $2 ORDER BY ticker, session_date DESC"""
DAILY_SQL = """SELECT DISTINCT ON (ticker) ticker, session_date, close, prev_close, beta, rate FROM book_daily
               WHERE ticker = ANY($1::text[]) AND session_date >= $2 ORDER BY ticker, session_date DESC"""
EARN_SQL = """SELECT DISTINCT ON (e.ticker) e.ticker, e.report_date, e.expected_move_perc, m.usual_pct
              FROM earnings_calendar e LEFT JOIN report_moves m ON m.ticker = e.ticker
              WHERE e.ticker = ANY($1::text[]) AND e.report_date >= $2 ORDER BY e.ticker, e.report_date"""
SNAP_SQL = """SELECT account_name, snapshot_date, balance, partial FROM balance_snapshots
              WHERE basis = 'derived' AND account_name = ANY($1::text[]) AND snapshot_date >= $2"""
FLOW_SQL = """SELECT account_name, flow_type, amount, activity_date FROM cash_flows
              WHERE account_name = ANY($1::text[]) AND activity_date >= $2"""


def _term(raw: Any) -> Dict[str, float]:
    body = json.loads(raw) if isinstance(raw, str) else raw
    out = {}
    for r in (body or {}).get("data", []) if isinstance(body, dict) else []:
        v = pb._f((r or {}).get("volatility"))
        if v and v > 0 and r.get("expiry"):
            out[str(r["expiry"])[:10]] = v
    return out


async def _optional(conn, sql: str, *args) -> list:
    """A table that is not there yet, or a read that fails, costs its own tile and nothing else."""
    try:
        return await conn.fetch(sql, *args)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_book] a read failed: %s", type(exc).__name__)
        return []


def reports() -> List[Dict[str, Any]]:
    """[{label, date}] of the reports BOOK marks, from the hub's own calendar files."""
    from stable_engine import phone_daily as pd_
    return [{"label": REPORT_WORDS[e["label"]], "date": e["date"]}
            for e in pd_.merge_events(pd_.own_calendar(), []) if e["label"] in REPORT_WORDS]


def report_moves(rows) -> Dict[str, Dict[str, Any]]:
    """{ticker: {priced_pct, usual_pct}} of the next reports that have at least one of the two."""
    from services.read_only.earnings import pct
    out = {}
    for r in map(dict, rows):
        usual = pb._f(r.get("usual_pct"))
        both = {"priced_pct": pct(r.get("expected_move_perc")), "usual_pct": None if usual is None else round(usual, 1)}
        if any(v is not None for v in both.values()):
            out[r["ticker"]] = both
    return out


def spy_now(stored: Optional[Dict[str, Any]] = None) -> Optional[float]:
    """SPY as the phone's LEVELS shows it at this moment, else its last stored close."""
    from stable_engine import phone_home
    for r in phone_home.screen("levels").get("rows") or []:
        if r.get("symbol") == "SPY" and pb._f(r.get("now")):
            return pb._f(r["now"])
    return pb._f((stored or {}).get("close"))


def add_plans(payload: Dict[str, Any], rows, price: Optional[float], today: date) -> None:
    """Each account's plan into its own scope. A row that cannot be read costs its own card only."""
    from models import phone_plan as pp
    for r in rows:
        scope = payload["scopes"].get(r["account"])
        try:
            body = json.loads(r["plan"]) if isinstance(r["plan"], str) else r["plan"]
            card = pp.served(body, price, today) if scope is not None else None
        except Exception as exc:                                    # noqa: BLE001
            logger.warning("[phone_book] a plan could not be read: %s", type(exc).__name__)
            card = None
        if card:
            scope["plan"] = card


async def build(now: Optional[datetime] = None) -> Dict[str, Any]:
    """One whole answer. Raises when the positions or the balances cannot be read: a book that is
    half there must not look like the book."""
    from api.portfolio import book_session, session_label
    from api.stable import enrich_tickers_with_theme
    from api.unified_positions import last_regular_close_at, mark_session_fields
    from database.postgres_client import get_postgres_client
    from models.accounts import CANONICAL_ACCOUNTS
    from models.book_reality_b7 import ACCOUNT_MAP
    from models.phone_plan import READ as PLAN_SQL
    from services.cash_ledger import moves_balance_without_performing
    from services.read_only.balances import get_account_balances
    from services.read_only.positions import list_positions
    from services.sleeve_ceiling import ceiling_from_balances
    from stable_engine import sessions
    from stable_engine.market_calendar import is_trading_day, previous_trading_day

    now = now or datetime.now(timezone.utc)
    now_et = now.astimezone(ET)
    session = sessions.session_at(now) or sessions.CLOSED
    rows, balances = await asyncio.gather(list_positions("OPEN"), get_account_balances())
    if rows is None or balances is None:
        raise RuntimeError("the positions or the balances could not be read")
    last_close = last_regular_close_at(now)
    for r in rows:
        r.update(mark_session_fields(r.get("mark_as_of") or r.get("price_updated_at"), last_close))
    tickers = sorted({str(r.get("ticker") or "").upper() for r in rows if r.get("ticker")})
    today, keys = now_et.date(), list(CANONICAL_ACCOUNTS)
    start = today - timedelta(days=HISTORY_DAYS)
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        legs = await _optional(conn, LEGS_SQL, [r.get("position_id") for r in rows])
        vols = await _optional(conn, VOL_SQL, tickers, today - timedelta(days=9))
        daily = await _optional(conn, DAILY_SQL, sorted(set(tickers) | {"SPY"}), today - timedelta(days=9))
        earn = await _optional(conn, EARN_SQL, tickers, today)
        snaps = await _optional(conn, SNAP_SQL, keys, start)
        flows = await _optional(conn, FLOW_SQL, keys, start)
        plans = await _optional(conn, PLAN_SQL)
    themes = await enrich_tickers_with_theme(tickers)
    events = await asyncio.to_thread(reports)

    by_leg: Dict[str, List[Dict[str, Any]]] = {}
    for r in legs:
        by_leg.setdefault(r["position_id"], []).append(dict(r))
    stored = {r["ticker"]: {k: (r[k] if k in ("ticker", "session_date") else pb._f(r[k])) for k in r.keys()} for r in daily}
    quotes = {t: q for t in tickers if (q := quote_for(_prices.get(t), stored.get(t), now))}
    rate = next((r["rate"] for r in sorted(stored.values(), key=lambda x: x["session_date"], reverse=True)
                 if r.get("rate") is not None), None)

    by_acct = {str(b.get("account_name") or "").upper(): b for b in balances}
    accounts = []
    for k in keys:
        b = by_acct.get(k) or {}
        accounts.append({"key": k, "label": ACCOUNT_MAP.get(k.lower()) or k, "value": pb._f(b.get("balance")),
                         "partial": bool(b.get("balance_partial")), "cash": pb._f(b.get("balance_cash"))})
    ceiling = ceiling_from_balances({a["key"]: a["value"] for a in accounts},
                                    understated={a["key"] for a in accounts if a["partial"]})
    day, finished = book_session(now)
    prior = previous_trading_day(day)
    values: Dict[str, Dict[date, Optional[float]]] = {}
    for r in snaps:
        values.setdefault(r["account_name"], {})[r["snapshot_date"]] = None if r["partial"] else pb._f(r["balance"])
    moved: Dict[str, Dict[date, float]] = {}
    for r in flows:
        if r["activity_date"] is not None and moves_balance_without_performing(dict(r)):
            m = moved.setdefault(r["account_name"], {})
            m[r["activity_date"]] = m.get(r["activity_date"], 0.0) + float(r["amount"] or 0)
    span = [start + timedelta(days=i) for i in range((prior - start).days + 1)]
    days = pb.days_from(accounts, values, moved, prior=prior, sessions=[d for d in span if is_trading_day(d)],
                        label=session_label(day, finished), finished=finished)
    out = pb.assemble(rows, legs=by_leg, accounts=accounts, days=days, ceiling=ceiling, quotes=quotes,
                      vols={r["ticker"]: {"day": pb._f(r["iv_30d"]), "term": _term(r["term_structure"])} for r in vols},
                      betas={t: r["beta"] for t, r in stored.items()}, rate=rate, events=events,
                      earnings={r["ticker"]: r["report_date"] for r in earn}, moves=report_moves(earn), themes=themes or {},
                      now=now, now_et=now_et, session=session, before=_before)
    if plans:
        add_plans(out, plans, spy_now(stored.get("SPY")), today)
    return out


# ── the held copy ───────────────────────────────────────────────────────────────────────────

def _mono() -> float:
    return _time.monotonic()


async def _refresh() -> Dict[str, Any]:
    t0 = _mono()
    payload = await build()
    payload["build_ms"] = round((_mono() - t0) * 1000)
    _held.update(payload=payload, mono=_mono())
    return payload


async def current(fresh: bool = False) -> Dict[str, Any]:
    """The newest answer, at once when there is one from the last quarter of an hour. One build runs at
    a time, whoever asked for it. `fresh` waits for a new one: after a close was recorded."""
    age = None if _held["mono"] is None else _mono() - _held["mono"]
    if not fresh and age is not None and age < FRESH_S:
        return dict(_held["payload"], age_s=round(age, 1))
    task = _held["task"]
    if task is None or task.done() or fresh:
        task = _held["task"] = asyncio.create_task(_refresh())
        task.add_done_callback(lambda t: t.cancelled() or t.exception())        # never "exception was never retrieved"
    if not fresh and age is not None and age < SERVE_S:
        return dict(_held["payload"], age_s=round(age, 1))
    return dict(await asyncio.shield(task), age_s=0.0)


def forget() -> None:
    """The next read waits for a new answer: something in the book was just written."""
    _held.update(payload=None, mono=None, task=None)


def reset_for_tests() -> None:
    forget()
    _prices.clear()
