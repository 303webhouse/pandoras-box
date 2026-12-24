"""The phone's VOL screen: PUT MARKUP, EXIT COST, CHEAPEST AND DEAREST (R-IV.1641(d), build 35).

PURE. Rows in, readings out: no I/O and no clock. The readers that fetch the rows are in
`services/read_only/phone_vol.py`; the field names are the phone's contract (phone-r2 CONTRACT.md,
"vol").

DISPLAY ONLY (#42). None of these is a signal, and nothing here ranks a trade. "CHEAP" says what an
option costs beside how much its stock has been moving. It says nothing about direction, and it
makes calls exactly as cheap as puts.

THREE RULES SHARED BY ALL THREE
  * A reading that cannot be made is `no_reading` with a reason. It is never a zero and never the
    last good figure in disguise.
  * A median, not a mean, wherever "normal" is measured, so that one bad night cannot move it.
  * Percent and vol points are plain numbers in those units (58.0 is 58%, 4.1 is 4.1 points).
"""
from __future__ import annotations

import math
from statistics import median
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from models.fear_price_b5 import ANNUALISE, REALIZED_DAYS, returns

OK = "ok"
NO_READING = "no_reading"


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _none(reason: str, **extra: Any) -> Dict[str, Any]:
    return {"state": NO_READING, "reason": reason, "value": None, **extra}


# ── EXIT COST ────────────────────────────────────────────────────────────────────────────────
#: The three index funds only. They are the easiest options in the world to get out of, so when
#: THEY are wide, everything else is wider. The reverse is not true, and the key says so.
EXIT_TICKERS: Tuple[str, ...] = ("SPY", "QQQ", "IWM")
#: "Now" is the mean of the last three five-minute slots. One slot is one quote: on SPY the whole
#: spread is a cent or two, and a single tick would read as "twice normal".
EXIT_SLOTS = 3
#: "Normal" is the median of the same slots over up to twenty earlier sessions, and needs eight.
EXIT_SESSIONS = 20
EXIT_MIN_SESSIONS = 8
#: Two of the three funds, or it is one fund's noise.
EXIT_MIN_TICKERS = 2
#: From here the phone paints it teal: notable, with no side.
EXIT_NOTABLE_AT = 1.5

ATM_ROLES: Tuple[str, ...] = ("atm_call", "atm_put")


def straddle_width(legs: Mapping[str, Tuple[Any, Any]]) -> Optional[float]:
    """Both at-the-money legs' bid-ask, as a share of what the pair is worth.

    `legs` maps "atm_call" and "atm_put" to (bid, ask). None when either leg is missing, one-sided
    or crossed: a zero bid is a market that is not there, and calling its spread "wide" would turn
    a dead quote into a liquidity alarm.
    """
    width = value = 0.0
    for role in ATM_ROLES:
        pair = legs.get(role)
        if not pair:
            return None
        bid, ask = _num(pair[0]), _num(pair[1])
        if bid is None or ask is None or bid <= 0 or ask < bid:
            return None
        width += ask - bid
        value += (ask + bid) / 2.0
    return width / value if value > 0 else None


def _widths(rows: Iterable[Mapping[str, Any]]) -> Dict[Tuple[str, Any, str], Tuple[int, float]]:
    """{(ticker, session, slot): (dte, width)} for every slot whose two legs are both good."""
    legs: Dict[Tuple[str, Any, str, int], Dict[str, Tuple[Any, Any]]] = {}
    for r in rows:
        role = r.get("leg_role")
        if role not in ATM_ROLES:
            continue
        try:
            dte = int(r.get("dte"))
        except (TypeError, ValueError):
            continue
        key = (str(r.get("ticker")), r.get("session_date"), str(r.get("slot_et")), dte)
        legs.setdefault(key, {})[role] = (r.get("bid"), r.get("ask"))
    out: Dict[Tuple[str, Any, str], Tuple[int, float]] = {}
    # Nearest expiry last, so that it is the one kept if a slot ever holds two.
    for (ticker, session, slot, dte), pair in sorted(legs.items(), key=lambda kv: -kv[0][3]):
        w = straddle_width(pair)
        if w is not None:
            out[(ticker, session, slot)] = (dte, w)
    return out


