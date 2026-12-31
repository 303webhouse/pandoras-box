"""Build 30 (R-IV.1635(d)): ONE HOME READ for the phone, GET /api/phone/home.

A background task builds the whole Home payload and holds it in process memory; the request
returns that copy and makes no vendor call and no database query. Before the first build it
answers "warming", never an invented figure.

EVERY VALUE IS COPIED from the function that already serves its tile -- the route handlers
themselves are called in-process (the same coroutine the screen's own request runs), so Home
cannot disagree with the screens. Where a screen works a value out in the browser (sectors
beating SPY, the tide's word, the crowd's axis, the bias dial), the browser's rule is ported here
line for line and named at the port. Every value carries its own time and a state:

    ok          a current reading
    stale       a reading older than its source allows (the age is carried)
    closed      the market it measures is closed; the value is the last close, named
    no_reading  nothing to show, with `reason`

No book figure anywhere: nothing here reads unified_positions, balances or the book. The event
strip's macro calendar is read through its own `_macro()` and built with NO book expiries and NO
earnings, so nothing about held names reaches an unauthenticated read.

Leave room: the payload is a flat dict of sections; SPINE may add up to five more fields from
stored data (R-IV.1635(d)8). Adding one is a new key, never a change to an existing one.
"""
from __future__ import annotations

import asyncio
import math
import logging
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

UTC = timezone.utc
VERSION = 1
CYCLE_S = 15.0                 # the phone polls every 15 s while visible (build 32)
SOURCE_TIMEOUT_S = 8.0
SPARK_POINTS = 24
STALE_STORED_S = 15 * 60       # a stored market read older than this, in a session, is stale

OK, STALE, CLOSED, NO_READING = "ok", "stale", "closed", "no_reading"

#: How often each source is re-read, in seconds. Fast tiles every cycle; the settled reads
#: (regime, breadth, sectors, crowd, premium, yields, bias) once a minute; the macro calendar
#: every 15 minutes (it is itself cached 30 minutes upstream).
TTL: Dict[str, float] = {
    "index_strip": 0, "futures": 0, "overnight": 0, "fx": 0, "kill": 0, "tide": 0,
    "bias": 60, "regime_strategy": 60, "breadth": 60, "sectors": 60, "crowd": 60,
    "premium": 900, "yields": 60,         # premium: see ttl_for (900 s in session, 3600 s outside)
    "macro": 900, "trend": 300,
    "iv": 900, "usual": 300, "sections": 900, "world": 60, "levels_in": 120, "tide_rows": 120,
    # VOL (build 35): EXIT COST every five minutes; the list and PUT MARKUP are settled reads.
    "vol_exit": 300, "vol_cd": 1800, "vol_markup": 900,      # vol_exit: see ttl_for (hourly outside the session)
    # R-IV.1646(d): the once-a-day closes (held in memory, fetched when due) and the stored tide.
    "daily": 300, "tide_last": 900, "market": 0,
    # R-IV.1674: one small read of two stored tables, written in the evening and a minute after a start.
    # phone_volume keeps its own clock (ten minutes); this only asks it.
    "reports": 300, "volume": 60,
}

#: /api/fear-price makes an UNCACHED Yahoo download (about 14 symbols of daily history) and may
#: read the SPY chain on every call, so the Home loop -- which runs whether or not anyone is
#: looking -- reads it every 15 minutes in the regular session and hourly outside it, never on
#: the 60-second cadence of the other settled reads.
PREMIUM_TTL_REGULAR_S, PREMIUM_TTL_OTHER_S = 900, 3600

#: A source that FAILED is asked again after this long, or after its own TTL if that is shorter.
#: Waiting out the full TTL left PREMIUM on "no reading" for up to an hour after every restart
#: (first P1, 2026-12-24 05:10Z: the start-up read missed the 8 s limit while a nightly attempt
#: was downloading). Five minutes still never repeats a failing vendor read every 15 seconds.
FAIL_RETRY_S = 300

#: R-IV.1660(e). With NOTHING held yet (the minutes after a restart) a failed source is asked again
#: after 20 s, then 40, 80 and 160, then every FAIL_RETRY_S. With an earlier reading held the five
#: minutes stand: the phone still has a figure to draw. Yahoo is not asked more often for it:
#: fear_price keeps its own five minutes after a failed download.
EMPTY_RETRY_S = (20, 40, 80, 160)

#: PREMIUM's first read after a restart downloads six years of daily closes and runs past the 8 s
#: limit. Stopping it there threw the finished download away, and the next try began another one.
#: It is left to finish, one at a time, and the first build after its end takes the answer. Not
#: for the reads that hold a database connection: a slow one must give it back at the limit.
LET_FINISH = ("premium",)
RUN_LIMIT_S = 120


def ttl_for(name: str) -> float:
    if name == "premium":
        ix = (_cache.get("index_strip") or (0, None, None))[1]
        return PREMIUM_TTL_REGULAR_S if _session_state(ix) == "regular" else PREMIUM_TTL_OTHER_S
    if name == "vol_exit":
        # Its slots only arrive in the session; outside it the last ones do not change.
        ix = (_cache.get("index_strip") or (0, None, None))[1]
        return TTL[name] if _session_state(ix) == "regular" else 3600
    return TTL.get(name, 0)


IV_TICKERS = ("SPY", "QQQ", "IWM")
IV_RECENT_SESSIONS = 5          # R-IV.1641(c)2: an iv_30d older than five sessions is not used
LEVEL_TICKERS = ("SPY", "QQQ", "IWM")
SCREENS = ("futures", "flow", "sectors", "rates", "vol", "levels", "next")
RIBBON_N = 40       # R-IV.1638(f)1: the last 40 sessions (the card serves 40)

_failed: Dict[str, Tuple[float, str, int]] = {}        # when, why, how many in a row
_running: Dict[str, Tuple[Any, float]] = {}            # LET_FINISH: the task and when it began
_snapshot: Optional[Dict[str, Any]] = None
_screens: Dict[str, Dict[str, Any]] = {}
_cache: Dict[str, Tuple[float, Any, Optional[str]]] = {}
_bg: set = set()                    # build 35: the PUT MARKUP task, held so it is not collected


# ── small helpers ─────────────────────────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(UTC)


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None          # NaN is no reading


def _ts(v) -> Optional[datetime]:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _iso(v) -> Optional[str]:
    d = _ts(v)
    return d.isoformat() if d else (str(v) if v not in (None, "") else None)


def _et_day(now: datetime) -> str:
    from zoneinfo import ZoneInfo
    return now.astimezone(ZoneInfo("America/New_York")).date().isoformat()


