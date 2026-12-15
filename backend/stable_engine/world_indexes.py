"""Other markets at night (build 27, R-IV.1614(c)3; the list of CC-BUILD's 2246Z proposal).

WHAT IT IS. Five foreign CASH indexes, one line each, on the desktop under the overnight line and
on the phone's Market screen under the overnight lines:

    Nikkei 225 · 38,512.30 · +0.4% vs Wed close · 1:25 AM ET · ~20 min late

Each is measured from ITS OWN previous close, in its own exchange's session, never from a US
close. DISPLAY ONLY (#42) while the alerts are off.

SOURCE. Yahoo through yfinance, the library the futures strip uses: one batched 5-minute request
for all five, on the futures loop (stable_jobs.stable_ext_hours_loop), ZERO UW calls. Yahoo's
index bars arrive late; how late is MEASURED on every read (fetch time minus the end of the
newest bar) and shown on the line, never assumed.

CALENDARS. Each index has its OWN exchange calendar (sessions, lunch breaks, holidays, early
closes), enumerated below from the exchanges' published schedules, with a horizon. Past the
horizon the line says the calendar is not listed: it never infers a session from the weekday.

THE SHARP LINE. Per index: the 95th percentile of the absolute close-to-close move over its last
500 sessions (about a 1-in-20-days move), never under 1.5%. Computed from Yahoo daily bars, stored
with the date it was computed, recomputed after 30 days. Shown on the route, not on the line.

ALERTS: ON since 2026-12-14 (R-IV.1616(b)3). Shipped OFF under R-IV.1614(c)3; switched on once the
first-bar fix was live and one full session each of Tokyo, Hong Kong and Europe had been read with it
(12-14: every "ok" line measured from Friday's close, lateness 10-14 min, "waiting" before the first
bar and after each lunch break). The form is build 24's (R-IV.1616(b)4): one alert per index per
direction per local session, quiet in US regular hours and whenever the index is not open, never
without a lateness in words, a row in stable_offhours_alerts written before the push (every firing
logged), the push through ntfy_push.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from . import sessions

logger = logging.getLogger(__name__)

#: THE SWITCH. False: the alert code runs no check, writes nothing and sends nothing.
#: True since 2026-12-14 under R-IV.1616(b)3; setting it back to False is the off switch.
ALERTS_ON = True

BAR_MINUTES = 5
STALE_AFTER_SECONDS = 45 * 60      # the feed is ~15-20 min late by itself; past this it is stuck
FETCH_TAIL = timedelta(minutes=45)  # keep reading this long after a session ends (late bars)
REFETCH_IDLE = timedelta(hours=6)   # and at least this often when every market is shut
SHARP_WINDOW = 500
SHARP_FLOOR = 1.5
SHARP_PCTL = 95
SHARP_MAX_AGE_DAYS = 30
_DOW = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

#: The enumerated horizon of every calendar below. Past it: "calendar not listed", no guess.
CALENDAR_FIRST = date(2026, 12, 1)
CALENDAR_LAST = date(2027, 12, 31)

S = Tuple[time, time]

# Holiday lists, 2026-12-01 .. 2027-12-31 (weekdays only; weekends are never sessions). Read
# 2026-12-10 from the exchanges' own schedules; each list names its source and its status.
def _ds(*xs: str) -> frozenset:
    return frozenset(date.fromisoformat(x) for x in xs)


# JPX: jpx.co.jp/english/corporate/about-jpx/calendar (read through search extracts; the page
# refused a direct fetch). 2027-03-22 and 2027-09-20 follow Japan's holiday law (substitute day,
# Respect for the Aged Day); not seen on the page itself.
JPX_HOLIDAYS = _ds("2026-12-31", "2027-01-01", "2027-01-11", "2027-02-11", "2027-02-23", "2027-03-22",
                   "2027-04-29", "2027-05-03", "2027-05-04", "2027-05-05", "2027-07-19", "2027-08-11",
                   "2027-09-20", "2027-09-23", "2027-10-11", "2027-11-03", "2027-11-23", "2027-12-31")
# HKEX: circulars CT/075/25 (2026) and CT/077/26 (2027), official and published.
HKEX_HOLIDAYS = _ds("2026-12-25", "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-26", "2027-03-29",
                    "2027-04-05", "2027-05-13", "2027-06-09", "2027-07-01", "2027-09-16", "2027-10-01",
                    "2027-10-08", "2027-12-27")
HKEX_HALF_DAYS = _ds("2026-12-24", "2026-12-31", "2027-02-05", "2027-12-24", "2027-12-31")  # morning only
# Xetra: cashmarket.deutsche-boerse.com trading calendar; Eurex circular 080/26.
XETRA_HOLIDAYS = _ds("2026-12-24", "2026-12-25", "2026-12-31", "2027-01-01", "2027-03-26", "2027-03-29",
                     "2027-12-24", "2027-12-31")
# LSE: londonstockexchange.com/equities-trading/business-days.
LSE_HOLIDAYS = _ds("2026-12-25", "2026-12-28", "2027-01-01", "2027-03-26", "2027-03-29", "2027-05-03",
                   "2027-05-31", "2027-08-30", "2027-12-27", "2027-12-28")
LSE_EARLY_CLOSE = _ds("2026-12-24", "2026-12-31", "2027-12-24", "2027-12-31")    # closes 12:30 London
# Eurex: 2026 calendar (official); 2027 from Eurex's INDICATIVE calendar (not yet final).
EUREX_HOLIDAYS = _ds("2026-12-24", "2026-12-25", "2026-12-31", "2027-01-01", "2027-03-26", "2027-03-29",
                     "2027-12-24", "2027-12-31")
#: Days whose HOURS are shortened but not published (Xetra's last day of the year): the line says
#: the hours are not confirmed rather than guess a close time.
XETRA_UNCONFIRMED = _ds("2026-12-30", "2027-12-30")
EMPTY: frozenset = frozenset()

#: Yahoo symbol -> the index, its exchange, its zone, its sessions (local), and its calendar.
INDEXES: Dict[str, Dict[str, Any]] = {
    "^N225": {"label": "Nikkei 225", "exchange": "Tokyo", "tz": "Asia/Tokyo",
              "sessions": ((time(9, 0), time(11, 30)), (time(12, 30), time(15, 30))),
              "holidays": "JPX_HOLIDAYS"},
    "^HSI": {"label": "Hang Seng", "exchange": "Hong Kong", "tz": "Asia/Hong_Kong",
             "sessions": ((time(9, 30), time(12, 0)), (time(13, 0), time(16, 0))),
             "holidays": "HKEX_HOLIDAYS", "half_days": "HKEX_HALF_DAYS"},
    "^GDAXI": {"label": "DAX", "exchange": "Xetra", "tz": "Europe/Berlin",
               "sessions": ((time(9, 0), time(17, 30)),), "holidays": "XETRA_HOLIDAYS",
               "unconfirmed": "XETRA_UNCONFIRMED"},
    "^FTSE": {"label": "FTSE 100", "exchange": "London", "tz": "Europe/London",
              "sessions": ((time(8, 0), time(16, 30)),), "holidays": "LSE_HOLIDAYS",
              "early_close": ("LSE_EARLY_CLOSE", time(12, 30))},
    "^STOXX50E": {"label": "Euro Stoxx 50", "exchange": "Eurex", "tz": "Europe/Berlin",
                  "sessions": ((time(9, 0), time(17, 30)),), "holidays": "EUREX_HOLIDAYS"},
}
ORDER = ("^N225", "^HSI", "^GDAXI", "^FTSE", "^STOXX50E")

OPEN, BREAK, CLOSED, HOLIDAY, UNKNOWN = "open", "break", "closed", "holiday", "unknown"


# ------------------------------------------------------------------ calendars
def _set(name: str) -> frozenset:
    return globals()[name]


def zone(sym: str) -> ZoneInfo:
    return ZoneInfo(INDEXES[sym]["tz"])


def is_session_day(sym: str, d: date) -> Optional[bool]:
    """True/False from the enumerated calendar; None past its horizon (never inferred)."""
    if d < CALENDAR_FIRST or d > CALENDAR_LAST:
        return None
    return d.weekday() < 5 and d not in _set(INDEXES[sym]["holidays"])


def sessions_on(sym: str, d: date) -> List[Tuple[datetime, datetime]]:
    """The day's sessions as aware UTC instants: lunch breaks kept, half days and early closes cut."""
    if not is_session_day(sym, d):
        return []
    ix, tz = INDEXES[sym], zone(sym)
    spans = list(ix["sessions"])
    if "half_days" in ix and d in _set(ix["half_days"]):
        spans = spans[:1]
    if "early_close" in ix:
        name, end = ix["early_close"]
        if d in _set(name):
            spans = [(a, min(b, end)) for a, b in spans if a < end]
    return [(datetime.combine(d, a, tzinfo=tz).astimezone(timezone.utc),
             datetime.combine(d, b, tzinfo=tz).astimezone(timezone.utc)) for a, b in spans]


