"""Futures, metals, energy and bitcoin all day, plus pre/after-hours ETF moves, measured
from the stock close (4 PM ET; 1 PM ET on a listed half day, R-IV.1637(a)).

yfinance-only (zero UW calls). Feeds the Agora index strip outside regular hours, when the
regular strip (strip.py) is correctly frozen at the close -- and, since R-IV.1635(e), reads
through the REGULAR session too, so the futures, gold, silver, copper, natural gas and bitcoin
lines never go dark at 09:30.

WHAT THE BASE IS, and why it is not the exchange settlement. Day traders read
"futures are up 0.4%" as the move since the stock market closed, so every percent
here is divided by the price AT THE CLOSE of the last completed regular session -- 16:00 ET,
or 13:00 ET on a listed half day (close_time; R-IV.1637(a): on Thu 2026-12-24 index futures
stop early and there is no 4 PM bar, so a fixed 16:00 left every row blank until Monday's close).
In the regular session that is YESTERDAY's close; from the close on it is today's. Where this
docstring says "4 PM" or "15:55", read "1 PM" and "12:55" on a half day:

    futures  the close of the 5-minute bar that ENDS at 16:00 (Yahoo labels bars
             by their start, so that is the bar stamped 15:55). Measured
             2026-09-29: ES 15:55-bar close 7732.50; the CME settlement Yahoo
             reports as chartPreviousClose was 7732.00 -- close, and not the same
             number, which is why the base is named on the surface.
    bitcoin  BTC-USD trades 24/7 and has no close of its own (Yahoo's daily bar ends at
             00:00 UTC). Its base is taken exactly like a future's: the close of ITS
             5-minute bar stamped 15:55 ET on the same last completed US regular session
             -- the bitcoin price at that 4 PM, so its percent is "since the stock market
             closed", like every other line. It never closes, so while the rest is not read
             (window_open False: Friday 20:05 ET to Sunday 17:55 ET) it is read ALONE, one
             request on the same 360 s clock (fetch_crypto, R-IV.1649(c)1).
    ETFs     the official daily close; the same 15:55-bar close only when the
             vendor's daily frame skipped the session (strip.py documents that gap).

The futures base is recomputed from the bars on EVERY tick rather than stored, so a
restart, a missed tick or a late-arriving 15:55 bar cannot leave a stale base.

DELAY. Yahoo's futures bars run ~10 minutes behind (measured 2026-09-30 02:38Z:
newest bar stamped 02:28Z). `bar_ts` is the newest bar's own time, never the fetch
time, so the age the screen shows is the real one; the route also serves each row's
`minutes_late` (fetch time minus the END of the newest bar, see minutes_late()).

LATE, CLOSED OR CURRENT (R-IV.1646(c)2). A row is judged when it is SERVED, not when it was read:
see row_state(). Measured 2026-12-24 08:26Z: Yahoo returned no futures bar past 23:55 ET, to a
5-day, a 1-day or a dated request alike, while every row was still being served as current.

LEVELS (R-IV.1635(e)2), for ES, NQ, RTY and YM, from the same 5-minute bars -- see
night_window(), prior_rth_window() and compute_levels() for the exact rules. The stored
table has no JSON/detail column (`spark` is the sparkline's list and is read as one), so
the levels are NOT stored: the loop holds the latest set in memory (levels_for()) and
/api/stable/futures serves them. After a restart there are none until the first read.

YAHOO LOAD (R-IV.1635(e)3). One yf.download per cycle for the 5-minute bars (all symbols in
one call; yfinance itself still sends one chart request per symbol inside it), and the ETFs'
daily frame only when it is due (daily_due()), not every cycle. In the regular session the
four ETFs are left out of the read: their extended-hours rows mean nothing then and keep
their last pre-market reading. The loop runs this every EXT_HOURS_REFRESH_SECONDS (360 s),
on its own clock (jobs/stable_jobs.py). On a rate-limit answer this loop BACKS OFF
(note_rate_limit()) so the nightly run and the registered shadow keep their share.

NOT HANDLED, stated: a quarterly contract roll inside the window (ES=F switches
contract) shows up as a jump of about the calendar spread, four times a year.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from . import futures_quote
from .market_calendar import CalendarHorizonError, is_trading_day, previous_trading_day

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")

# Yahoo symbol -> (label, the regular-hours ETF it leads). Order is display order.
FUTURES = {
    "ES=F": ("S&P 500", "SPY"),
    "NQ=F": ("Nasdaq 100", "QQQ"),
    "RTY=F": ("Russell 2000", "IWM"),
    "YM=F": ("Dow", "DIA"),
    "CL=F": ("Crude oil", None),
    "ZN=F": ("10Y note", None),
    # R-IV.1635(e)1: metals, natural gas and bitcoin, on the same read.
    "GC=F": ("Gold", None),
    "SI=F": ("Silver", None),
    "HG=F": ("Copper", None),
    "NG=F": ("Natural gas", None),
    "BTC-USD": ("Bitcoin", None),
}
# Not a future: stored with kind 'crypto' so nothing reads it as one. Its base is the
# same 4 PM bar (module docstring, "bitcoin").
CRYPTO = {"BTC-USD"}
ETFS = ["SPY", "QQQ", "IWM", "DIA"]
# R-IV.1637(b)2: live credit, HYG against IEI, in the regular session only (the credit tile takes
# bitcoin's place then). They ride the SAME one yf.download as the futures, so they add no request.
# Held in memory (credit_now()), never stored: no column holds them and nothing records them.
CREDIT_SYMBOLS = ("HYG", "IEI")
# R-IV.1678: the VIX's own bars. Cboe publishes the index from 3:15 ET, six hours before the stock
# market opens (measured 2026-12-28 13:03Z: 55 bars from 08:15Z, the newest 15 minutes behind). It
# rides the SAME one yf.download while it is published, one symbol more; held in memory (vix_now()),
# never stored. VIX9D and VIX3M have no bar before 9:30, so there is no curve before the open.
VIX = "^VIX"
VIX_FROM = time(3, 15)
VIX_AFTER_CLOSE = timedelta(minutes=45)      # its last print is 15 minutes after the close; then Yahoo's delay
# The four index futures that get the night's range and yesterday's regular-hours range (the Dow
# joined under R-IV.1646(c)5, so its row on the phone has its bar).
LEVEL_SYMBOLS = ("ES=F", "NQ=F", "RTY=F", "YM=F")
DATA_DELAY_MINUTES = 10
BAR_MINUTES = 5            # Yahoo's 5-minute bars, labelled by their START
# A reason that starts with this is a wait, not a failure: the delayed feed has not
# reached the close yet. The read does not degrade on it (it clears within a tick).
WAITING = "waiting for the first bar"
SPARK_POINTS = 48          # sparkline resolution; the series is downsampled to at most this
CLOSE = time(16, 0)        # the ordinary close; a listed half day closes at 13:00 (close_time)
BASE_BAR = time(15, 55)    # the 5-min bar that ends at 16:00 on an ordinary day (base_bar_time)
FALLBACK_SPAN = timedelta(minutes=15)   # how far before the close a missing base bar may fall back
NIGHT_OPEN = time(18, 0)   # CME Globex reopens after the 17:00-18:00 ET halt
RTH_OPEN = time(9, 30)

# Yahoo load (R-IV.1635(e)3). The daily frame (ETF official closes) is re-read only when due:
# never more often than DAILY_MIN_GAP, and not at all once it holds every ETF's close for the
# base session read at least DAILY_SETTLE_DELAY after that session's close (16:30 ET; 13:30 ET
# on a half day).
DAILY_MIN_GAP = timedelta(minutes=30)
DAILY_SETTLE_DELAY = timedelta(minutes=30)
# Back-off on a rate-limit answer: the first wait is two cycles, doubling per consecutive
# rate-limit answer, never longer than an hour. Any read without one clears it.
BACKOFF_FIRST_SECONDS = 720
BACKOFF_MAX_SECONDS = 3600
RATE_LIMIT_MARKERS = ("yfratelimiterror", "too many requests", "rate limited", "429")


def close_time(session) -> time:
    """The close of `session` (R-IV.1637(a)): market_calendar.session_close -- 16:00 ET, or 13:00
    ET on a listed half day (Thu 2026-12-24, Fri 2026-11-27). Index futures stop early on a half
    day too, so there is no 4 PM bar to measure from; the base is the bar ending at THIS close."""
    from .market_calendar import session_close

    return session_close(session) or CLOSE


def base_bar_time(session) -> time:
    """The start stamp of the 5-minute bar that ENDS at the session's close (Yahoo labels bars by
    their start): 15:55 on an ordinary day, 12:55 on a half day."""
    return (datetime.combine(session, close_time(session)) - timedelta(minutes=BAR_MINUTES)).time()


def close_words(session) -> str:
    """The close as words: '4 PM ET', or '1 PM ET' on a half day."""
    c = close_time(session)
    h = c.hour % 12 or 12
    return ("%d:%02d" % (h, c.minute) if c.minute else str(h)) + (" PM ET" if c.hour >= 12 else " AM ET")


def base_label(session) -> str:
    """'since 4 PM ET Wed' / 'since 1 PM ET Thu' -- what every percent here is measured from."""
    return "since %s %s" % (close_words(session), session.strftime("%a"))


def base_session(now: datetime):
    """The session whose close every percent is measured from.

    Today once that day's close (close_time: 16:00 ET, 13:00 ET on a half day) has passed on a
    trading day; otherwise the previous trading day (so Monday pre-market and the whole weekend
    read "since Friday 4 PM", and after a Thursday half day "since 1 PM ET Thu").
    Raises CalendarHorizonError past the enumerated calendar -- no weekday guess.
    """
    if now.tzinfo is None:
        raise ValueError("base_session requires a timezone-aware datetime")
    et = now.astimezone(ET)
    d = et.date()
    if is_trading_day(d) and et.time() >= close_time(d):
        return d
    return previous_trading_day(d)


def window_open(now: datetime) -> bool:
    """Is there anything to fetch? False only while BOTH futures and the ETF
    extended sessions are shut: Friday 20:05 ET through Sunday 17:55 ET."""
    et = now.astimezone(ET)
    wd, t = et.weekday(), et.time()
    if wd == 5:
        return False
    if wd == 4 and t >= time(20, 5):
        return False
    if wd == 6 and t < time(17, 55):
        return False
    return True


def futures_open(now: datetime) -> bool:
    """CME equity-index futures trading hours: Sunday 18:00 ET to Friday 17:00 ET,
    less the daily 17:00-18:00 ET halt. Exchange holiday schedules are not modelled;
    on those days the reading's own age says the feed is quiet."""
    et = now.astimezone(ET)
    wd, t = et.weekday(), et.time()
    if wd == 5:
        return False
    if wd == 6:
        return t >= time(18, 0)
    if wd == 4 and t >= time(17, 0):
        return False
    return not (time(17, 0) <= t < time(18, 0))