def exit_cost(rows: Iterable[Mapping[str, Any]], session: Any, earlier: Sequence[Any],
              tickers: Sequence[str] = EXIT_TICKERS) -> Dict[str, Any]:
    """What it costs to get out of an at-the-money option now, against the same minutes before.

    `rows` are option_quote_grid rows for the last slots of `session` and for the SAME slots of
    the `earlier` sessions. The reader leaves half days out of `earlier`, because a same-day option
    at 12:45 on a half day has fifteen minutes to live, and on a full day it has three hours.

    Same slot, because spreads widen toward the close on every ordinary day. Same days to expiry,
    because a one-day option and a same-day option are different animals.
    """
    widths = _widths(rows)
    order = {d: i for i, d in enumerate(earlier)}
    ratios: Dict[str, float] = {}
    used: Dict[str, int] = {}
    newest_slot: Optional[str] = None
    why: List[str] = []
    for t in tickers:
        now = {slot: v for (tk, d, slot), v in widths.items() if tk == t and d == session}
        slots = sorted(now)[-EXIT_SLOTS:]
        if not slots:
            why.append("%s: no two-sided quote this session" % t)
            continue
        dte = now[slots[-1]][0]
        slots = [s for s in slots if now[s][0] == dte]
        current = sum(now[s][1] for s in slots) / len(slots)
        nights: List[float] = []
        for d in sorted(order, key=order.get)[:EXIT_SESSIONS]:
            seen = [widths[(t, d, s)][1] for s in slots
                    if (t, d, s) in widths and widths[(t, d, s)][0] == dte]
            if seen:
                nights.append(sum(seen) / len(seen))
        if len(nights) < EXIT_MIN_SESSIONS:
            why.append("%s: %d earlier sessions at these minutes, %d needed"
                       % (t, len(nights), EXIT_MIN_SESSIONS))
            continue
        normal = median(nights)
        if normal <= 0:
            why.append("%s: its normal spread is zero, so nothing can be divided by it" % t)
            continue
        ratios[t] = current / normal
        used[t] = len(nights)
        newest_slot = max(newest_slot or slots[-1], slots[-1])
    if len(ratios) < EXIT_MIN_TICKERS:
        return _none("; ".join(why) or "no rows", slot_et=newest_slot, by_ticker={})
    value = median(ratios.values())
    return {"state": OK, "reason": None, "value": round(value, 2),
            "notable": value >= EXIT_NOTABLE_AT, "slot_et": newest_slot,
            "by_ticker": {t: round(v, 2) for t, v in ratios.items()}, "sessions": used,
            "basis": "median over %s of the last %d slots' at-the-money bid-ask, as a share of the "
                     "option's price, against the same minutes of earlier sessions"
                     % (", ".join(ratios), EXIT_SLOTS)}


# ── PUT MARKUP ───────────────────────────────────────────────────────────────────────────────
#: A one-in-four-odds option: far enough out to be insurance, near enough to trade every day.
WING_DELTA = 0.25
#: The two listed strikes either side of 25 delta must be this close in delta, or the figure
#: between them is a guess across a gap.
WING_MAX_GAP = 0.15
#: "Usual" is the median of up to twenty earlier readings, and needs eight.
MARKUP_DAYS = 20
MARKUP_MIN_DAYS = 8


def wing_iv(contracts: Iterable[Mapping[str, Any]], kind: str,
            target: float = WING_DELTA) -> Tuple[Optional[float], str]:
    """(implied volatility at `target` delta, basis), read between two listed strikes.

    `contracts` are one expiry's rows with `type`, `iv` (0.21 is 21%) and `delta` (a put's is
    negative; only its size is used). Never extrapolated: with nothing on one side of the target
    there is no reading.
    """
    pts: List[Tuple[float, float]] = []
    for c in contracts:
        if str(c.get("type") or "").lower()[:1] != kind[:1]:
            continue
        iv, d = _num(c.get("iv")), _num(c.get("delta"))
        if iv is None or d is None or not 0.01 < iv < 5.0:
            continue
        d = abs(d)
        if 0.01 < d < 0.99:
            pts.append((d, iv))
    if not pts:
        return None, "no %s carries both a volatility and a delta" % kind
    below = [p for p in pts if p[0] <= target]
    above = [p for p in pts if p[0] >= target]
    if not below or not above:
        return None, "the %ss listed do not reach both sides of %d delta" % (kind, target * 100)
    lo, hi = max(below), min(above)
    if hi[0] - lo[0] > WING_MAX_GAP:
        return None, "the two %ss nearest %d delta are too far apart" % (kind, target * 100)
    if hi[0] == lo[0]:
        return lo[1], "exact"
    w = (target - lo[0]) / (hi[0] - lo[0])
    return lo[1] + w * (hi[1] - lo[1]), "between %.2f and %.2f delta" % (lo[0], hi[0])


