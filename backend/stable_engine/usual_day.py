"""R-IV.1637(b)1: the size of ONE ORDINARY DAY for every Home tile, and today's move in those units.

Two rules, and every tile says which one it used:

  options   SPY, QQQ, IWM: what
            options price for one day -- the stored 30-day at-the-money implied volatility
            (iv_snapshots.iv_30d, the newest session) divided by the square root of 252, in percent.
  history   VIX, the 10-year, the dollar, crude, gold, bitcoin and credit: the standard deviation
            of the last 60 daily changes (points for VIX, basis points for the 10-year, percent
            for the rest; credit is HYG's total-return percent minus IEI's).

The daily closes are fetched from Yahoo ONCE PER ET DAY, in one request for all eight symbols,
and held in process memory. Nothing is fetched while the funds' loop (ext_hours) is backing off from a
Yahoo rate limit (that back-off protects the nightly run and the registered shadow first), and a
failed fetch is not retried for 30 minutes. A tile with no figure says why; nothing is guessed.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

N_CHANGES = 60
TRADING_DAYS = 252
RETRY_AFTER = timedelta(minutes=30)

#: Home tile key -> (Yahoo symbol, change kind). Credit is built from HYG and IEI.
HISTORY: Dict[str, Tuple[str, str]] = {
    "VIX": ("^VIX", "points"),
    "TNX": ("^TNX", "bp"),          # Yahoo's ^TNX is the yield in percent: a change x100 is bp
    "DXY": ("DX-Y.NYB", "pct"),
    "CL": ("USO", "pct"),           # the funds the tiles are measured with (R-IV.1690)
    "GC": ("GLD", "pct"),
    "BTC": ("BTC-USD", "pct"),
}
CREDIT = ("HYG", "IEI")
SYMBOLS: List[str] = [s for s, _ in HISTORY.values()] + list(CREDIT)

_cache: Dict[str, Any] = {"day": None, "tried_at": None, "closes": {}, "divs": {}, "fetched_at": None}


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


# ── the arithmetic (pure) ─────────────────────────────────────────────────────────────────────

def changes(closes: Sequence[Optional[float]], kind: str) -> List[float]:
    """Day-over-day changes of a close series, oldest first. A missing close breaks the pair."""
    out = []
    for a, b in zip(closes, closes[1:]):
        a, b = _f(a), _f(b)
        if a is None or b is None:
            continue
        if kind == "points":
            out.append(b - a)
        elif kind == "bp":
            out.append((b - a) * 100.0)
        elif a:
            out.append((b / a - 1.0) * 100.0)
    return out


def total_return_changes(closes: Sequence[Optional[float]], divs: Sequence[float]) -> List[float]:
    """Percent changes that add back a dividend on its ex-day, so a payout never reads as selling."""
    out = []
    for i in range(1, len(closes)):
        a, b = _f(closes[i - 1]), _f(closes[i])
        if a and b is not None:
            out.append(((b + (divs[i] or 0.0)) / a - 1.0) * 100.0)
    return out


def stdev(xs: Sequence[float], n: int = N_CHANGES) -> Optional[float]:
    """Sample standard deviation of the last n values; None with fewer than n."""
    xs = list(xs)[-n:]
    if len(xs) < n:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def options_day_pct(iv_30d: Optional[float]) -> Optional[float]:
    """One ordinary day priced by options, in percent: annual IV / sqrt(252)."""
    iv = _f(iv_30d)
    if iv is None or iv <= 0:
        return None
    return iv * 100.0 / math.sqrt(TRADING_DAYS)


def in_usual_days(move: Optional[float], size: Optional[float]) -> Optional[float]:
    m, s = _f(move), _f(size)
    if m is None or s is None or s <= 0:
        return None
    return round(m / s, 2)


def usual_block(move, size, unit: str, rule: str, basis: str, reason: Optional[str] = None) -> Dict[str, Any]:
    if _f(size) is None:
        return {"size": None, "unit": unit, "rule": rule, "move": None,
                "reason": reason or "no ordinary-day figure", "basis": basis}
    return {"size": round(float(size), 3), "unit": unit, "rule": rule,
            "move": in_usual_days(move, size), "basis": basis}


# ── the history (once a day) ─────────────────────────────────────────────────────────────────

def _et_day(now: datetime) -> date:
    from zoneinfo import ZoneInfo
    return now.astimezone(ZoneInfo("America/New_York")).date()


def refresh_due(now: datetime) -> bool:
    if _cache["day"] == _et_day(now) and _cache["closes"]:
        return False
    tried = _cache["tried_at"]
    if tried is not None and now - tried < RETRY_AFTER:
        return False
    try:
        from stable_engine import ext_hours
        if ext_hours.backoff_active(now):
            return False
    except Exception:                                           # noqa: BLE001
        pass
    return True


def _series(frame, sym: str, col: str) -> List[Tuple[date, float]]:
    try:
        sub = frame[sym] if sym in getattr(frame.columns, "levels", [[]])[0] else frame
        s = sub[col].dropna()
    except Exception:                                           # noqa: BLE001
        return []
    out = []
    for idx, v in s.items():
        d = idx.date() if hasattr(idx, "date") else idx
        if _f(v) is not None:
            out.append((d, float(v)))
    return out


def fetch(now: Optional[datetime] = None, yf=None) -> bool:
    """ONE yf.download of the eight symbols' daily closes and dividends (about 100 sessions).
    Returns True when the cache was refreshed."""
    now = now or datetime.now(timezone.utc)
    _cache["tried_at"] = now
    if yf is None:
        import yfinance as yf
    try:
        from stable_engine import ext_hours
        frame, limited = ext_hours._download(yf, SYMBOLS, period="6mo", interval="1d",
                                             auto_adjust=False, actions=True, group_by="ticker",
                                             progress=False, threads=True)
        if limited:
            ext_hours.note_rate_limit(now)
            return False
    except Exception as exc:                                    # noqa: BLE001
        logger.warning("[usual_day] fetch failed: %s", type(exc).__name__)
        return False
    if frame is None or getattr(frame, "empty", True):
        return False
    closes, divs = {}, {}
    for sym in SYMBOLS:
        closes[sym] = _series(frame, sym, "Close")
        divs[sym] = dict(_series(frame, sym, "Dividends"))
    if not any(closes.values()):
        return False
    _cache.update(day=_et_day(now), closes=closes, divs=divs, fetched_at=now)
    return True


def _before(rows: List[Tuple[date, float]], day: date) -> List[Tuple[date, float]]:
    """Settled closes only: a row dated today (Yahoo's live daily bar) is not a close yet."""
    return [r for r in rows if r[0] < day]


def history_sizes(now: Optional[datetime] = None) -> Dict[str, Any]:
    """{key: {size, unit, prior_close, prior_date}} for the history rule, from the held closes."""
    now = now or datetime.now(timezone.utc)
    today = _et_day(now)
    out: Dict[str, Any] = {}
    units = {"points": "pts", "bp": "bp", "pct": "%"}
    for key, (sym, kind) in HISTORY.items():
        rows = _before(_cache["closes"].get(sym) or [], today)
        out[key] = {"size": stdev(changes([c for _, c in rows], kind)), "unit": units[kind],
                    "prior_close": rows[-1][1] if rows else None,
                    "prior_date": rows[-1][0].isoformat() if rows else None, "symbol": sym}
    # Credit: HYG's total-return percent minus IEI's, day by day, on the days both closed.
    h = dict(_before(_cache["closes"].get("HYG") or [], today))
    i = dict(_before(_cache["closes"].get("IEI") or [], today))
    days = sorted(set(h) & set(i))
    hd, idv = _cache["divs"].get("HYG") or {}, _cache["divs"].get("IEI") or {}
    hc = total_return_changes([h[d] for d in days], [hd.get(d, 0.0) for d in days])
    ic = total_return_changes([i[d] for d in days], [idv.get(d, 0.0) for d in days])
    out["CREDIT"] = {"size": stdev([a - b for a, b in zip(hc, ic)]), "unit": "%",
                     "prior_date": days[-1].isoformat() if days else None}
    out["fetched_at"] = _cache["fetched_at"].isoformat() if _cache["fetched_at"] else None
    return out


def dividend_today(sym: str, now: Optional[datetime] = None) -> float:
    """The dividend whose ex-date is today (Yahoo's daily row for today), else 0."""
    now = now or datetime.now(timezone.utc)
    return float((_cache["divs"].get(sym) or {}).get(_et_day(now), 0.0) or 0.0)


def reset_for_tests() -> None:
    _cache.update(day=None, tried_at=None, closes={}, divs={}, fetched_at=None)