def next_open(sym: str, now: datetime, horizon_days: int = 10) -> Optional[datetime]:
    """The next session start after `now`, or None past the calendar's horizon."""
    d = now.astimezone(zone(sym)).date()
    for i in range(horizon_days + 1):
        day = d + timedelta(days=i)
        if is_session_day(sym, day) is None:
            return None
        for a, _b in sessions_on(sym, day):
            if a > now:
                return a
    return None


def status_at(sym: str, now: datetime) -> Tuple[str, Optional[datetime]]:
    """(state, when the next session starts). state: open | break | closed | holiday | unknown."""
    d = now.astimezone(zone(sym)).date()
    day = is_session_day(sym, d)
    if day is None or d in _set(INDEXES[sym].get("unconfirmed", "EMPTY")):
        return UNKNOWN, None
    spans = sessions_on(sym, d)
    for a, b in spans:
        if a <= now < b:
            return OPEN, None
    nxt = next_open(sym, now)
    if spans and spans[0][0] <= now < spans[-1][1]:
        return BREAK, nxt
    if not day and d.weekday() < 5:
        return HOLIDAY, nxt
    return CLOSED, nxt


def after_break_start(sym: str, now: datetime) -> Optional[datetime]:
    """The start of the open span holding `now` when it is NOT the day's first span (the market
    has come back from its lunch break); None otherwise."""
    spans = sessions_on(sym, now.astimezone(zone(sym)).date())
    for i, (a, b) in enumerate(spans):
        if a <= now < b:
            return a if i > 0 else None
    return None