# ── what a row is at the moment it is served (R-IV.1646(c)2) ─────────────────────────────────
ROW_FRESH = timedelta(minutes=30)          # the newest bar's END is at most this old: "ok"
HALF_DAY_GRACE = timedelta(minutes=15)     # CME index futures stop 15 minutes after a half day's close
#: After a reopening the first bar needs its own 5 minutes, the feed's 10 and one read of the loop.
#: Until then the closing price is all there can be, so it is still "closed", never "late".
REOPEN_GRACE = timedelta(minutes=20)


def _no_evening_session(next_day: date) -> bool:
    """The evenings futures do not reopen: before New Year's Day, Christmas Day (or the day either
    is observed) and Good Friday. `next_day` is the day after the evening asked about."""
    from .market_calendar import is_market_holiday

    if not is_market_holiday(next_day):
        return False
    if (next_day.month, next_day.day) in ((12, 24), (12, 25), (12, 26), (12, 31), (1, 1), (1, 2)):
        return True
    return next_day.weekday() == 4 and next_day.month in (3, 4)


def futures_shut(now: datetime) -> bool:
    """Is there no futures trading to be late for? The weekend and the 17:00-18:00 ET halt
    (futures_open), a full market holiday, a half day from 15 minutes after its close, and the
    evenings of _no_evening_session. A holiday on which futures do trade for part of the day reads
    as current while its bars are fresh: row_state asks for freshness first."""
    from .market_calendar import early_close_time, is_market_holiday

    if not futures_open(now) or not futures_open(now - REOPEN_GRACE):
        return True
    et = now.astimezone(ET)
    d = et.date()
    if is_market_holiday(d):
        return True
    early = early_close_time(d)
    if early and et >= datetime.combine(d, early, tzinfo=ET) + HALF_DAY_GRACE:
        return True
    return et.time() >= NIGHT_OPEN and _no_evening_session(d + timedelta(days=1))