def put_markup(contracts: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """How many volatility points more a 25-delta put costs than the matching call.

    Index puts always cost more than index calls. The level is ordinary; only a CHANGE from its
    own usual says anything, which is why the phone draws the bar from `usual` and not from zero.
    """
    rows = list(contracts)
    p, pwhy = wing_iv(rows, "put")
    c, cwhy = wing_iv(rows, "call")
    if p is None or c is None:
        return _none(pwhy if p is None else cwhy, usual=None)
    return {"state": OK, "reason": None, "value": round((p - c) * 100.0, 2), "usual": None,
            "put_iv": round(p * 100.0, 2), "call_iv": round(c * 100.0, 2)}


def with_usual(reading: Mapping[str, Any], earlier: Sequence[Any]) -> Dict[str, Any]:
    """The same reading with `usual` filled from its own earlier values, newest first.

    Too few earlier days leaves `usual` None: the phone then prints the number without a bar.
    """
    out = dict(reading)
    past = [v for v in (_num(x) for x in earlier) if v is not None][:MARKUP_DAYS]
    out["usual"] = round(median(past), 2) if len(past) >= MARKUP_MIN_DAYS else None
    out["days"] = len(past)
    return out


def average_markup(by_ticker: Mapping[str, Mapping[str, Any]],
                   need: int = 2) -> Dict[str, Any]:
    """One figure from the index funds that have one. Fewer than `need` is no reading."""
    good = {t: float(r["value"]) for t, r in by_ticker.items()
            if r.get("state") == OK and r.get("value") is not None}
    if len(good) < need:
        return _none("; ".join("%s: %s" % (t, r.get("reason")) for t, r in by_ticker.items()
                               if t not in good) or "no index has a reading", usual=None)
    return {"state": OK, "reason": None, "value": round(sum(good.values()) / len(good), 2),
            "usual": None, "by_ticker": {t: round(v, 2) for t, v in good.items()}}


# ── CHEAPEST AND DEAREST ─────────────────────────────────────────────────────────────────────
#: A volatility product's own options price something else, so its ratio is not comparable.
NOT_COMPARABLE = frozenset({"UVXY", "VXX", "UVIX", "SVIX", "SVXY"})
LIST_N = 5
#: Below this an implied figure is a data fault, not a quiet stock.
MIN_IV = 0.03


def steady_realized(closes: Sequence[Any],
                    days: int = REALIZED_DAYS) -> Optional[Dict[str, float]]:
    """Realized volatility over `days` returns with the single largest day left out, in percent.

    WHY ONE DAY IS LEFT OUT. QUERY's 2026-12-23 read of 178 names: of the twenty widest gaps
    between implied and realized, nineteen had realized on top, and in most of them one or two days
    of 7 to 21% did it. An option that looks "cheap" beside a stock that jumped once on its
    earnings three weeks ago is not cheap; the jump is over. Leaving out the largest day keeps the
    stock's ordinary pace. `with_jump` is the plain figure and `biggest_day` the day left out, so
    a reader can see what was set aside.
    """
    r = returns([_num(c) for c in closes])
    if len(r) < days:
        return None
    window = r[-days:]
    big = max(range(len(window)), key=lambda i: abs(window[i]))
    steady = [x for i, x in enumerate(window) if i != big]

    def _annual(xs: List[float]) -> float:
        m = sum(xs) / len(xs)
        return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) * math.sqrt(ANNUALISE) * 100.0

    return {"steady": _annual(steady), "with_jump": _annual(window),
            "biggest_day": (math.exp(window[big]) - 1.0) * 100.0}


def cheap_and_dear(ivs: Mapping[str, Any], closes: Mapping[str, Sequence[Any]],
                   universe: Iterable[str], reports: Optional[Mapping[str, Any]] = None,
                   n: int = LIST_N) -> Dict[str, Any]:
    """The `n` lowest and `n` highest of implied over realized, from the FIXED public universe.

    `ivs`: {ticker: 30-day implied, 0.48 is 48%}. `closes`: {ticker: daily closes, oldest first,
    already checked for age by the reader}. `reports`: {ticker: its next earnings date, when that
    falls inside the option's 30 days}; the phone marks those, because an option that spans a
    report is dear for a reason everyone knows.

    THE UNIVERSE IS A GATE, NOT A LABEL. iv_snapshots also holds names that are there only because
    Nick has a position in them. A name outside `universe` is dropped and is never counted or named
    in the answer: a list that hinted at it would publish the book.
    """
    allowed = {str(t).upper() for t in universe} - NOT_COMPARABLE
    rows: List[Dict[str, Any]] = []
    dropped = {"no_implied": 0, "no_bars": 0}
    for t in sorted(allowed & {str(k).upper() for k in ivs}):
        iv = _num(ivs.get(t))
        if iv is None or iv < MIN_IV:
            dropped["no_implied"] += 1
            continue
        rv = steady_realized(closes.get(t) or [])
        if rv is None or rv["steady"] <= 0:
            dropped["no_bars"] += 1
            continue
        due = (reports or {}).get(t)
        rows.append({"symbol": t, "pct": round(iv * 100.0 / rv["steady"] * 100.0),
                     "implied": round(iv * 100.0, 1), "realized": round(rv["steady"], 1),
                     "with_jump": round(rv["with_jump"], 1),
                     "biggest_day": round(rv["biggest_day"], 1),
                     "earnings": str(due)[:10] if due else None})
    if len(rows) < 2 * n:
        return {"state": NO_READING, "universe": len(rows), "cheap": [], "dear": [],
                "dropped": dropped,
                "reason": "%d names have both figures, %d needed" % (len(rows), 2 * n)}
    rows.sort(key=lambda r: (r["pct"], r["symbol"]))
    return {"state": OK, "reason": None, "universe": len(rows), "cheap": rows[:n],
            "dear": rows[-n:][::-1], "dropped": dropped,
            "basis": "30-day implied over %d-day realized, the largest single day left out"
                     % REALIZED_DAYS}
