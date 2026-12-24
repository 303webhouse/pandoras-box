"""The phone's BOOK, worked out once in Python (R-IV.1658(g), R-IV.1662).

PURE. Rows in, one answer out: no vendor, no database, no clock of its own, nothing written.

EVERY FIGURE HAS ONE AUTHOR, AND IT IS NOT THIS FILE:
  * money (cost, value, P&L, the size still held) is the `derived` block that
    services.position_economics puts on every row, fees in, the open remainder only;
  * one line per instrument follows the desktop's own rule (v2.js pqKey, R-IV.1608(e)): never
    across accounts, never shares with options;
  * the payoff at expiry is the sum of the legs' intrinsic values less what the line cost;
  * what an option is worth at another price, day or volatility is utils.options_math, at ONE
    volatility solved from the line's own mark and held still (R-IV.1239(e)2). Where no single
    volatility explains a spread's mark (its strikes carry different ones), the stock's own for that
    expiry is used and the line says so: every figure is a difference of two model prices.

THE LADDER'S FIVE CONDITIONS (R-IV.1658(g)5): +10% is in it; the beta is the raw one; returns are
matched by date (jobs.book_betas_job); a structure he owes is priced with its sign, not refused;
the size is the size HELD.

AN UNKNOWN STAYS UNKNOWN. A sum with a missing piece says how many pieces it is made of. Nothing
is filled with zero, and a line that cannot be priced is counted in `left_out`.

It names what he holds, so it is served to a signed-in reader only (api.phone_book).
"""
from __future__ import annotations

import datetime as _dt
import math
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from models.accounts import ROBINHOOD
from utils.options_math import bs_price

VERSION = 1
MULT = 100
#: SPY's moves on the ladder, in percent, up side first as drawn.
SCENARIOS: Tuple[float, ...] = (10.0, 5.0, 3.0, -3.0, -5.0, -10.0)
#: A run of the mark job is due every 15 minutes in the session; two missed runs are late.
LATE_AFTER_MIN = 35
#: Fewer comparable days than this give no usual day.
USUAL_MIN_DAYS = 10
USUAL_DAYS = 20
#: Teal from here down: seven days or less.
SOON_DAYS = 7
MAX_EXPIRIES = 6

_SINGLES = {"long_put": ("PUT", 1), "long_call": ("CALL", 1),
            "short_put": ("PUT", -1), "short_call": ("CALL", -1)}
_SHARES = {"", "stock", "shares", "share", "equity", "etf", "stock_long", "long_stock",
           "stock_short", "short_stock"}


# ── small helpers ───────────────────────────────────────────────────────────────────────────

