"""VOLUME for the time of day, and the yen all day (R-IV.1674): two small Yahoo reads for the phone.

VOLUME (LEVELS)  today's regular-hours shares in SPY, QQQ and IWM, up to the last finished five
minutes, against the average of the last 20 full sessions UP TO THE SAME MINUTE. 1.0 is a normal
day. Both sides are the same thing, Yahoo's own 5-minute bars, so what those bars leave out
(auctions, late prints) is left out on both and cancels. The daily bar's running total, which the
index strip already reads, is NOT used: it counts what the 5-minute bars do not, and would read
high all day.

  * a half day has nothing to be compared with: no figure on one, and none of them in the average;
  * a session whose bars are not nearly all there is left out of the average, and today gives no
    figure when more than a tenth of its bars are missing: a gap must not read as a quiet day;
  * nothing before two bars are finished (09:40 ET), and nothing outside the session;
  * nothing under 0.3: so little is what one exchange alone would count, so the source is in doubt and
    not the market. The quietest full sessions of a year stay well above it.

YEN (the rare-move alarm)  dollar-yen's newest 5-minute price. The hub's own currency row comes with
the index strip, which stops with the stock market; the yen's big days start in the night.

YAHOO LOAD. The 20 sessions: 3 requests once a day, from 06:30 ET. Then one small read every ten
minutes: SPY, QQQ, IWM and the yen in the session (4 requests), the yen alone outside it (1), nothing
while currencies are shut (Friday 17:00 to Sunday 17:00 ET). About 280 a day. Never while the
futures loop is backing off from a rate limit, and a limit met here starts that same back-off.

Held in process memory, never stored. Display only.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
UTC = timezone.utc

FUNDS = ("SPY", "QQQ", "IWM")
YEN = "USDJPY=X"
BAR = timedelta(minutes=5)
OPEN, CLOSE = dtime(9, 30), dtime(16, 0)
SESSIONS, MIN_SESSIONS = 20, 10
SLOTS = 78                          # 5-minute bars in a full session
WHOLE = 0.9                         # this share of the bars must be there, on either side
MIN_BARS = 2
LEAST = 0.3
MORNING = dtime(6, 30)
EVERY = timedelta(minutes=10)
RETRY_AFTER = timedelta(minutes=30)

Bars = Dict[date, Dict[dtime, float]]            # session -> the bar's start (ET) -> shares

_hist: Dict[str, Any] = {"day": None, "tried_at": None, "bars": {}}
_live: Dict[str, Any] = {"tried_at": None, "at": None, "bars": {}, "yen": None}


# ── the arithmetic (pure) ───────────────────────────────────────────────────────────────────

def _is_full(d: date) -> Optional[bool]:
    """A full regular session: True, a half day or no session: False, past the calendar: None."""
    from stable_engine import market_calendar as mc
    try:
        return bool(mc.is_trading_day(d)) and not mc.early_close_time(d)
    except Exception:                                               # noqa: BLE001
        return None


def finished(today: Dict[dtime, float], now_et: datetime) -> List[dtime]:
    """The starts of today's bars that are over, oldest first. The newest bar is still filling until
    its five minutes are up."""
    out = []
    for t in sorted(today):
        end = datetime.combine(now_et.date(), t, tzinfo=ET) + BAR
        if end <= now_et:
            out.append(t)
    return out


def times_normal(today: Dict[dtime, float], past: Bars, now: datetime) -> Optional[Dict[str, Any]]:
    """{"x", "sessions", "until"}: today's shares over the average of the same minutes, or None."""
    now_et = now.astimezone(ET)
    done = finished(today, now_et)
    if len(done) < MIN_BARS:
        return None
    last = done[-1]
    due = int((datetime.combine(now_et.date(), last) - datetime.combine(now_et.date(), OPEN)) / BAR) + 1
    if len(done) < WHOLE * due:
        return None
    sums = []
    for d in sorted((d for d in past if d < now_et.date()), reverse=True):
        slots = past[d]
        if len(slots) < WHOLE * SLOTS or _is_full(d) is not True:
            continue
        sums.append(sum(v for t, v in slots.items() if t <= last))
        if len(sums) == SESSIONS:
            break
    if len(sums) < MIN_SESSIONS:
        return None
    usual = sum(sums) / len(sums)
    if usual <= 0:
        return None
    x = sum(today[t] for t in done) / usual
    if x < LEAST:
        logger.warning("[phone_volume] %.2f of a normal day by %s: not shown", x, last)
        return None
    return {"x": round(x, 2), "sessions": len(sums),
            "until": (datetime.combine(now_et.date(), last, tzinfo=ET) + BAR).astimezone(UTC).isoformat()}


# ── the frames ──────────────────────────────────────────────────────────────────────────────

def _column(frame, sym: str, col: str):
    try:
        sub = frame[sym] if getattr(frame.columns, "nlevels", 1) > 1 else frame
        s = sub[col].dropna()
    except Exception:                                               # noqa: BLE001
        return []
    out = []
    for idx, v in s.items():
        ts = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else idx
        ts = ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts
        out.append((ts.astimezone(ET), float(v)))
    return out


