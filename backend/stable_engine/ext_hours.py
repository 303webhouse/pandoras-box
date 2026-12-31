"""What the markets do outside the stock market's hours: nine funds and bitcoin, each measured from
the stock close (4 PM ET; 1 PM ET on a listed half day, R-IV.1637(a)).

WHERE THE FUTURES WENT (R-IV.1690). Until 2026-12-29 this module read ten CME futures from Yahoo. Then
Yahoo closed them to readers who are not signed in: hourly prices up to an hour late, and no bar at all
for a request that spans seven days or less (Yahoo help SLN37732; yfinance issue 3208). The licence is the
exchange's, so it will not pass, and the hub signs in nowhere. Since 2026-12-06 the funds trade 23 hours a
day themselves, so FUNDS stand in the futures' places: SPY, QQQ, IWM and DIA for the four indexes, USO for
oil, GLD and SLV for gold and silver, UNG for natural gas, IEF for the 10-year note. A fund's PERCENT
follows its market closely; its PRICE is the fund's own and is never shown as the market's.

TWO SOURCES, ONE ROW. Yahoo's 5-minute bars cover 4:00 to 20:00 ET. In the overnight session (21:00 to
4:00) it has none, and the overnight line's reads of Unusual Whales stand in for them: SPY, QQQ and IWM
every five minutes, DIA, USO, GLD and IEF every ten (overnight_line.NIGHT_NAMES). Silver and natural gas
are not read at night and say so ("closed"). The reads are stored, so a restart loses nothing.

WHAT THE BASE IS. Day traders read "up 0.4%" as the move since the stock market closed, so every percent
is divided by the price AT THE CLOSE of the last completed regular session (base_session): in the regular
session that is YESTERDAY's close, from the close on it is today's.

    funds    the official daily close; the close of the 5-minute bar that ENDS at 16:00 (Yahoo labels bars
             by their start, so the one stamped 15:55) only when the daily frame skipped the session.
    bitcoin  trades 24/7 and has no close of its own: the close of ITS bar stamped 15:55 ET on the same
             session, so its percent is "since the stock market closed" like every other line. While
             nothing else trades (window_open False: 20:10 to 21:00 ET, weekends, holidays) it is read
             ALONE, one request on the same 360 s clock (fetch_crypto, R-IV.1649(c)1).

The base is worked out from the bars on EVERY read rather than stored, so a restart, a missed read or a
late bar cannot leave a stale one.

LATE, CLOSED OR CURRENT (R-IV.1646(c)2). A row is judged when it is SERVED, not when it was read: see
row_state(). `bar_ts` is the newest price's own time, never the fetch time.

LEVELS (R-IV.1635(e)2), for the four index funds: the night's range, yesterday's regular hours and today's
so far -- see night_window(), prior_rth_window() and compute_levels(). The stored table has no column for
them, so the loop holds the newest set in memory (levels_for()). After a restart there are none until the
first read, about two minutes later, at the weekend too (should_fetch).

YAHOO LOAD (R-IV.1635(e)3). One yf.download per read for the 5-minute bars (all symbols in one call;
yfinance itself sends one chart request per symbol inside it) every EXT_HOURS_REFRESH_SECONDS (360 s): 11
or 12 symbols outside the session, 13 in it, and at night, when the funds' bars stand still, bitcoin alone
(and the VIX from 3:15 ET). The funds' daily frame only when it is due (daily_due()). On a rate-limit
answer the loop BACKS OFF (note_rate_limit()) so the nightly run and the registered shadow keep their share.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from .market_calendar import CalendarHorizonError, is_trading_day, previous_trading_day

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")

#: R-IV.1690: symbol -> what it stands for. Order is display order.
FUNDS = {
    "SPY": "S&P 500", "QQQ": "Nasdaq 100", "IWM": "Russell 2000", "DIA": "Dow",
    "USO": "Crude oil", "IEF": "10Y note", "GLD": "Gold", "SLV": "Silver", "UNG": "Natural gas",
}
# Not a fund: stored with kind 'crypto' so nothing reads it as one.
CRYPTO = {"BTC-USD": "Bitcoin"}
#: Every row the loop keeps. The stored table still holds the ten futures' last rows; nothing serves them.
SHOWN = tuple(FUNDS) + tuple(CRYPTO)
# R-IV.1637(b)2: live credit, HYG against IEI, in the regular session only (the credit tile takes
# bitcoin's place then). They ride the SAME one yf.download as the funds, so they add no request.
# Held in memory (credit_now()), never stored: no column holds them and nothing records them.
CREDIT_SYMBOLS = ("HYG", "IEI")
# R-IV.1678: the VIX's own bars. Cboe publishes the index from 3:15 ET, six hours before the stock
# market opens (measured 2026-12-28 13:03Z: 55 bars from 08:15Z, the newest 15 minutes behind). It
# rides the SAME one yf.download while it is published, one symbol more; held in memory (vix_now()),
# never stored. VIX9D and VIX3M have no bar before 9:30, so there is no curve before the open.
VIX = "^VIX"
VIX_FROM = time(3, 15)
VIX_AFTER_CLOSE = timedelta(minutes=45)      # its last print is 15 minutes after the close; then Yahoo's delay
#: The four index funds that get the night's range and yesterday's regular-hours range.
LEVEL_SYMBOLS = ("SPY", "QQQ", "IWM", "DIA")
DATA_DELAY_MINUTES = 0     # Yahoo's fund bars run with the market (its futures ran ten minutes behind)
BAR_MINUTES = 5            # Yahoo's 5-minute bars, labelled by their START
SPARK_POINTS = 48          # sparkline resolution; the series is downsampled to at most this
CLOSE = time(16, 0)        # the ordinary close; a listed half day closes at 13:00 (close_time)
FALLBACK_SPAN = timedelta(minutes=15)   # how far before the close a missing base bar may fall back
RTH_OPEN = time(9, 30)
OVERNIGHT_FROM, OVERNIGHT_TO = time(21, 0), time(4, 0)      # where Yahoo has no bars (sessions.py)
NIGHT_HOLE = timedelta(minutes=60)      # longer than this without a read overnight: not a whole night

# Yahoo load (R-IV.1635(e)3). The daily frame (the funds' official closes) is re-read only when due:
# never more often than DAILY_MIN_GAP, and not at all once it holds every fund's close for the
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
    ET on a listed half day (Thu 2026-12-24, Fri 2026-11-27). The base is the price at THIS close."""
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