def row_state(symbol: str | None, bar_ts: datetime | None, now: datetime) -> str:
    """"ok", "closed" or "stale" for a futures row at `now`, the moment it is served.

    ok      the newest bar ENDED at most 30 minutes ago
    closed  older than that, and the market is shut (futures_shut); bitcoin never closes
    stale   older than that while it should be trading, or a price that carries no time
    """
    if bar_ts is not None and now - (bar_ts + timedelta(minutes=BAR_MINUTES)) <= ROW_FRESH:
        return "ok"
    if symbol not in CRYPTO and futures_shut(now):
        return "closed"
    return "stale"


def should_fetch(now: datetime) -> bool:
    """Does the loop read now? R-IV.1635(e)1: in EVERY session, the regular one included --
    the only gate left is window_open (the weekend, when only bitcoin trades: fetch_crypto)."""
    return window_open(now)


def include_etfs(now: datetime) -> bool:
    """Are the four ETFs part of this read? Not in the regular session (THE calendar): their
    rows are extended-hours moves, the regular strip is the live read then, and leaving them
    out keeps the Yahoo count down. None (the calendar cannot answer) includes them."""
    from .sessions import REGULAR, session_at

    return session_at(now) != REGULAR


def minutes_late(bar_ts: datetime | None, fetched_at: datetime | None) -> float | None:
    """How late Yahoo's newest bar was when it was read: the fetch time minus the END of that
    bar (its start + 5 minutes), in minutes to one decimal. ~10 for the futures."""
    if bar_ts is None or fetched_at is None:
        return None
    end = bar_ts + timedelta(minutes=BAR_MINUTES)
    return round((fetched_at - end).total_seconds() / 60.0, 1)


def _series(data, symbol: str, single: bool) -> pd.Series:
    """Close series for one symbol, indexed in ET."""
    try:
        sub = data if single else (data[symbol] if isinstance(data.columns, pd.MultiIndex) else data)
        c = sub["Close"].dropna()
    except Exception:
        return pd.Series(dtype=float)
    if c.empty:
        return c
    idx = c.index
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    c.index = idx.tz_convert(ET)
    # SORTED, because every `iloc[-1]` below means "the newest bar" and that is only true of an
    # ascending index. yfinance returns ascending today, so this changes nothing now -- but this
    # repo has already shipped the same assumption and been wrong: `fetch_crypto_ohlc` returns
    # vendor-order bars (UW and OKX descending, Binance ascending) and positional slices read
    # the oldest bar as the newest. An unsorted frame here would take an overnight percent from
    # a bar hours old and report it as current, with nothing raising.
    return c.sort_index().astype(float)


def _high_low(data, symbol: str, single: bool) -> pd.DataFrame:
    """High and low per 5-minute bar for one symbol, indexed in ET and sorted, from the SAME
    frame the closes come from. A frame without High/Low columns falls back to the close for
    both (a range from closes is narrower than the true one, never wider)."""
    try:
        sub = data if single else (data[symbol] if isinstance(data.columns, pd.MultiIndex) else data)
        close = sub["Close"]
        high = sub["High"] if "High" in sub.columns else close
        low = sub["Low"] if "Low" in sub.columns else close
        df = pd.DataFrame({"high": high, "low": low}).dropna()
    except Exception:
        return pd.DataFrame(columns=["high", "low"], dtype=float)
    if df.empty:
        return df
    idx = df.index
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    df.index = idx.tz_convert(ET)
    return df.sort_index().astype(float)