def fetch_due(now: datetime, last_fetch: Optional[datetime]) -> bool:
    """Read while any market is open or in its lunch break, for FETCH_TAIL after any session ends
    (the late bars), and at least every REFETCH_IDLE (so a restart never leaves the lines blank)."""
    if last_fetch is None or now - last_fetch >= REFETCH_IDLE:
        return True
    for sym in ORDER:
        st, _ = status_at(sym, now)
        if st in (OPEN, BREAK):
            return True
        d = now.astimezone(zone(sym)).date()
        for day in (d, d - timedelta(days=1)):
            for _a, b in sessions_on(sym, day) if is_session_day(sym, day) else []:
                if b <= now < b + FETCH_TAIL:
                    return True
    return False


# ------------------------------------------------------------------ words
def et_clock(instant: datetime) -> str:
    t = sessions.to_et(instant)
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'} ET"


def signed_pct(p: float) -> str:
    return ("+" if p >= 0 else "−") + f"{abs(p):.1f}%"


def opens_words(nxt: Optional[datetime], now: datetime) -> str:
    if nxt is None:
        return ""
    same = sessions.to_et(nxt).date() == sessions.to_et(now).date()
    return "opens " + ("" if same else _DOW[sessions.to_et(nxt).weekday()] + " ") + et_clock(nxt)


