"""R-IV.1647(b): a live price for every future when Yahoo's 5-minute bars stop at midnight ET.

MEASURED on 2026-12-24 at 08:26Z (CC-BUILD): whatever form the request takes, Yahoo's newest
5-minute bar for every CME, COMEX and NYMEX future was 23:55 ET, more than three hours old, while
the SAME answer's header carried a price ten minutes old. yf.download returns the bars and drops
the header. So when the bars stop, this module reads the header, one small request per symbol,
the way models/yield_intraday.py already reads the Treasury indexes.

IT IS A FALLBACK AND NOTHING ELSE. While the bars are fresh it does nothing and asks for nothing.
When the bars come back the next read rebuilds every row, spark and range from them, as before.

YAHOO LOAD. An ordinary read outside the session is 15 requests (11 futures and bitcoin, 4 ETFs)
every 360 s. While the bars are stopped they are asked for only every 30 minutes; the reads between
take the 4 ETFs' bars and 11 headers, the same 15. That is about 172 requests an hour for 150. If
the first header is no newer than the bar already held, the market is shut (a holiday): one
request, no more. A rate-limit answer stops the read and starts the loop's own back-off.

WHAT A HEADER CANNOT GIVE. The path and the extremes between two reads: the night's high and low
are widened by each price seen, so a spike shorter than six minutes can be missed.

THE BARS THAT RETURN ARE NOT WHOLE (measured 2026-12-24): they came back at 9:45 AM ET without the
hours from midnight to the open, and the night's range was rebuilt from 72 of its 186 bars and called
complete. So the prices seen are kept for the night and stay in its range (night_ranges), and a night
with more than NIGHT_HOLE that neither a bar nor a price covers -- a restart at 3 AM, a long rate
limit -- has no range at all, with the hours in its reason. A range from part of a night is not served.
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

URL = "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=15m"
TIMEOUT = 6
BAR = timedelta(minutes=5)
STOPPED = timedelta(minutes=30)       # the newest bar ended longer ago than this: the bars stopped
BARS_AGAIN = timedelta(minutes=30)    # and they are asked for again this often
SPARK_MAX = 48
NIGHT_HOLE = timedelta(minutes=60)    # longer than this with neither a bar nor a price: not a whole night
NIGHT_AT = "_night_at"                # compute_levels' own list of the night's bar times; never served

Quote = Tuple[float, datetime]
_held: Dict[str, Any] = {"on": False, "tried": None, "session": None, "rows": {}, "levels": {}}
_seen: Dict[str, List[Tuple[datetime, float]]] = {}      # the night's header prices, per symbol


class RateLimited(Exception):
    """Yahoo answered 429."""


def latest(symbol: str) -> Optional[Quote]:
    """(price, its own time) from the header of Yahoo's chart answer, or None. Raises RateLimited."""
    req = urllib.request.Request(URL % urllib.parse.quote(symbol), headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as exc:
        if getattr(exc, "code", None) == 429:
            raise RateLimited(symbol) from None
        return None
    except Exception as exc:                                        # noqa: BLE001
        logger.info("[futures_quote] %s: %s", symbol, type(exc).__name__)
        return None
    return parse(body, symbol)


def parse(body: Any, symbol: str) -> Optional[Quote]:
    """The header's price and time, only when the answer is for the symbol that was asked."""
    try:
        meta = body["chart"]["result"][0]["meta"]
        price, at = float(meta["regularMarketPrice"]), int(meta["regularMarketTime"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if str(meta.get("symbol", "")).upper() != symbol.upper() or not price > 0:
        return None
    return price, datetime.fromtimestamp(at, timezone.utc)


def _late(row: dict, now: datetime) -> bool:
    ts = row.get("bar_ts")
    return ts is not None and now - (ts + BAR) > STOPPED


def resting(now: datetime, session) -> bool:
    """Are the futures' bars left out of this read? Only while they are known to have stopped, for
    the same base session, and were asked for inside the last half hour."""
    return bool(_held["on"] and _held["session"] == session and _held["tried"] is not None
                and now - _held["tried"] < BARS_AGAIN)


def restore(out: dict, only=None) -> dict:
    """Put the held futures rows and ranges back: all of them into a read that left the futures
    out, or `only` those whose bars came back no newer than when they stopped."""
    keep = {s for s in _held["rows"] if only is None or s in only}
    out["rows"] = [dict(_held["rows"][r["symbol"]]) if r["symbol"] in keep else r for r in out["rows"]]
    out["levels"] = {**(out.get("levels") or {}),
                     **{k: dict(v) for k, v in _held["levels"].items() if k in keep}}
    return out


def _apply(row: dict, quote: Quote, new_point: bool) -> bool:
    price, at = quote
    start = at - BAR                       # a row's time is the START of its five minutes
    if row.get("bar_ts") is not None and start <= row["bar_ts"]:
        return False
    row["last"], row["bar_ts"] = round(price, 4), start
    base = row.get("base")
    row["pct"] = round((price / base - 1.0) * 100, 3) if base else None
    if row["pct"] is not None:
        pts = list(row.get("spark") or [])
        pts = pts + [row["pct"]] if new_point or not pts else pts[:-1] + [row["pct"]]
        row["spark"] = pts[-SPARK_MAX:]
    return True


def _hole(times: Iterable[datetime], start: datetime, end: datetime) -> Optional[Tuple[datetime, datetime]]:
    """The longest stretch of [start, end) over NIGHT_HOLE that no bar and no price covers, or None."""
    worst, at = None, start
    for t in sorted(t for t in times if start <= t < end) + [end]:
        if t - at > max(NIGHT_HOLE, worst[1] - worst[0] if worst else NIGHT_HOLE):
            worst = (at, t)
        at = max(at, t + BAR)
    return worst


def _clock(t: datetime) -> str:
    return "%d:%02d %s" % (t.hour % 12 or 12, t.minute, "AM" if t.hour < 12 else "PM")


def night_ranges(levels: Dict[str, dict], now: datetime) -> Dict[str, dict]:
    """The levels as they may be served: each night's range with the prices the headers gave where no
    bar covers them, and no range at all for a night that is not whole. The raw dicts stay as they are."""
    served = {}
    for sym, raw in levels.items():
        lv = {k: v for k, v in raw.items() if k != NIGHT_AT}
        served[sym] = lv
        if raw.get(NIGHT_AT) is None:
            continue
        start, end = (datetime.fromisoformat(lv[k]) for k in ("overnight_from", "overnight_to"))
        _seen[sym] = [q for q in _seen.get(sym, []) if q[0] >= start]
        bars = set(raw[NIGHT_AT])
        seen = [(t, round(p, 4)) for t, p in _seen[sym]
                if t < end and t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0) not in bars]
        ends = [v for v in (lv["overnight_high"], lv["overnight_low"]) if v is not None] + [p for _, p in seen]
        if not ends:
            continue                                                    # no bar and no price: the reason stands
        hole = _hole(raw[NIGHT_AT] + [t for t, _ in seen], start, min(now, end))
        if hole:
            a, b = (t.astimezone(start.tzinfo) for t in hole)
            lv.update(overnight_high=None, overnight_low=None, overnight_mid=None, overnight_complete=False,
                      overnight_reason="no prices from %s to %s ET" % (_clock(a), _clock(b)))
            continue
        hi, lo = max(ends), min(ends)
        lv.update(overnight_high=hi, overnight_low=lo, overnight_mid=round((hi + lo) / 2.0, 4),
                  overnight_complete=now >= end, overnight_reason=None)
    return served


def fill(out: dict, now: datetime, **kw) -> dict:
    """Bring stopped rows up to date from the headers, then the night's ranges as they may be served."""
    out = _fill(out, now, **kw)
    out["levels"] = night_ranges(out.get("levels") or {}, now)
    return out


def _fill(out: dict, now: datetime, *, session, symbols, rested: bool, is_open: bool,
          get: Optional[Callable[[str], Optional[Quote]]] = None,
          on_limit: Optional[Callable[[datetime], Any]] = None) -> dict:
    """`rested` is True when this read left the futures' bars out. `symbols` is the loop's own list
    (futures, then bitcoin)."""
    rows = {r["symbol"]: r for r in out.get("rows") or [] if r["symbol"] in symbols}
    futures = [r for r in rows.values() if r.get("kind") == "future" and r.get("bar_ts") is not None]
    stopped = is_open and bool(futures) and sum(_late(r, now) for r in futures) * 2 > len(futures)
    if not rested:
        before = _held["on"] and _held["session"] == session
        _held.update(on=stopped, tried=now, session=session)
        if not stopped:
            _held.update(rows={}, levels={})
            return out
        if before:                                 # still stopped: keep what the headers have added
            out = restore(out, {s for s, r in rows.items() if _late(r, now)})
            rows = {r["symbol"]: r for r in out["rows"] if r["symbol"] in symbols}
    get = get or latest
    levels = out.get("levels") or {}
    wanted = [s for s in symbols if s in rows and (rested or _late(rows[s], now))]
    got = 0
    for i, sym in enumerate(wanted):
        try:
            q = get(sym)
        except RateLimited:
            logger.warning("[futures_quote] rate limited at %s; backing off", sym)
            if on_limit is not None:
                on_limit(now)
            break
        moved = q is not None and _apply(rows[sym], q, new_point=not rested)
        if moved:
            got += 1
            if sym in levels:
                _seen.setdefault(sym, []).append((q[1], q[0]))
        elif i == 0 and q is not None:
            _held["on"] = False                    # no newer than what is held: the market is shut
            break
    if _held["on"]:
        _held["rows"] = {s: dict(r) for s, r in rows.items()}
        _held["levels"] = {s: dict(levels[s]) for s in rows if s in levels}
    out["quoted"] = got
    return out


def reset_for_tests() -> None:
    _held.update(on=False, tried=None, session=None, rows={}, levels={})
    _seen.clear()
