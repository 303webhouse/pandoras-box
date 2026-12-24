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
import logging
import time
from datetime import date, datetime, timezone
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
}

#: /api/fear-price makes an UNCACHED Yahoo download (about 14 symbols of daily history) and may
#: read the SPY chain on every call, so the Home loop -- which runs whether or not anyone is
#: looking -- reads it every 15 minutes in the regular session and hourly outside it, never on
#: the 60-second cadence of the other settled reads.
PREMIUM_TTL_REGULAR_S, PREMIUM_TTL_OTHER_S = 900, 3600


def ttl_for(name: str) -> float:
    if name == "premium":
        ix = (_cache.get("index_strip") or (0, None, None))[1]
        return PREMIUM_TTL_REGULAR_S if _session_state(ix) == "regular" else PREMIUM_TTL_OTHER_S
    return TTL.get(name, 0)


_failed: Dict[str, Tuple[float, str]] = {}
_snapshot: Optional[Dict[str, Any]] = None
_cache: Dict[str, Tuple[float, Any, Optional[str]]] = {}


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
              if isinstance(s, dict)][-30:]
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
    out = {"state": OK, "name": name, "symbol": row.get("symbol"), "last": last,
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
    if ln:
        out["etf_overnight"] = {k: ln.get(k) for k in ("symbol", "state", "last", "pct", "base",
                                                       "session", "reason") if k in ln}
    elif isinstance(ol, dict) and (ol.get("next_session") or {}).get("words"):
        out["etf_overnight"] = {"symbol": etf, "state": CLOSED,
                                "reason": ol["next_session"]["words"]}
    return out


def vix_tile(fp, err, now) -> Dict[str, Any]:
    """The fear-price card's own ^VIX: its curve's 1M tenor (yfinance ^VIX daily)."""
    cv = (fp or {}).get("curve") or {}
    tenors, values = cv.get("tenors") or [], cv.get("values") or []
    v = _f(values[tenors.index("1M")]) if "1M" in tenors and tenors.index("1M") < len(values) else None
    if v is None:
        return no_reading(err or "the fear-price curve has no 1M (^VIX) reading", name="VIX")
    return {"state": OK, "name": "VIX", "symbol": "^VIX", "last": v, "pct": None,
            "pct_reason": "the fear-price card carries the level only", "from": "the daily ^VIX read",
            "spark": [], "settled": (fp or {}).get("settled_close"), "as_of": (fp or {}).get("as_of"),
            "minutes_late": None}


def ten_year_tile(yc, err, now) -> Dict[str, Any]:
    t10 = next((t for t in (yc or {}).get("tenors") or [] if (t or {}).get("tenor") == "10Y"), None)
    if not t10 or _f(t10.get("level_pct")) is None:
        return no_reading(err or "the yield curve has no 10Y reading", name="10-year yield")
    bars = ((((yc or {}).get("intraday") or {}).get("tenors") or {}).get("10Y") or {}).get("bars") or []
    return {"state": OK, "name": "10-year yield", "symbol": t10.get("series") or "DGS10",
            "last": _f(t10["level_pct"]), "unit": "%", "change_bp": _f(t10.get("change_bp")),
            "pct": None, "from": "the prior FRED observation (%s)" % t10.get("as_of"),
            "spark": spark(bars, key="pct"), "as_of": t10.get("as_of"),
            "minutes_late": None}


def dxy_tile(fx, err, now) -> Dict[str, Any]:
    row = next((r for r in (fx or {}).get("fx") or [] if (r or {}).get("symbol") == "DXY"), None)
    if not row or _f(row.get("level")) is None:
        return no_reading(err or "the fx read has no DXY", name="Dollar index")
    st = CLOSED if _session_state(fx) != "regular" else OK
    return {"state": st, "name": "Dollar index", "symbol": "DXY", "last": _f(row["level"]),
            "pct": _f(row.get("day_change_pct")), "from": "the prior day's close",
            "spark": spark(row.get("series") or []), "as_of": row.get("as_of"),
            "minutes_late": _age_min(row.get("as_of"), now)}


def tiles(src: Dict[str, Any], errs: Dict[str, Optional[str]], now: datetime) -> List[Dict[str, Any]]:
    ix, fut, ol = src.get("index_strip"), src.get("futures"), src.get("overnight")
    return [
        index_tile("S&P", "SPY", "ES=F", ix, fut, ol, now),
        index_tile("Nasdaq", "QQQ", "NQ=F", ix, fut, ol, now),
        index_tile("Russell", "IWM", "RTY=F", ix, fut, ol, now),
        vix_tile(src.get("premium"), errs.get("premium"), now),
        ten_year_tile(src.get("yields"), errs.get("yields"), now),
        dxy_tile(src.get("fx"), errs.get("fx"), now),
        _tile_from_future("Crude", _fut_row(fut, "CL=F"), fut, now),
        _tile_from_future("Gold", _fut_row(fut, "GC=F"), fut, now,
                          reason_missing="gold is not in the futures read"),
        _tile_from_future("Bitcoin", _fut_row(fut, "BTC-USD"), fut, now,
                          reason_missing="bitcoin is not in the futures read"),
    ]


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
        label, _kind = es.classify_macro(ev.get("name", ""))
        if label:
            events.append((d, label))
    events.sort()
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

def _sources() -> Dict[str, Callable[[], Awaitable[Any]]]:
    from api import stable, board_state, fear_price, crowd as crowd_api, yield_curve, bias
    from api import event_strip

    async def _trend():
        from database.postgres_client import get_postgres_client
        from stable_engine.bars_polygon import load_series
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            return await load_series(conn, TREND_TICKERS, limit=260)

    async def _macro():
        rows, err = await event_strip._macro()
        if err:
            raise RuntimeError(err)
        return rows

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
        "premium": fear_price.get_fear_price,
        "crowd": crowd_api.get_crowd,
        "yields": yield_curve.get_yield_curve,
        "bias": bias.get_composite_bias,
        "macro": _macro,
        "trend": _trend,
    }


