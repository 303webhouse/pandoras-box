"""Four rare alarms (R-IV.1674): the 10-year yield, dollar-yen, oil and credit, each on about one day
in a hundred. Together about ten pushes in an ordinary year.

THE RULE. The alarm asks whether today has gone further from the last close than a day goes on 99 days
out of 100. For the yield, the yen and oil that is measured the way it is asked: for each of the last
252 sessions, the furthest the price went from the close before it AT ANY MOMENT of the day (the daily
bar's high and low), and the 99th percentile of those. Closing moves would set the bar too low: a day
touches a level about twice as often as it closes beyond it. Credit (HYG minus IEI, dividends added
back) has no high or low of its own, so it takes the 99th percentile of its closing moves, raised by
15%. A floor under each keeps a very quiet year from crying wolf, and a ceiling keeps a year with a
shock from making it deaf: three days of 19 to 31% in the spring of 2026 had put oil's limit at 17%.

TWO READINGS, NOT ONE. It fires when two readings, at least four minutes apart, are both past the
limit on the same side. One bad print never reaches the phone. A reading counts only while its own
time is at most half an hour old (an hour for the yield) and its row says "ok"; late and closed say nothing.

ONCE. One push a series a day, and after one the series is silent for five sessions unless the move is
larger than the one last sent. The row in rare_moves is written BEFORE the push, so a restart cannot
send it twice. A series' day turns where its moves start again from zero: at the stock market's close
(16:00 ET, 13:00 on a half day), which is what the phone measures the yield, oil and credit from, and
for the yen at midnight in London, where Yahoo ends its currency day.

THE WORDS. The name, the move, and where the S&P is: "10-YEAR +16 bp", "S&P -0.2%". No advice, no
level, nothing of the book. An estimate (the yield at night, carried by a Treasury fund) says so.

IT READS what the phone's Home already holds, and asks Yahoo for two things of its own: once a day a
year of daily bars of five symbols, and every ten minutes, while currencies trade, dollar-yen's newest
5-minute price (about 140 small requests a day). The hub's own currency row comes with the index strip,
which stops with the stock market, and the yen's big days start in the night. Never while the funds'
loop is backing off from a rate limit, and a limit met here starts that same back-off.

Display only: no table of a test, no signal, no kill switch.
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
UTC = timezone.utc

TNX, YEN, OIL, HYG, IEI = "^TNX", "USDJPY=X", "USO", "HYG", "IEI"      # oil by its fund (R-IV.1690)
DOLLAR = "DX-Y.NYB"        # R-IV.1680: rides the yen's read, for the phone's tile outside the session
SYMBOLS = (TNX, YEN, OIL, HYG, IEI)
#: name -> (unit, the smallest limit it may have, the largest)
SERIES: Dict[str, Tuple[str, float, float]] = {
    "10-YEAR": ("bp", 10.0, 16.0), "DOLLAR-YEN": ("%", 1.2, 2.0), "OIL": ("%", 3.0, 7.0), "CREDIT": ("%", 0.6, 1.2)}

WINDOW, MIN_DAYS, PCTL = 252, 200, 99.0
YEAR_DAYS = 385                             # calendar days that hold 252 sessions and the one before them
CLOSES_ONLY = 1.15                          # credit: closing moves raised to stand for the day's furthest
FRESH = timedelta(minutes=30)
#: The yield's own bars are 15 minutes long and 15 late, and its box holds one for 15 more.
FRESH_OF = {"10-YEAR": timedelta(minutes=60)}
APART, TOGETHER = timedelta(minutes=4), timedelta(minutes=45)
QUIET_SESSIONS = 5
#: A price seen after this hour in London stands for that day's close (on a Friday currencies shut at 22:00).
LONDON_LATE = dtime(20, 30)
MORNING, RETRY_AFTER, EVERY = dtime(6, 45), timedelta(minutes=30), timedelta(seconds=55)
YEN_EVERY = timedelta(minutes=10)

DDL = """CREATE TABLE IF NOT EXISTS rare_moves (
    id           BIGSERIAL PRIMARY KEY,
    name         TEXT NOT NULL,
    day          DATE NOT NULL,              -- the day the move belongs to (day_of)
    move         DOUBLE PRECISION NOT NULL,
    unit         TEXT NOT NULL,              -- bp | %
    past         DOUBLE PRECISION NOT NULL,  -- the limit it went past
    text         TEXT NOT NULL,              -- exactly what was pushed
    read_at      TIMESTAMPTZ NOT NULL,       -- the reading's own time
    fired_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    push_sent    BOOLEAN,
    push_reason  TEXT,
    UNIQUE (name, day)
)"""
RECENT = "SELECT name, day, move FROM rare_moves WHERE day >= $1"
WRITE = """INSERT INTO rare_moves (name, day, move, unit, past, text, read_at) VALUES ($1, $2, $3, $4, $5, $6, $7)
           ON CONFLICT (name, day) DO NOTHING RETURNING id"""
NOTE = "UPDATE rare_moves SET push_sent = $2, push_reason = $3 WHERE id = $1"

_year: Dict[str, Any] = {"day": None, "tried_at": None, "limits": {}, "yen": []}
_yen: Dict[str, Any] = {"tried_at": None, "now": None, "dollar": None}      # {"last", "bar_ts"} of the newest price
_run: Dict[str, Any] = {"at": None, "busy": False, "first": {}, "yen": {}}


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


# ── the limit (pure) ────────────────────────────────────────────────────────────────────────

def percentile(xs: Sequence[float], p: float = PCTL) -> float:
    s = sorted(xs)
    k = (len(s) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def furthest(bars: Sequence[Tuple[date, float, float, float]], unit: str) -> List[float]:
    """For each day after the first, how far it went from the close before it at its furthest.
    `bars` is (day, high, low, close), oldest first."""
    out = []
    for a, b in zip(bars, bars[1:]):
        base = a[3]
        far = max(abs(b[1] - base), abs(b[2] - base))
        out.append(far * 100.0 if unit == "bp" else far / base * 100.0)
    return out


def limit(sizes: Sequence[float], floor: float, ceiling: float) -> Optional[float]:
    """The 99th percentile of the last 252, kept between the floor and the ceiling; None with fewer than 200."""
    xs = [abs(x) for x in sizes][-WINDOW:]
    return None if len(xs) < MIN_DAYS else round(min(ceiling, max(floor, percentile(xs))), 2)


# ── the year of daily bars (one request a day) ──────────────────────────────────────────────

def _rows(frame, sym: str, cols: Sequence[str]) -> List[tuple]:
    try:
        sub = frame[sym] if getattr(frame.columns, "nlevels", 1) > 1 else frame
        sub = sub[list(cols)].dropna()
    except Exception:                                               # noqa: BLE001
        return []
    out = []
    for idx, row in zip(sub.index, sub.itertuples(index=False)):
        vals = [float(v) for v in row]
        if all(v > 0 for v in vals[:3]):
            out.append((idx.date() if hasattr(idx, "date") else idx, *vals))
    return sorted(out)


def limits_from(frame, today: date) -> Dict[str, float]:
    """{name: limit} from the daily frame. Today's own unfinished bar never sets the bar for today."""
    out: Dict[str, float] = {}
    for name, sym in (("10-YEAR", TNX), ("DOLLAR-YEN", YEN), ("OIL", OIL)):
        bars = [r for r in _rows(frame, sym, ("High", "Low", "Close")) if r[0] < today]
        got = limit(furthest(bars, SERIES[name][0]), *SERIES[name][1:])
        if got is not None:
            out[name] = got
    from stable_engine.usual_day import _series, total_return_changes
    legs = []
    for sym in (HYG, IEI):
        close = {d: v for d, v in _series(frame, sym, "Close") if d < today}
        legs.append((close, dict(_series(frame, sym, "Dividends"))))
    days = sorted(set(legs[0][0]) & set(legs[1][0]))
    ch = [total_return_changes([c[d] for d in days], [dv.get(d, 0.0) for d in days]) for c, dv in legs]
    got = limit([(a - b) * CLOSES_ONLY for a, b in zip(*ch)], *SERIES["CREDIT"][1:])
    if got is not None:
        out["CREDIT"] = got
    return out