def _age_min(as_of, now: datetime) -> Optional[int]:
    d = _ts(as_of)
    return None if d is None else max(0, int((now - d).total_seconds() // 60))


def no_reading(reason: str, **extra) -> Dict[str, Any]:
    out = {"state": NO_READING, "reason": reason}
    out.update(extra)
    return out


def spark(series: List[Any], key: str = "value", n: int = SPARK_POINTS) -> List[float]:
    """Up to n points, evenly taken from the series, last point always kept."""
    vals = [_f(p.get(key) if isinstance(p, dict) else p) for p in (series or [])]
    vals = [v for v in vals if v is not None]
    if len(vals) <= n:
        return [round(v, 4) for v in vals]
    step = (len(vals) - 1) / (n - 1)
    return [round(vals[round(i * step)], 4) for i in range(n)]


def clamp100(x: Optional[float]) -> Optional[int]:
    return None if x is None else int(round(max(0.0, min(100.0, x))))


# ── the four calls ────────────────────────────────────────────────────────────────────────────

def _lean_of_bias(level: str) -> str:
    lv = (level or "").upper()
    return "bull" if lv.startswith("TORO") else "bear" if lv.startswith("URSA") else "neutral"


def market_mix(bias: Optional[dict], err: Optional[str], now: datetime) -> Dict[str, Any]:
    """bias_level in words, and the desktop's dial: app.js maps composite_score -1..+1 onto
    0..100 ((score + 1) * 50; -1 = 0 max bearish, 0 = 50 neutral, +1 = 100 max bullish)."""
    if not isinstance(bias, dict) or bias.get("bias_level") is None:
        return no_reading(err or "the bias composite has no reading")
    score = _f(bias.get("composite_score"))
    as_of = bias.get("timestamp") or bias.get("last_updated") or bias.get("as_of")
    return {"state": OK, "word": str(bias["bias_level"]).replace("_", " "),
            "lean": _lean_of_bias(bias["bias_level"]),
            "number": None if score is None else round(score, 2),
            "position": clamp100(None if score is None else (score + 1.0) * 50.0),
            "scale": "composite score -1..+1 on 0..100, the desktop dial's own mapping",
            "fact": _factor_fact(bias),
            "as_of": _iso(as_of)}


def _factor_fact(bias: dict) -> Optional[Dict[str, Any]]:
    """R-IV.1637(c): how many of its factors are live -- the composite's own lists."""
    fs, act = bias.get("factors"), bias.get("active_factors")
    if not isinstance(fs, dict) or not isinstance(act, list):
        return None
    return {"live": len(act), "of": len(fs), "words": "%d of %d factors live" % (len(act), len(fs))}


#: The regime ladder, worst to best, for the small scale. Display only.
REGIME_LADDER = ("crash_liquidation", "breakdown", "correction", "range_chop",
                 "narrow_uptrend", "uptrend")
_REGIME_LEAN = {"crash_liquidation": "bear", "breakdown": "bear", "correction": "bear",
                "range_chop": "neutral", "narrow_uptrend": "bull", "uptrend": "bull"}


def _ma200_fact(rs: dict, ix: Optional[dict]) -> Optional[Dict[str, Any]]:
    """R-IV.1637(c): SPY's distance from the 200-day line RIGHT NOW -- the index strip's live SPY
    price against the regime card's own settled 200-day average (ma200_row.ma). With no live
    price, the card's own settled-close figure, named as such."""
    row = rs.get("ma200_row") or {}
    ma = _f(row.get("ma"))
    if ma is None or ma <= 0:
        return None
    r = _strip_row(ix, "SPY")
    last = _f((r or {}).get("extra"))
    if last is not None:
        pct = (last / ma - 1.0) * 100.0
        return {"pct": round(pct, 2), "basis": "SPY now vs the settled 200-day average",
                "words": "SPY %s%.1f%% from its 200-day" % ("+" if pct >= 0 else "\u2212", abs(pct))}
    pct = _f(row.get("pct"))
    if pct is None:
        return None
    return {"pct": pct, "basis": "SPY's settled close vs its 200-day (no live price)",
            "words": "SPY %s%.1f%% from its 200-day at the close" % ("+" if pct >= 0 else "\u2212", abs(pct))}


def regime(rs: Optional[dict], err: Optional[str], now: datetime, ix: Optional[dict] = None) -> Dict[str, Any]:
    if not isinstance(rs, dict) or not rs.get("available") or not rs.get("regime_label"):
        return no_reading(err or (rs or {}).get("reason") or "the regime card has no label")
    key = rs.get("regime_key")
    ribbon = [s.get("label") for s in ((rs.get("ribbon") or {}).get("sessions") or [])
              if isinstance(s, dict)][-RIBBON_N:]
    fresh = rs.get("data_freshness") or {}
    state = STALE if fresh.get("stale") else OK
    pos = (REGIME_LADDER.index(key) / (len(REGIME_LADDER) - 1) * 100.0) if key in REGIME_LADDER else None
    out = {"state": state, "word": rs.get("regime_label"), "key": key, "lean": _REGIME_LEAN.get(key, "neutral"),
           "number": rs.get("held_sessions"), "number_means": "sessions in the current label",
           "settled": rs.get("settled_close"), "ribbon": ribbon,
           "position": clamp100(pos),
           "scale": "the regime ladder, crash_liquidation (0) to uptrend (100)",
           "fact": _ma200_fact(rs, ix),
           "as_of": rs.get("as_of")}
    if state == STALE:
        out["reason"] = fresh.get("reason")
    return out


#: The desktop's crowd axis (v2.js CROWD_PLOT): bears crowded LEFT, bulls crowded RIGHT; a high
#: FUTURES net sits right at pct, a high PUT/CALL sits left at 100 - pct.
CROWD_PLOT: Dict[str, Callable[[float], float]] = {"FUTURES": lambda p: p, "PUT/CALL": lambda p: 100 - p}


def crowd(c: Optional[dict], err: Optional[str], now: datetime) -> Dict[str, Any]:
    if not isinstance(c, dict) or not c.get("headline"):
        return no_reading(err or "the crowd read has no headline")
    head = str(c["headline"])
    word = head[6:] if head.upper().startswith("CROWD ") else head
    positions = {}
    lead = None
    for r in c.get("rows") or []:
        plot = CROWD_PLOT.get((r or {}).get("key"))
        p = _f((r or {}).get("pct"))
        if plot and p is not None:
            positions[r["key"]] = clamp100(plot(p))
            if r.get("extreme") and lead is None:
                lead = r["key"]
    lead = lead or ("FUTURES" if "FUTURES" in positions else next(iter(positions), None))
    gauges = [r for r in c.get("rows") or [] if _f((r or {}).get("pct")) is not None]
    n_ext = sum(1 for r in gauges if r.get("extreme"))
    fact = ({"extreme": n_ext, "of": len(gauges),
             "words": "%d of %d gauges at the extreme" % (n_ext, len(gauges))} if gauges else None)
    return {"state": OK, "word": word, "lean": c.get("headline_lean"),
            "number": positions.get(lead) if lead else None,
            "number_means": ("%s, on the bears-to-bulls axis" % lead) if lead else None,
            "position": positions.get(lead) if lead else None, "positions": positions,
            "scale": "bears crowded (0) to bulls crowded (100), the desktop's axis",
            "basis": c.get("headline_basis"), "fact": fact, "as_of": c.get("as_of")}


#: The premium scale: the average gap from -10 to +10 points onto 0..100 (cheap left).
PREMIUM_SPAN_PTS = 10.0


def premium(fp: Optional[dict], err: Optional[str], now: datetime) -> Dict[str, Any]:
    from models.fear_price_b5 import average_gap
    if not isinstance(fp, dict) or not fp.get("headline"):
        return no_reading(err or "the fear-price read has no headline")
    avg, n_have, n_all = average_gap([(g or {}).get("pts") for g in (fp.get("gaps") or [])])
    if _f(fp.get("average_gap_pts")) is not None:       # the headline's own figure, when served
        avg = _f(fp["average_gap_pts"])
    spy = next((g for g in fp.get("gaps") or [] if (g or {}).get("ticker") == "SPY"), None) or {}
    fact = ({"implied": _f(spy.get("implied")), "realized": _f(spy.get("realized")),
             "words": "SPY implied %.1f, realized %.1f" % (_f(spy["implied"]), _f(spy["realized"]))}
            if _f(spy.get("implied")) is not None and _f(spy.get("realized")) is not None else None)
    return {"state": OK, "word": fp["headline"], "lean": fp.get("headline_lean"),
            "number": None if avg is None else round(avg, 1),
            "number_means": "average implied-minus-realized gap, points (%d of %d indices)" % (n_have, n_all),
            "position": clamp100(None if avg is None else 50.0 + 50.0 * avg / PREMIUM_SPAN_PTS),
            "scale": "average gap -%g (cheap, 0) to +%g points (rich, 100)" % (PREMIUM_SPAN_PTS, PREMIUM_SPAN_PTS),
            "settled": fp.get("settled_close"), "fact": fact, "as_of": fp.get("as_of")}


# ── the nine tiles ────────────────────────────────────────────────────────────────────────────

def _strip_row(ix: Optional[dict], sym: str) -> Optional[dict]:
    for r in (ix or {}).get("indices") or []:
        if (r or {}).get("symbol") == sym:
            return r
    return None


def _fut_row(fut: Optional[dict], sym: str) -> Optional[dict]:
    for r in ((fut or {}).get("futures") or []) + ((fut or {}).get("etfs") or []):
        if (r or {}).get("symbol") == sym:
            return r
    return None


def _overnight_line(ol: Optional[dict], etf: str) -> Optional[dict]:
    for ln in (ol or {}).get("lines") or []:
        if (ln or {}).get("ticker") == etf or (ln or {}).get("symbol") == etf:
            return ln
    return None


def _session_state(src: Optional[dict]) -> str:
    return (src or {}).get("market_session") or (src or {}).get("session") or "unknown"


def _tile_from_future(name, row, fut, now, unit="", reason_missing=None) -> Dict[str, Any]:
    if not row:
        return no_reading(reason_missing or "not in the futures read", name=name)
    last, pct = _f(row.get("last")), _f(row.get("pct"))
    if last is None:
        return no_reading(row.get("reason") or "no price in the futures read", name=name,
                          symbol=row.get("symbol"))
    late = (fut or {}).get("data_delay_minutes")
    from stable_engine import ext_hours
    # R-IV.1646(c)2: judged now, as it is served -- not "ok" because a read once succeeded.
    out = {"state": ext_hours.row_state(row.get("symbol"), _ts(row.get("bar_ts")), now),
           "name": name, "symbol": row.get("symbol"), "last": last,
           "pct": None if pct is None else round(pct, 3),
           # The feed's own words for its base when it serves them (a half day closes at 1 PM,
           # R-IV.1637(a)3); otherwise the session it names, never an assumed "4 PM".
           "from": (("the %s %s close" % (row["base_session"], row["base_close_words"]))
                    if row.get("base_close_words") and row.get("base_session")
                    else ("the %s close" % row["base_session"]) if row.get("base_session")
                    else "the last close"),
           "spark": spark(row.get("spark") or []), "as_of": _iso(row.get("bar_ts")),
           # The feed's own lateness (fetch time minus the newest bar's end) when it serves one.
           "minutes_late": row.get("minutes_late") if row.get("minutes_late") is not None
                           else (_age_min(row.get("bar_ts"), now) if row.get("bar_ts") else late)}
    if unit:
        out["unit"] = unit
    return out


def index_tile(name: str, etf: str, fut_sym: str, ix, fut, ol, now) -> Dict[str, Any]:
    """In the regular session the ETF from the index strip; outside it the future, plus the
    ETF's own live overnight price from build 23's overnight line."""
    if _session_state(ix) == "regular":
        r = _strip_row(ix, etf)
        if not r or _f(r.get("value")) is None:
            return no_reading((r or {}).get("reason") or "no %s reading in the index strip" % etf, name=name)
        as_of = r.get("as_of") or (ix or {}).get("as_of")
        age = _age_min(as_of, now)
        return {"state": STALE if (age is not None and age * 60 > STALE_STORED_S) else OK,
                "name": name, "symbol": etf, "last": _f(r.get("extra")), "pct": round(_f(r["value"]), 3),
                "from": "the prior regular close %s" % (r.get("prior_close") or ""),
                "spark": [], "spark_reason": "the index strip carries no intraday series",
                "as_of": _iso(as_of), "minutes_late": age}
    out = _tile_from_future(name, _fut_row(fut, fut_sym), fut, now)
    ln = _overnight_line(ol, etf)
    if out.get("state") in (STALE, NO_READING) and ln and ln.get("state") == OK and _f(ln.get("last")) is not None:
        # R-IV.1646(c)3: the future is late, or its vendor has not one bar of it (2026-12-31), and the
        # ETF's own overnight price is not, so the tile IS the ETF -- its symbol, price, percent and
        # time, never the future's name on the ETF's price.
        return {"state": OK, "name": name, "symbol": etf, "last": _f(ln["last"]),
                "pct": None if _f(ln.get("pct")) is None else round(_f(ln["pct"]), 3),
                "from": "the %s close" % ln["base_date"] if ln.get("base_date") else "the last close",
                "spark": [], "spark_reason": "the overnight line carries no intraday series",
                "as_of": _iso(ln.get("price_at")), "minutes_late": _age_min(ln.get("price_at"), now),
                "instead_of": fut_sym}
    if ln:
        out["etf_overnight"] = {k: ln.get(k) for k in ("symbol", "state", "last", "pct", "base",
                                                       "session", "reason") if k in ln}
    elif isinstance(ol, dict) and (ol.get("next_session") or {}).get("words"):
        out["etf_overnight"] = {"symbol": etf, "state": CLOSED,
                                "reason": ol["next_session"]["words"]}
    return out


#: R-IV.1638(f)2: VIX / VIX3M under 0.92 is CALM, to 1.00 FLAT, 1.00 and above STRESS.
CURVE_CALM_BELOW, CURVE_STRESS_AT = 0.92, 1.00


def curve_word(tenors, values) -> Tuple[Optional[str], Optional[float]]:
    try:
        one, three = _f(values[tenors.index("1M")]), _f(values[tenors.index("3M")])
    except (ValueError, IndexError):
        return None, None
    if one is None or not three:
        return None, None
    r = one / three
    return ("CALM" if r < CURVE_CALM_BELOW else "STRESS" if r >= CURVE_STRESS_AT else "FLAT"), round(r, 3)


# Yahoo's bars run 15 minutes behind, the loop reads every six, and the index rests from 9:15 ET to the
# open. The fear-price card's daily read, every 15 minutes in the session, gets the same limit.
VIX_FRESH = timedelta(minutes=45)
CURRENCY_FRESH = timedelta(minutes=45)      # read every ten minutes (rare_moves.fetch_yen)


def _day_before(day: Optional[str]) -> Optional[str]:
    """The trading day before `day`, or None when the calendar cannot say."""
    from stable_engine.market_calendar import previous_trading_day
    try:
        return previous_trading_day(date.fromisoformat(str(day)[:10])).isoformat()
    except Exception:                                               # noqa: BLE001
        return None


def close_before(day: Optional[str], *closes) -> Optional[float]:
    """R-IV.1680: the close that a move on `day` is measured from: of the trading day before it, taken
    from the first (close, date) that is of that day. None rather than an older one, which would count
    two days as one (Yahoo's daily bars were late on 11-19, 12-15 and 12-22)."""
    want = _day_before(day)
    return next((_f(c) for c, d in closes if want and d == want and _f(c)), None)


def vix_tile(fp, err, now, live=None, regular=False) -> Dict[str, Any]:
    """The VIX. R-IV.1678: its own 5-minute bars first, which begin at 3:15 ET (ext_hours.vix_now), so
    the tile moves before the open. On Mon 2026-12-28 the VIX stood 16% higher at 6 AM MT and the tile
    still held Thursday's close.

    Without a fresh bar it is the fear-price card's daily read (its curve's 1M tenor): `closed` outside
    the session, and in it `stale` when that read is old or is still an earlier day's close.

    The curve's word (R-IV.1638(f)2) compares VIX with 3-month VIX, which has no figure before the open:
    beside a live VIX it is given only when the curve is of the same day."""
    cv = (fp or {}).get("curve") or {}
    tenors, values = cv.get("tenors") or [], cv.get("values") or []
    v = _f(values[tenors.index("1M")]) if "1M" in tenors and tenors.index("1M") < len(values) else None
    settled = cv.get("date") or (fp or {}).get("settled_close")
    lv, bar = _f((live or {}).get("last")), _ts((live or {}).get("bar_ts"))
    out = {"name": "VIX", "symbol": "^VIX", "pct": None, "spark": [], "settled": settled}

    def with_curve(figures) -> Optional[Dict[str, Any]]:
        word, ratio = curve_word(tenors, figures)
        return {"word": word, "ratio": ratio, "tenors": tenors, "values": figures} if word else None

    if lv is not None and bar is not None and now - bar <= VIX_FRESH:
        same_day = settled is not None and settled == (live or {}).get("day")
        return dict(out, state=OK, live=True, last=lv, day=live.get("day"), as_of=bar.isoformat(), settled_last=v,
                    minutes_late=_age_min(bar.isoformat(), now), **{"from": "the VIX's own 5-minute bars"},
                    curve=with_curve([lv if t == "1M" else x for t, x in zip(tenors, values)]) if same_day else None)
    if v is None:
        return no_reading(err or "the fear-price curve has no 1M (^VIX) reading", name="VIX")
    read = _ts((fp or {}).get("series_read_at") or (fp or {}).get("as_of"))
    earlier = settled is not None and settled < _et_day(now)
    old = earlier or (read is not None and now - read > VIX_FRESH)
    return dict(out, state=(STALE if old else OK) if regular else CLOSED, live=False, last=v, day=settled,
                as_of=settled if earlier else _iso(read), minutes_late=None, curve=with_curve(values),
                **{"from": "the daily ^VIX read"})


def _behind(as_of, now: datetime) -> bool:
    """Is a dated daily figure older than the newest settled session?"""
    try:
        from stable_engine.market_calendar import last_settled_session
        return str(as_of)[:10] < last_settled_session(now).isoformat()
    except Exception:                                               # noqa: BLE001
        return False


def ten_year_tile(yc, err, now, live: Optional[dict] = None) -> Dict[str, Any]:
    """R-IV.1646(d): the LIVE 10-year (phone_daily.live_yield) when there is one. FRED's daily
    figure is the fallback, and it is `stale` once it is older than the last settled session."""
    t10 = next((t for t in (yc or {}).get("tenors") or [] if (t or {}).get("tenor") == "10Y"), None)
    bars = ((((yc or {}).get("intraday") or {}).get("tenors") or {}).get("10Y") or {}).get("bars") or []
    if live and _f(live.get("pct")) is not None:
        return {"state": live["state"], "name": "10-year yield", "symbol": "^TNX",
                "last": _f(live["pct"]), "unit": "%", "change_bp": _f(live.get("change_bp")),
                "pct": None, "approx": bool(live.get("approx")),
                "from": "the last yield, carried by the note future" if live.get("approx")
                        else "the prior day's close",
                "spark": spark(bars, key="pct"), "as_of": live.get("as_of"),
                "minutes_late": _age_min(live.get("as_of"), now)}
    if not t10 or _f(t10.get("level_pct")) is None:
        return no_reading(err or "the yield curve has no 10Y reading", name="10-year yield")
    return {"state": STALE if _behind(t10.get("as_of"), now) else OK,
            "name": "10-year yield", "symbol": t10.get("series") or "DGS10",
            "last": _f(t10["level_pct"]), "unit": "%", "change_bp": _f(t10.get("change_bp")),
            "pct": None, "from": "the prior FRED observation (%s)" % t10.get("as_of"),
            "spark": spark(bars, key="pct"), "as_of": t10.get("as_of"),
            "minutes_late": None}


def currency_now(live: Optional[dict], now: datetime) -> Optional[Dict[str, Any]]:
    """{last, as_of, day} of a currency's newest bar while it is fresh, else None."""
    last, bar = _f((live or {}).get("last")), _ts((live or {}).get("bar_ts"))
    if last is None or bar is None or now - bar > CURRENCY_FRESH:
        return None
    return {"last": round(last, 3), "as_of": bar.isoformat(), "day": _et_day(bar), "minutes_late": _age_min(bar, now)}


def fx_row(fx, symbol: str, now: datetime) -> Tuple[Optional[dict], str]:
    """The strip's row and what it is worth: `ok` in the session while it was read within 45 minutes,
    `stale` in it when not (for some minutes after each open it is still the last session's), else `closed`."""
    row = next((r for r in (fx or {}).get("fx") or [] if (r or {}).get("symbol") == symbol), None)
    if not row or _f(row.get("level")) is None:
        return None, NO_READING
    if _session_state(fx) != "regular":
        return row, CLOSED
    at = _ts(row.get("as_of"))
    return row, OK if at is not None and now - at <= CURRENCY_FRESH else STALE


def dxy_tile(fx, err, now, live=None, prior=None) -> Dict[str, Any]:
    """The strip's own read in the regular session. Outside it that read stands still, so the dollar's
    newest bar of the night is shown (R-IV.1680; twelve an hour since Sunday 18:00 ET, 14 minutes behind,
    measured 2026-12-28), measured from the last DAILY close, not from Yahoo's header, which has another
    one. A night without bars (12-24) leaves the close, and it says so."""
    row, st = fx_row(fx, "DXY", now)
    got = None if st == OK else currency_now(live, now)
    if got:
        base = close_before(got["day"], ((prior or {}).get("prior_close"), (prior or {}).get("prior_date")))
        return {"state": OK, "name": "Dollar index", "symbol": "DXY", "last": got["last"],
                "pct": None if base is None else round((got["last"] / base - 1.0) * 100.0, 3), "from": "the last close",
                "spark": [], "as_of": got["as_of"], "minutes_late": got["minutes_late"]}
    if row is None:
        return no_reading(err or "the fx read has no DXY", name="Dollar index")
    return {"state": st, "name": "Dollar index", "symbol": "DXY", "last": _f(row["level"]),
            "pct": _f(row.get("day_change_pct")), "from": "the prior day's close",
            "spark": spark(row.get("series") or []), "as_of": row.get("as_of"),
            "minutes_late": _age_min(row.get("as_of"), now)}


def credit_tile(cr: Optional[dict], now: datetime, sections: Optional[dict] = None) -> Dict[str, Any]:
    """R-IV.1637(b)2: HYG's percent today minus IEI's, dividend days added back. The small line is
    the high-yield spread (FRED BAMLH0A0HYM2, the regime card's own read) when it is served."""
    if not cr or cr.get("state") != OK or _f(cr.get("pct")) is None:
        return no_reading((cr or {}).get("reason") or "no live credit read yet this session",
                          name="Credit")
    spread = ((sections or {}).get("credit") or {})
    legs = cr.get("legs") or {}
    stamp = (legs.get("HYG") or {}).get("bar_ts")
    return {"state": OK, "name": "Credit", "symbol": "HYG-IEI", "last": None, "pct": _f(cr["pct"]),
            "unit": "%", "from": "the %s close" % cr.get("base_session"), "spark": [],
            "legs": {k: {"pct": v.get("pct"), "dividend": v.get("dividend")} for k, v in legs.items()},
            "as_of": stamp, "minutes_late": _age_min(stamp, now) if stamp else None,
            "spread_bp": _f(spread.get("bp")) if spread.get("available") else None}


#: Home tile name -> (usual-day key, the rule, the move field and its unit).
USUAL_OF = {
    "S&P": ("SPY", "options"), "Nasdaq": ("QQQ", "options"), "Russell": ("IWM", "options"),
    "VIX": ("VIX", "history"), "10-year yield": ("TNX", "history"), "Dollar index": ("DXY", "history"),
    "Crude": ("CL", "history"), "Gold": ("GC", "history"), "Bitcoin": ("BTC", "history"),
    "Credit": ("CREDIT", "history"),
}


#: The phone's stable tile identity (build 33's contract).
KEY_OF = {"S&P": "spx", "Nasdaq": "ndx", "Russell": "rut", "VIX": "vix", "10-year yield": "tnx",
          "Dollar index": "dxy", "Crude": "oil", "Gold": "gold", "Bitcoin": "btc", "Credit": "credit"}


def attach_usual(tile: Dict[str, Any], iv: Dict[str, Any], hist: Dict[str, Any]) -> Dict[str, Any]:
    """R-IV.1637(b)1: one ordinary day for this tile, and today's move in those units, signed.
    Also the tile's `key`, the flat `ud` the phone draws, and VIX's `curve_ratio`."""
    tile = _attach_usual(tile, iv, hist)
    if tile.get("name") in KEY_OF:
        tile["key"] = KEY_OF[tile["name"]]
    u = (tile.get("usual") or {}).get("move")
    if u is not None:
        tile["ud"] = u
    if (tile.get("curve") or {}).get("ratio") is not None:
        tile["curve_ratio"] = tile["curve"]["ratio"]
    return tile


def _attach_usual(tile: Dict[str, Any], iv: Dict[str, Any], hist: Dict[str, Any]) -> Dict[str, Any]:
    from stable_engine import usual_day as ud
    name = tile.get("name")
    if name not in USUAL_OF:
        return tile
    key, rule = USUAL_OF[name]
    if rule == "options":
        # R-IV.1641(c)2: the newest iv_30d from the last five sessions (the reader keeps only
        # those); with none, the prior VIX close / sqrt(252). `rule` says which was used.
        row = (iv or {}).get(key) or {}
        size = ud.options_day_pct(row.get("iv_30d"))
        if size is not None:
            tile["usual"] = ud.usual_block(tile.get("pct"), size, "%", "options",
                                           "%s 30-day implied %s / sqrt(252)" % (key, row.get("session_date")))
            return tile
        vix = (hist or {}).get("VIX") or {}
        vprior = _f(vix.get("prior_close"))
        size = None if vprior is None else vprior / math.sqrt(252)
        tile["usual"] = ud.usual_block(tile.get("pct"), size, "%", "vix",
                                       "no %s implied volatility in the last five sessions: the %s "
                                       "VIX close / sqrt(252)" % (key, vix.get("prior_date")),
                                       reason=None if size is not None else
                                       "no recent %s implied volatility and no prior VIX close" % key)
        return tile
    h = (hist or {}).get(key) or {}
    move = tile.get("pct")
    if name == "10-year yield":
        move = tile.get("change_bp")
    elif name == "VIX":
        # A close is never measured against itself (R-IV.1678): from midnight on the newest close in the
        # history IS the figure of a tile that is not live, and "0.0" would read as an unchanged VIX.
        prior = close_before(tile.get("day"), (h.get("prior_close"), h.get("prior_date")),
                             (tile.get("settled_last"), tile.get("settled")))
        if prior and _f(tile.get("last")) is not None:
            tile["change_pts"] = round(tile["last"] - prior, 2)
            tile["pct"] = round((tile["last"] / prior - 1.0) * 100.0, 1)
            tile["change_from"] = "the %s close" % _day_before(tile["day"])
        move = tile.get("change_pts")
    reason = None if h.get("size") is not None else (
        "the daily history has not been read yet" if not (hist or {}).get("fetched_at")
        else "fewer than 60 daily changes in the history")
    tile["usual"] = ud.usual_block(move, h.get("size"), h.get("unit") or "%", "history",
                                   "standard deviation of the last 60 daily changes", reason=reason)
    return tile


def tiles(src: Dict[str, Any], errs: Dict[str, Optional[str]], now: datetime) -> List[Dict[str, Any]]:
    ix, fut, ol = src.get("index_strip"), src.get("futures"), src.get("overnight")
    regular = _session_state(ix) == "regular"
    last = (credit_tile(src.get("credit"), now, src.get("sections")) if regular else
            _tile_from_future("Bitcoin", _fut_row(fut, "BTC-USD"), fut, now,
                              reason_missing="bitcoin is not in the futures read"))
    out = [
        index_tile("S&P", "SPY", "ES=F", ix, fut, ol, now),
        index_tile("Nasdaq", "QQQ", "NQ=F", ix, fut, ol, now),
        index_tile("Russell", "IWM", "RTY=F", ix, fut, ol, now),
        vix_tile(src.get("premium"), errs.get("premium"), now, src.get("vix_live"), regular),
        ten_year_tile(src.get("yields"), errs.get("yields"), now,
                      (src.get("live_yields") or {}).get("10Y")),
        dxy_tile(src.get("fx"), errs.get("fx"), now, (src.get("currencies") or {}).get("DXY"),
                 (src.get("usual") or {}).get("DXY")),
        _tile_from_future("Crude", _fut_row(fut, "CL=F"), fut, now),
        _tile_from_future("Gold", _fut_row(fut, "GC=F"), fut, now,
                          reason_missing="gold is not in the futures read"),
        last,
    ]
    return [attach_usual(t, src.get("iv"), src.get("usual")) for t in out]


# ── the tape ──────────────────────────────────────────────────────────────────────────────────

#: v2.js tideView: TIDE_MIN 25e6, TIDE_STRONG 100e6, the desktop's own rule, ported.
TIDE_MIN, TIDE_STRONG = 25e6, 100e6


def tide_word(nc: float, np_: float) -> str:
    c_on, p_on = abs(nc) >= TIDE_MIN, abs(np_) >= TIDE_MIN
    lean = nc - np_
    if not c_on and not p_on:
        return "TWO-WAY"
    if c_on and p_on and nc > 0 and np_ < 0:
        return "BULL FLOW"
    if c_on and p_on and nc < 0 and np_ > 0:
        return "BEAR FLOW"
    if c_on and p_on and nc < 0 and np_ < 0:
        return "PREMIUM SELLING"
    return "BULL FLOW" if lean >= TIDE_STRONG else "BEAR FLOW" if lean <= -TIDE_STRONG else "TWO-WAY"


def sectors_beating(div: Optional[dict], ix: Optional[dict]) -> Dict[str, Any]:
    """phone-v2.js sectorView, ported: each sector's last 1-day % minus SPY's index-strip %."""
    if not isinstance(div, dict) or not div.get("sectors") or div.get("degraded"):
        if _session_state(div) != "regular":
            return no_reading("the 1-day sector read has no series outside the regular session",
                              state_hint=CLOSED)
        return no_reading("the sector feed is unavailable")
    spy_row = _strip_row(ix, "SPY")
    spy = _f((spy_row or {}).get("value"))
    if spy is None or "SPY" in ((ix or {}).get("incoherent") or []):
        return no_reading("there is no trustworthy SPY reading to compare the sectors with")
    rows, own = [], []
    for s in div["sectors"]:
        last = next((p for p in reversed(s.get("series") or []) if _f((p or {}).get("value")) is not None), None)
        if last:
            rows.append(_f(last["value"]) - spy)
            own.append({"symbol": s.get("symbol"), "pct": round(_f(last["value"]), 2)})
    if not rows:
        return no_reading("no sector readings yet")
    # R-IV.1637(b)5: each sector's own percent today and SPY's, so the phone draws the twelve
    # numbers without fetching the 119 KB series.
    return {"state": OK, "beating": sum(1 for v in rows if v > 0), "of": len(rows),
            "rows": sorted(own, key=lambda r: -r["pct"]), "spy": round(spy, 2),
            "as_of": div.get("as_of"), "close_date": div.get("last_close_date")}


def tape(src: Dict[str, Any], errs: Dict[str, Optional[str]], now: datetime) -> Dict[str, Any]:
    td = src.get("tide")
    t = (td or {}).get("tide") or {}
    nc, np_ = _f(t.get("net_call_premium")), _f(t.get("net_put_premium"))
    if nc is None or np_ is None:
        tide = no_reading(errs.get("tide") or "no tide reading")
        if _session_state(td) not in ("regular", "unknown"):
            tide.update(state=CLOSED, reason="options closed; the tide reads in the regular session")
    else:
        tide = {"state": OK, "word": tide_word(nc, np_), "net": round(nc - np_),
                "net_means": "net call premium minus net put premium, dollars",
                "as_of": (td or {}).get("as_of")}
    br = src.get("breadth") or {}
    pct50 = _f((br.get("breadth") or {}).get("pct_above_50dma"))
    above = ({"state": STALE if br.get("flatline") else OK, "pct": pct50,
              "date": br.get("metrics_date"), "scope": br.get("regime_scope")}
             if pct50 is not None else no_reading(errs.get("breadth") or "no breadth reading"))
    return {"tide": tide, "above_50dma": above,
            "sectors": sectors_beating(src.get("sectors"), src.get("index_strip"))}


# ── trend squares (R-IV.1637(b)3) ────────────────────────────────────────────────────────────

TREND_TICKERS = ("SPY", "QQQ", "IWM")
TREND_LENGTHS = ("20", "50", "200")


def trend_squares(series: Optional[Dict[str, list]], err: Optional[str]) -> Dict[str, Any]:
    """Above or below the 20, 50 and 200-day average at the last settled close, and whether that
    changed from the close before. regime_daily_bars, through the regime card's OWN moving-
    average function (models.regime_inputs.latest_moving_averages), so the 200-day here can
    never disagree with the card's."""
    from models.regime_inputs import _closes, latest_moving_averages

    if not isinstance(series, dict):
        return no_reading(err or "regime_daily_bars could not be read")
    out: Dict[str, Any] = {"state": OK, "basis": "close vs its simple average including that day, "
                           "regime_daily_bars, the regime card's own function", "rows": {}}
    for t in TREND_TICKERS:
        bars = series.get(t) or []
        cs = _closes(bars)
        if len(cs) < 201:
            out["rows"][t] = no_reading("%d settled closes; the 200-day needs 201 for a change" % len(cs))
            continue
        now_ma = latest_moving_averages(cs)["sma"]
        prev_ma = latest_moving_averages(cs[:-1])["sma"]
        row = {"date": str(getattr(bars[-1], "date", ""))[:10], "close": cs[-1]}
        for n in TREND_LENGTHS:
            a, b = _f(now_ma.get(n)), _f(prev_ma.get(n))
            if a is None or b is None:
                row[n] = None
                continue
            above, was = cs[-1] > a, cs[-2] > b
            row[n] = {"above": above, "changed": above != was, "ma": round(a, 2)}
        out["rows"][t] = row
    return out


# ── next ──────────────────────────────────────────────────────────────────────────────────────

def next_block(macro: Optional[list], err: Optional[str], now: datetime) -> Dict[str, Any]:
    from models import event_strip_b4 as es
    from stable_engine import market_calendar as mc

    today = mc._now_et(now).date()

    def _trading(d):
        try:
            return mc.is_trading_day_or_none(d)
        except Exception:                                           # noqa: BLE001
            return None

    out: Dict[str, Any] = {}
    events = []
    for ev in macro or []:
        d = ev.get("date")
        if not isinstance(d, date) or d < today:
            continue
        label = ev.get("label") or es.classify_macro(ev.get("name", ""))[0]
        if label:
            events.append((d, label))
    events.sort()
    out["events"] = [{"date": d.isoformat(), "label": lb} for d, lb in events[:10]]
    out["macro"] = ({"state": OK, "date": events[0][0].isoformat(), "label": events[0][1]}
                    if events else no_reading(err or "no macro report on the calendar"))
    fed = next(((d, lb) for d, lb in events if lb.startswith("FOMC")), None)
    out["fed"] = ({"state": OK, "date": fed[0].isoformat(), "label": fed[1]} if fed
                  else no_reading(err or "no FOMC date on the calendar"))
    try:
        od, days_away, basis = es.next_opex(today, is_trading_day=_trading)
        out["opex"] = {"state": OK, "date": od.isoformat(), "days": days_away, "basis": basis}
    except Exception as exc:                                        # noqa: BLE001
        out["opex"] = no_reading("OpEx: %s" % type(exc).__name__)
    try:
        if mc.is_market_holiday(today):
            words = "market closed today (holiday)"
        elif mc.early_close_time(today):
            t = mc.early_close_time(today)
            words = "closes %d:%02d %s ET today" % ((t.hour % 12) or 12, t.minute,
                                                     "AM" if t.hour < 12 else "PM")
        else:
            words = None
        out["today"] = {"state": OK, "words": words, "date": today.isoformat()}
    except Exception as exc:                                        # noqa: BLE001
        out["today"] = no_reading("calendar: %s" % type(exc).__name__)
    return out


def kill_block(k: Optional[dict], err: Optional[str]) -> Dict[str, Any]:
    ks = (k or {}).get("kill_switch")
    if not isinstance(ks, dict):
        return no_reading(err or "the kill switch could not be read")
    return {"state": OK, "display_state": ks.get("display_state"), "active": ks.get("active"),
            "as_of": (k or {}).get("as_of")}


# ── the sources: the route handlers themselves ───────────────────────────────────────────────

def recent_sessions_start(now: datetime, n: int = IV_RECENT_SESSIONS) -> date:
    """The oldest of the last `n` settled sessions.

    Walked BACK one session at a time. `add_trading_days` only goes forward and raises on a
    negative count, which is how the implied-volatility read failed on every try from the moment
    build 34 went live (2026-12-24 05:31Z): each index tile's usual day fell back to VIX."""
    from stable_engine.market_calendar import last_settled_session, previous_trading_day
    d = last_settled_session(now)
    for _ in range(n - 1):
        d = previous_trading_day(d)
    return d


class NoAnswer(Exception):
    """A read that came back saying it has nothing. Its text is the source's own reason."""


def _sources() -> Dict[str, Callable[[], Awaitable[Any]]]:
    from api import stable, board_state, fear_price, crowd as crowd_api, yield_curve, bias
    from api import event_strip

    async def _premium():
        """/api/fear-price answers "error" when its download brought nothing. Held as a reading,
        that kept PREMIUM and VIX empty for an hour outside the session (R-IV.1660(e))."""
        data = await fear_price.get_fear_price()
        if isinstance(data, dict) and data.get("error") and not data.get("headline"):
            raise NoAnswer(data["error"])
        return data

    async def _trend():
        from database.postgres_client import get_postgres_client
        from stable_engine.bars_polygon import load_series
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            return await load_series(conn, TREND_TICKERS, limit=260)

    async def _iv():
        from database.postgres_client import get_postgres_client
        pool = await get_postgres_client()
        since = recent_sessions_start(_now())
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT DISTINCT ON (ticker) ticker, session_date, iv_30d FROM iv_snapshots
                   WHERE ticker = ANY($1::text[]) AND iv_30d IS NOT NULL AND session_date >= $2
                   ORDER BY ticker, session_date DESC""", list(IV_TICKERS), since)
        return {r["ticker"]: {"iv_30d": _f(r["iv_30d"]), "session_date": r["session_date"].isoformat()}
                for r in rows}

    async def _usual():
        from stable_engine import usual_day
        if usual_day.refresh_due(_now()):
            await asyncio.to_thread(usual_day.fetch)
        return usual_day.history_sizes()

    async def _credit():
        from stable_engine import ext_hours
        return ext_hours.credit_now()

    async def _vix_live():
        from stable_engine import ext_hours
        return ext_hours.vix_now()

    async def _currencies():
        from stable_engine import rare_moves
        return rare_moves.currencies()

    async def _tide_rows():
        from database.postgres_client import get_postgres_client
        from jobs.uw_flow_poller import load_tide_rows
        return await load_tide_rows(await get_postgres_client())

    async def _sections():
        """Credit, real and breakeven from the regime card's own FRED reads (cached 15 minutes in
        integrations.fred_series). NOT the regime-sections route: its leadership block makes an
        uncached Yahoo download on every call, so SECTORS' leaders wait for a cached source."""
        from api import regime_sections as rsec
        from models import regime_sections_b8 as rs
        out = {}
        try:
            out["credit"] = rs.credit_block(await asyncio.to_thread(rsec._fred, rs.HY_SERIES))
        except Exception as exc:                                    # noqa: BLE001
            out["credit"] = {"available": False, "reason": type(exc).__name__}
        try:
            series = {sid: await asyncio.to_thread(rsec._fred, sid) for sid in rs.RATES_SERIES.values()}
            out["rates"] = rs.rates_block(series, move=None)
        except Exception as exc:                                    # noqa: BLE001
            out["rates"] = {"available": False, "reason": type(exc).__name__}
        try:                                                        # R-IV.1646(d): RATES' small bars
            from stable_engine import phone_daily as pd_
            out["moves"] = pd_.fred_moves(await asyncio.to_thread(pd_.fred_now))
        except Exception as exc:                                    # noqa: BLE001
            out["moves"] = {}
            logger.warning("[phone_home] fred moves failed: %s", type(exc).__name__)
        return out

    async def _daily():
        """R-IV.1646(d): the once-a-day closes behind SECTORS, RATES and the 10-year."""
        from stable_engine import phone_daily as pd_
        if pd_.refresh_due(_now()):
            await asyncio.to_thread(pd_.fetch)
        return {"closes": pd_.closes()}

    async def _tide_last():
        from database.postgres_client import get_postgres_client
        from stable_engine import phone_daily as pd_
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            return pd_.stored_tide(await conn.fetch(pd_.TIDE_SQL))

    async def _levels_in():
        from database.postgres_client import get_postgres_client
        tick = list(LEVEL_TICKERS)
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            bars = await conn.fetch(
                """SELECT ticker, date, h, l, c FROM regime_daily_bars
                   WHERE ticker = ANY($1::text[]) AND date >= CURRENT_DATE - 40
                   ORDER BY ticker, date""", tick)
            ev = await conn.fetch(
                """SELECT ticker, alert_type, timestamp, vah, val, poc FROM pythia_events
                   WHERE ticker = ANY($1::text[]) AND timestamp >= NOW() - INTERVAL '12 days'
                     AND alert_type IN ('eod_snapshot', 'ib_break_up', 'ib_break_down',
                                        'vah_cross_above', 'val_cross_below')""", tick)
            term = await conn.fetchrow(
                """SELECT session_date, term_structure FROM iv_snapshots WHERE ticker = 'SPY'
                   ORDER BY session_date DESC LIMIT 1""")
        out = {"bars": {}, "pythia": {}, "term": {}}
        for r in bars:
            out["bars"].setdefault(r["ticker"], []).append(
                {"date": r["date"], "h": _f(r["h"]), "l": _f(r["l"]), "c": _f(r["c"])})
        for r in ev:
            out["pythia"].setdefault(r["ticker"], []).append(dict(r))
        if term:
            ts = term["term_structure"]
            if isinstance(ts, str):
                import json as _json
                ts = _json.loads(ts)
            out["term"] = {"session_date": term["session_date"],
                           "rows": (ts or {}).get("data") if isinstance(ts, dict) else ts}
        return out

    async def _vol_exit():
        from database.postgres_client import get_postgres_client
        from services.read_only import phone_vol
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            return await phone_vol.exit_cost(conn, vol_session(_now()))

    async def _vol_cd():
        from database.postgres_client import get_postgres_client
        from services.read_only import phone_vol
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            return await phone_vol.cheap_and_dear(conn)

    async def _vol_markup():
        """The newest stored PUT MARKUP card (written once a day by phone_calls_daily)."""
        import json as _json
        from database.postgres_client import get_postgres_client
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            try:
                row = await conn.fetchrow(
                    """SELECT session_date, put_markup FROM phone_calls_daily
                        WHERE put_markup IS NOT NULL ORDER BY session_date DESC LIMIT 1""")
            except Exception as exc:                                # noqa: BLE001
                if type(exc).__name__ in ("UndefinedTableError", "UndefinedColumnError"):
                    return None                                     # nothing stored yet
                raise
        if not row:
            return None
        card = row["put_markup"]
        card = _json.loads(card) if isinstance(card, str) else dict(card or {})
        card["stored_for"] = row["session_date"].isoformat()
        return card

    async def _market():
        """R-IV.1648: the two market-wide cards. Starts a read when one is due; never waits."""
        from stable_engine import phone_market as pm
        from stable_engine.sessions import REGULAR, session_at
        now = _now()
        regular = session_at(now) == REGULAR
        pm.kick(now, regular)
        return pm.current(now, regular)

    async def _volume():
        """R-IV.1676(f): the day's volume for its hour."""
        from stable_engine import phone_volume as pv
        now = _now()
        if pv.due(now):
            await asyncio.to_thread(pv.fetch, now)
        return pv.current(now)

    async def _reports():
        """R-IV.1674: the largest companies that report within the next ten sessions."""
        from database.postgres_client import get_postgres_client
        from services.read_only import report_moves
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            return await report_moves.largest(conn, _now())

    async def _macro():
        """R-IV.1646(d): the hub's own calendar files first, then whatever the vendor's calendar
        adds. The vendor alone left NEXT with no reports at all on 2026-12-24."""
        from stable_engine import phone_daily as pd_
        try:
            rows, err = await event_strip._macro()
        except Exception as exc:                                    # noqa: BLE001
            rows, err = [], type(exc).__name__
        out = pd_.merge_events(await asyncio.to_thread(pd_.own_calendar), rows)
        if not out and err:
            raise RuntimeError(err)
        return out

    return {
        "index_strip": stable.get_index_strip,
        "futures": stable.get_futures,
        "overnight": stable.get_overnight_line,
        "fx": stable.get_fx,
        "breadth": stable.get_regime,
        "regime_strategy": stable.get_regime_strategy,
        "sectors": lambda: stable.get_sector_divergence(window="1d"),
        "tide": board_state.get_tide,
        "kill": board_state.get_kill_switch,
        "premium": _premium,
        "crowd": crowd_api.get_crowd,
        "yields": yield_curve.get_yield_curve,
        "bias": bias.get_composite_bias,
        "macro": _macro,
        "trend": _trend,
        "iv": _iv,
        "usual": _usual,
        "credit": _credit, "vix_live": _vix_live, "currencies": _currencies,
        "sections": _sections,
        "world": stable.get_world_indexes,
        "levels_in": _levels_in,
        "tide_rows": _tide_rows,
        "vol_exit": _vol_exit,
        "vol_cd": _vol_cd,
        "vol_markup": _vol_markup,
        "daily": _daily,
        "tide_last": _tide_last,
        "market": _market,
        "reports": _reports,
        "volume": _volume,
    }


def vol_session(now: datetime):
    """EXIT COST's session: today from the open on a trading day, else the last settled one."""
    from stable_engine import sessions
    from stable_engine.market_calendar import is_trading_day, last_settled_session
    et = sessions.to_et(now)
    if is_trading_day(et.date()) and et.time() >= dtime(9, 30):
        return et.date()
    return last_settled_session(now)


def _retry_after(held: bool, failures: int) -> float:
    """How long a source that has failed `failures` times in a row waits for its next try."""
    if held or failures > len(EMPTY_RETRY_S):
        return FAIL_RETRY_S
    return EMPTY_RETRY_S[max(failures, 1) - 1]


class _StillReading(Exception):
    """A LET_FINISH read is past the limit and still running."""


async def _finish(name: str, fn: Callable[[], Awaitable[Any]], mono: float) -> Any:
    """Read a LET_FINISH source: wait up to the limit once, then leave it running and look again
    at each build. Never two at a time. Given up after RUN_LIMIT_S."""
    run = _running.get(name)
    if run is None:
        run = _running[name] = (asyncio.ensure_future(fn()), mono)
        await asyncio.wait({run[0]}, timeout=SOURCE_TIMEOUT_S)
    task, began = run
    if not task.done():
        if mono - began <= RUN_LIMIT_S:
            raise _StillReading()
        task.cancel()
    _running.pop(name, None)
    if not task.done() or task.cancelled():
        raise asyncio.TimeoutError()
    return task.result()


async def _read(name: str, fn: Callable[[], Awaitable[Any]], mono: float) -> Tuple[Any, Optional[str]]:
    hit = _cache.get(name)
    ttl = ttl_for(name)
    if hit and mono - hit[0] < ttl and hit[2] is None:
        return hit[1], hit[2]
    # A source with a TTL that just failed waits (_retry_after, or its TTL if that is shorter): a
    # failing read must not be repeated every 15 seconds. One still running is only looked at.
    failed = _failed.get(name)
    if ttl and failed and name not in _running \
            and mono - failed[0] < min(ttl, _retry_after(bool(hit), failed[2])):
        return (hit[1] if hit else None), failed[1]
    late = "%s did not answer within %gs" % (name, SOURCE_TIMEOUT_S)
    try:
        data = await (_finish(name, fn, mono) if name in LET_FINISH
                      else asyncio.wait_for(fn(), timeout=SOURCE_TIMEOUT_S))
        if hasattr(data, "body") and not isinstance(data, dict):   # a JSONResponse
            import json
            data = json.loads(data.body)
        err = None
    except _StillReading:
        return (hit[1] if hit else None), late                      # not a failure: no wait after it
    except asyncio.TimeoutError:
        data, err = (hit[1] if hit else None), late
    except Exception as exc:                                        # noqa: BLE001
        data, err = (hit[1] if hit else None), "%s: %s" % (name, str(exc) if isinstance(exc, NoAnswer)
                                                           else type(exc).__name__)
    if err is None:
        _cache[name] = (mono, data, None)
        _failed.pop(name, None)
    else:
        _failed[name] = (mono, err, (failed[2] if failed else 0) + 1)
    return data, err


def _live_yields(src: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    """The live 10-year, 30-year and 5-year, once a build, for Home, RATES and the alarm alike."""
    from stable_engine import phone_daily as pd_
    try:
        return pd_.live_yields(src.get("yields"), (src.get("daily") or {}).get("closes") or {}, now,
                               regular=_session_state(src.get("index_strip")) == "regular",
                               note=_fut_row(src.get("futures"), pd_.ZN))
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_home] live yields failed: %s", type(exc).__name__)
        return {}


async def build(now: Optional[datetime] = None, sources=None) -> Dict[str, Any]:
    started = time.perf_counter()
    now = now or _now()
    srcs = sources or _sources()
    mono = time.monotonic()
    names = list(srcs)
    got = await asyncio.gather(*(_read(n, srcs[n], mono) for n in names))
    src = {n: g[0] for n, g in zip(names, got)}
    errs = {n: g[1] for n, g in zip(names, got)}
    src["live_yields"] = _live_yields(src, now)
    payload = {
        "state": "ok", "version": VERSION, "built_at": now.isoformat(),
        "session": _session_state(src.get("index_strip")),
        "calls": {
            "market_mix": market_mix(src.get("bias"), errs.get("bias"), now),
            "regime": regime(src.get("regime_strategy"), errs.get("regime_strategy"), now,
                             src.get("index_strip")),
            "crowd": crowd(src.get("crowd"), errs.get("crowd"), now),
            "premium": premium(src.get("premium"), errs.get("premium"), now),
        },
        "tiles": tiles(src, errs, now),
        "tape": tape(src, errs, now),
        "trend": trend_squares(src.get("trend"), errs.get("trend")),
        "next": next_block(src.get("macro"), errs.get("macro"), now),
        "kill_switch": kill_block(src.get("kill"), errs.get("kill")),
        "source_errors": {k: v for k, v in errs.items() if v},
        "display_only": True,
    }
    add_r2(payload, src, now)
    payload["build_ms"] = int((time.perf_counter() - started) * 1000)
    return payload


def add_r2(payload: Dict[str, Any], src: Dict[str, Any], now: datetime) -> None:
    """Build 34 (R-IV.1638): the Home additions build 33 reads, and the seven screens, from the
    same source reads. A failure here never costs the Home read its other fields."""
    global _screens
    from stable_engine import phone_screens as ps
    try:
        from zoneinfo import ZoneInfo
        today = now.astimezone(ZoneInfo("America/New_York")).date()
        ps.hold_tide(src, today)
        regular = payload["session"] == "regular"
        payload["tape"]["breadth"] = ps.breadth_block(src)
        levels = ps.levels_rows(src, now)
        if not regular:
            payload["open_map"] = ps.open_map(levels)
            payload["world"] = ps.world_block(src)
        payload["alarm"] = ps.alarm_block(src, payload["tiles"], payload["tape"])
        idx = [t.get("as_of") for t in payload["tiles"][:3] if t.get("as_of")]
        payload["header"] = {"index_as_of": max(idx) if idx else None}
        payload["last_session"] = (src.get("index_strip") or {}).get("last_close_date")
        try:
            from stable_engine import market_calendar as mc
            payload["half_day"] = bool(mc.early_close_time(today))
        except Exception:                                           # noqa: BLE001
            pass
        payload["next"]["dates"] = ps.next_dates(payload["next"], now)[:2]
        screens = {
            "futures": ps.futures_screen(src, now),
            "flow": ps.flow_screen(payload["tape"], src.get("tide_rows"), src.get("tide_last"),
                                   regular=regular, today=today, market=src.get("market")),
            "sectors": ps.sectors_screen(src, payload["tape"]),
            "rates": ps.rates_screen(src, payload["tiles"], now),
            "vol": ps.vol_screen(src, payload["calls"], now),
            "levels": {"rows": levels},
            "next": ps.next_screen(src, payload["next"], now),
        }
        env = {"state": "ok", "version": VERSION, "built_at": now.isoformat(),
               "session": payload["session"], "display_only": True}
        _screens = {k: dict(env, **v) for k, v in screens.items()}
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_home] r2 additions failed: %s", type(exc).__name__)
        payload.setdefault("source_errors", {})["r2"] = type(exc).__name__