async def _read(name: str, fn: Callable[[], Awaitable[Any]], mono: float) -> Tuple[Any, Optional[str]]:
    hit = _cache.get(name)
    ttl = ttl_for(name)
    if hit and mono - hit[0] < ttl and hit[2] is None:
        return hit[1], hit[2]
    # A source with a TTL that just failed is not asked again until its TTL has passed: a failing
    # vendor-backed read (fear-price's Yahoo download) must not be retried every 15 seconds.
    failed = _failed.get(name)
    if ttl and failed and mono - failed[0] < ttl:
        return (hit[1] if hit else None), failed[1]
    try:
        data = await asyncio.wait_for(fn(), timeout=SOURCE_TIMEOUT_S)
        if hasattr(data, "body") and not isinstance(data, dict):   # a JSONResponse
            import json
            data = json.loads(data.body)
        err = None
    except asyncio.TimeoutError:
        data, err = (hit[1] if hit else None), "%s did not answer within %gs" % (name, SOURCE_TIMEOUT_S)
    except Exception as exc:                                        # noqa: BLE001
        data, err = (hit[1] if hit else None), "%s: %s" % (name, type(exc).__name__)
    if err is None:
        _cache[name] = (mono, data, None)
        _failed.pop(name, None)
    else:
        _failed[name] = (mono, err)
    return data, err


async def build(now: Optional[datetime] = None, sources=None) -> Dict[str, Any]:
    started = time.perf_counter()
    now = now or _now()
    srcs = sources or _sources()
    mono = time.monotonic()
    names = list(srcs)
    got = await asyncio.gather(*(_read(n, srcs[n], mono) for n in names))
    src = {n: g[0] for n, g in zip(names, got)}
    errs = {n: g[1] for n, g in zip(names, got)}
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
        "build_ms": int((time.perf_counter() - started) * 1000),
        "display_only": True,
    }
    return payload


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


async def loop() -> None:
    """Started once at app startup; rebuilds every CYCLE_S seconds, forever."""
    await asyncio.sleep(5)          # let the app's own startup reads go first
    while True:
        await run_once()
        await asyncio.sleep(CYCLE_S)


def reset_for_tests() -> None:
    global _snapshot
    _snapshot = None
    _cache.clear()
    _failed.clear()