def _held_back(now: datetime) -> bool:
    try:
        from stable_engine import ext_hours
        return ext_hours.backoff_active(now)
    except Exception:                                               # noqa: BLE001
        return False


def year_due(now: datetime) -> bool:
    tried = _year["tried_at"]
    if _held_back(now) or (tried is not None and now - tried < RETRY_AFTER):
        return False
    et = now.astimezone(ET)
    if not _year["limits"]:
        return True
    return _year["day"] != et.date() and et.weekday() < 5 and et.time() >= MORNING


def fetch_year(now: Optional[datetime] = None, yf=None) -> bool:
    now = now or datetime.now(UTC)
    _year["tried_at"] = now
    from stable_engine import ext_hours
    if yf is None:
        import yfinance as yf
    since = (now.astimezone(ET).date() - timedelta(days=YEAR_DAYS)).isoformat()
    frame, limited = ext_hours._download(yf, list(SYMBOLS), start=since, interval="1d", auto_adjust=False,
                                         actions=True, group_by="ticker", progress=False, threads=True)
    if limited:
        ext_hours.note_rate_limit(now)
        return False
    if frame is None or getattr(frame, "empty", True):
        return False
    today = now.astimezone(ET).date()
    got = limits_from(frame, today)
    if not got:
        return False
    # A series that did not come keeps the limit it had.
    _year.update(day=today, limits=dict(_year["limits"], **got))
    # Finished days only: the bar of the day that is running holds its price of this moment, not a close.
    london = now.astimezone(LONDON).date()
    yen = [(d, c) for d, _h, _l, c in _rows(frame, YEN, ("High", "Low", "Close")) if d < london]
    if yen:
        _year["yen"] = yen
    return True