def night_window(now: datetime) -> tuple[datetime, datetime]:
    """The overnight session the levels read: [start, end) in ET.

    start  the most recent 18:00 ET at or before `now` on a SUNDAY-to-THURSDAY evening -- the
           evenings CME equity-index futures reopen (Friday 17:00 to Sunday 18:00 they are
           shut). So Monday's night starts SUNDAY 18:00; Friday evening, Saturday and Sunday
           before 18:00 all read the night that started THURSDAY 18:00 (the last one).
    end    09:30 ET the next calendar morning (the regular open), so the night spans midnight.

    Before 18:00 on a weekday (the regular session, the afternoon) that is the night that
    ended at 09:30 this morning; from 18:00 it is the night in progress. Exchange holidays are
    not modelled (as in futures_open): a window with no bars says so rather than guessing.
    """
    et = now.astimezone(ET)
    d = et.date() if et.time() >= NIGHT_OPEN else et.date() - timedelta(days=1)
    while d.weekday() in (4, 5):          # Friday, Saturday evening: no session opens
        d -= timedelta(days=1)
    start = datetime.combine(d, NIGHT_OPEN, tzinfo=ET)
    end = datetime.combine(d + timedelta(days=1), RTH_OPEN, tzinfo=ET)
    return start, end


def prior_rth_window(now: datetime) -> tuple[date, datetime, datetime]:
    """Yesterday's regular hours: [09:30, close) ET of base_session(now) -- the last regular
    session whose close (close_time) has passed (the session every percent here is measured
    from). In the regular session and before it that is the previous trading day; from the close
    on it is the session that just closed. The close is market_calendar.session_close: 16:00, or 13:00
    on a listed half day."""
    session = base_session(now)
    close = close_time(session)
    return (session, datetime.combine(session, RTH_OPEN, tzinfo=ET),
            datetime.combine(session, close, tzinfo=ET))


def compute_levels(intra, symbol: str, now: datetime, single: bool = False) -> dict:
    """The night's range and yesterday's regular-hours range for one symbol, from the 5-minute
    bars already fetched. A bar counts when its START (Yahoo's label) is inside the window, so
    the night takes the 18:00 bar through the 09:25 bar, and the regular hours the 09:30 bar
    through the 15:55 bar (12:55 on a half day) -- each bar's whole 5 minutes inside.

      overnight_high  the highest bar HIGH in night_window(now), up to the newest bar Yahoo
                      has delivered (~10 min late; `overnight_complete` is False while the
                      night is still running). Yahoo leaves hours out: futures_quote.night_ranges
                      serves no range for a night that is not whole
      overnight_low   the lowest bar LOW in that window
      overnight_mid   (overnight_high + overnight_low) / 2 -- the halfway point
      prior_rth_high  the highest bar HIGH in prior_rth_window(now)
      prior_rth_low   the lowest bar LOW in that window

    A window with no bars gives None with a reason, never a zero.
    """
    hl = _high_low(intra, symbol, single) if intra is not None else pd.DataFrame()
    n_start, n_end = night_window(now)
    session, r_start, r_end = prior_rth_window(now)
    out = {
        "overnight_from": n_start.isoformat(), "overnight_to": n_end.isoformat(),
        "overnight_high": None, "overnight_low": None, "overnight_mid": None,
        "overnight_bars": 0, "overnight_complete": now >= n_end, "overnight_reason": None,
        "prior_rth_session": session.isoformat(),
        "prior_rth_from": r_start.isoformat(), "prior_rth_to": r_end.isoformat(),
        "prior_rth_high": None, "prior_rth_low": None, "prior_rth_bars": 0,
        "prior_rth_reason": None,
        # R-IV.1638(i)4: today's regular hours so far, for RANGE USED (None outside them).
        "today_rth_high": None, "today_rth_low": None, "today_rth_bars": 0,
    }
    night = hl[(hl.index >= n_start) & (hl.index < n_end)] if not hl.empty else hl
    if night.empty:
        out["overnight_reason"] = "no bars since %s 18:00 ET" % n_start.date()
    else:
        hi, lo = float(night["high"].max()), float(night["low"].min())
        out.update(overnight_high=round(hi, 4), overnight_low=round(lo, 4),
                   overnight_mid=round((hi + lo) / 2.0, 4), overnight_bars=int(len(night)))
    out[futures_quote.NIGHT_AT] = [t.to_pydatetime() for t in night.index]
    rth = hl[(hl.index >= r_start) & (hl.index < r_end)] if not hl.empty else hl
    if rth.empty:
        out["prior_rth_reason"] = "no bars in the %s regular session" % session
    else:
        out.update(prior_rth_high=round(float(rth["high"].max()), 4),
                   prior_rth_low=round(float(rth["low"].min()), 4), prior_rth_bars=int(len(rth)))
    t_start, t_end = today_rth_window(now)
    if t_start is not None and not hl.empty:
        today = hl[(hl.index >= t_start) & (hl.index < t_end)]
        if not today.empty:
            out.update(today_rth_high=round(float(today["high"].max()), 4),
                       today_rth_low=round(float(today["low"].min()), 4),
                       today_rth_bars=int(len(today)))
    return out


def today_rth_window(now: datetime):
    """[09:30 today, the close) ET while today's regular session is under way; (None, None)
    before 09:30, after the close, and on a day with no session."""
    et = now.astimezone(ET)
    d = et.date()
    if not is_trading_day(d):
        return None, None
    start = datetime.combine(d, RTH_OPEN, tzinfo=ET)
    end = datetime.combine(d, close_time(d), tzinfo=ET)
    return (start, end) if start <= et < end else (None, None)