# ------------------------------------------------------------------ the pure computation
def _series(frame, sym: str):
    import pandas as pd

    if frame is None or getattr(frame, "empty", True):
        return pd.Series(dtype=float)
    try:
        sub = frame[sym] if isinstance(frame.columns, pd.MultiIndex) else frame
        c = sub["Close"].dropna()
    except Exception:
        return pd.Series(dtype=float)
    if c.empty:
        return c
    idx = c.index
    if getattr(idx, "tz", None) is None:
        idx = idx.tz_localize("UTC")
    c.index = idx.tz_convert(timezone.utc)
    return c.sort_index().astype(float)


def _daily(frame, sym: str) -> List[Tuple[date, float]]:
    """(local date, close), ascending. Daily bars are labelled by DATE: the date is read as is,
    never converted through UTC (which would move a midnight stamp onto the day before)."""
    import pandas as pd

    if frame is None or getattr(frame, "empty", True):
        return []
    try:
        sub = frame[sym] if isinstance(frame.columns, pd.MultiIndex) else frame
        c = sub["Close"].dropna()
    except Exception:
        return []
    out = {}
    for ts, v in c.items():
        d = ts.date() if hasattr(ts, "date") else ts
        out[d] = float(v)
    return sorted(out.items())


def compute_rows(intra, daily, fetched_at: datetime) -> List[Dict[str, Any]]:
    """One row per index from a 5-minute frame and a daily frame (made-up frames in the tests)."""
    rows = []
    for sym in ORDER:
        ix = INDEXES[sym]
        row = {"symbol": sym, "label": ix["label"], "last": None, "prev_close": None, "prev_date": None,
               "pct": None, "bar_ts": None, "session_date": None, "lateness_s": None,
               "status": status_at(sym, fetched_at)[0], "fetched_at": fetched_at, "reason": None}
        c = _series(intra, sym)
        if c.empty:
            row["reason"] = "the vendor returned no bars"
            rows.append(row)
            continue
        last_ts = c.index[-1].to_pydatetime()
        bar_end = last_ts + timedelta(minutes=BAR_MINUTES)
        sdate = last_ts.astimezone(zone(sym)).date()
        # The previous close is the LATER of the daily frame's and the 5-minute frame's own last
        # bar of an earlier local date; the daily (the official close) wins a tie. 12-11: Yahoo's
        # daily frame had no Thursday bar for Tokyo or Hong Kong until 02:30Z, so for their first
        # 2.5 hours both were measured against WEDNESDAY's close (Hang Seng -2.39% where the move
        # on Thursday's close was about -2.3%, Nikkei off by about 0.8 points), while the 5-minute
        # frame held Thursday's last bar all along (within 0.05% of the official close).
        cands = []
        dprev = [(d, v) for d, v in _daily(daily, sym) if d < sdate]
        if dprev:
            cands.append((dprev[-1][0], 1, dprev[-1][1]))
        earlier = c[[t.astimezone(zone(sym)).date() < sdate for t in c.index.to_pydatetime()]]
        if not earlier.empty:
            cands.append((earlier.index[-1].to_pydatetime().astimezone(zone(sym)).date(), 0,
                          float(earlier.iloc[-1])))
        prev = [(max(cands)[0], max(cands)[2])] if cands else []
        last = float(c.iloc[-1])
        row.update(last=round(last, 2), bar_ts=last_ts, session_date=sdate)
        if prev:
            pd_, pv = prev[-1]
            row.update(prev_close=round(pv, 2), prev_date=pd_,
                       pct=round((last / pv - 1.0) * 100, 3) if pv else None)
        else:
            row["reason"] = "no previous close to measure from"
        # Lateness is only a measurement while the market is open: a closed market's last bar
        # is old because nothing traded, not because the feed is late. And only once TODAY's
        # first bar is in: for the feed's ~15 minutes after the open the last bar is the
        # previous session's close, and 12-11 00:04-00:14Z measured that as 17.6 hours "late".
        # Likewise after a lunch break, until the afternoon's first bar: 12-11 03:30Z measured the
        # break itself as an hour "late".
        resumed = after_break_start(sym, fetched_at)
        if (row["status"] == OPEN and sdate == fetched_at.astimezone(zone(sym)).date()
                and not (resumed is not None and bar_end <= resumed)):
            row["lateness_s"] = int(max(0.0, (fetched_at - bar_end).total_seconds()))
        rows.append(row)
    return rows