AFTER_LATE = timedelta(minutes=10)      # one more read after 20:00 ET, for the evening's last bars


def window_open(now: datetime) -> bool:
    """Does anything but bitcoin trade? False only while THE calendar says closed (sessions.session_at):
    20:10 to 21:00 ET, weekends, holidays and the evenings before them. A calendar that cannot answer
    counts as open: a read too many, never a dark screen."""
    from .sessions import CLOSED, session_at

    return session_at(now) != CLOSED or session_at(now - AFTER_LATE) != CLOSED


# ── what a row is at the moment it is served (R-IV.1646(c)2) ─────────────────────────────────
ROW_FRESH = timedelta(minutes=30)          # the newest bar's END is at most this old: "ok"
#: After a reopening the first price needs a trade, its bar and one read of the loop. Until then the
#: closing price is all there can be, so it is still "closed", never "late".
REOPEN_GRACE = timedelta(minutes=20)


def night_names() -> tuple:
    """The funds the overnight line reads between 21:00 and 4:00 ET; no other row has a price then."""
    from .overnight_line import NIGHT_NAMES

    return NIGHT_NAMES


def asleep(symbol: str | None, now: datetime) -> bool:
    """Is there no price to be late for? The market is closed, or it is the overnight session and
    nobody reads this fund then; and for REOPEN_GRACE after either."""
    from .sessions import CLOSED, OVERNIGHT, session_at

    if symbol in CRYPTO:
        return False
    quiet = (CLOSED,) if symbol in night_names() else (CLOSED, OVERNIGHT)
    return session_at(now) in quiet or session_at(now - REOPEN_GRACE) in quiet


def row_state(symbol: str | None, bar_ts: datetime | None, now: datetime) -> str:
    """"ok", "closed" or "stale" for a row at `now`, the moment it is served.

    ok      the newest bar ENDED at most 30 minutes ago
    closed  older than that, and it cannot be otherwise (asleep); bitcoin never closes
    stale   older than that while it should be trading, or a price that carries no time
    """
    if bar_ts is not None and now - (bar_ts + timedelta(minutes=BAR_MINUTES)) <= ROW_FRESH:
        return "ok"
    return "closed" if asleep(symbol, now) else "stale"


def should_fetch(now: datetime) -> bool:
    """Does the loop read everything now? In EVERY session, the regular one included (R-IV.1635(e)1), and
    once after a restart at any other hour, so that no screen stands empty for a weekend. Otherwise it reads
    bitcoin alone (fetch_crypto)."""
    return window_open(now) or _held["read_at"] is None