def _daily_close(data, symbol: str, session) -> float | None:
    """The official close of `session` from the daily frame. Daily bars are
    labelled by DATE: converting their midnight stamp through UTC would land it on
    the previous evening and read yesterday's close as today's."""
    try:
        sub = data[symbol] if isinstance(data.columns, pd.MultiIndex) else data
        c = sub["Close"].dropna()
    except Exception:
        return None
    # sorted for the same reason: `same[-1]` is "that session's last bar" only in order.
    same = [float(v) for ts, v in c.sort_index().items() if ts.date() == session]
    return same[-1] if same else None


def _bar_close_at_close(c: pd.Series, session) -> float | None:
    """The price at the close of `session` (16:00 ET, 13:00 ET on a half day): the close of the
    bar ending then (stamped 15:55, or 12:55).

    Falls back to the last bar that started in the 15 minutes before the close (15:45-15:55, or
    12:45-12:55 on a half day) when the exact bar itself is missing, and to nothing past that --
    a base from an hour earlier would quietly relabel an afternoon move as an overnight one.
    """
    if c.empty:
        return None
    day = c[c.index.date == session]
    if day.empty:
        return None
    close = close_time(session)
    exact = day[[t.time() == base_bar_time(session) for t in day.index]]
    if not exact.empty:
        return float(exact.iloc[-1])
    lo = (datetime.combine(session, close) - FALLBACK_SPAN).time()
    near = day[[lo <= t.time() < close for t in day.index]]
    return float(near.iloc[-1]) if not near.empty else None


def _ext_session(ts: pd.Timestamp, session) -> str | None:
    """Which extended session an ETF bar belongs to: THE calendar's answer (sessions.session_at,
    build 18), so a bar between 21:00 and 04:00 ET is "overnight", not "pre_market" as the old
    clock here called anything after midnight. `session` (the base) is kept for the callers."""
    from .sessions import AFTER_HOURS, OVERNIGHT, PRE_MARKET, session_at

    s = session_at(ts.to_pydatetime())
    return s if s in (PRE_MARKET, AFTER_HOURS, OVERNIGHT) else None