def bars_of(frame, sym: str) -> Bars:
    """{session: {bar start: shares}}, regular hours only."""
    out: Bars = {}
    for ts, v in _column(frame, sym, "Volume"):
        if OPEN <= ts.time() < CLOSE and v > 0:
            out.setdefault(ts.date(), {})[ts.time().replace(second=0, microsecond=0)] = v
    return out


def last_price(frame, sym: str) -> Optional[Dict[str, Any]]:
    rows = _column(frame, sym, "Close")
    if not rows:
        return None
    ts, v = max(rows)
    return {"last": v, "bar_ts": ts.astimezone(UTC)}


# ── when, and what ──────────────────────────────────────────────────────────────────────────

def currencies_open(now: datetime) -> bool:
    """Sunday 17:00 ET to Friday 17:00 ET."""
    et = now.astimezone(ET)
    wd, t = et.weekday(), et.time()
    return not (wd == 5 or (wd == 4 and t >= dtime(17)) or (wd == 6 and t < dtime(17)))


def _held_back(now: datetime) -> bool:
    try:
        from stable_engine import ext_hours
        return ext_hours.backoff_active(now)
    except Exception:                                               # noqa: BLE001
        return False


def _in_session(now: datetime) -> bool:
    et = now.astimezone(ET)
    return _is_full(et.date()) is True and OPEN <= et.time() < CLOSE


def history_due(now: datetime) -> bool:
    """Once a trading day from 06:30 ET, at once when nothing is held; every half hour until it came."""
    et = now.astimezone(ET)
    if _is_full(et.date()) is not True or et.time() < MORNING or et.time() >= CLOSE:
        return False
    if _hist["day"] == et.date() and _hist["bars"]:
        return False
    tried = _hist["tried_at"]
    return (tried is None or now - tried >= RETRY_AFTER) and not _held_back(now)


def live_symbols(now: datetime) -> List[str]:
    """What a live read asks for now. Empty: nothing to read."""
    return (list(FUNDS) if _in_session(now) else []) + ([YEN] if currencies_open(now) else [])


def live_due(now: datetime) -> bool:
    tried = _live["tried_at"]
    return bool(live_symbols(now)) and (tried is None or now - tried >= EVERY) and not _held_back(now)


def _ask(syms: Sequence[str], now: datetime, yf=None, **kw):
    from stable_engine import ext_hours
    if yf is None:
        import yfinance as yf
    frame, limited = ext_hours._download(yf, list(syms), interval="5m", prepost=False, auto_adjust=False,
                                         actions=False, group_by="ticker", progress=False, threads=True, **kw)
    if limited:
        ext_hours.note_rate_limit(now)
        return None
    return None if frame is None or getattr(frame, "empty", True) else frame


def fetch_history(now: Optional[datetime] = None, yf=None) -> bool:
    now = now or datetime.now(UTC)
    _hist["tried_at"] = now
    frame = _ask(FUNDS, now, yf, period="1mo")
    bars = {s: bars_of(frame, s) for s in FUNDS} if frame is not None else {}
    if not any(bars.values()):
        return False
    _hist.update(day=now.astimezone(ET).date(), bars=bars)
    return True


def fetch_live(now: Optional[datetime] = None, yf=None) -> bool:
    now = now or datetime.now(UTC)
    syms = live_symbols(now)
    _live["tried_at"] = now
    if not syms:
        return False
    frame = _ask(syms, now, yf, period="1d")
    if frame is None:
        return False
    today = now.astimezone(ET).date()
    _live["bars"] = {s: bars_of(frame, s).get(today) or {} for s in FUNDS if s in syms}
    _live["at"] = now
    if YEN in syms:
        got = last_price(frame, YEN)
        if got and (_live["yen"] is None or got["bar_ts"] >= _live["yen"]["bar_ts"]):
            _live["yen"] = got
    return True


def refresh(now: Optional[datetime] = None, yf=None) -> None:
    """Whatever is due. Blocking: the caller runs it in a thread."""
    now = now or datetime.now(UTC)
    if history_due(now):
        fetch_history(now, yf)
    if live_due(now):
        fetch_live(now, yf)


def current(now: Optional[datetime] = None) -> Dict[str, Any]:
    """{"volume": {SPY: {x, sessions, until}, ...}, "yen": {last, bar_ts} or None}. Reads memory only."""
    now = now or datetime.now(UTC)
    out: Dict[str, Any] = {}
    at = _live["at"]
    if _in_session(now) and at is not None and at.astimezone(ET).date() == now.astimezone(ET).date():
        for s in FUNDS:
            # Judged at the moment it was READ: bars that finished since then are not in it.
            got = times_normal(_live["bars"].get(s) or {}, _hist["bars"].get(s) or {}, at)
            if got:
                out[s] = got
    yen = _live["yen"]
    return {"volume": out, "yen": dict(yen) if yen else None}


def reset_for_tests() -> None:
    _hist.update(day=None, tried_at=None, bars={})
    _live.update(tried_at=None, at=None, bars={}, yen=None)