def compute_sharp(daily_long, computed_on: date) -> Dict[str, Dict[str, Any]]:
    """Per index: max(SHARP_FLOOR, the SHARP_PCTL-th percentile of |close-to-close %| over the
    last SHARP_WINDOW sessions). An index with fewer than 250 moves gets no figure."""
    out = {}
    for sym in ORDER:
        closes = [v for _d, v in _daily(daily_long, sym)]
        moves = [abs(b / a - 1.0) * 100 for a, b in zip(closes, closes[1:]) if a][-SHARP_WINDOW:]
        if len(moves) < 250:
            out[sym] = {"sharp_pct": None, "p95_pct": None, "n_moves": len(moves), "computed_on": computed_on}
            continue
        s = sorted(moves)
        k = (len(s) - 1) * SHARP_PCTL / 100.0
        lo, hi = math.floor(k), math.ceil(k)
        p = s[lo] + (s[hi] - s[lo]) * (k - lo)
        out[sym] = {"sharp_pct": round(max(SHARP_FLOOR, p), 3), "p95_pct": round(p, 3),
                    "n_moves": len(moves), "computed_on": computed_on}
    return out


# ------------------------------------------------------------------ the served answer
def line_for(sym: str, row: Optional[Dict[str, Any]], now: datetime) -> Dict[str, Any]:
    ix = INDEXES[sym]
    label = ix["label"]
    st, nxt = status_at(sym, now)
    out = {"symbol": sym, "label": label, "exchange": ix["exchange"], "status": st, "state": "ok",
           "last": None, "pct": None, "prev_date": None, "price_at": None, "lateness_min": None,
           "next_open": nxt.isoformat() if nxt else None, "reason": None}
    if row is None or row.get("last") is None:
        out.update(state="no_reading", reason=(row or {}).get("reason") or "no read stored yet",
                   text=f"{label} · NO READING")
        return out
    bar_end = row["bar_ts"] + timedelta(minutes=BAR_MINUTES)
    pd_ = row.get("prev_date")
    vs = (f" · {signed_pct(row['pct'])} vs {_DOW[pd_.weekday()]} close" if row.get("pct") is not None and pd_
          else " · no close to measure from")
    price = f"{row['last']:,.2f}"
    late = row.get("lateness_s")
    out.update(last=row["last"], pct=row.get("pct"), prev_date=pd_.isoformat() if pd_ else None,
               price_at=bar_end.isoformat(),
               lateness_min=round(late / 60) if late is not None else None)
    sdate = row.get("session_date")
    if st == OPEN and sdate is not None and sdate < now.astimezone(zone(sym)).date():
        # Open, but the feed has not delivered today's first bar: the price is the last close,
        # and its move is that session's, not today's. Not "ok", so no alert can read it.
        out.update(state="waiting", lateness_min=None)
        text = f"{label} · open · first bar not in yet · last {price} ({_DOW[sdate.weekday()]} close)"
        out["text"] = text
        return out
    resumed = after_break_start(sym, now) if st == OPEN else None
    if resumed is not None and bar_end <= resumed:
        # Back from the lunch break, the afternoon's first bar not in yet: the price is the
        # morning's close. Not "ok", so no alert can read it, and no lateness is claimed.
        out.update(state="waiting", lateness_min=None)
        out["text"] = f"{label} · open · first bar after the lunch break not in yet · last {price}{vs}"
        return out
    if st == OPEN:
        age = (now - bar_end).total_seconds()
        text = f"{label} · {price}{vs} · {et_clock(bar_end)}"
        if late is not None:
            text += f" · ~{round(late / 60)} min late"
        if age > STALE_AFTER_SECONDS:
            out["state"] = "stale"
            text += f" · {int(age // 60)} min old"
    elif st == BREAK:
        text = f"{label} · lunch break · {price}{vs} · resumes {et_clock(nxt)}" if nxt else \
            f"{label} · lunch break · {price}{vs}"
    elif st == HOLIDAY:
        text = f"{label} · holiday ({ix['exchange']} calendar) · last {price}{vs}" + \
            (f" · {opens_words(nxt, now)}" if nxt else "")
        out["state"] = "closed"
    elif st == UNKNOWN:
        today = now.astimezone(zone(sym)).date()
        why = (f"today's hours not confirmed ({ix['exchange']})" if CALENDAR_FIRST <= today <= CALENDAR_LAST
               else f"calendar not listed past {CALENDAR_LAST.isoformat()}")
        text = f"{label} · {price}{vs} · {why}"
        out["state"] = "closed"
    else:
        text = f"{label} · closed · {price}{vs}" + (f" · {opens_words(nxt, now)}" if nxt else "")
        out["state"] = "closed"
    out["text"] = text
    return out


