"""The phone's levels: the S&P open map (R-IV.1637(b)4), LEVELS for SPY, QQQ and IWM, RANGE USED
and FIRST HOUR (R-IV.1638(i)3-4), and NEXT, what each coming session costs (R-IV.1638(i)2).

Pure functions over reads that already exist; display only. Nothing here calls a vendor.

YESTERDAY is ext_hours.base_session(now): in the session and before it, the previous session; from
the close on, the session that just ended. Its high, low and close come from regime_daily_bars when
that day is stored, else from the ETF's own 5-minute bars held by the futures loop. PYTHIA's value
area is the eod_snapshot for that same session, so it stays good all day (it used to drop at the
9:30 bell). The night's bracket is the future's night range carried to the ETF IN PERCENT
(ES -> SPY, NQ -> QQQ, RTY -> IWM), never in points.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time as dtime, timedelta
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Sequence
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
FUT_OF = {"SPY": "ES=F", "QQQ": "NQ=F", "IWM": "RTY=F"}
FIRST_HOUR_ENDS = dtime(10, 30)
ATR_N = 14
NEXT_N = 10
NOTABLE_X = 1.5


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _r(v, n=2):
    return None if v is None else round(v, n)


# ── the word ─────────────────────────────────────────────────────────────────────────────────

def where_word(now: Optional[float], y_low, y_high, val=None, vah=None) -> Optional[str]:
    """GAP UP / ABOVE VALUE / IN VALUE / BELOW VALUE / GAP DOWN. GAP only outside yesterday's
    whole range. With no stored value area: ABOVE, INSIDE or BELOW YESTERDAY."""
    p, lo, hi = _f(now), _f(y_low), _f(y_high)
    if p is None or lo is None or hi is None:
        return None
    va_lo, va_hi = _f(val), _f(vah)
    if va_lo is None or va_hi is None:
        return "ABOVE YESTERDAY" if p > hi else "BELOW YESTERDAY" if p < lo else "INSIDE YESTERDAY"
    if p > hi:
        return "GAP UP"
    if p < lo:
        return "GAP DOWN"
    return "ABOVE VALUE" if p > va_hi else "BELOW VALUE" if p < va_lo else "IN VALUE"


# ── yesterday ────────────────────────────────────────────────────────────────────────────────

def yesterday_bar(session: date, bars: Sequence[dict], etf_lv: Optional[dict]) -> Optional[dict]:
    """{high, low, close, date, source} for `session`: the stored daily bar, else the ETF's own
    5-minute bars (high/low from regular hours, close the official close)."""
    for b in bars or []:
        if b.get("date") == session and _f(b.get("h")) is not None:
            return {"high": _f(b["h"]), "low": _f(b["l"]), "close": _f(b["c"]),
                    "date": session.isoformat(), "source": "regime_daily_bars"}
    lv = etf_lv or {}
    if lv.get("prior_rth_session") == session.isoformat() and _f(lv.get("prior_rth_high")) is not None:
        return {"high": _f(lv["prior_rth_high"]), "low": _f(lv["prior_rth_low"]),
                "close": _f(lv.get("prior_rth_close")), "date": session.isoformat(),
                "source": "the ETF's own 5-minute bars"}
    return None


VALUE_LATE_S = 30 * 60      # R-IV.1641(c)4: a value area read this long before the close is amber


def value_area(events: Sequence[dict], session: date) -> Optional[dict]:
    """PYTHIA's value area for `session`: the newest eod_snapshot that day; with none (a half day,
    whose close no 16:00 snapshot sees -- 11-27 had none), the newest reading of any type that
    session carrying VAH and VAL (R-IV.1641(c)4). `late` is True when that reading is more than
    VALUE_LATE_S before the session's own close; the phone draws the band amber then."""
    from stable_engine.market_calendar import session_close
    snap = other = None
    for e in events or []:
        ts = e.get("timestamp")
        if ts is None or ts.astimezone(ET).date() != session:
            continue
        if _f(e.get("vah")) is None or _f(e.get("val")) is None:
            continue
        if e.get("alert_type") == "eod_snapshot":
            if snap is None or ts > snap["timestamp"]:
                snap = e
        elif other is None or ts > other["timestamp"]:
            other = e
    best = snap or other
    if best is None:
        return None
    late = False
    try:
        close = session_close(session)
        if close is not None:
            closed_at = datetime.combine(session, close, tzinfo=ET)
            late = best["timestamp"] < closed_at - timedelta(seconds=VALUE_LATE_S)
    except Exception:                                               # noqa: BLE001
        late = False
    return {"vah": _f(best["vah"]), "val": _f(best["val"]), "poc": _f(best.get("poc")),
            "as_of": best["timestamp"].isoformat(), "late": late}


