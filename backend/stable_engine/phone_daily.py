"""R-IV.1646(d): what four phone screens were missing, from reads the hub already makes plus ONE
Yahoo daily download a day.

  10-YEAR (Home, RATES)  the LIVE yield (^TNX, the yield-curve box's own 15-minute bars) with its
            change since the prior close. FRED's daily series, which the tile used to show, is one
            or two sessions behind by nature; it is now only the fallback, and says so. Outside
            the yield index's hours a Treasury fund (IEF) carries the last yield forward: that
            figure is an estimate and is marked `approx`.
  SECTORS   each sector's 20-session return against SPY's (`vs_spy`), and WHO LEADS (`leads`),
            which is the regime card's own leadership_block on the same five ratios.
  RATES     the size of one ordinary day for the 30-year, the yen and the five FRED series.
  NEXT      the reports, from the hub's own data/econ_calendar_*.json files, with the vendor's
            calendar added when it has something.
  FLOW      last session's tide, from the readings the hub already stores.

Everything here is display only. The arithmetic is pure and tested without a network; the daily
closes are held in process memory, never stored.

YAHOO LOAD. One yf.download of SYMBOLS (21) a day, from 06:30 ET, so it stays clear of the nightly
run; at once when nothing is held (a restart); never while the funds' loop is backing off from a
rate limit; and again at most every three hours while the newest settled session is still missing
from Yahoo's daily bars (it was late on 11-19, 12-15 and 12-22).
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
UTC = timezone.utc

SECTORS = ("XLK", "XLF", "XLV", "XLY", "XLP", "XLE", "XLI", "XLB", "XLU", "XLRE", "XLC")
LEADER_LEGS = ("SPY", "RSP", "IWM", "SMH", "CPER", "GLD")       # XLY and XLP are sectors already
#: NOTE is the fund that carries the 10-year while its index sleeps (R-IV.1690; the note future until then).
TNX, TYX, NOTE, JPY = "^TNX", "^TYX", "IEF", "USDJPY=X"
SYMBOLS: List[str] = list(LEADER_LEGS) + list(SECTORS) + [TNX, TYX, NOTE, JPY]

LOOKBACK = 20              # sessions, the regime card's own leadership window
N_CHANGES = 60             # one ordinary day = the deviation of the last 60 daily changes
FLAT_PTS = 0.25            # inside this, neither ahead of nor behind SPY (the arrows' own rule)

MORNING = dtime(6, 30)
RETRY_AFTER = timedelta(minutes=30)
RETRY_LATE = timedelta(hours=3)

#: A live yield bar older than this is not "now": Yahoo is 15 minutes late, a bar is 15 minutes
#: long and the box holds it for 15 more.
YIELD_FRESH = timedelta(minutes=60)
YIELD_INDEX_SHUTS = dtime(15, 0)        # the CBOE yield indexes stop at 3 PM ET
NOTE_FRESH = timedelta(minutes=35)      # the fund: read every ten minutes at night, and it need not trade in each
#: Basis points of 10-year yield for a 1% move in the fund. Measured from the last 60 sessions; this
#: value (it holds notes of 7 to 10 years, which lose about 7% a point) when they cannot be read.
NOTE_BP_PER_PCT, NOTE_BP_RANGE = -14.0, (-20.0, -9.0)

OK, STALE, CLOSED, NO_READING = "ok", "stale", "closed", "no_reading"
Closes = Dict[str, List[Tuple[date, float]]]

_cache: Dict[str, Any] = {"day": None, "tried_at": None, "closes": {}, "fetched_at": None}
_yield_seen: Dict[str, Dict[str, Any]] = {}          # tenor -> the last bar its index had


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _ts(v) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _stdev(xs: Sequence[float], n: int = N_CHANGES) -> Optional[float]:
    xs = list(xs)[-n:]
    if len(xs) < n:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def in_usual_days(move: Optional[float], size: Optional[float]) -> Optional[float]:
    m, s = _f(move), _f(size)
    return None if m is None or s is None or s <= 0 else round(m / s, 2)


# ── the daily closes ────────────────────────────────────────────────────────

def _missing_newest(now: datetime) -> bool:
    """Does the held copy still lack the newest settled session (SPY's row is the witness)?"""
    from stable_engine.market_calendar import last_settled_session
    rows = _cache["closes"].get("SPY") or []
    try:
        return not rows or rows[-1][0] < last_settled_session(now)
    except Exception:                                               # noqa: BLE001
        return False


def refresh_due(now: datetime) -> bool:
    try:
        from stable_engine import ext_hours
        if ext_hours.backoff_active(now):
            return False
    except Exception:                                               # noqa: BLE001
        pass
    tried = _cache["tried_at"]
    if tried is not None and now - tried < RETRY_AFTER:
        return False
    if not _cache["closes"]:
        return True
    et = now.astimezone(ET)
    if _cache["day"] != et.date():
        return et.time() >= MORNING
    return tried is None or (now - tried >= RETRY_LATE and _missing_newest(now))


def fetch(now: Optional[datetime] = None, yf=None) -> bool:
    """ONE yf.download of SYMBOLS' daily closes. True when the held copy was replaced."""
    now = now or datetime.now(UTC)
    _cache["tried_at"] = now
    if yf is None:
        import yfinance as yf
    from stable_engine import ext_hours
    from stable_engine.usual_day import _series
    try:
        frame, limited = ext_hours._download(yf, SYMBOLS, period="6mo", interval="1d",
                                             auto_adjust=True, actions=False, group_by="ticker",
                                             progress=False, threads=True)
        if limited:
            ext_hours.note_rate_limit(now)
            return False
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[phone_daily] fetch failed: %s", type(exc).__name__)
        return False
    if frame is None or getattr(frame, "empty", True):
        return False
    closes = {s: _series(frame, s, "Close") for s in SYMBOLS}
    if not closes.get("SPY"):
        return False
    # A symbol that came back empty keeps what is already held rather than going dark.
    for s, rows in list(closes.items()):
        if not rows:
            closes[s] = _cache["closes"].get(s) or []
    _cache.update(day=now.astimezone(ET).date(), closes=closes, fetched_at=now)
    return True


def closes(now: Optional[datetime] = None) -> Closes:
    """Settled closes only: a row dated today, before today's close has settled, is Yahoo's live bar."""
    from stable_engine.market_calendar import last_settled_session
    now = now or datetime.now(UTC)
    try:
        edge = last_settled_session(now)
    except Exception:                                               # noqa: BLE001
        edge = now.astimezone(ET).date() - timedelta(days=1)
    return {s: [r for r in rows if r[0] <= edge] for s, rows in (_cache["closes"] or {}).items()}


# ── SECTORS ─────────────────────────────────────────────────────────────────

def vs_spy(cl: Closes, lookback: int = LOOKBACK) -> Dict[str, Dict[str, Any]]:
    """{sector: {pts, side}}: its return over the last 20 sessions minus SPY's over the SAME days,
    in percentage points. `side` is ahead, behind, or None inside a quarter of a point."""
    spy = dict(cl.get("SPY") or [])
    out: Dict[str, Dict[str, Any]] = {}
    for s in SECTORS:
        own = dict(cl.get(s) or [])
        days = sorted(set(own) & set(spy))
        if len(days) < lookback + 1:
            continue
        a, b = days[-1 - lookback], days[-1]
        if not own[a] or not spy[a]:
            continue
        pts = ((own[b] / own[a]) - (spy[b] / spy[a])) * 100.0
        out[s] = {"pts": round(pts, 2),
                  "side": "ahead" if pts >= FLAT_PTS else "behind" if pts <= -FLAT_PTS else None}
    return out


def leads(cl: Closes) -> List[Dict[str, Any]]:
    """WHO LEADS: the regime card's own five ratios through its own leadership_block, on days both
    legs closed, so the phone cannot disagree with the desktop about what is leading."""
    from models import regime_sections_b8 as rs
    from stable_engine.phone_screens import LEADS
    out = []
    for name, a, b, means in rs.LEADERSHIP:
        da, db = dict(cl.get(a) or []), dict(cl.get(b) or [])
        days = sorted(set(da) & set(db))
        row = rs.ratio_row(name, [da[d] for d in days], [db[d] for d in days], means)
        if name in LEADS and row.get("available") and _f(row.get("change_pct")) is not None:
            out.append({"key": LEADS[name], "value": _f(row["change_pct"])})
    return out


# ── one ordinary day ────────────────────────────────────────────────────────

def _changes(rows: Iterable[Tuple[date, Optional[float]]], kind: str) -> List[float]:
    vals = [v for _, v in rows if _f(v) is not None]
    if kind == "bp":
        return [(b - a) * 100.0 for a, b in zip(vals, vals[1:])]
    return [(b / a - 1.0) * 100.0 for a, b in zip(vals, vals[1:]) if a]


def sizes(cl: Closes) -> Dict[str, Optional[float]]:
    return {"30Y": _stdev(_changes(cl.get(TYX) or [], "bp")),
            "JPY": _stdev(_changes(cl.get(JPY) or [], "pct"))}


#: RATES tile -> its FRED series. All five are published in percentage points.
FRED_OF = {"two": "DGS2", "s2s10": "T10Y2Y", "credit": "BAMLH0A0HYM2", "real": "DFII10",
           "breakeven": "T10YIE"}


def fred_now() -> Dict[str, List[Tuple[date, Optional[float]]]]:
    """The five series through the hub's one FRED client, which caches each for 30 minutes BY ID,
    whatever length was asked for. So each is asked for exactly as its other reader asks: the
    yield-curve box takes the full history (its labels are z-scores over it), the regime card two
    years. Asking for a shorter DGS2 here would quietly shorten the box's own statistics."""
    from api import regime_sections as rsec
    from integrations import fred_series as fred
    return {sid: fred.fetch_series(sid) if tile in ("two", "s2s10") else rsec._fred(sid)
            for tile, sid in FRED_OF.items()}


def fred_moves(series: Dict[str, Sequence[Tuple[date, Optional[float]]]]) -> Dict[str, Dict[str, Any]]:
    """{tile: {change_bp, ud, as_of}}: the newest daily change of each FRED series, and that change
    in ordinary days. Missing days are skipped, not counted as zero."""
    out: Dict[str, Dict[str, Any]] = {}
    for tile, sid in FRED_OF.items():
        rows = [(d, _f(v)) for d, v in series.get(sid) or [] if _f(v) is not None]
        ch = _changes(rows, "bp")
        if not ch:
            continue
        out[tile] = {"change_bp": round(ch[-1], 1), "ud": in_usual_days(ch[-1], _stdev(ch)),
                     "as_of": rows[-1][0].isoformat()}
    return out


# ── the live yields ─────────────────────────────────────────────────────────

def fund_goes_ex(now: datetime) -> bool:
    """Is this the trading day on which the fund usually pays, the first of a month but January? From the
    evening before, its price is lower by the payout (about 0.3%) while Yahoo's close is not yet, and the
    10-year would read 4 bp too high. The night's own trading date decides."""
    from stable_engine import sessions
    from stable_engine.market_calendar import previous_trading_day
    try:
        day = sessions.trade_date_of(now)
        return day is not None and day.month != 1 and previous_trading_day(day).month != day.month
    except Exception:                                               # noqa: BLE001
        return False


def note_bp_per_pct(tnx: Sequence[Tuple[date, float]], note: Sequence[Tuple[date, float]]) -> float:
    """How many basis points the 10-year yield has moved for a 1% move in the fund, from
    the last 60 sessions both closed (least squares through zero); the fixed figure otherwise."""
    a, b = dict(tnx or []), dict(note or [])
    days = sorted(set(a) & set(b))[-(N_CHANGES + 1):]
    if len(days) < N_CHANGES + 1:
        return NOTE_BP_PER_PCT
    dy = [(a[q] - a[p]) * 100.0 for p, q in zip(days, days[1:])]
    dz = [(b[q] / b[p] - 1.0) * 100.0 for p, q in zip(days, days[1:])]
    den = sum(z * z for z in dz)
    if den <= 0:
        return NOTE_BP_PER_PCT
    beta = sum(y * z for y, z in zip(dy, dz)) / den
    return beta if NOTE_BP_RANGE[0] <= beta <= NOTE_BP_RANGE[1] else NOTE_BP_PER_PCT


def _close_before(rows: Sequence[Tuple[date, float]], day: date) -> Optional[float]:
    return next((v for d, v in reversed(rows or []) if d < day), None)


def _close_on(rows: Sequence[Tuple[date, float]], day: date) -> Optional[float]:
    return next((v for d, v in reversed(rows or []) if d == day), None)


def live_yield(block: Optional[dict], daily: Sequence[Tuple[date, float]], now: datetime, *,
               regular: bool, note: Optional[dict] = None,
               bp_per_pct: float = NOTE_BP_PER_PCT) -> Optional[Dict[str, Any]]:
    """{state, pct, change_bp, as_of, approx} for one Treasury yield index, or None with no bar.

    A bar from the last hour is the live yield; its change is since the prior day's close. With no
    such bar, and only when `note` (the fund's row) is given and fresh, the yield at the
    close the fund is measured from is carried forward by the fund's move: `approx`, and the
    change is since that close. Otherwise the last bar is a close: `closed`, or `stale` when the
    index should be trading (a regular session before 3 PM ET)."""
    last, at = _f((block or {}).get("last_pct")), _ts((block or {}).get("as_of"))
    if last is None or at is None:
        return None
    day = at.astimezone(ET).date()
    prior = _close_before(daily, day)
    out = {"state": OK, "pct": round(last, 3), "approx": False, "as_of": at.isoformat(),
           "change_bp": None if prior is None else round((last - prior) * 100.0, 1)}
    if now - at <= YIELD_FRESH:
        return out
    pct, bar = _f((note or {}).get("pct")), _ts((note or {}).get("bar_ts"))
    base = (note or {}).get("base_session")
    if pct is not None and bar is not None and base and now - bar <= NOTE_FRESH:
        try:
            base_day = date.fromisoformat(str(base)[:10])
        except ValueError:
            base_day = None
        level = None if base_day is None else last if base_day == day else _close_on(daily, base_day)
        if level is not None:
            dy = pct * bp_per_pct
            return {"state": OK, "pct": round(level + dy / 100.0, 3), "approx": True,
                    "as_of": bar.isoformat(), "change_bp": round(dy, 1)}
    trading = regular and now.astimezone(ET).time() < YIELD_INDEX_SHUTS
    return dict(out, state=STALE if trading else CLOSED)


def yield_block(tenor: str, block: Dict[str, Any], daily: Sequence[Tuple[date, float]]) -> Dict[str, Any]:
    """R-IV.1680: Yahoo's one-day range turns to the new day at about 8:00 ET and is empty until its first
    bar, about 8:35 (measured 2026-12-28; on 12-24 the bars began only at 10:30), and a read can fail.
    Then the last bar that was seen stands in, or the newest daily close when that is of a later day
    (after a restart), each with its own time; live_yield judges the age. Without this the 10-year
    fell back to FRED every morning, one or two sessions behind."""
    if block.get("verified") is not False and _f(block.get("last_pct")) is not None and _ts(block.get("as_of")):
        _yield_seen[tenor] = {"last_pct": block["last_pct"], "as_of": block["as_of"]}
        return block
    seen = _yield_seen.get(tenor) or {}
    if daily and (not seen or _ts(seen["as_of"]).astimezone(ET).date() < daily[-1][0]):
        return {"last_pct": daily[-1][1], "as_of": datetime.combine(daily[-1][0], YIELD_INDEX_SHUTS, tzinfo=ET)}
    return seen


def live_yields(yields: Optional[dict], cl: Closes, now: datetime, *, regular: bool,
                note: Optional[dict] = None) -> Dict[str, Any]:
    """{"5Y", "10Y", "30Y"} from the yield-curve box's intraday bars. Only the 10-year has a fund
    to carry it through the night, and not on the day that fund pays."""
    ten = ((((yields or {}).get("intraday") or {}).get("tenors")) or {})
    if note and fund_goes_ex(now):
        note = None
    out: Dict[str, Any] = {}
    for tenor, sym in (("10Y", TNX), ("30Y", TYX), ("5Y", None)):
        rows = cl.get(sym) or [] if sym else []
        got = live_yield(yield_block(tenor, ten.get(tenor) or {}, rows), rows, now, regular=regular,
                         note=note if tenor == "10Y" else None,
                         bp_per_pct=note_bp_per_pct(cl.get(TNX) or [], cl.get(NOTE) or [])
                         if tenor == "10Y" else NOTE_BP_PER_PCT)
        if got:
            out[tenor] = got
    return out


# ── NEXT: the reports ───────────────────────────────────────────────────────

#: The only report names the phone writes. "FOMC 2pm" is the event strip's own label; the phone
#: turns its hour into Mountain time.
REPORTS = ("Jobs report", "CPI", "PPI", "PCE", "GDP", "Retail sales", "ISM", "Fed minutes", "FOMC 2pm")
_WORDS = {"JOBS": "Jobs report", "RETAIL": "Retail sales"}
_NOT_REPORTS = ("speak", "member", "day 1", "quarter end", "opex", "expiration", "strategy meeting")


def report_label(name: Any) -> Optional[str]:
    """The phone's word for a calendar event, or None for one it does not list."""
    from models import event_strip_b4 as es
    low = str(name or "").strip().lower()
    if not low or any(w in low for w in _NOT_REPORTS):
        return None
    if "minutes" in low and ("fed" in low or "fomc" in low):
        return "Fed minutes"
    if low.startswith("nfp") or "employment situation" in low:
        return "Jobs report"
    word = es.classify_macro(name)[0]
    word = _WORDS.get(word, word)
    return word if word in REPORTS else None


def merge_events(own: Iterable[dict], vendor: Iterable[dict]) -> List[Dict[str, Any]]:
    """[{date, name, label}] by date, each report once a day. `own` is the hub's calendar files."""
    seen, out = set(), []
    for ev in list(own or []) + list(vendor or []):
        d = ev.get("date")
        if isinstance(d, str):
            try:
                d = date.fromisoformat(d[:10])
            except ValueError:
                continue
        label = report_label(ev.get("event") or ev.get("name"))
        if not isinstance(d, date) or label is None or (d, label) in seen:
            continue
        seen.add((d, label))
        out.append({"date": d, "name": str(ev.get("event") or ev.get("name")), "label": label})
    return sorted(out, key=lambda r: r["date"])


def own_calendar() -> List[dict]:
    """Every row of data/econ_calendar_*.json, through the catalyst calendar's own reader."""
    from api.catalyst_calendar import _load_static_calendar
    return _load_static_calendar()


# ── FLOW: the stored tide ───────────────────────────────────────────────────

TIDE_SQL = """SELECT session_date, tick_at, net_call_premium::float8 AS c, net_put_premium::float8 AS p
              FROM market_tide_history
              WHERE session_date = (SELECT MAX(session_date) FROM market_tide_history)
              ORDER BY tick_at"""


def stored_tide(rows: Iterable[Any]) -> Optional[Dict[str, Any]]:
    """The newest stored session's tide: {day, calls, puts, net_call, net_put, as_of}."""
    rows = [r for r in rows or [] if _f(r["c"]) is not None and _f(r["p"]) is not None]
    if not rows:
        return None
    last = rows[-1]
    day = last["session_date"]
    return {"day": day.isoformat() if hasattr(day, "isoformat") else str(day)[:10],
            "calls": [round(r["c"]) for r in rows], "puts": [round(r["p"]) for r in rows],
            "net_call": _f(last["c"]), "net_put": _f(last["p"]), "as_of": _ts(last["tick_at"]).isoformat()}


def reset_for_tests() -> None:
    _cache.update(day=None, tried_at=None, closes={}, fetched_at=None)
    _yield_seen.clear()