def payload(now: Optional[datetime] = None, rows: Optional[List[Dict[str, Any]]] = None,
            sharp: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    if rows is None:
        rows = latest_rows()
    if sharp is None:
        sharp = latest_sharp()
    by = {r["symbol"]: r for r in rows}
    lines = []
    for sym in ORDER:
        line = line_for(sym, by.get(sym), now)
        sh = (sharp or {}).get(sym) or {}
        line["sharp_pct"] = sh.get("sharp_pct")
        line["sharp_computed_on"] = sh.get("computed_on").isoformat() if sh.get("computed_on") else None
        lines.append(line)
    return {"as_of": now.isoformat(), "display_only": not ALERTS_ON, "alerts_on": ALERTS_ON,
            "lines": lines, "calendar_through": CALENDAR_LAST.isoformat()}


# ------------------------------------------------------------------ storage
def store(rows: List[Dict[str, Any]]) -> int:
    """Upsert the latest row per index and append every read to the history table.

    The lateness is the read's own, None included (R-IV.1618(b)5): a closed index has none, and
    keeping the last measured one made every closed line show the lateness of its last open read."""
    from . import db

    good = [r for r in rows if r.get("last") is not None]
    db.init_schema()
    with db.connect() as conn:
        with conn.cursor() as cur:
            for r in rows:
                cur.execute(
                    """INSERT INTO stable_world_index_reads
                           (symbol, fetched_at, status, last, prev_close, prev_date, pct, bar_ts,
                            session_date, lateness_s, reason)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (r["symbol"], r["fetched_at"], r["status"], r["last"], r["prev_close"], r["prev_date"],
                     r["pct"], r["bar_ts"], r["session_date"], r["lateness_s"], r["reason"]))
            for r in good:
                cur.execute(
                    """INSERT INTO stable_world_indexes
                           (symbol, label, last, prev_close, prev_date, pct, bar_ts, session_date,
                            lateness_s, status, reason, fetched_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (symbol) DO UPDATE SET
                         label=EXCLUDED.label, last=EXCLUDED.last, prev_close=EXCLUDED.prev_close,
                         prev_date=EXCLUDED.prev_date, pct=EXCLUDED.pct, bar_ts=EXCLUDED.bar_ts,
                         session_date=EXCLUDED.session_date,
                         lateness_s=EXCLUDED.lateness_s,
                         status=EXCLUDED.status, reason=EXCLUDED.reason, fetched_at=EXCLUDED.fetched_at""",
                    (r["symbol"], r["label"], r["last"], r["prev_close"], r["prev_date"], r["pct"],
                     r["bar_ts"], r["session_date"], r["lateness_s"], r["status"], r["reason"],
                     r["fetched_at"]))
    return len(rows)


def latest_rows() -> List[Dict[str, Any]]:
    from . import db

    db.init_schema()
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT symbol, label, last, prev_close, prev_date, pct, bar_ts, session_date,
                                  lateness_s, status, reason, fetched_at FROM stable_world_indexes""")
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]


def latest_sharp() -> Dict[str, Dict[str, Any]]:
    from . import db

    db.init_schema()
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT DISTINCT ON (symbol) symbol, sharp_pct, p95_pct, n_moves, computed_on
                           FROM stable_world_sharp ORDER BY symbol, computed_on DESC""")
            return {s: {"sharp_pct": sp, "p95_pct": p, "n_moves": n, "computed_on": d}
                    for s, sp, p, n, d in cur.fetchall()}


def store_sharp(figs: Dict[str, Dict[str, Any]]) -> int:
    from . import db

    db.init_schema()
    with db.connect() as conn:
        with conn.cursor() as cur:
            for sym, f in figs.items():
                cur.execute("""INSERT INTO stable_world_sharp (symbol, computed_on, sharp_pct, p95_pct, n_moves)
                               VALUES (%s, %s, %s, %s, %s)
                               ON CONFLICT (symbol, computed_on) DO UPDATE SET sharp_pct=EXCLUDED.sharp_pct,
                                 p95_pct=EXCLUDED.p95_pct, n_moves=EXCLUDED.n_moves""",
                            (sym, f["computed_on"], f["sharp_pct"], f["p95_pct"], f["n_moves"]))
    return len(figs)


def sharp_due(current: Dict[str, Dict[str, Any]], today: date) -> bool:
    if set(current) != set(ORDER):
        return True
    return any(f.get("computed_on") is None or (today - f["computed_on"]).days >= SHARP_MAX_AGE_DAYS
               for f in current.values())


# ------------------------------------------------------------------ the alert code (OFF)
def decide(line: Dict[str, Any], fired: Dict[str, int], now: datetime) -> Optional[Dict[str, Any]]:
    """One alert per index per direction per local session (keyed by the close it is measured from).
    Quiet in US regular hours, while the index is not open, on a stale price, without a sharp line."""
    if sessions.session_at(now) == sessions.REGULAR:
        return None
    if line.get("status") != OPEN or line.get("state") != "ok":
        return None
    pct, sharp, pd_ = line.get("pct"), line.get("sharp_pct"), line.get("prev_date")
    if pct is None or sharp is None or pd_ is None or abs(pct) < sharp:
        return None
    late = line.get("lateness_min")
    if late is None:                    # R-IV.1616(b)3: the alert says how late it is, or is not sent
        return None
    direction = "up" if pct > 0 else "down"
    if fired.get(direction):
        return None
    at = datetime.fromisoformat(line["price_at"])
    pdate = date.fromisoformat(pd_)
    text = (f"{line['label']} {signed_pct(pct)} vs {_DOW[pdate.weekday()]} close · "
            f"{line['exchange']} session · {et_clock(at)} · about {late} min late · "
            f"sharp line {sharp:.1f}%")
    return {"symbol": line["symbol"], "base_date": pdate, "direction": direction, "level": 1, "pct": pct,
            "session": "world:" + line["exchange"].lower().replace(" ", "_"), "price_at": at,
            "fired_at": now, "text": text}


def fired_for_session(symbol: str, base_date) -> Dict[str, int]:
    from . import db

    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT direction, max(level) FROM stable_offhours_alerts
                           WHERE symbol = %s AND base_date = %s GROUP BY direction""", (symbol, base_date))
            return {d: int(m) for d, m in cur.fetchall()}