# ── the yen, day and night ──────────────────────────────────────────────────────────────────

def currencies_open(now: datetime) -> bool:
    """Sunday 17:00 ET to Friday 17:00 ET."""
    et = now.astimezone(ET)
    wd, t = et.weekday(), et.time()
    return not (wd == 5 or (wd == 4 and t >= dtime(17)) or (wd == 6 and t < dtime(17)))


def yen_due(now: datetime) -> bool:
    tried = _yen["tried_at"]
    return currencies_open(now) and (tried is None or now - tried >= YEN_EVERY) and not _held_back(now)


def last_price(frame, sym: str) -> Optional[Dict[str, Any]]:
    """{"last", "bar_ts"} of the newest bar of a 5-minute frame."""
    try:
        sub = frame[sym] if getattr(frame.columns, "nlevels", 1) > 1 else frame
        s = sub["Close"].dropna()
        idx, v = s.index[-1], float(s.iloc[-1])
    except Exception:                                               # noqa: BLE001 -- no such column, no bar
        return None
    ts = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else idx
    return {"last": v, "bar_ts": (ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts).astimezone(UTC)}


def fetch_yen(now: Optional[datetime] = None, yf=None) -> bool:
    now = now or datetime.now(UTC)
    _yen["tried_at"] = now
    from stable_engine import ext_hours
    if yf is None:
        import yfinance as yf
    # Five days, though only the newest bar is used: a one-day range is empty while a symbol's day turns
    # (^TNX on 2026-12-28 from about 8:00 ET), and an empty answer counts as a refusal and holds the
    # funds' reads back (ext_hours._download).
    frame, limited = ext_hours._download(yf, [YEN, DOLLAR], period="5d", interval="5m", prepost=True, auto_adjust=False,
                                         actions=False, group_by="ticker", progress=False, threads=True)
    if limited:
        ext_hours.note_rate_limit(now)
        return False
    if frame is None or getattr(frame, "empty", True):
        return False
    dollar = last_price(frame, DOLLAR)
    if dollar is not None and not (_yen["dollar"] is not None and dollar["bar_ts"] < _yen["dollar"]["bar_ts"]):
        _yen["dollar"] = dollar
    got = last_price(frame, YEN)
    if got is None or (_yen["now"] is not None and got["bar_ts"] < _yen["now"]["bar_ts"]):
        return False
    _yen["now"] = got
    return True


