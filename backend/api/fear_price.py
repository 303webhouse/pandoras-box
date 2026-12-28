"""`GET /api/fear-price` — B5's Fear Price tile, live.

SOURCES, each named in the payload beside what it produced:
  * ^VIX / ^VXN / ^RVX / ^VIX9D / ^VIX3M / ^VIX6M / ^SKEW and SPY / QQQ / IWM daily closes --
    ONE batched yfinance call. No key, no spend.
  * the ATM straddle -- the hub's existing options-chain service (Unusual Whales), one cached
    call for one SPY expiry. No new spend; UW is already the hub's chain source.

NO BOOK TABLE IS READ HERE, so this route is not gated: every figure on it is public market
data. /api/event-strip and /api/position-watch read `unified_positions` and ARE gated.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter

from models import fear_price_b5 as fp

logger = logging.getLogger("api_fear_price")

router = APIRouter(prefix="/fear-price", tags=["fear-price"])

#: Enough history for SKEW's five-year percentile, in calendar days.
HISTORY_DAYS = 365 * 6


_LAST_DATES: Dict[str, str] = {}
_LAST_DAYS: List[str] = []             # the last two row dates of the download, oldest first

# R-IV.1641(c)5: the batched yfinance download took about 2.1 s on every read and nothing was
# held in front of it. It is now held: 15 minutes in the regular session; outside it, from the
# close to the next open -- except the first SETTLE_WINDOW_S after a close, still on 15 minutes, so
# the copy held overnight carries the settled closes (^VIX settles 16:15 ET), not the 16:00 print.
# A failed download is not held as a figure; the next attempt waits FAIL_RETRY_S.
SERIES_TTL_RTH_S = 900
SETTLE_WINDOW_S = 30 * 60
FAIL_RETRY_S = 300
#: R-IV.1683(b)1: an answer can lack a symbol, refused this once or gone for good at the vendor. What came is served,
#: and the download is asked for again after five minutes, three times, then every half hour. Held like a whole answer
#: it stood until the next open, 16 hours on a weeknight; five minutes all night would be 190 downloads for nothing.
LACK_RETRY_S, LACK_TRIES, LACK_SLOW_S = 300, 3, 1800
#: The cards do without it: Yahoo has given ^RVX no figure since early December, and IWM's row is left out meanwhile.
NOT_NEEDED = ("^RVX",)
_held: Dict[str, Any] = {"series": None, "dates": None, "days": None, "read_at": None, "until": None,
                         "retry_at": None, "lacks": [], "lacked": 0}      # lacked: how many such answers in a row
_held_lock: Optional[asyncio.Lock] = None


def hold_until(now: _dt.datetime) -> _dt.datetime:
    """When a download read at `now` stops being served (see the note above)."""
    from stable_engine import sessions
    from stable_engine.market_calendar import is_trading_day, session_close
    short = now + _dt.timedelta(seconds=SERIES_TTL_RTH_S)
    try:
        if sessions.is_rth(now) is not False:        # in session, or the calendar cannot say
            return short
        et = sessions.to_et(now)
        d = et.date()
        if is_trading_day(d):
            close = session_close(d)
            if close is not None:
                closed_at = _dt.datetime.combine(d, close, tzinfo=sessions.ET)
                if closed_at <= et < closed_at + _dt.timedelta(seconds=SETTLE_WINDOW_S):
                    return short
        nxt = sessions.next_regular_open(now)
        return nxt if nxt is not None and nxt > now else short
    except Exception:                                               # noqa: BLE001
        return short


async def held_series(now: Optional[_dt.datetime] = None) -> Dict[str, List[Optional[float]]]:
    """The download, read at most once per hold. Concurrent readers share one download."""
    global _held_lock
    if _held_lock is None:
        _held_lock = asyncio.Lock()
    async with _held_lock:
        now = now or _dt.datetime.now(_dt.timezone.utc)
        if _held["series"] and _held["until"] and now < _held["until"]:
            return _held["series"]
        if _held["retry_at"] and now < _held["retry_at"]:
            return _held["series"] or {}
        try:
            series = await asyncio.to_thread(_series)
        except Exception:                           # a refusal that raises waits like an empty one
            _held["retry_at"] = now + _dt.timedelta(seconds=FAIL_RETRY_S)
            raise
        if series:
            lacks, until = lacking(series), hold_until(now)
            _held["lacked"] = _held["lacked"] + 1 if lacks else 0
            if lacks:
                wait = LACK_RETRY_S if _held["lacked"] <= LACK_TRIES else LACK_SLOW_S
                until = min(until, now + _dt.timedelta(seconds=wait))
                logger.warning("[fear-price] the download brought no figure for %s", ", ".join(lacks))
            _held.update(series=series, dates=dict(_LAST_DATES), days=list(_LAST_DAYS), read_at=now,
                         until=until, retry_at=None, lacks=lacks)
            return series
        _held["retry_at"] = now + _dt.timedelta(seconds=FAIL_RETRY_S)
        return _held["series"] or {}


def reset_hold_for_tests() -> None:
    global _held_lock
    _held.update(series=None, dates=None, days=None, read_at=None, until=None, retry_at=None, lacks=[], lacked=0)
    _held_lock = None


def _symbols() -> List[str]:
    """Every symbol of the download, each once, in its order."""
    return list(dict.fromkeys([s for _, s in fp.PAIRS] + [s for _, s in fp.CURVE] + ["^SKEW"]
                              + [u for u, _ in fp.PAIRS]))


def lacking(series: Dict[str, List[Optional[float]]]) -> List[str]:
    """The symbols the cards need and of which not one figure came."""
    return [s for s in _symbols() if s not in NOT_NEEDED and _last(series.get(s)) is None]


def _series() -> Dict[str, List[Optional[float]]]:
    """One batched yfinance download of every symbol B5 needs. Ascending, always sorted.

    Each symbol's last observation DATE is recorded too: the tile's "close <date>" line must
    state the date of the reading, not the date it was read. A figure stamped with today when
    its source last printed on Friday is the stale-looks-fresh fault.
    """
    import yfinance as yf

    syms = _symbols()
    frame = yf.download(syms, period="%dd" % HISTORY_DAYS, interval="1d",
                        auto_adjust=False, progress=False, threads=False, group_by="ticker")
    out: Dict[str, List[Optional[float]]] = {}
    if frame is None or getattr(frame, "empty", True):
        return out
    try:
        _LAST_DAYS[:] = [d.date().isoformat() for d in frame.sort_index().index[-2:]]
    except Exception:                                               # noqa: BLE001
        _LAST_DAYS.clear()
    for sym in syms:
        try:
            sub = frame[sym] if len(syms) > 1 else frame
        except Exception:                                           # noqa: BLE001
            continue
        if sub is None or getattr(sub, "empty", True):
            continue
        sub = sub.sort_index()
        try:
            _LAST_DATES[sym] = sub.index[-1].date().isoformat()
        except Exception:                                           # noqa: BLE001
            pass
        vals: List[Optional[float]] = []
        for _, row in sub.iterrows():
            try:
                v = float(row["Close"])
                vals.append(None if v != v else v)
            except Exception:                                       # noqa: BLE001
                vals.append(None)
        out[sym] = vals
    return out


def _last(vals: Optional[List[Optional[float]]]) -> Optional[float]:
    for v in reversed(vals or []):
        if v is not None:
            return v
    return None


def curve_of_one_day(series: Dict[str, List[Optional[float]]], days: List[str]):
    """(values, day) of the curve: the newest of the last two rows on which all four have a figure.

    R-IV.1678: ^VIX has its daily row from 3:15 ET, the other three only from about 9:45, so the
    newest figure of each put two days into one curve (2026-12-28 13:03Z: 17.27 of the day over
    VIX3M's 18.71 of the 24th). With no such row the newest of each, and no day."""
    cols = [series.get(s) or [] for _, s in fp.CURVE]
    if len({len(c) for c in cols}) == 1:
        for back, day in enumerate(reversed(days or []), start=1):
            row = [c[-back] if len(c) >= back else None for c in cols]
            if all(v is not None for v in row):
                return row, day
    return [_last(c) for c in cols], None


async def _straddle(spy_spot: Optional[float]) -> Dict[str, Any]:
    """The ATM straddle for the first SPY expiry at or after the next macro event.

    THE EXPIRY IS CHOSEN BY THE CALENDAR, NOT BY A FIXED NUMBER OF DAYS, which is the whole
    point of the mock's "SPY MOVE -> FOMC" label: the useful question is what the market has
    priced into the next catalyst, and B4's own macro list already knows when that is. If the
    calendar is unavailable the label says "next weekly" instead of naming an event it did not
    actually read.
    """
    label = "SPY MOVE"
    target: Optional[_dt.date] = None
    try:
        from api.event_strip import _macro

        macro, _err = await _macro()
        upcoming = sorted(m["date"] for m in macro if m["date"] >= _dt.date.today())
        if upcoming:
            from models import event_strip_b4 as es

            nxt = [m for m in macro if m["date"] == upcoming[0]]
            word = es.macro_word(nxt[0]["name"]) if nxt else None
            target = upcoming[0]
            label = "SPY MOVE → %s" % (word or "next event")
    except Exception as exc:                                        # noqa: BLE001
        logger.debug("[fear] macro unavailable for the expected move: %s", type(exc).__name__)
    if target is None:
        target = _dt.date.today() + _dt.timedelta(days=7)
        label = "SPY MOVE → next week"

    try:
        from services.read_only import options_chain as oc

        expiry = _next_friday_on_or_after(target)
        chain = await oc.get_options_chain("SPY", expiry.isoformat(), "both")
    except Exception as exc:                                        # noqa: BLE001
        return fp.expected_move(spy_spot, None, None, label=label) | {
            "reason": "the options chain call failed: %s" % type(exc).__name__}
    if not chain:
        return fp.expected_move(spy_spot, None, None, label=label) | {
            "reason": "no options chain was returned for SPY %s" % expiry.isoformat()}

    call_mid, put_mid = _atm_mids(chain, spy_spot)
    days = (expiry - _dt.date.today()).days
    out = fp.expected_move(spy_spot, call_mid, put_mid, days=days, label=label)
    out["expiry"] = expiry.isoformat()
    return out


def _next_friday_on_or_after(d: _dt.date) -> _dt.date:
    """The week's WEEKLY expiry at or after `d`: its Friday, or -- when that Friday is not a
    trading day -- the last trading day before it (R-IV.1635(g)1: Fri 12-25 and Fri 01-01 are
    holidays, so those weeks' expiries are Thu 12-24 and Thu 12-31). Taken from the market
    calendar. SPY has daily expiries, but the weekly is the one every chain reliably carries.

    The holiday step never goes back before `d` itself: when it would, the NEXT week's expiry is
    taken, so the answer is always at or after `d`. A calendar that cannot answer leaves the
    Friday as it was (the chain call then names that date in its reason)."""
    from stable_engine import market_calendar as mc

    fri = d + _dt.timedelta(days=(4 - d.weekday()) % 7)
    for _ in range(3):
        exp = fri
        try:
            while mc.is_trading_day_or_none(exp) is False and exp > fri - _dt.timedelta(days=4):
                exp -= _dt.timedelta(days=1)
        except Exception:                                           # noqa: BLE001
            return fri
        if exp >= d and mc.is_trading_day_or_none(exp) is not False:
            return exp
        fri += _dt.timedelta(days=7)
    return fri


def _atm_mids(chain: Dict[str, Any], spot: Optional[float]):
    """(call mid, put mid) for the strike nearest spot. (None, None) when it cannot be found."""
    if spot is None:
        return None, None
    rows = chain.get("contracts") or chain.get("options") or chain.get("chain") or []
    best: Dict[str, Any] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            strike = float(r.get("strike") or r.get("strike_price"))
        except Exception:                                           # noqa: BLE001
            continue
        kind = str(r.get("type") or r.get("option_type") or "").lower()
        kind = "call" if kind.startswith("c") else ("put" if kind.startswith("p") else "")
        if not kind:
            continue
        mid = _mid(r)
        if mid is None:
            continue
        key = kind
        if key not in best or abs(strike - spot) < abs(best[key]["strike"] - spot):
            best[key] = {"strike": strike, "mid": mid}
    if "call" in best and "put" in best:
        return best["call"]["mid"], best["put"]["mid"]
    return None, None


def _mid(r: Dict[str, Any]) -> Optional[float]:
    bid, ask = r.get("bid"), r.get("ask")
    try:
        b, a = float(bid), float(ask)
        if b > 0 and a > 0:
            return (b + a) / 2.0
    except Exception:                                               # noqa: BLE001
        pass
    for k in ("mid", "last", "last_price", "close"):
        try:
            v = float(r.get(k))
            if v > 0:
                return v
        except Exception:                                           # noqa: BLE001
            continue
    return None


@router.get("")
async def get_fear_price() -> Dict[str, Any]:
    try:
        series = await held_series()
        if not series:
            return {"live": True, "error": "NoSeries", "gaps": [],
                    "note": "yfinance returned nothing; no cached figure is substituted"}
        gaps, gap_vals = [], []
        for under, idx in fp.PAIRS:
            implied = _last(series.get(idx))
            g, basis = fp.gap(implied, series.get(under, []))
            rv = fp.realized_vol(series.get(under, []))
            gap_vals.append(g)
            # R-IV.1637(c): the two figures the basis words already carry, as numbers, so the
            # phone's Home read copies them instead of parsing text (additive keys).
            gaps.append({"ticker": under, "index": idx,
                         "pts": None if g is None else round(g, 1), "basis": basis,
                         "implied": None if implied is None else round(implied, 1),
                         "realized": None if rv is None else round(rv, 1)})
        word, lean, hbasis = fp.headline(gap_vals)
        avg_gap, _n_have, _n_all = fp.average_gap(gap_vals)
        curve_vals, curve_day = curve_of_one_day(series, _held["days"] or _LAST_DAYS)
        clabel, cbasis = fp.curve_label(curve_vals)
        skew_hist = (series.get("^SKEW") or [])[-fp.SKEW_WINDOW:]
        skew_now = _last(series.get("^SKEW"))
        pct = fp.percentile(skew_now, skew_hist)
        spy_spot = _last(series.get("SPY"))
        em = await _straddle(spy_spot)
        return {
            "live": True,
            "headline": word,
            "headline_lean": lean,
            "headline_basis": hbasis,
            # The headline's own average, unrounded inside, so a reader never re-averages
            # the one-decimal pts and lands 0.1 away from the words (R-IV.1635(d)2).
            "average_gap_pts": None if avg_gap is None else round(avg_gap, 1),
            "gaps": gaps,
            "curve": {"label": clabel, "basis": cbasis, "date": curve_day,
                      "tenors": [t for t, _ in fp.CURVE],
                      "values": [None if v is None else round(v, 2) for v in curve_vals]},
            "skew": {"value": None if skew_now is None else round(skew_now, 2),
                     "pct": pct, "pct_label": fp.ordinal(pct),
                     "left": "CHEAP HEDGES", "right": "CROWDED HEDGES",
                     "basis": ("percentile rank within %d sessions of ^SKEW's own history"
                               % len(skew_hist))},
            "expected_move": em,
            "settled_close": (_held["dates"] or _LAST_DATES).get("^VIX"),
            # When the held download was read (R-IV.1641(c)5): `as_of` stays the answer's time.
            "series_read_at": _held["read_at"].isoformat() if _held["read_at"] else None,
            # R-IV.1683(b)1: what the download lacks, and in how many seconds it is asked for again. None: it is whole.
            "lacking": list(_held["lacks"]) or None,
            "asks_again_s": (round(max(0.0, (_held["until"] - _dt.datetime.now(_dt.timezone.utc)).total_seconds()))
                             if _held["lacks"] and _held["until"] else None),
            "caption": "implied minus 20d realized · display only",
            "sources": {
                "implied": "yfinance ^VIX / ^VXN / ^RVX, one batched daily call",
                "realized": "%d-day annualised close-to-close, from the same call"
                            % fp.REALIZED_DAYS,
                "curve": "yfinance ^VIX9D / ^VIX / ^VIX3M / ^VIX6M",
                "skew": "yfinance ^SKEW, percentile over its own history",
                "expected_move": "the hub's options-chain service (Unusual Whales), ATM "
                                 "straddle mids, one cached call",
            },
            "as_of": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "field_origin": {"gaps": "derived", "headline": "derived", "curve": "derived",
                             "skew": "derived", "expected_move": "derived"},
        }
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[fear-price] failed: %s", type(exc).__name__)
        return {"live": True, "error": "%s" % type(exc).__name__, "gaps": [],
                "note": "the Fear Price read failed; no mock is substituted"}