def minutes_late(bar_ts: datetime | None, fetched_at: datetime | None) -> float | None:
    """How old the newest price was when it was read: the fetch time minus the END of its bar (its
    start + 5 minutes), in minutes to one decimal; 0 while that bar is still running."""
    if bar_ts is None or fetched_at is None:
        return None
    end = bar_ts + timedelta(minutes=BAR_MINUTES)
    return max(0.0, round((fetched_at - end).total_seconds() / 60.0, 1))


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


def _bars(data, symbol: str, single: bool = False) -> pd.DataFrame:
    """close, high and low per 5-minute bar for one symbol, in ET, oldest first; empty without bars."""
    if data is None:
        return pd.DataFrame(columns=["close", "high", "low"], dtype=float)
    out = _high_low(data, symbol, single)
    out["close"] = _series(data, symbol, single)
    return out.dropna()[["close", "high", "low"]]


def _as_bar(t: datetime) -> datetime:
    """The start of the 5-minute bar a trade at `t` ends: a bar's time is its START. But never before the
    bell the trade came after, or the evening's first trades would count for the regular hours."""
    t = t.astimezone(ET)
    start, close = t - timedelta(minutes=BAR_MINUTES), datetime.combine(t.date(), close_time(t.date()), tzinfo=ET)
    return close if start < close <= t else start


def with_reads(bars: pd.DataFrame, reads) -> pd.DataFrame:
    """The overnight line's reads beside Yahoo's bars. `reads` is [(read_at, traded_at, price)]; each
    becomes a bar of one price (_as_bar). The same trade read twice is one bar, and Yahoo's own bar of the
    same start stands."""
    seen = {_as_bar(t): float(p) for _, t, p in reads or []}
    if not seen:
        return bars
    extra = pd.DataFrame({"close": list(seen.values())}, index=pd.DatetimeIndex(list(seen)))
    extra["high"] = extra["low"] = extra["close"]
    out = (extra if bars.empty else pd.concat([extra, bars])).sort_index(kind="stable")
    return out[~out.index.duplicated(keep="last")]


def night_window(now: datetime) -> tuple[datetime, datetime]:
    """The night the levels read: [the close of base_session(now), 9:30 ET of the next trading day), so
    after hours, the overnight session and the pre-market, across a weekend or a holiday too. In the
    regular session that is the night that ended this morning; from the close on, the one in progress."""
    from .market_calendar import next_trading_day

    session = base_session(now)
    return (datetime.combine(session, close_time(session), tzinfo=ET),
            datetime.combine(next_trading_day(session), RTH_OPEN, tzinfo=ET))


def night_hole(reads, end: datetime, now: datetime):
    """(from, to) of the longest stretch over NIGHT_HOLE of the overnight session before `end` that no
    read covers, or None. Only 21:00 to 4:00 ET needs reads: Yahoo's bars cover the rest. It goes by the
    time of the READ: a fund that did not trade for an hour was read all the same."""
    morning = end.date()
    start = datetime.combine(morning - timedelta(days=1), OVERNIGHT_FROM, tzinfo=ET)
    until = min(now.astimezone(ET), datetime.combine(morning, OVERNIGHT_TO, tzinfo=ET))
    worst, at = None, start
    for t in sorted(r.astimezone(ET) for r, _, _ in reads or [] if start <= r < until) + [until]:
        if t - at > NIGHT_HOLE and (worst is None or t - at > worst[1] - worst[0]):
            worst = (at, t)
        at = max(at, t)
    return worst


def _clock(t: datetime) -> str:
    return "%d:%02d %s" % (t.hour % 12 or 12, t.minute, "AM" if t.hour < 12 else "PM")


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