def currencies() -> Dict[str, Optional[Dict[str, Any]]]:
    """The newest dollar index and dollar-yen as last read, day and night, for the phone (R-IV.1680). The yen
    carries the change that its alarm uses."""
    yen = _yen["now"]
    return {"DXY": _yen["dollar"],
            "USDJPY": None if yen is None else dict(yen, pct=yen_move(yen, _year["yen"], _run["yen"]))}


# ── the readings ────────────────────────────────────────────────────────────────────────────

def _at(v) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _weekday(d: date, step: int) -> date:
    while d.weekday() >= 5:
        d += timedelta(days=step)
    return d


def note_yen(yen: Optional[Dict[str, Any]]) -> None:
    """Keeps the last price seen on each London day. The daily bars are read in the American morning, so in
    the evening they do not hold the close of the day that has just ended; this does."""
    last, at = _f((yen or {}).get("last")), _at((yen or {}).get("bar_ts"))
    if last is None or at is None:
        return
    seen, day = _run["yen"], at.astimezone(LONDON).date()
    if day not in seen or at >= seen[day][1]:
        seen[day] = (last, at)
    for d in sorted(seen)[:-5]:
        seen.pop(d)


def yen_base(day: date, closes: Sequence[Tuple[date, float]], seen: Dict[date, tuple]) -> Optional[float]:
    """The close of the last currency day before `day`, or None: never an older one in its place, which would
    count two days as one. Only Christmas and New Year's Day, which may have no bar, are stepped over."""
    by = dict(closes)
    for _ in range(2):
        day = _weekday(day - timedelta(days=1), -1)
        if day in by:
            return by[day]
        px, at = seen.get(day) or (None, None)
        if px is not None and at.astimezone(LONDON).time() >= LONDON_LATE:
            return px
        if (day.month, day.day) not in ((12, 25), (1, 1)):
            return None
    return None


def yen_move(yen: Optional[Dict[str, Any]], closes: Sequence[Tuple[date, float]],
             seen: Optional[Dict[date, tuple]] = None) -> Optional[float]:
    """Percent since the last close of the currency day, which is London's."""
    last, at = _f((yen or {}).get("last")), _at((yen or {}).get("bar_ts"))
    if last is None or at is None:
        return None
    base = yen_base(at.astimezone(LONDON).date(), closes, seen or {})
    return None if not base else round((last / base - 1.0) * 100.0, 3)


def readings(home: Optional[Dict[str, Any]], yen: Optional[Dict[str, Any]], now: datetime) -> Dict[str, Dict[str, Any]]:
    """{name: {move, at, approx}} of what can be believed at this moment."""
    by = {t.get("key"): t for t in (home or {}).get("tiles") or [] if isinstance(t, dict)}
    out: Dict[str, Dict[str, Any]] = {}
    for name, key, field in (("10-YEAR", "tnx", "change_bp"), ("OIL", "oil", "pct"), ("CREDIT", "credit", "pct")):
        t = by.get(key) or {}
        if t.get("state") == "ok":
            out[name] = {"move": _f(t.get(field)), "at": _at(t.get("as_of")), "approx": bool(t.get("approx"))}
    if yen:
        out["DOLLAR-YEN"] = {"move": yen_move(yen, _year["yen"], _run["yen"]), "at": _at(yen.get("bar_ts")), "approx": False}
    return {k: v for k, v in out.items()
            if v["move"] is not None and v["at"] is not None and now - v["at"] <= FRESH_OF.get(k, FRESH)}


def day_of(name: str, at: datetime) -> date:
    """The day a reading's move belongs to: the first weekday after the close it is measured from."""
    if name == "DOLLAR-YEN":
        return _weekday(at.astimezone(LONDON).date(), 1)
    from stable_engine import ext_hours
    return _weekday(ext_hours.base_session(at) + timedelta(days=1), 1)


def confirmed(name: str, r: Dict[str, Any], past: float) -> bool:
    """Is this the second reading past the limit on the same side? Remembers the first."""
    first = _run["first"].get(name)
    if abs(r["move"]) < past:
        _run["first"].pop(name, None)
        return False
    side = r["move"] > 0
    if first is None or first["side"] != side or r["at"] - first["at"] > TOGETHER:
        _run["first"][name] = {"side": side, "at": r["at"]}
        return False
    return r["at"] - first["at"] >= APART