async def check(lines: Iterable[Dict[str, Any]], now: Optional[datetime] = None, *,
                on: Optional[bool] = None,
                fired: Callable[[str, Any], Dict[str, int]] = fired_for_session,
                write: Optional[Callable[[Dict[str, Any]], bool]] = None,
                push: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
                note: Optional[Callable[[Dict[str, Any], Dict[str, Any]], None]] = None) -> List[Dict[str, Any]]:
    """Run the rule over the served lines. OFF (ALERTS_ON False): returns [] and touches nothing."""
    import asyncio

    if not (ALERTS_ON if on is None else on):
        return []
    from . import offhours_alerts as oa

    write = write or oa.record
    note = note or oa.mark_push
    now = now or datetime.now(timezone.utc)
    out = []
    for line in lines:
        try:
            if line.get("prev_date") is None:
                continue
            fm = await asyncio.to_thread(fired, line["symbol"], date.fromisoformat(line["prev_date"]))
            alert = decide(line, fm, now)
            if alert is None or not await asyncio.to_thread(write, alert):
                continue
            try:
                result = await (push or _push)(alert)
            except Exception as exc:  # noqa: BLE001
                result = {"sent": False, "reason": type(exc).__name__}
            await asyncio.to_thread(note, alert, result)
            alert["push"] = result
            out.append(alert)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[world_indexes] alert check failed: %s", type(exc).__name__)
    return out