def compute_levels(bars: pd.DataFrame, now: datetime, reads=None) -> dict:
    """The night's range, yesterday's regular hours and today's so far for one fund, from its bars
    (_bars, with_reads). A bar counts when its START is inside the window.

      overnight_high/low/mid  the highest and lowest CLOSE of a 5-minute bar in night_window(now), and
                              halfway between. Closes, not the bars' highs and lows: outside the regular
                              hours those carry single odd prints. `overnight_complete` is False while
                              the night runs. A night with a hole (night_hole) has no range at all, with
                              the hours in `overnight_reason`: a range from part of a night is not served
      prior_rth_high/low      the highest bar HIGH and the lowest bar LOW in prior_rth_window(now)
      today_rth_high/low      the same for today's regular hours so far, for RANGE USED (None outside them)

    A window with no bars gives None with a reason, never a zero.
    """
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
        "today_rth_high": None, "today_rth_low": None, "today_rth_bars": 0,
    }

    def within(a, b):
        return bars[(bars.index >= a) & (bars.index < b)] if not bars.empty else bars

    night, hole = within(n_start, n_end), night_hole(reads, n_end, now)
    if night.empty:
        out["overnight_reason"] = "no price since the %s close" % session
    elif hole:
        out.update(overnight_complete=False,
                   overnight_reason="no prices from %s to %s ET" % (_clock(hole[0]), _clock(hole[1])))
    else:
        hi, lo = float(night["close"].max()), float(night["close"].min())
        out.update(overnight_high=round(hi, 4), overnight_low=round(lo, 4),
                   overnight_mid=round((hi + lo) / 2.0, 4), overnight_bars=int(len(night)))
    rth = within(r_start, r_end)
    if rth.empty:
        out["prior_rth_reason"] = "no bars in the %s regular session" % session
    else:
        out.update(prior_rth_high=round(float(rth["high"].max()), 4),
                   prior_rth_low=round(float(rth["low"].min()), 4), prior_rth_bars=int(len(rth)))
    t_start, t_end = today_rth_window(now)
    if t_start is not None:
        today = within(t_start, t_end)
        if not today.empty:
            out.update(today_rth_high=round(float(today["high"].max()), 4),
                       today_rth_low=round(float(today["low"].min()), 4), today_rth_bars=int(len(today)))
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


def compute_rows(intra, daily, now: datetime, only=None, held=None, reads=None) -> dict:
    """Pure: build the stored rows from a 5-minute prepost frame and a daily frame.

    Separated from the fetch so it can be exercised on recorded frames. `held` is {fund: _bars} of an
    earlier read, used for a fund this frame does not hold (at night the funds are not asked for);
    `reads` is {fund: [(read_at, traded_at, price)]}, the overnight line's own.
    `levels` maps LEVEL_SYMBOLS to compute_levels(); it is not stored (no column holds it).
    `only` keeps the read to those symbols, with no levels (fetch_crypto).
    """
    session = base_session(now)
    close_at = datetime.combine(session, close_time(session), tzinfo=ET)
    rows, levels = [], {}
    for sym in SHOWN:
        if only is not None and sym not in only:
            continue
        kind, label = ("crypto", CRYPTO[sym]) if sym in CRYPTO else ("fund", FUNDS[sym])
        bars = _bars(intra, sym)
        if bars.empty and held:
            bars = held.get(sym, bars)
        bars = with_reads(bars, (reads or {}).get(sym))
        c = bars["close"]
        if c.empty:
            rows.append(_row(sym, kind, label, None, None, None, None, session, "the vendor returned no bars"))
            continue
        official = _daily_close(daily, sym, session) if daily is not None and sym in FUNDS else None
        base = official or _bar_close_at_close(c, session)
        after = c[c.index >= close_at]
        if after.empty:
            # Nothing traded since the close yet: the price IS the close, with the time of its own bar.
            before = c[c.index.date == session]
            last, at = (base, before.index[-1]) if base and not before.empty else (float(c.iloc[-1]), c.index[-1])
        else:
            last, at = float(after.iloc[-1]), after.index[-1]
        rows.append(_row(sym, kind, label, None, last, base, at.to_pydatetime().astimezone(timezone.utc), session,
                         None if base else "no price at the %s %s close to measure from" % (session, close_words(session)),
                         ext_session=_ext_session(at, session) if kind == "fund" and not after.empty else None,
                         spark=_spark(c, base, close_at) if base else []))
        if sym in LEVEL_SYMBOLS and only is None:
            levels[sym] = dict(compute_levels(bars, now, (reads or {}).get(sym)), prior_rth_close=base)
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
#: The funds' bars of the last read that asked for them: at night Yahoo has nothing newer.
_held: dict = {"session": None, "read_at": None, "bars": {}}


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
    lacks any fund's close for this session, or when it was read less than DAILY_SETTLE_DELAY after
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
    if any(_daily_close(frame, s, session) is None for s in FUNDS):
        return True
    return at < datetime.combine(session, close_time(session), tzinfo=ET) + DAILY_SETTLE_DELAY


def _answered(frame, syms: list) -> int:
    """How many of `syms` came back with at least one close."""
    return 0 if frame is None else sum(not _series(frame, s, False).empty for s in syms)