def _f(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _date(v: Any) -> Optional[_dt.date]:
    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return v
    try:
        return _dt.date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def _instant(v: Any) -> Optional[_dt.datetime]:
    if isinstance(v, _dt.datetime):
        t = v
    else:
        try:
            t = _dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    return t.replace(tzinfo=_dt.timezone.utc) if t.tzinfo is None else t


def _money(v: Optional[float]) -> Optional[float]:
    return None if v is None else round(v, 2)


def _num(k: float) -> str:
    """50 -> '50', 7.5 -> '7.5'."""
    return ("%.4f" % k).rstrip("0").rstrip(".")


def _total(values: Iterable[Optional[float]]) -> Optional[float]:
    """The sum, or None when any piece is missing."""
    vals = list(values)
    return None if not vals or any(v is None for v in vals) else sum(vals)


# ── one stored row ──────────────────────────────────────────────────────────────────────────

def is_shares(row: Dict[str, Any]) -> bool:
    kind = str(row.get("asset_type") or "").upper()
    if kind in ("OPTION", "SPREAD"):
        return False
    return kind in ("EQUITY", "STOCK", "ETF", "CRYPTO") or \
        str(row.get("structure") or "").strip().lower() in _SHARES


def legs_of(row: Dict[str, Any], stored: Optional[Sequence[Dict[str, Any]]] = None
            ) -> Optional[List[Dict[str, Any]]]:
    """[{type, sign, strike, expiry, ratio}] for ONE unit of the position, or None.

    The stored legs win (the position_legs table). Without them the two strike columns are read,
    for a single option or a two-strike spread; the long leg is always at `long_strike`. Any other
    structure without stored legs is not guessed at.

    A leg's stored size is for the whole position, so it is divided by the units it was stored for.
    For a named structure those are its smallest leg (a 1x2 is one of the one). A COMPOSITE's smallest
    leg can be one of two spreads bought together, so there the size held is tried first, then the size
    opened, whichever divides every leg into whole numbers.
    """
    if stored:
        sizes = [abs(_f(l.get("qty")) or 0.0) for l in stored]
        base = min([q for q in sizes if q > 0] or [1.0])
        if "+" in str(row.get("structure") or ""):
            for units in ((row.get("derived") or {}).get("open_remainder"), row.get("quantity")):
                u = _f(units)
                if u and all(abs(q / u - round(q / u)) < 1e-6 and round(q / u) >= 1 for q in sizes):
                    base = u
                    break
        out = []
        for l, q in zip(stored, sizes):
            k, exp = _f(l.get("strike")), _date(l.get("expiry") or row.get("expiry"))
            t, s = str(l.get("option_type") or "").upper(), str(l.get("side") or "").upper()
            if k is None or exp is None or t[:1] not in ("C", "P") or s[:1] not in ("L", "S") or q <= 0:
                return None
            out.append({"type": "CALL" if t[0] == "C" else "PUT", "sign": 1 if s[0] == "L" else -1,
                        "strike": k, "expiry": exp, "ratio": q / base})
        return out
    s = str(row.get("structure") or "").strip().lower()
    lk, sk, exp = _f(row.get("long_strike")), _f(row.get("short_strike")), _date(row.get("expiry"))
    if exp is None or "+" in s:
        return None
    if s in _SINGLES:
        kind, sign = _SINGLES[s]
        k = lk if sign > 0 or sk is None else sk
        return None if k is None else [
            {"type": kind, "sign": sign, "strike": k, "expiry": exp, "ratio": 1.0}]
    kind = "PUT" if "put" in s else "CALL" if "call" in s else None
    if kind is None or "spread" not in s or "ratio" in s or lk is None or sk is None:
        return None
    return [{"type": kind, "sign": 1, "strike": lk, "expiry": exp, "ratio": 1.0},
            {"type": kind, "sign": -1, "strike": sk, "expiry": exp, "ratio": 1.0}]


def _shape(legs: Optional[Sequence[Dict[str, Any]]]) -> Tuple:
    return tuple(sorted((l["type"], l["sign"], l["strike"], l["expiry"].isoformat(), round(l["ratio"], 6))
                        for l in legs or ()))


def line_key(row: Dict[str, Any], legs: Optional[Sequence[Dict[str, Any]]]) -> Tuple:
    """The same instrument in the same account, on the same side (v2.js pqKey)."""
    acct = str(row.get("account") or "").upper()
    ticker, side = str(row.get("ticker") or "").upper(), str(row.get("direction") or "").upper()
    if is_shares(row):
        return (acct, ticker, "S", side)
    exp = _date(row.get("expiry"))
    return (acct, ticker, "O", str(row.get("structure") or "").strip().lower(), _f(row.get("long_strike")),
            _f(row.get("short_strike")), exp.isoformat() if exp else None, side, _shape(legs))


def what(row: Dict[str, Any], legs: Optional[Sequence[Dict[str, Any]]]) -> str:
    """'50/45 P', '120 C', '45/50/60/65', 'SHARES': short enough for a phone's line."""
    if is_shares(row):
        return "SHARES"
    if not legs:
        ks = [k for k in (_f(row.get("long_strike")), _f(row.get("short_strike"))) if k is not None]
        s = str(row.get("structure") or "").lower()
        t = " P" if "put" in s and "call" not in s else " C" if "call" in s and "put" not in s else ""
        return "/".join(_num(k) for k in ks) + t if ks else "OPTION"
    kinds = {l["type"] for l in legs}
    letter = " " + next(iter(kinds))[0] if len(kinds) == 1 else " P+C" if len(legs) == 2 else ""
    strikes: List[float] = []
    for l in (legs if len(legs) <= 2 else sorted(legs, key=lambda x: x["strike"])):
        if l["strike"] not in strikes:
            strikes.append(l["strike"])
    return "/".join(_num(k) for k in strikes) + letter


def risk_of(derived: Dict[str, Any]) -> Optional[float]:
    """Dollars at risk in one row: what is still paid for it, or the worst case of a credit
    structure. The same floor as capital_at_risk_from_derived: a debit cannot risk less than 0."""
    if (derived.get("basis_direction") or "") == "credit":
        worst = _f(derived.get("max_loss"))
        return None if worst is None else max(0.0, worst)
    cost = _f(derived.get("cost_at_remainder"))
    return None if cost is None else max(0.0, cost)


def piece(row: Dict[str, Any]) -> Dict[str, Any]:
    """One buy of a line: what the close form needs to find it, and what tells it from the others."""
    d, opened = row.get("derived") or {}, _date(row.get("entry_date"))
    held, cost = _f(d.get("open_remainder")), _f(d.get("cost_at_remainder"))
    each = None if not held or cost is None else abs(cost) / held / (1 if is_shares(row) else MULT)
    return {"id": row.get("id"), "held": held, "since": opened.isoformat() if opened else None,
            "average": None if each is None else round(each, 4), "pnl": _f(d.get("unrealized_pnl")),
            "pnl_pct": _f(d.get("unrealized_pnl_pct"))}


def mark_late(row: Dict[str, Any], session: str, now: _dt.datetime) -> bool:
    """A price from before the last regular close, or two missed runs old in the session."""
    if _f(row.get("current_price")) is None:
        return False                                        # no price is "no price", not late
    if row.get("mark_before_last_close") is True:
        return True
    at = _instant(row.get("mark_as_of") or row.get("price_updated_at"))
    if at is None:
        return True
    return session == "regular" and (now - at).total_seconds() > LATE_AFTER_MIN * 60


def _weekday_before(d: _dt.date) -> _dt.date:
    """The weekday before `d`. The caller passes the market calendar's own; this knows no holiday."""
    d -= _dt.timedelta(days=1)
    while d.weekday() > 4:
        d -= _dt.timedelta(days=1)
    return d


def marked_in(rows: Sequence[Dict[str, Any]], now_et: _dt.datetime,
              before: Callable[[_dt.date], _dt.date]) -> Optional[_dt.datetime]:
    """The market moment (ET) the line's oldest mark speaks of, or None.

    The mark job first runs at 9:02 ET, before anything trades: what it reads then is still the last
    close, and so is a mark read on a day without a session."""
    marks = [_instant(r.get("mark_as_of") or r.get("price_updated_at")) for r in rows]
    if not marks or not all(marks):
        return None
    at = min(marks).astimezone(now_et.tzinfo)
    early = any(r.get("mark_run") == "pre-open" for r in rows)
    if early or before(at.date() + _dt.timedelta(days=1)) != at.date():
        return _dt.datetime.combine(before(at.date()), _dt.time(16), tzinfo=now_et.tzinfo)
    return at


# ── what a set of legs is worth ─────────────────────────────────────────────────────────────

def years_left(expiry: _dt.date, now_et: _dt.datetime) -> float:
    """Whole calendar days / 365, as the checked ladder counts them (R-IV.1654). On the last day,
    the hours left to 4 PM; 0 once it is over."""
    days = (expiry - now_et.date()).days
    if days >= 1:
        return days / 365.0
    if days < 0:
        return 0.0
    close = now_et.replace(hour=16, minute=0, second=0, microsecond=0)
    return max(0.0, (close - now_et).total_seconds()) / 86400.0 / 365.0


def unit_worth(legs: Sequence[Dict[str, Any]], spot: float, years: Sequence[float], rate: float,
               vol: float) -> Optional[float]:
    """Dollars one unit is worth to its holder: above zero owned, below zero owed."""
    total = 0.0
    for leg, t in zip(legs, years):
        p = bs_price(spot, leg["strike"], max(t, 0.0), rate, vol, leg["type"])
        if p is None:
            return None
        total += leg["sign"] * leg["ratio"] * p
    return total * MULT


#: Where a volatility is looked for: 1% to 500%, as options_math does, in steps of about 11%.
_VOLS = [0.01 * (500.0 ** (i / 60.0)) for i in range(61)]


def vol_from_value(legs: Sequence[Dict[str, Any]], spot: float, years: Sequence[float], rate: float,
                   unit_value: float, near: Optional[float] = None) -> Optional[float]:
    """The one volatility at which the legs are worth what the line is marked at, or None.

    A SPREAD'S VALUE IS NOT ONE-WAY IN VOLATILITY: near its strikes it rises and then falls, so the two
    ends of the range can both sit below an ordinary mark, and a solver that looks only at the ends
    refuses the most ordinary spread there is. The whole range is walked; where two volatilities give
    the same price, the one nearest the stock's own (`near`) is taken, else the lower.

    A structure he owes has a value below zero. It is solved as it stands, sign and all, so a short
    option or a credit spread is priced and not refused (R-IV.1658(g)5)."""
    target = unit_value / MULT
    if abs(target) < 1e-9:
        return None                                         # a worthless mark says nothing of volatility

    def miss(vol: float) -> Optional[float]:
        v = unit_worth(legs, spot, years, rate, vol)
        return None if v is None else v / MULT - target

    found, before = [], None
    for vol in _VOLS:
        m = miss(vol)
        if m is None:
            return None
        if abs(m) < 1e-9:
            found.append(vol)
        elif before is not None and before[1] * m < 0:
            lo, hi, mlo = before[0], vol, before[1]
            for _ in range(60):
                mid = (lo + hi) / 2.0
                mm = miss(mid)
                if mm is None:
                    return None
                if mm * mlo <= 0:
                    hi = mid
                else:
                    lo, mlo = mid, mm
            found.append((lo + hi) / 2.0)
        before = (vol, m) if abs(m) >= 1e-9 else None
    if not found:
        return None
    return min(found, key=lambda v: abs(math.log(v / near))) if near else min(found)


def intrinsic(legs: Sequence[Dict[str, Any]], price: float) -> float:
    """What one unit is worth at expiry with the stock at `price`, in dollars."""
    v = 0.0
    for l in legs:
        v += l["sign"] * l["ratio"] * (max(0.0, price - l["strike"]) if l["type"] == "CALL"
                                       else max(0.0, l["strike"] - price))
    return v * MULT


def payoff(legs: Sequence[Dict[str, Any]], held: float, cost: float) -> Optional[Dict[str, Any]]:
    """The line's result at expiry: corners, break-evens, the most it can make and lose.

    None when the legs expire on different days: the later leg still has time value then, so there
    is no single result at expiry."""
    if len({l["expiry"] for l in legs}) > 1:
        return None
    ks = sorted({l["strike"] for l in legs})
    at = lambda s: held * intrinsic(legs, s) - cost                                 # noqa: E731
    xs = [0.0] + ks
    ys = [at(x) for x in xs]
    slope = held * MULT * sum(l["sign"] * l["ratio"] for l in legs if l["type"] == "CALL")
    slope = 0.0 if abs(slope) < 1e-9 else slope
    evens: List[float] = []
    for (x0, y0), (x1, y1) in zip(zip(xs, ys), zip(xs[1:], ys[1:])):
        if (y0 < 0 < y1) or (y1 < 0 < y0):
            evens.append(x0 - y0 * (x1 - x0) / (y1 - y0))
        elif y1 == 0 and y0 != 0:
            evens.append(x1)
    if slope and ys[-1] and (ys[-1] < 0) == (slope > 0):
        evens.append(xs[-1] - ys[-1] / slope)
    return {"at": at, "strikes": ks, "break_evens": sorted({round(e, 4) for e in evens}),
            "max_gain": None if slope > 0 else max(ys), "max_loss": None if slope < 0 else -min(ys),
            "gain_open": slope > 0, "loss_open": slope < 0}


def vol_at(term: Dict[str, float], expiry: _dt.date, today: _dt.date) -> Optional[float]:
    """The at-the-money volatility of one expiry from a stored term structure {iso date: vol}: that
    expiry's own (X4's read), else between its neighbours in variance x time, else the nearest end."""
    rows = sorted((_dt.date.fromisoformat(k), v) for k, v in (term or {}).items() if v and v > 0)
    if not rows:
        return None
    exact = [v for d, v in rows if d == expiry]
    if exact:
        return exact[0]
    below, above = [r for r in rows if r[0] < expiry], [r for r in rows if r[0] > expiry]
    if not below or not above:
        return (below[-1] if below else above[0])[1]
    (d0, v0), (d1, v1) = below[-1], above[0]
    t0, t1, t = ((d - today).days for d in (d0, d1, expiry))
    if t0 <= 0 or t <= 0:
        return v1
    var = v0 * v0 * t0 + (v1 * v1 * t1 - v0 * v0 * t0) * (t - t0) / (t1 - t0)
    return math.sqrt(var / t) if var > 0 else v1


def reach(pay: Dict[str, Any], spot: float, usual: float) -> Optional[float]:
    """How far the break-even is, in units of the usual move left until expiry.

    Below zero: past it already, by that much. 1.0: a usual move gets there. None when no price
    makes the line whole."""
    if usual <= 0:
        return None
    evens = pay["break_evens"]
    here = pay["at"](spot)
    if not evens:
        return -1.0 if here > 0 else None
    gap = min(abs(e - spot) for e in evens) / usual
    return round(-gap if here > 0 else gap, 2)


# ── one line ────────────────────────────────────────────────────────────────────────────────

def build_line(key: Tuple, rows: List[Dict[str, Any]], legs: Optional[List[Dict[str, Any]]], *,
               now: _dt.datetime, now_et: _dt.datetime, session: str, quote: Optional[Dict[str, Any]],
               vols: Dict[str, Any], beta: Optional[float], rate: Optional[float],
               events: Sequence[Dict[str, Any]], earnings: Optional[_dt.date], report: Optional[Dict[str, Any]] = None,
               before: Callable[[_dt.date], _dt.date] = _weekday_before) -> Dict[str, Any]:
    """One line of the list, with everything its own page needs. Rows are pieces of one instrument.

    `quote` is the stock: {price, at, day, day_pct, kind, closes: {day: official close}}."""
    first, shares = rows[0], is_shares(rows[0])
    d = [r.get("derived") or {} for r in rows]
    held = _total(_f(x.get("open_remainder")) for x in d)
    cost = _total(_f(x.get("cost_at_remainder")) for x in d)
    value = _total(_f(x.get("market_value")) for x in d)
    pnl = _total(_f(x.get("unrealized_pnl")) for x in d)
    risk = _total(risk_of(x) for x in d)
    marks = [_instant(r.get("mark_as_of") or r.get("price_updated_at")) for r in rows]
    opened = [x for x in (_date(r.get("entry_date")) for r in rows) if x]
    today = now_et.date()
    exp = None if shares else _date(first.get("expiry")) or (min(l["expiry"] for l in legs) if legs else None)
    out: Dict[str, Any] = {
        "id": "|".join(str(x) for x in key[:8] if x is not None), "account": key[0], "ticker": key[1],
        "kind": "shares" if shares else "option", "what": what(first, legs), "held": held,
        "short": shares and str(first.get("structure") or "").strip().lower() in ("short_stock", "stock_short"),
        "expiry": exp.isoformat() if exp else None, "days": max(0, (exp - today).days) if exp else None,
        "pieces": sorted((piece(r) for r in rows), key=lambda p: (p["since"] or "", str(p["id"]))), "since": min(opened).isoformat() if opened else None,
        "cost": _money(cost), "value": _money(value), "pnl": _money(pnl), "risk": _money(risk),
        "pnl_pct": round(pnl / abs(cost) * 100, 1) if pnl is not None and cost else None,
        "mark_at": min(marks).isoformat() if marks and all(marks) else None,
        "late": any(mark_late(r, session, now) for r in rows), "beta": beta,
    }
    out["soon"] = out["days"] is not None and out["days"] <= SOON_DAYS
    if pnl is None:
        out["why"] = next((x.get("basis_reason") for x in d if x.get("unrealized_pnl") is None), None) or \
            next((r.get("mark_reason") for r in rows if r.get("mark_reason")), None) or "no price"
    if exp:
        ev = [{"label": e["label"], "date": e["date"].isoformat()} for e in events if today <= e["date"] <= exp]
        if earnings and today <= earnings <= exp:
            ev.append({"label": "EARN", "date": earnings.isoformat()})
            if report:                                      # R-IV.1674: what the options charge for it, and the usual move
                out["report"] = dict(report, date=earnings.isoformat())
        out["events"] = sorted(ev, key=lambda e: (e["date"], e["label"]))
    seen, q = marked_in(rows, now_et, before), quote or {}
    if shares and held and value is not None:
        q = _own_price(q, abs(value) / held, seen, out, rows, before)
    spot = _f(q.get("price"))
    one: Dict[str, Any] = {"now": spot, "now_at": q.get("at"), "now_kind": q.get("kind"), "day_pct": q.get("day_pct")}
    vol30 = _f(vols.get("day"))
    if spot and vol30:
        one["usual_day_pct"] = round(vol30 * 100 / math.sqrt(252), 2)
    out["one"] = one
    if shares:
        out["side"] = "down" if out["short"] else "up"
        if held and cost is not None:
            out["average"] = round(cost / held, 4)
        out["_model"] = None if spot is None or held is None else {
            "worth": lambda s, days=0.0, vol=0.0: held * s * (-1.0 if out["short"] else 1.0), "spot": spot}
        return out
    if legs:                                                # which way it wants the stock to go, by its two far ends
        ends = intrinsic(legs, 2.0 * max(l["strike"] for l in legs)) - intrinsic(legs, 0.0)
        out["side"] = "up" if ends > 0 else "down" if ends < 0 else None
    if not legs or held is None or cost is None or held <= 0:
        out["_model"], out["_why"] = None, "the legs or the size are not known"
        return out
    pay = payoff(legs, held, cost)
    if pay:
        one.update(max_gain=_money(pay["max_gain"]), max_loss=_money(pay["max_loss"]),
                   gain_open=pay["gain_open"], loss_open=pay["loss_open"])
        if pnl is not None and pay["max_gain"]:
            one["made_pct"] = round(pnl / pay["max_gain"] * 100)
    out["_model"], own = None, vol_at(vols.get("term") or {}, exp, today) or vol30
    if spot is None:
        out["_why"] = "no price for the stock"
    elif rate is None:
        out["_why"] = "no interest rate"
    elif value is None:
        out["_why"] = "no price for the option"
    else:
        years = [years_left(l["expiry"], now_et) for l in legs]
        # The mark is read against the stock and the day it was made on. After an open 5% lower, the
        # first minutes still hold last night's marks: read against the new price, that fall would
        # pass for a change in volatility.
        then_spot, then_at = spot, seen or now_et
        if seen and q.get("day") and q["day"] != seen.date():
            then_spot = _f((q.get("closes") or {}).get(seen.date())) or spot
        vol = vol_from_value(legs, then_spot, [years_left(l["expiry"], then_at) for l in legs], rate, value / held, own)
        one["vol_from"] = "mark" if vol is not None else "stock"
        vol = own if vol is None else vol
        if vol is None:
            out["_why"] = "no volatility explains its price"
        else:
            def worth(s: float, days: float = 0.0, up: float = 0.0) -> Optional[float]:
                u = unit_worth(legs, s, [y - days / 365.0 for y in years], rate, max(vol + up, 1e-4))
                return None if u is None else u * held
            here = worth(spot)
            out["_model"] = {"worth": worth, "spot": spot}
            one["vol"] = round(vol, 4)
            for name, args in (("stock1", (spot + 1.0,)), ("day1", (spot, 1.0)), ("vol1", (spot, 0.0, 0.01))):
                then = worth(*args)
                one[name] = None if then is None or here is None else _money(then - here)
    if pay and spot:                                        # a stock without a volatility of its own: the option's
        _chart(one, out, pay, spot, own or one.get("vol"), years_left(exp, now_et))
    return out


def _own_price(quote: Dict[str, Any], price: float, seen: Optional[_dt.datetime], out: Dict[str, Any],
               rows: Sequence[Dict[str, Any]], before: Callable[[_dt.date], _dt.date]) -> Dict[str, Any]:
    """A share line's NOW is the price its own P&L is worked out from: NOW times the size is its WORTH."""
    base = _f((quote.get("closes") or {}).get(before(seen.date()))) if seen else None
    runs = {r.get("mark_run") for r in rows}
    return {"price": round(price, 4), "at": out["mark_at"], "day": seen.date() if seen else None,
            "kind": "late" if out["late"] else "close" if runs & {"pre-open", "post-close"} else "now",
            "day_pct": round((price / base - 1.0) * 100, 2) if base else None}


def _chart(one: Dict[str, Any], out: Dict[str, Any], pay: Dict[str, Any], spot: float,
           vol: Optional[float], years: float) -> None:
    """The payoff line's corners between two prices, the usual range by expiry, and REACH."""
    usual = spot * vol * math.sqrt(max(years, 0.5 / 365.0)) if vol else None
    marks = pay["strikes"] + pay["break_evens"] + [spot]
    if usual:
        marks += [spot - usual, spot + usual]
        one["range"] = [round(max(0.0, spot - usual), 2), round(spot + usual, 2)]
        out["reach"] = reach(pay, spot, usual)
    lo, hi = min(marks), max(marks)
    pad = max((hi - lo) * 0.08, spot * 0.01)
    lo, hi = max(0.0, lo - pad), hi + pad
    xs = [lo] + [k for k in pay["strikes"] if lo < k < hi] + [hi]
    one["line"] = [[round(x, 4), round(pay["at"](x), 2)] for x in xs]
    if pay["break_evens"]:
        be = min(pay["break_evens"], key=lambda e: abs(e - spot))
        one.update(break_even=round(be, 2), break_evens=pay["break_evens"],
                   needs_pct=round((be - spot) / spot * 100, 1))


# ── sums ────────────────────────────────────────────────────────────────────────────────────

def ladder(lines: Sequence[Dict[str, Any]], scenarios: Sequence[float] = SCENARIOS) -> Dict[str, Any]:
    """What the lines make or lose if SPY moves, each by its own raw beta. A line without a price, a
    beta or a volatility is left out and counted."""
    totals, out_of, left = [0.0] * len(scenarios), 0, []
    for ln in lines:
        m, beta = ln.get("_model"), ln.get("beta")
        why = ln.get("_why") if m is None else "no beta" if beta is None else None
        cells = []
        if why is None:
            here = m["worth"](m["spot"])
            for sc in scenarios:
                then = m["worth"](max(m["spot"] * (1.0 + beta * sc / 100.0), 0.01))
                cells.append(None if then is None or here is None else then - here)
            if any(c is None for c in cells):
                why = "a price could not be worked out"
        if why is not None:
            left.append({"ticker": ln["ticker"], "why": why})
            continue
        out_of += 1
        totals = [t + c for t, c in zip(totals, cells)]
    if not out_of:
        return {"state": "no_reading", "reason": "no line can be priced", "left_out": left}
    return {"state": "ok", "cells": [{"spy": s, "usd": round(t)} for s, t in zip(scenarios, totals)],
            "lines": out_of, "left_out": left,
            "stock_vol": sum(1 for ln in lines if (ln.get("one") or {}).get("vol_from") == "stock" and ln.get("_model"))}


def _sum_of(lines: Sequence[Dict[str, Any]], field: str) -> Dict[str, Any]:
    vals = [(ln.get("one") or {}).get(field) for ln in lines if ln["kind"] == "option"]
    known = [v for v in vals if v is not None]
    if not vals:
        return {"state": "none", "usd": 0, "of": 0, "priced": 0}
    if not known:
        return {"state": "no_reading", "of": len(vals), "priced": 0}
    return {"state": "ok", "usd": round(sum(known), 2), "of": len(vals), "priced": len(known)}


def by_expiry(lines: Sequence[Dict[str, Any]], events: Sequence[Dict[str, Any]], today: _dt.date) -> Dict[str, Any]:
    """Dollars at risk in the options by expiry day, soonest first, with the first report that falls
    since the expiry before it. More days than fit are added up in the last column."""
    days: Dict[_dt.date, List[Optional[float]]] = {}
    for ln in lines:
        if ln["kind"] == "option" and ln["expiry"]:
            days.setdefault(_dt.date.fromisoformat(ln["expiry"]), []).append(ln.get("risk"))
    if not days:
        return {"state": "none", "total": 0, "days": []}
    order = sorted(days)
    groups = [[d] for d in order[:MAX_EXPIRIES]]
    if len(order) > MAX_EXPIRIES:
        groups[-1] += order[MAX_EXPIRIES:]
    out, since, total, missing = [], today, 0.0, 0
    for g in groups:
        risks = [r for d in g for r in days[d]]
        missing += sum(1 for r in risks if r is None)
        usd = sum(r for r in risks if r is not None)
        total += usd
        inside = [e for e in events if (since < e["date"] or since == today == e["date"]) and e["date"] <= g[-1]]
        row = {"date": g[0].isoformat(), "usd": round(usd) if any(r is not None for r in risks) else None,
               "lines": len(risks), "soon": (g[0] - today).days <= SOON_DAYS}
        if len(g) > 1:
            row["more"] = len(g) - 1
        if inside:
            top = min(inside, key=lambda e: (REPORT_ORDER.get(e["label"], 9), e["date"]))
            row["event"] = {"label": top["label"], "date": top["date"].isoformat()}
        out.append(row)
        since = g[-1]
    return {"state": "ok", "total": round(total), "days": out, "missing": missing}


#: The reports BOOK names, the ones that move the whole market, most weight first.
REPORT_ORDER = {"FOMC": 0, "CPI": 1, "JOBS": 2}


def could_lose(ln: Dict[str, Any]) -> Optional[float]:
    """What one line can lose, as the correlated-risk measure counts it (R-IV.1658(e)): an option what is
    still paid for it, a credit its worst case; shares what a 10% move of SPY against them costs, the
    ladder's own row. Shares at their full price would drown every option in the book."""
    if ln["kind"] == "option":
        return ln.get("risk")
    worth = ln.get("value") if ln.get("value") is not None else ln.get("cost")
    return None if worth is None else abs(worth) * 0.10 * abs(1.0 if ln.get("beta") is None else ln["beta"])


def bets(lines: Sequence[Dict[str, Any]], themes: Dict[str, Any]) -> Dict[str, Any]:
    """{"groups": [{name, themed, side, usd, lines}], "whole", "unknown"}, the largest first.

    One group is one theme on one side: long shares of a theme and puts on it are two bets, not one of
    twice the size, and an inverse fund is on the other side of its theme. A name with no theme of its
    own stands alone under its ticker. Cash-like funds are not a bet and are left out of the whole."""
    by: Dict[Tuple[str, Optional[str]], Dict[str, Any]] = {}
    whole, unknown = 0.0, 0
    for ln in lines:
        if ln["ticker"] in CASH_LIKE:
            continue
        usd, t = could_lose(ln), (themes or {}).get(ln["ticker"]) or {}
        if usd is None:
            unknown += 1
            continue
        themed = bool(t.get("theme")) and t["theme"] not in NOT_A_THEME
        side = ln.get("side")
        if themed and t.get("inverse") and side:
            side = "down" if side == "up" else "up"
        g = by.setdefault((t["theme"] if themed else ln["ticker"], side),
                          {"name": t["theme"] if themed else ln["ticker"], "themed": themed, "side": side, "usd": 0.0, "lines": 0})
        g["usd"] += usd
        g["lines"] += 1
        whole += usd
    return {"groups": sorted(by.values(), key=lambda g: (-g["usd"], g["name"], g["side"] or "")), "whole": whole, "unknown": unknown}


def top_bet(lines: Sequence[Dict[str, Any]], themes: Dict[str, Any]) -> Dict[str, Any]:
    """The largest bet, as a share of all that the lines can lose."""
    b = bets(lines, themes)
    if not b["groups"] or b["whole"] <= 0:
        return {"state": "no_reading", "reason": "nothing here can lose a known amount"}
    g = b["groups"][0]
    return {"state": "ok", "theme": g["name"], "pct": round(g["usd"] / b["whole"] * 100), "side": g["side"],
            "lines": g["lines"], "usd": round(g["usd"])}


#: From here on the largest bet of one account is worth a word (R-IV.1658(e)). Recorded only, for now.
GROUP_LINE_PCT = 12.0


def group_of_account(lines: Sequence[Dict[str, Any]], themes: Dict[str, Any], value: Optional[float],
                     partial: bool) -> Dict[str, Any]:
    """The largest bet in one account, as a share of THAT account's own value (R-IV.1665(e)1).

    TOP BET says which bet is the largest of all that the lines could lose; this says what it could cost
    the account. No share without a whole value: an account that is short a price has none. A line whose
    loss is not known is counted in `unknown`, and the share is then the least it can be."""
    b = bets(lines, themes)
    if not b["groups"]:
        return {"state": "none", "reason": "nothing here can lose a known amount", "unknown": b["unknown"], "over": False}
    g = b["groups"][0]
    out = {"name": g["name"], "themed": g["themed"], "side": g["side"], "lines": g["lines"], "usd": round(g["usd"], 2),
           "unknown": b["unknown"], "over": False}
    if partial or value is None or value <= 0:
        return dict(out, state="no_reading", reason="a position in the account has no price" if partial else "the account has no value yet")
    pct = g["usd"] / value * 100
    return dict(out, state="ok", value=round(value, 2), pct=round(pct, 1), over=pct >= GROUP_LINE_PCT)


#: The universe's own buckets that say what a fund is and not what it bets on (api.stable's `generic`).
NOT_A_THEME = frozenset({"Sector ETF", "Benchmark", "Scan Only", "Unmapped"})
#: Treasury-bill funds: cash that pays interest.
CASH_LIKE = frozenset({"SHV", "SGOV", "BIL", "BILS", "USFR", "TFLO", "CLTL", "GBIL"})


# ── the day ─────────────────────────────────────────────────────────────────────────────────

def usual_change(history: Sequence[Tuple[_dt.date, Optional[float], float]],
                 sessions: Sequence[_dt.date]) -> Optional[float]:
    """The median size of a day's change in dollars, deposits taken out.

    `history` is (day, value at that day's close, money that moved in that day). Only two values on
    neighbouring sessions make a change; a gap makes none."""
    by = {d: (_f(v), float(m or 0.0)) for d, v, m in history}
    order = sorted(sessions)
    changes = []
    for a, b in zip(order, order[1:]):
        if a in by and b in by and by[a][0] is not None and by[b][0] is not None:
            changes.append(abs(by[b][0] - by[a][0] - by[b][1]))
    changes = changes[-USUAL_DAYS:]
    if len(changes) < USUAL_MIN_DAYS:
        return None
    s, n = sorted(changes), len(changes)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def day_block(value: Optional[float], partial: bool, before: Optional[float], funded: float,
              usual: Optional[float], label: str, finished: bool) -> Dict[str, Any]:
    """One account's day: its value now against the last session's, deposits taken out. An account
    that is short a price has no day (the same rule as /api/portfolio/pnl)."""
    if value is None or partial or before is None or before + funded == 0:
        why = "a position has no price" if partial else "no value yet" if value is None else \
            "no value from the session before"
        return {"state": "no_reading", "reason": why, "label": label}
    usd = value - before - funded
    out = {"state": "ok", "usd": round(usd, 2), "pct": round(usd / (before + funded) * 100, 2),
           "label": label, "finished": finished}
    if usual:
        out["ud"] = round(usd / usual, 2)
        out["usual_usd"] = round(usual, 2)
    return out


def days_from(accounts: Sequence[Dict[str, Any]], snaps: Dict[str, Dict[_dt.date, Optional[float]]],
              moved: Dict[str, Dict[_dt.date, float]], *, prior: _dt.date, sessions: Sequence[_dt.date],
              label: str, finished: bool) -> Dict[str, Dict[str, Any]]:
    """{"ALL": block, account: block}: each account's day and what an ordinary day is for it.

    `snaps` is {account: {day: its value at that day's end, None when it was short a price}} and
    `moved` {account: {day: deposits and other money that is not performance}}. ALL adds up only the
    accounts that have both ends, on both ends, and says how many of how many that is."""
    out: Dict[str, Dict[str, Any]] = {}
    whole = []
    for a in accounts:
        key, held = a["key"], snaps.get(a["key"]) or {}
        days = [d for d in held if d <= prior and held[d] is not None]
        before = held[max(days)] if days else None
        funded = sum(v for d, v in (moved.get(key) or {}).items() if d > prior)
        hist = [(d, held.get(d), (moved.get(key) or {}).get(d, 0.0)) for d in sessions if d in held]
        out[key] = day_block(_f(a.get("value")), bool(a.get("partial")), before, funded,
                             usual_change(hist, sessions), label, finished)
        if out[key]["state"] == "ok":
            whole.append((a, before, funded))
    if not whole:
        out["ALL"] = {"state": "no_reading", "reason": "no account has both ends of the day", "label": label}
        return out
    keys = [a["key"] for a, _, _ in whole]
    hist = []
    for d in sessions:
        vals = [(snaps.get(k) or {}).get(d) for k in keys]
        if all(v is not None for v in vals):
            hist.append((d, sum(vals), sum((moved.get(k) or {}).get(d, 0.0) for k in keys)))
    out["ALL"] = day_block(sum(_f(a["value"]) for a, _, _ in whole), False, sum(b for _, b, _ in whole),
                           sum(f for _, _, f in whole), usual_change(hist, sessions), label, finished)
    out["ALL"].update(counted=len(whole), of=len(accounts))
    return out


# ── the whole answer ────────────────────────────────────────────────────────────────────────

def scope_block(lines: List[Dict[str, Any]], *, day: Dict[str, Any], cash: Optional[float],
                value: Optional[float], ceiling: Optional[Dict[str, Any]], themes: Dict[str, Any],
                events: Sequence[Dict[str, Any]], today: _dt.date) -> Dict[str, Any]:
    """The top of the page for one account or for all of them."""
    with_pnl = [ln for ln in lines if ln["pnl"] is not None]
    cost = sum(abs(ln["cost"]) for ln in with_pnl if ln["cost"] is not None)
    opened: Dict[str, Any] = {"state": "none" if not lines else "no_reading", "lines": len(lines), "priced": len(with_pnl)}
    if with_pnl:
        usd = sum(ln["pnl"] for ln in with_pnl)
        opened.update(state="ok", usd=round(usd, 2), pct=round(usd / cost * 100, 1) if cost else None)
    out: Dict[str, Any] = {"today": day, "open": opened, "moves": ladder(lines), "day1": _sum_of(lines, "day1"),
                           "vol1": _sum_of(lines, "vol1"), "top": top_bet(lines, themes),
                           "expiry": by_expiry(lines, events, today)}
    one = ladder(lines, (1.0,))
    out["spy1"] = {"state": one["state"], "usd": one["cells"][0]["usd"], "lines": one["lines"]} \
        if one["state"] == "ok" else {"state": "no_reading"}
    if cash is not None:
        out["cash"] = {"usd": round(cash, 2)}
        if value:
            out["cash"]["pct"] = round(cash / value * 100)
    if ceiling is not None:
        out["room"] = ceiling
    return out


def room_block(ceiling: Dict[str, Any], lines: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """TA-070: Robinhood's options may put 10% of all three accounts at risk. What is left of it.

    Blank when the ceiling is (an account is short a price) or when a line's risk is not known."""
    cap = _f((ceiling or {}).get("ceiling"))
    if cap is None or cap <= 0:
        return {"state": "no_reading", "reason": (ceiling or {}).get("partial_reason") or "no ceiling this cycle"}
    risks = [ln.get("risk") for ln in lines if ln["account"] == ROBINHOOD and ln["kind"] == "option"]
    if any(r is None for r in risks):
        return {"state": "no_reading", "reason": "the cost of an option is not known"}
    used = sum(risks)
    return {"state": "ok", "usd": round(cap - used), "used_pct": round(used / cap * 100), "ceiling": round(cap),
            "at_risk": round(used)}


def assemble(rows: Sequence[Dict[str, Any]], *, legs: Dict[str, List[Dict[str, Any]]], accounts: Sequence[Dict[str, Any]],
             days: Dict[str, Dict[str, Any]], ceiling: Dict[str, Any], quotes: Dict[str, Dict[str, Any]],
             vols: Dict[str, Dict[str, Any]], betas: Dict[str, Optional[float]], rate: Optional[float],
             events: Sequence[Dict[str, Any]], earnings: Dict[str, _dt.date], themes: Dict[str, Any],
             now: _dt.datetime, now_et: _dt.datetime, session: str, moves: Optional[Dict[str, Dict[str, Any]]] = None,
             before: Callable[[_dt.date], _dt.date] = _weekday_before) -> Dict[str, Any]:
    """BOOK's one answer. `accounts` is [{key, label, value, cash, partial}] in the order of the buttons."""
    groups: Dict[Tuple, List[Dict[str, Any]]] = {}
    shapes: Dict[Tuple, Optional[List[Dict[str, Any]]]] = {}
    for r in rows:
        lg = None if is_shares(r) else legs_of(r, legs.get(r.get("position_id")))
        k = line_key(r, lg)
        groups.setdefault(k, []).append(r)
        shapes.setdefault(k, lg)
    lines = [build_line(k, g, shapes[k], now=now, now_et=now_et, session=session, quote=quotes.get(k[1]),
                        vols=vols.get(k[1]) or {}, beta=betas.get(k[1]), rate=rate, events=events,
                        earnings=earnings.get(k[1]), report=(moves or {}).get(k[1]), before=before) for k, g in groups.items()]
    seen: Dict[str, int] = {}
    for ln in lines:                                        # two different shapes can share a name
        seen[ln["id"]] = seen.get(ln["id"], 0) + 1
        if seen[ln["id"]] > 1:
            ln["id"] += "#%d" % seen[ln["id"]]
    order = {a["key"]: i for i, a in enumerate(accounts)}
    lines.sort(key=lambda ln: (ln["kind"] == "shares", ln["days"] if ln["days"] is not None else 99999,
                               order.get(ln["account"], 9) if ln["kind"] == "shares" else 0,
                               -(ln["value"] or 0.0) if ln["kind"] == "shares" else 0.0, ln["ticker"], ln["id"]))
    values = {a["key"]: (a.get("value"), a.get("partial")) for a in accounts}
    for ln in lines:
        v, partial = values.get(ln["account"], (None, True))
        if ln["kind"] == "shares" and ln["value"] is not None and v and not partial:
            ln["share_pct"] = round(ln["value"] / v * 100)
    today = now_et.date()
    room = room_block(ceiling, lines)
    known = [a for a in accounts if a.get("cash") is not None]
    whole = _total(a.get("value") for a in accounts)
    scopes = {"ALL": scope_block(lines, day=days.get("ALL") or {"state": "no_reading"}, value=whole,
                                 cash=sum(a["cash"] for a in known) if known and len(known) == len(accounts) else None,
                                 ceiling=room, themes=themes, events=events, today=today)}
    for a in accounts:
        scopes[a["key"]] = scope_block([ln for ln in lines if ln["account"] == a["key"]],
                                       day=days.get(a["key"]) or {"state": "no_reading"}, cash=a.get("cash"),
                                       value=a.get("value"), ceiling=room if a["key"] == ROBINHOOD else None,
                                       themes=themes, events=events, today=today)
        scopes[a["key"]]["group"] = group_of_account([ln for ln in lines if ln["account"] == a["key"]], themes,
                                                     _f(a.get("value")), bool(a.get("partial")))
    for ln in lines:
        m, beta = ln.get("_model"), ln.get("beta")
        if m and beta is not None:
            here, then = m["worth"](m["spot"]), m["worth"](m["spot"] * (1.0 + beta / 100.0))
            ln["one"]["spy1"] = None if here is None or then is None else _money(then - here)
        why = ln.pop("_why", None)
        if ln.pop("_model", None) is None and why:
            ln["one"]["model_why"] = why
    return {"state": "ok", "version": VERSION, "built_at": now.isoformat(), "session": session, "display_only": True,
            "accounts": [{"key": a["key"], "label": a["label"]} for a in accounts], "scopes": scopes, "lines": lines}