def screen(name: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """One swipe screen's held copy, or "warming". Never builds, never reads anything."""
    if name not in SCREENS:
        return {"state": "unknown", "version": VERSION, "reason": "no such screen"}
    if name not in _screens:
        return {"state": "warming", "version": VERSION,
                "reason": "the first build has not finished since the hub started"}
    out = dict(_screens[name])
    built = _ts(out.get("built_at"))
    out["age_s"] = None if built is None else round(((now or _now()) - built).total_seconds(), 1)
    return out


def current(now: Optional[datetime] = None) -> Dict[str, Any]:
    """The held copy, or "warming". Never builds, never reads anything."""
    if _snapshot is None:
        return {"state": "warming", "version": VERSION,
                "reason": "the first Home build has not finished since the hub started"}
    now = now or _now()
    out = dict(_snapshot)
    built = _ts(out.get("built_at"))
    out["age_s"] = None if built is None else round((now - built).total_seconds(), 1)
    return out


async def run_once() -> None:
    global _snapshot
    try:
        _snapshot = await build()
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_home] build failed: %s", type(exc).__name__)
    try:                                    # R-IV.1641(g): one row a day of the four calls
        from stable_engine import phone_calls_daily
        await phone_calls_daily.maybe_write(_now(), _snapshot)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_home] daily calls row failed: %s", type(exc).__name__)
    try:                                    # R-IV.1674: the four rare alarms, once a minute, off the loop's path
        from stable_engine import rare_moves
        if rare_moves.due(_now()):
            task = asyncio.ensure_future(rare_moves.tick(_snapshot, _now()))
            _bg.add(task)
            task.add_done_callback(_bg.discard)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_home] rare moves task failed: %s", type(exc).__name__)
    try:                                    # build 35: PUT MARKUP, once a day, off the loop's path
        from stable_engine import phone_calls_daily
        if phone_calls_daily.markup_window(_now()) and not phone_calls_daily._mk["running"]:
            _bg.add(asyncio.ensure_future(phone_calls_daily.maybe_write_markup(_now())))
            for t in [t for t in _bg if t.done()]:
                _bg.discard(t)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_home] put markup task failed: %s", type(exc).__name__)


async def loop() -> None:
    """Started once at app startup; rebuilds every CYCLE_S seconds, forever."""
    await asyncio.sleep(5)          # let the app's own startup reads go first
    while True:
        await run_once()
        await asyncio.sleep(CYCLE_S)


def reset_for_tests() -> None:
    global _snapshot
    _snapshot = None
    _screens.clear()
    _cache.clear()
    _failed.clear()
    _running.clear()
    from stable_engine import phone_screens, phone_calls_daily
    phone_screens.reset_for_tests()
    phone_calls_daily.reset_for_tests()