def silent(name: str, move: float, day: date, sent: Sequence[Dict[str, Any]]) -> bool:
    """Sent today already, or within the last five sessions and not larger than then."""
    mine = [r for r in sent if r["name"] == name]
    if any(r["day"] == day for r in mine):
        return True
    since = day
    for _ in range(QUIET_SESSIONS):
        since = _weekday(since - timedelta(days=1), -1)
    return any(r["day"] >= since and abs(move) <= abs(r["move"]) for r in mine)


# ── the words ───────────────────────────────────────────────────────────────────────────────

def signed(v: float, unit: str) -> str:
    n = "%.0f bp" % abs(v) if unit == "bp" else "%.1f%%" % abs(v)
    return ("+" if v >= 0 else "\u2212") + n


def words(name: str, r: Dict[str, Any], home: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """("+16 bp", "S&P -0.2%")."""
    spx = next((t for t in (home or {}).get("tiles") or [] if (t or {}).get("key") == "spx"), {}) or {}
    pct = _f(spx.get("pct"))
    side = "S&P " + signed(pct, "%") if pct is not None and spx.get("state") == "ok" else "S&P closed"
    return ("\u2248" if r["approx"] else "") + signed(r["move"], SERIES[name][0]), side


async def _push(name: str, move: str, side: str) -> Dict[str, Any]:
    from integrations import ntfy_push
    # The title goes out as a header, which takes plain letters only: the signs stand in the text.
    return await ntfy_push.send(name, move, side, title="Pandora: %s" % name)


# ── the tick ────────────────────────────────────────────────────────────────────────────────

async def check(home, yen, now: datetime, conn_of, push=_push) -> List[str]:
    """One look at the four. Touches the database only when one of them is past its limit twice."""
    out = []
    for name, r in readings(home, yen, now).items():
        past = _year["limits"].get(name)
        if past is None or not confirmed(name, r, past):
            continue
        day = day_of(name, r["at"])
        async with conn_of() as conn:
            sent = [dict(x) for x in await conn.fetch(RECENT, day - timedelta(days=12))]
            if silent(name, r["move"], day, sent):
                continue
            move, side = words(name, r, home)
            row = await conn.fetchval(WRITE, name, day, r["move"], SERIES[name][0], past, "%s %s, %s" % (name, move, side), r["at"])
        if row is None:
            continue
        try:
            res = await push(name, move, side)
        except Exception as exc:                                    # noqa: BLE001 -- the row stands
            res = {"sent": False, "reason": type(exc).__name__}
        async with conn_of() as conn:
            await conn.execute(NOTE, row, bool(res.get("sent")), res.get("reason") or None)
        logger.info("[rare_moves] %s past %s, push sent=%s", name, past, res.get("sent"))
        out.append(name)
    return out


def due(now: datetime) -> bool:
    return not _run["busy"] and (_run["at"] is None or now - _run["at"] >= EVERY)


async def tick(home: Optional[Dict[str, Any]], now: datetime) -> List[str]:
    """Once a minute from the phone's own loop, in a task of its own. Never raises."""
    if not due(now):
        return []
    _run.update(busy=True, at=now)
    try:
        if year_due(now):
            await asyncio.to_thread(fetch_year, now)
        if yen_due(now):
            await asyncio.to_thread(fetch_yen, now)
        note_yen(_yen["now"])
        if not _year["limits"] or not home:
            return []
        from contextlib import asynccontextmanager

        from database.postgres_client import get_postgres_client

        @asynccontextmanager
        async def conn_of():
            pool = await get_postgres_client()
            async with pool.acquire() as conn:
                yield conn
        return await check(home, _yen["now"], now, conn_of)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[rare_moves] tick failed: %s", type(exc).__name__)
        return []
    finally:
        _run["busy"] = False


def reset_for_tests() -> None:
    _year.update(day=None, tried_at=None, limits={}, yen=[])
    _yen.update(tried_at=None, now=None, dollar=None)
    _run.update(at=None, busy=False, first={}, yen={})