async def _push(alert: Dict[str, Any]) -> Dict[str, Any]:
    from integrations import ntfy_push

    label = INDEXES[alert["symbol"]]["label"]
    head, _, rest = alert["text"].partition(" · ")
    return await ntfy_push.send(label, head[len(label) + 1:], rest, title=f"Pandora: {label}")


# ------------------------------------------------------------------ the job
_last_fetch: Optional[datetime] = None


def fetch(now: datetime) -> Dict[str, Any]:
    import yfinance as yf

    syms = list(ORDER)
    intra = daily = None
    try:
        intra = yf.download(syms, period="5d", interval="5m", auto_adjust=True, group_by="ticker",
                            progress=False, threads=True, actions=False)
    except Exception as e:  # noqa: BLE001
        logger.warning("[world_indexes] intraday fetch failed: %s", type(e).__name__)
    try:
        daily = yf.download(syms, period="1mo", interval="1d", auto_adjust=True, group_by="ticker",
                            progress=False, threads=True, actions=False)
    except Exception as e:  # noqa: BLE001
        logger.warning("[world_indexes] daily fetch failed: %s", type(e).__name__)
    return {"rows": compute_rows(intra, daily, now), "fetched_at": now}


def refresh_sharp(today: date) -> Dict[str, Dict[str, Any]]:
    import yfinance as yf

    long = yf.download(list(ORDER), period="3y", interval="1d", auto_adjust=True, group_by="ticker",
                       progress=False, threads=True, actions=False)
    figs = compute_sharp(long, today)
    store_sharp({s: f for s, f in figs.items() if f["sharp_pct"] is not None})
    return figs


def run_world_indexes(now: Optional[datetime] = None) -> Dict[str, Any]:
    global _last_fetch
    now = now or datetime.now(timezone.utc)
    res = fetch(now)
    rows = res["rows"]
    n = store(rows)
    _last_fetch = now
    sharp_info = None
    try:
        if sharp_due(latest_sharp(), now.date()):
            figs = refresh_sharp(now.date())
            sharp_info = {s: f["sharp_pct"] for s, f in figs.items()}
    except Exception as e:  # noqa: BLE001 -- the lines never wait on the sharp figures
        logger.warning("[world_indexes] sharp refresh failed: %s", type(e).__name__)
    return {"stored": n, "no_price": [r["symbol"] for r in rows if r["last"] is None],
            "lateness_s": {r["symbol"]: r["lateness_s"] for r in rows if r["lateness_s"] is not None},
            "sharp": sharp_info}