def _spark(c: pd.Series, base: float, since: datetime) -> list:
    """Percent-from-base path since the close, downsampled, for the sparkline."""
    after = c[c.index >= since]
    if after.empty or not base:
        return []
    step = max(1, -(-len(after) // SPARK_POINTS))
    pts = after.iloc[::step]
    if pts.index[-1] != after.index[-1]:
        pts = pd.concat([pts, after.iloc[-1:]])
    return [round((float(v) / base - 1.0) * 100, 3) for v in pts.values]


def _row(symbol, kind, label, leads, last, base, bar_ts, base_session_d, reason,
         ext_session=None, spark=None) -> dict:
    pct = round((last / base - 1.0) * 100, 3) if (last is not None and base) else None
    if pct is None and reason is None:
        reason = "no price could be sourced"
    return {
        "symbol": symbol, "kind": kind, "label": label, "leads": leads,
        "last": round(last, 4) if last is not None else None,
        "base": round(base, 4) if base is not None else None,
        "pct": pct, "bar_ts": bar_ts, "base_session": base_session_d,
        "ext_session": ext_session, "reason": reason if pct is None else None,
        "spark": spark or [],
    }


def compute_rows(intra, daily, now: datetime, with_etfs: bool = True, only=None) -> dict:
    """Pure: build the stored rows from a 5-minute prepost frame and a daily frame.

    Separated from the fetch so it can be exercised on recorded frames. `with_etfs` False
    (the regular session, include_etfs()) builds no ETF rows at all, so store() leaves their
    last extended-hours rows as they are instead of overwriting them with "no bars".
    `levels` maps LEVEL_SYMBOLS to compute_levels(); it is not stored (no column holds it).
    `only` keeps the read to those symbols of FUTURES, with no levels (fetch_crypto).
    """
    session = base_session(now)
    close_at = datetime.combine(session, close_time(session), tzinfo=ET)
    words = close_words(session)
    rows = []
    syms = list(FUTURES) + ETFS
    single = len(syms) == 1

    for sym, (label, leads) in FUTURES.items():
        if only is not None and sym not in only:
            continue
        kind = "crypto" if sym in CRYPTO else "future"
        c = _series(intra, sym, single) if intra is not None else pd.Series(dtype=float)
        if c.empty:
            rows.append(_row(sym, kind, label, leads, None, None, None, session,
                             "the vendor returned no bars"))
            continue
        base = _bar_close_at_close(c, session)
        last, last_ts = float(c.iloc[-1]), c.index[-1]
        reason = None if base else "no bar at the %s %s close to measure from" % (session, words)
        if base and last_ts < datetime.combine(session, base_bar_time(session), tzinfo=ET):
            # The delayed feed has not reached the close yet: a percent here would be
            # an afternoon move served under an overnight label.
            base, reason = None, (WAITING + " at or after the %s %s close "
                                  "(the feed runs ~%d min behind)"
                                  % (session, words, DATA_DELAY_MINUTES))
        rows.append(_row(sym, kind, label, leads, last, base,
                         last_ts.to_pydatetime().astimezone(timezone.utc), session, reason,
                         spark=_spark(c, base, close_at) if base else []))

    for sym in (ETFS if with_etfs else []):
        c = _series(intra, sym, single) if intra is not None else pd.Series(dtype=float)
        official = _daily_close(daily, sym, session) if daily is not None else None
        base = official if official else _bar_close_at_close(c, session)
        after = c[c.index >= close_at] if not c.empty else c
        if after.empty:
            rows.append(_row(sym, "etf", sym, None, None, base, None, session,
                             "no extended-hours trade since the %s close" % session))
            continue
        last_ts = after.index[-1]
        reason = None if base else "no %s close to measure from" % session
        rows.append(_row(sym, "etf", sym, None, float(after.iloc[-1]), base,
                         last_ts.to_pydatetime().astimezone(timezone.utc), session, reason,
                         ext_session=_ext_session(last_ts, session)))
    levels = {sym: compute_levels(intra, sym, now, single) for sym in LEVEL_SYMBOLS if only is None}
    return {"rows": rows, "base_session": session, "levels": levels,
            "base_label": base_label(session)}


# ── in-process state: the levels the route serves, the back-off, the daily frame ─────────────
# One uvicorn worker (Procfile), and the loop runs in it, so the route reads the same memory.
_levels: dict = {}
_levels_at: datetime | None = None
_backoff = {"level": 0, "until": None, "last_hit": None}
_daily_cache = {"session": None, "frame": None, "fetched_at": None}
_credit: dict = {}
_vix: dict = {}
_etf_levels: dict = {}


def etf_levels_for(symbol: str) -> dict | None:
    """SPY/QQQ/IWM/DIA's prior regular session high, low and close from their own 5-minute bars,
    held from the last read outside the regular session (R-IV.1638(i)3, the phone's LEVELS when
    the daily bar for the session that just closed is not stored yet)."""
    lv = _etf_levels.get(symbol)
    return dict(lv) if lv else None


def levels_for(symbol: str) -> dict | None:
    """The latest levels the loop computed for `symbol` (LEVEL_SYMBOLS), with the fetch time
    they were computed at; None before the first read after a restart."""
    lv = _levels.get(symbol)
    if lv is None:
        return None
    return dict(lv, computed_at=_levels_at.isoformat() if _levels_at else None)


def is_rate_limit(err) -> bool:
    """A Yahoo rate-limit answer: YFRateLimitError, HTTP 429 or "Too Many Requests", whether
    raised or recorded by yf.download in yf.shared._ERRORS (it records per-symbol failures
    there as repr strings rather than raising)."""
    if err is None:
        return False
    text = ((type(err).__name__ + " ") if isinstance(err, BaseException) else "") + str(err)
    text = text.lower()
    return any(m in text for m in RATE_LIMIT_MARKERS)


def note_rate_limit(now: datetime) -> datetime:
    """Back off: hold this loop's reads for BACKOFF_FIRST_SECONDS, doubling per consecutive
    rate-limit answer (720 s, 1440 s, 2880 s), capped at BACKOFF_MAX_SECONDS (3600 s)."""
    _backoff["level"] += 1
    wait = min(BACKOFF_FIRST_SECONDS * (2 ** (_backoff["level"] - 1)), BACKOFF_MAX_SECONDS)
    _backoff["until"] = now + timedelta(seconds=wait)
    _backoff["last_hit"] = now
    logger.warning("[stable_ext] Yahoo rate limit: holding reads for %d s (level %d)",
                   wait, _backoff["level"])
    return _backoff["until"]


def note_clear() -> None:
    _backoff["level"] = 0
    _backoff["until"] = None


def backoff_active(now: datetime) -> bool:
    until = _backoff["until"]
    return until is not None and now < until


def backoff_state() -> dict:
    return {"level": _backoff["level"],
            "until": _backoff["until"].isoformat() if _backoff["until"] else None,
            "last_hit": _backoff["last_hit"].isoformat() if _backoff["last_hit"] else None}


def daily_due(now: datetime, session, cache: dict | None = None) -> bool:
    """Is the ETFs' daily frame worth another request? No if one was made within DAILY_MIN_GAP.
    Otherwise yes when none is held, when it was read for a different base session, when it
    lacks any ETF's close for this session, or when it was read less than DAILY_SETTLE_DELAY after
    the session's close (16:30 ET; 13:30 ET on a half day -- Yahoo's first daily close can be
    provisional)."""
    cache = _daily_cache if cache is None else cache
    at = cache.get("fetched_at")
    if at is None:
        return True
    if now - at < DAILY_MIN_GAP:
        return False
    frame = cache.get("frame")
    if cache.get("session") != session or frame is None:
        return True
    if any(_daily_close(frame, s, session) is None for s in ETFS):
        return True
    return at < datetime.combine(session, close_time(session), tzinfo=ET) + DAILY_SETTLE_DELAY


def _answered(frame, syms: list) -> int:
    """How many of `syms` came back with at least one close."""
    return 0 if frame is None else sum(not _series(frame, s, False).empty for s in syms)


def _parts(frame, syms: list) -> tuple:
    """(parts of the answer that came, parts asked for). The futures are ONE part, there when at least half
    of them came; every other symbol is a part of its own.

    Yahoo loses its futures all together: on 2026-12-31 from 0:05 ET it had not one bar of any of the ten,
    for the hub and for a PC at home alike, while bitcoin and the funds kept coming. Counted singly they
    were most of the answer, so it passed for a refusal, was thrown away whole, and the back-off held
    everything else on the same clock too: bitcoin, the funds' levels, the VIX, the dollar and the yen."""
    futures = [s for s in syms if s in FUTURES and s not in CRYPTO]
    others = [s for s in syms if s not in futures]
    came = _answered(frame, others) + (1 if futures and _answered(frame, futures) * 2 >= len(futures) else 0)
    return came, len(others) + (1 if futures else 0)


def _download(yf, syms: list, **kw):
    """One yf.download call for `syms` (all of them in the one call). Returns (frame or None,
    rate_limited).

    R-IV.1658(c): from yfinance 1.4.0 a refused symbol is an empty column and a log line; nothing a
    caller can read says why. So with no reason given, an answer with fewer than half its parts (_parts)
    is taken as a refusal too: the caller keeps what it holds and backs off. (Every read asks for at
    least five days, so an ordinary answer is never empty, on a holiday or at the weekend either.)"""
    try:
        frame = yf.download(syms, **kw)
    except Exception as e:  # noqa: BLE001
        logger.warning("[stable_ext] fetch failed: %s", type(e).__name__)
        return None, is_rate_limit(e)
    wanted = {s.upper() for s in syms}
    errs = getattr(getattr(yf, "shared", None), "_ERRORS", None) or {}
    try:
        limited = any(is_rate_limit(v) for k, v in dict(errs).items() if str(k).upper() in wanted)
    except Exception:  # noqa: BLE001
        limited = False
    if not limited and not errs and frame is not None:
        came, of = _parts(frame, syms)
        if came * 2 < of:
            logger.warning("[stable_ext] %d of %d symbols came back: taken as a refusal", _answered(frame, syms), len(syms))
            limited = True
    return frame, limited


def vix_hours(now: datetime) -> bool:
    """Is the VIX being published (3:15 ET to 45 minutes after the close of a trading day)? A calendar
    that cannot answer leaves it out: the tile then falls back to the daily read."""
    et = now.astimezone(ET)
    try:
        if not is_trading_day(et.date()) or et.time() < VIX_FROM:
            return False
        return et < datetime.combine(et.date(), close_time(et.date()), tzinfo=ET) + VIX_AFTER_CLOSE
    except Exception:  # noqa: BLE001
        return False


def request_plan(now: datetime, cache: dict | None = None) -> dict:
    """What one read will ask Yahoo for: the 5-minute symbols, and whether the daily frame is
    due (and for which symbols). Exposed so the hourly count can be checked without a fetch."""
    etfs = include_etfs(now)
    intra = list(FUTURES) + (ETFS if etfs else list(CREDIT_SYMBOLS)) + ([VIX] if vix_hours(now) else [])
    try:
        session = base_session(now)
    except CalendarHorizonError:
        session = None
    daily = list(ETFS) if (etfs and session is not None and daily_due(now, session, cache)) else []
    return {"intraday": intra, "daily": daily}


def fetch(now: datetime | None = None, yf=None) -> dict:
    """One read: the 5-minute bars (extended hours) for every symbol in ONE yf.download call,
    and the ETFs' daily frame only when daily_due(). Nothing at all while backing off from a
    rate-limit answer; on one, back off and keep the last stored reading."""
    if yf is None:
        import yfinance as yf

    global _levels_at
    now = now or datetime.now(timezone.utc)
    if backoff_active(now):
        return {"rows": [], "base_session": None, "fetched_at": now, "backing_off": True}
    try:
        session = base_session(now)
    except CalendarHorizonError as e:
        logger.error("[stable_ext] market calendar horizon exceeded: %s", e)
        return {"rows": [], "base_session": None, "fetched_at": now}

    plan = request_plan(now)
    with_etfs = include_etfs(now)
    # R-IV.1647(b): Yahoo's futures bars stop at midnight ET. While they are stopped they are asked
    # for every half hour, and futures_quote brings the rows up to date in between.
    rested = futures_quote.resting(now, session)
    if rested:
        plan["intraday"] = [s for s in plan["intraday"] if s not in FUTURES]
    intra, limited = _download(yf, plan["intraday"], period="5d", interval="5m", prepost=True,
                               auto_adjust=True, group_by="ticker", progress=False, threads=True,
                               actions=False)
    if limited:
        until = note_rate_limit(now)
        return {"rows": [], "base_session": None, "fetched_at": now, "rate_limited": True,
                "backoff_until": until}
    if plan["daily"]:
        daily, limited = _download(yf, plan["daily"], period="10d", interval="1d",
                                   auto_adjust=True, group_by="ticker", progress=False,
                                   threads=True, actions=False)
        _daily_cache["fetched_at"] = now
        if daily is not None and not getattr(daily, "empty", True) and not limited:
            _daily_cache["frame"], _daily_cache["session"] = daily, session
        if limited:
            note_rate_limit(now)
    else:
        limited = False
    if not limited:
        note_clear()
    if intra is None or getattr(intra, "empty", True):
        # Keep the last stored reading (with its honest age) rather than blanking it.
        return {"rows": [], "base_session": None, "fetched_at": now}
    out = compute_rows(intra, _daily_cache["frame"] if with_etfs else None, now, with_etfs=with_etfs)
    if rested:
        out = futures_quote.restore(out)
    out = futures_quote.fill(out, now, session=session, symbols=list(FUTURES), rested=rested,
                             is_open=futures_open(now), on_limit=note_rate_limit)
    out["fetched_at"] = now
    _levels.update(out.get("levels") or {})
    _levels_at = now
    if with_etfs:
        single = len(plan["intraday"]) == 1
        for sym in ETFS:
            lv = compute_levels(intra, sym, now, single)
            lv.pop(futures_quote.NIGHT_AT)
            lv["prior_rth_close"] = next((r["base"] for r in out.get("rows") or []
                                          if r["symbol"] == sym), None)
            _etf_levels[sym] = lv
    if not with_etfs:
        _credit.clear()
        _credit.update(compute_credit(intra, now, len(plan["intraday"]) == 1))
    got = compute_vix(intra, now) if VIX in plan["intraday"] else None
    if got:
        _vix.clear()
        _vix.update(got)
    return out


def fetch_crypto(now: datetime | None = None, yf=None) -> dict:
    """R-IV.1649(c)1: bitcoin alone, for the hours the rest is not read (window_open False). ONE
    request. Its row is the only one that can move then, and the only one this returns, so store()
    leaves the others with their own prices and ages; the levels, the daily frame, live credit and
    what futures_quote holds are not touched. A rate-limit answer backs the loop off as in fetch()."""
    if yf is None:
        import yfinance as yf

    now = now or datetime.now(timezone.utc)
    empty = {"rows": [], "base_session": None, "fetched_at": now}
    if backoff_active(now):
        return dict(empty, backing_off=True)
    try:
        base_session(now)
    except CalendarHorizonError as e:
        logger.error("[stable_ext] market calendar horizon exceeded: %s", e)
        return empty
    intra, limited = _download(yf, sorted(CRYPTO), period="5d", interval="5m", prepost=True,
                               auto_adjust=True, group_by="ticker", progress=False, threads=False,
                               actions=False)
    if limited:
        return dict(empty, rate_limited=True, backoff_until=note_rate_limit(now))
    note_clear()
    if intra is None or getattr(intra, "empty", True):
        return empty
    return dict(compute_rows(intra, None, now, with_etfs=False, only=CRYPTO), fetched_at=now)


def compute_credit(intra, now: datetime, single: bool = False, divs: dict | None = None) -> dict:
    """Pure: HYG's percent since the base close minus IEI's, each with today's dividend added back
    (a payout on the ex-day is not selling). Returns {} when either side has no bar."""
    session = base_session(now)
    if divs is None:
        from . import usual_day
        divs = {s: usual_day.dividend_today(s, now) for s in CREDIT_SYMBOLS}
    legs = {}
    for sym in CREDIT_SYMBOLS:
        c = _series(intra, sym, single) if intra is not None else pd.Series(dtype=float)
        base = _bar_close_at_close(c, session) if not c.empty else None
        if not base or c.empty or c.index[-1].date() == session:
            return {"state": "no_reading", "reason": "no %s bar since the %s close" % (sym, session)}
        last = float(c.iloc[-1])
        legs[sym] = {"last": round(last, 4), "base": round(base, 4),
                     "dividend": divs.get(sym) or 0.0,
                     "pct": round(((last + (divs.get(sym) or 0.0)) / base - 1.0) * 100, 3),
                     "bar_ts": c.index[-1].to_pydatetime().astimezone(timezone.utc).isoformat()}
    return {"state": "ok", "pct": round(legs["HYG"]["pct"] - legs["IEI"]["pct"], 3),
            "legs": legs, "base_session": session.isoformat(), "fetched_at": now.isoformat()}


def compute_vix(intra, now: datetime) -> dict | None:
    """Pure: the VIX's newest 5-minute bar, or None. Always read beside other symbols, so the frame has
    a column level of symbols."""
    c = _series(intra, VIX, False) if intra is not None and isinstance(intra.columns, pd.MultiIndex) else pd.Series(dtype=float)
    if c.empty:
        return None
    return {"last": round(float(c.iloc[-1]), 2), "day": c.index[-1].date().isoformat(),
            "bar_ts": c.index[-1].to_pydatetime().astimezone(timezone.utc).isoformat(),
            "fetched_at": now.isoformat()}


def vix_now() -> dict | None:
    """The VIX's newest bar as last read; the reader judges its age by `bar_ts`."""
    return dict(_vix) if _vix else None


def credit_now() -> dict | None:
    """The latest live credit the loop computed in the regular session; None outside it or before
    the first read."""
    return dict(_credit) if _credit else None


def store(result: dict) -> int:
    """Upsert one latest row per symbol into stable_ext_quotes. A symbol whose
    fetch produced nothing keeps its previous row and age."""
    from psycopg2.extras import execute_values
    from . import db

    rows = result.get("rows") or []
    if not rows:
        return 0
    db.init_schema()
    fetched_at = result.get("fetched_at") or datetime.now(timezone.utc)
    payload = [(r["symbol"], r["kind"], r["label"], r["leads"], r["last"], r["base"], r["pct"],
                r["bar_ts"], r["base_session"], r["ext_session"], r["reason"],
                json.dumps(r["spark"]), fetched_at) for r in rows]
    with db.connect() as conn:
        with conn.cursor() as cur:
            execute_values(
                cur,
                """INSERT INTO stable_ext_quotes (symbol, kind, label, leads, last, base, pct,
                       bar_ts, base_session, ext_session, reason, spark, fetched_at)
                   VALUES %s
                   ON CONFLICT (symbol) DO UPDATE SET
                     kind=EXCLUDED.kind, label=EXCLUDED.label, leads=EXCLUDED.leads,
                     last=EXCLUDED.last, base=EXCLUDED.base, pct=EXCLUDED.pct,
                     bar_ts=EXCLUDED.bar_ts, base_session=EXCLUDED.base_session,
                     ext_session=EXCLUDED.ext_session, reason=EXCLUDED.reason,
                     spark=EXCLUDED.spark, fetched_at=EXCLUDED.fetched_at""",
                payload,
            )
    return len(payload)


def run_ext_hours_update(read=None) -> dict:
    """Read and store. `read` is fetch, or fetch_crypto in the hours only bitcoin trades."""
    result = (read or fetch)()
    stored = store(result)
    unresolved = [r["symbol"] for r in result.get("rows") or [] if r["pct"] is None]
    logger.info("[stable_ext] stored %d rows (base=%s, unresolved=%s)",
                stored, result.get("base_session"), unresolved)
    return {"stored": stored, "base_session": str(result.get("base_session")),
            "unresolved": unresolved, "quoted": result.get("quoted") or 0,
            "rate_limited": bool(result.get("rate_limited") or result.get("backing_off"))}