def _download(yf, syms: list, **kw):
    """One yf.download call for `syms` (all of them in the one call). Returns (frame or None,
    rate_limited).

    R-IV.1658(c): from yfinance 1.4.0 a refused symbol is an empty column and a log line; nothing a
    caller can read says why. So with no reason given, an answer with fewer than half its symbols is
    taken as a refusal too: the caller keeps what it holds and backs off. (Every read asks for at
    least five days, so an ordinary answer is never empty, on a holiday or at the weekend either; and
    nothing asks for a CME future, which is, module docstring.)"""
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
        got = _answered(frame, syms)
        if got * 2 < len(syms):
            logger.warning("[stable_ext] %d of %d symbols came back: taken as a refusal", got, len(syms))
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


def _night_held(now: datetime, session) -> bool:
    """Are the funds' bars left out of this read? In the overnight session only, once a read made after
    Yahoo's last bar (20:00 ET) holds them for the same base session."""
    from .sessions import CLOSED, OVERNIGHT, session_at

    return (session_at(now) == OVERNIGHT and _held["session"] == session and _held["read_at"] is not None
            and session_at(_held["read_at"]) in (CLOSED, OVERNIGHT))


def request_plan(now: datetime, cache: dict | None = None) -> dict:
    """What one read will ask Yahoo for: the 5-minute symbols, and whether the daily frame is
    due (and for which symbols). Exposed so the hourly count can be checked without a fetch."""
    from .sessions import REGULAR, session_at

    try:
        session = base_session(now)
    except CalendarHorizonError:
        session = None
    funds = [] if _night_held(now, session) else list(FUNDS)
    intra = (funds + list(CRYPTO) + (list(CREDIT_SYMBOLS) if session_at(now) == REGULAR else [])
             + ([VIX] if vix_hours(now) else []))
    daily = list(FUNDS) if (session is not None and daily_due(now, session, cache)) else []
    return {"intraday": intra, "daily": daily}


def night_reads(session, now: datetime) -> dict:
    """{fund: [(read_at, traded_at, price)]} of the overnight line since the close, oldest first. A
    database that cannot answer costs the night's prices, never the read."""
    from . import overnight_line

    try:
        return overnight_line.reads_since(datetime.combine(session, close_time(session), tzinfo=ET))
    except Exception as e:  # noqa: BLE001
        logger.warning("[stable_ext] the night's reads could not be read: %s", type(e).__name__)
        return {}


def fetch(now: datetime | None = None, yf=None) -> dict:
    """One read: the 5-minute bars (extended hours) for every symbol in ONE yf.download call,
    and the funds' daily frame only when daily_due(). Nothing at all while backing off from a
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
    if not limited:
        note_clear()
    if intra is None or getattr(intra, "empty", True):
        # Keep the last stored reading (with its honest age) rather than blanking it.
        return {"rows": [], "base_session": None, "fetched_at": now}
    if FUNDS.keys() & set(plan["intraday"]):
        got = {s: _bars(intra, s) for s in FUNDS}
        # A fund that came back empty keeps the bars it had rather than going dark.
        _held.update(session=session, read_at=now, bars={s: b if not b.empty else _held["bars"].get(s, b)
                                                         for s, b in got.items()})
    out = compute_rows(intra, _daily_cache["frame"], now, held=_held["bars"], reads=night_reads(session, now))
    out["fetched_at"] = now
    _levels.update(out["levels"])
    _levels_at = now
    if CREDIT_SYMBOLS[0] in plan["intraday"]:
        _credit.clear()
        _credit.update(compute_credit(intra, now))
    got = compute_vix(intra, now) if VIX in plan["intraday"] else None
    if got:
        _vix.clear()
        _vix.update(got)
    return out


def fetch_crypto(now: datetime | None = None, yf=None) -> dict:
    """R-IV.1649(c)1: bitcoin alone, for the hours nothing else trades (window_open False). ONE
    request. Its row is the only one that can move then, and the only one this returns, so store()
    leaves the others with their own prices and ages; the levels, the daily frame, live credit and
    the funds' bars are not touched. A rate-limit answer backs the loop off as in fetch()."""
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
    intra, limited = _download(yf, list(CRYPTO), period="5d", interval="5m", prepost=True,
                               auto_adjust=True, group_by="ticker", progress=False, threads=False,
                               actions=False)
    if limited:
        return dict(empty, rate_limited=True, backoff_until=note_rate_limit(now))
    note_clear()
    if intra is None or getattr(intra, "empty", True):
        return empty
    return dict(compute_rows(intra, None, now, only=CRYPTO), fetched_at=now)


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
            "unresolved": unresolved,
            "rate_limited": bool(result.get("rate_limited") or result.get("backing_off"))}