VALUE_DAYS = 5


def value_days(events: Sequence[dict], session: date, n: int = VALUE_DAYS) -> List[Dict[str, Any]]:
    """R-IV.1674: PYTHIA's value area for each of the last `n` sessions up to `session`, oldest first:
    [{"date", "val", "vah"}]. A session without one keeps its place with None on both edges, so a day
    is never drawn as if it followed the one before the gap. Empty when fewer than two have one."""
    from stable_engine.market_calendar import previous_trading_day
    days, d = [session], session
    try:
        while len(days) < n:
            d = previous_trading_day(d)
            days.append(d)
    except Exception:                                               # noqa: BLE001 -- past the calendar
        pass
    out = []
    for d in reversed(days):
        va = value_area(events, d) or {}
        out.append({"date": d.isoformat(), "val": va.get("val"), "vah": va.get("vah")})
    return out if sum(1 for r in out if r["val"] is not None) >= 2 else []


def night_bracket(close: Optional[float], fut_row: Optional[dict]) -> Dict[str, Optional[float]]:
    """The future's night high and low, carried to the ETF by percent from the same base close."""
    lv = (fut_row or {}).get("levels") or {}
    base, c = _f((fut_row or {}).get("base")), _f(close)
    if not base or c is None:
        return {"on_low": None, "on_high": None, "on_mid": None}
    conv = lambda x: None if _f(x) is None else round(c * _f(x) / base, 2)   # noqa: E731
    return {"on_low": conv(lv.get("overnight_low")), "on_high": conv(lv.get("overnight_high")),
            "on_mid": conv(lv.get("overnight_mid"))}


# ── range used and the first hour ────────────────────────────────────────────────────────────

def atr_pct(bars: Sequence[dict], n: int = ATR_N) -> Optional[float]:
    """The average true range of the last n stored sessions, each as a percent of its prior close."""
    rows = sorted((b for b in bars or [] if _f(b.get("c")) is not None), key=lambda b: b["date"])
    trs = []
    for a, b in zip(rows, rows[1:]):
        pc, hi, lo = _f(a["c"]), _f(b["h"]), _f(b["l"])
        if pc and hi is not None and lo is not None:
            trs.append((max(hi, pc) - min(lo, pc)) / pc * 100.0)
    trs = trs[-n:]
    return sum(trs) / len(trs) if len(trs) == n else None


def range_used_pct(fut_row: Optional[dict], atr: Optional[float]) -> Optional[int]:
    """Today's high to low so far, counting the prior close, as a share of a normal day (the 14-day
    ATR). Measured on the future's regular-hours bars in percent of its base close."""
    lv = (fut_row or {}).get("levels") or {}
    hi, lo, base = _f(lv.get("today_rth_high")), _f(lv.get("today_rth_low")), _f((fut_row or {}).get("base"))
    if hi is None or lo is None or not base or not atr:
        return None
    tr = (max(hi, base) - min(lo, base)) / base * 100.0
    return int(round(tr / atr * 100.0))


def first_hour(events: Sequence[dict], now: datetime) -> Optional[str]:
    """FORMING / INSIDE / BROKE UP / BROKE DOWN / BOTH, from PYTHIA's own ib_break alerts today."""
    et = now.astimezone(ET)
    if et.time() < dtime(9, 30):
        return None
    if et.time() < FIRST_HOUR_ENDS:
        return "FORMING"
    today = [e for e in events or [] if e.get("timestamp") and e["timestamp"].astimezone(ET).date() == et.date()]
    up = any(e.get("alert_type") == "ib_break_up" for e in today)
    down = any(e.get("alert_type") == "ib_break_down" for e in today)
    return "BOTH" if up and down else "BROKE UP" if up else "BROKE DOWN" if down else "INSIDE"


# ── one row ──────────────────────────────────────────────────────────────────────────────────

def level_row(symbol: str, *, now: datetime, session: date, in_session: bool, bars, etf_lv,
              events, fut_row, live_price: Optional[float]) -> Dict[str, Any]:
    y = yesterday_bar(session, bars, etf_lv)
    if y is None:
        return {"symbol": symbol, "state": "no_reading",
                "reason": "no stored high and low for the %s session" % session}
    va = value_area(events, session) or {}
    br = night_bracket(y["close"], fut_row)
    price = _f(live_price)
    if price is None and _f((fut_row or {}).get("pct")) is not None and y["close"] is not None:
        price = round(y["close"] * (1 + _f(fut_row["pct"]) / 100.0), 2)
    return {"symbol": symbol, "state": "ok", "word": where_word(price, y["low"], y["high"],
                                                                va.get("val"), va.get("vah")),
            "now": _r(price), "y_low": y["low"], "y_high": y["high"], "close": y["close"],
            "y_date": y["date"], "y_source": y["source"],
            "val": va.get("val"), "vah": va.get("vah"), "poc": va.get("poc"),
            "value_late": bool(va.get("late")), "value_as_of": va.get("as_of"),
            "on_low": None if in_session else br["on_low"],
            "on_high": None if in_session else br["on_high"],
            "on_mid": None if in_session else br["on_mid"],
            "range_used_pct": range_used_pct(fut_row, atr_pct(bars)) if in_session else None,
            "first_hour": first_hour(events, now) if in_session else None,
            "as_of": now.isoformat()}


# ── NEXT: what each session costs ───────────────────────────────────────────────────────────

def session_bars(term: Sequence[dict], asof: date, sessions: Sequence[date]) -> List[Dict[str, Any]]:
    """WHAT EACH DAY COSTS (R-IV.1641(c)3): one standard deviation, in percent, per session.

    Calendar-day time: the total variance to an expiry is iv^2 x (calendar days from `asof` to
    it) / 365 -- the vendor quotes IV on calendar days. A session's own variance is the difference
    between the expiry on it and the one before it (zero before the first), square-rooted.
    A session with no expiry of its own is never split off: it is joined to the next session that
    has one, as ONE bar -- {"date": the first, "joint_to": the last, "size_pct": both together}.
    A negative difference is None (drawn as a dash). Sessions after the last stored expiry are
    rows with None. Returns [{"date", "joint_to" (None when single), "size_pct"}] in order.
    """
    iv_on: Dict[date, float] = {}
    for row in term or []:
        try:
            e = date.fromisoformat(str(row.get("expiry"))[:10])
        except ValueError:
            continue
        v = _f(row.get("volatility"))
        if e > asof and v is not None and v > 0:
            iv_on[e] = v
    out: List[Dict[str, Any]] = []
    prev_var, pending = 0.0, []
    for s_ in sessions:
        pending.append(s_)
        if s_ not in iv_on:
            continue
        var = iv_on[s_] ** 2 * (s_ - asof).days / 365.0
        diff = var - prev_var
        out.append({"date": pending[0], "joint_to": s_ if len(pending) > 1 else None,
                    "size_pct": round(math.sqrt(diff) * 100.0, 3) if diff > 0 else None})
        prev_var, pending = var, []
    out.extend({"date": s_, "joint_to": None, "size_pct": None} for s_ in pending)
    return out


def notable_flags(sizes: Sequence[Optional[float]]) -> List[bool]:
    """Teal at NOTABLE_X times the middle value of its neighbours (the sessions either side)."""
    flags = []
    for i, s in enumerate(sizes):
        nb = [x for x in (sizes[i - 1] if i else None, sizes[i + 1] if i + 1 < len(sizes) else None)
              if x is not None]
        flags.append(bool(s is not None and nb and s >= NOTABLE_X * median(nb)))
    return flags
