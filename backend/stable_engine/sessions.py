"""THE session calendar — which session an instant falls in. R-IV.566(e)3.

Five answers, and they are a vocabulary rather than a boolean:

    regular       09:30-16:00 ET on a session (09:30-13:00 on a listed half day)
    pre_market    04:00-09:30 ET on a session
    after_hours   16:00-20:00 ET on a session (13:00-20:00 on a half day)
    overnight     21:00-04:00 ET, belonging to the trading date it LEADS INTO (R-IV.1611(c))
    closed        20:00-21:00 ET, and every minute not named above

OVERNIGHT (R-IV.1611(c)1-2). US stocks now trade through the night, so "closed" from 20:00 to
04:00 was telling the River and every agent that nothing trades while it does. The night belongs
to the next trading date: 21:00 Sunday is overnight when Monday trades, 21:00 Friday is closed
(Saturday does not trade), and the night before a holiday is closed. The 00:00-04:00 half of a
night is overnight exactly when that same date trades. Built as ruled; whether every venue
follows the holiday-eve rule is not modelled.

WHY THIS MODULE EXISTS. There were already two `is_rth` implementations that did not
agree. `jobs/stable_jobs.is_rth` reads `dt.hour` straight off whatever it is handed
and calls holidays "best-effort", so it answers on a UTC datetime as though it were
ET and says a Thanksgiving 10:00 is a trading session.
`integrations/uw_governor._is_rth` converts properly and consults the holiday
calendar. A signal tagged by the first and a quota gated by the second would disagree
about the same minute, and the River's whole drop/hold policy (R-IV.565) keys on this
answer -- an intraday signal is dropped or kept on it.

So: one author, built on `market_calendar`, which holds holidays as DATA with a loud
failure past its horizon rather than a computed rule that answers confidently for any
year.

FAILING SAFE MEANS DIFFERENT THINGS TO DIFFERENT CALLERS, so this module does not
choose for them. It returns `None` when the calendar cannot answer, and each caller
says what that means: the governor fails OPEN (gating a live caller on a calendar
error turns a data problem into an outage), while a signal tagger should fail to
`closed`-or-unknown rather than silently claim a session.

HALF DAYS (R-IV.1611(c)3): the regular session ends at `market_calendar.session_close`, 13:00
on a listed half day. After-hours still runs to 20:00 on those days -- whether the venues end
their late session earlier is not modelled.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

REGULAR = "regular"
PRE_MARKET = "pre_market"
AFTER_HOURS = "after_hours"
OVERNIGHT = "overnight"
CLOSED = "closed"

SESSIONS = (REGULAR, PRE_MARKET, AFTER_HOURS, OVERNIGHT, CLOSED)

# The boundaries, in ET. Inclusive of the open, exclusive of the close, so 16:00:00
# is the first instant of after-hours and never both.
PRE_MARKET_OPEN = time(4, 0)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
AFTER_HOURS_CLOSE = time(20, 0)
OVERNIGHT_OPEN = time(21, 0)       # 20:00-21:00 ET is closed; 21:00 opens the next date's night


def to_et(instant: datetime) -> datetime:
    """The instant on the exchange's clock.

    A NAIVE datetime is read as UTC, because that is what this database stores: ten
    of the twelve timestamp columns on `signals` are `timestamp without time zone`
    holding UTC-naive values. Reading them as local is the RV1 defect itself, and a
    helper that repeated it here would tag every overnight signal with the wrong
    session.
    """
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(ET)


def session_at(instant: Optional[datetime]) -> Optional[str]:
    """Which session the instant falls in, or None when it cannot be decided.

    None means the calendar could not answer -- past its stated horizon, or no
    instant at all. It is NOT `closed`: "the market was shut" and "nobody knows" are
    different claims, and a tagger that collapses them would drop a signal on the
    strength of a missing answer.
    """
    if instant is None:
        return None
    try:
        et = to_et(instant)
        from stable_engine.market_calendar import is_trading_day_or_none, session_close

        t = et.time()
        if t >= OVERNIGHT_OPEN:
            # The evening half of a night belongs to TOMORROW's trading date.
            lead = is_trading_day_or_none(et.date() + timedelta(days=1))
            if lead is None:
                return None
            return OVERNIGHT if lead else CLOSED
        trading = is_trading_day_or_none(et.date())
        if trading is None:
            return None
        if not trading:
            return CLOSED
        if t < PRE_MARKET_OPEN:
            return OVERNIGHT                   # the morning half of tonight's (= today's) night
        close = session_close(et.date()) or REGULAR_CLOSE
    except Exception:  # noqa: BLE001
        return None
    if REGULAR_OPEN <= t < close:
        return REGULAR
    if t < REGULAR_OPEN:
        return PRE_MARKET
    if t < AFTER_HOURS_CLOSE:
        return AFTER_HOURS
    return CLOSED                              # 20:00-21:00 ET


def trade_date_of(instant: Optional[datetime]) -> Optional[date]:
    """The trading date a session instant belongs to, or None when it is in no session.

    Overnight after 21:00 ET carries the NEXT day's date (R-IV.1611(c)2); every other session
    carries its own ET date. Closed and unanswerable instants have none.
    """
    s = session_at(instant)
    if s is None or s == CLOSED:
        return None
    d = to_et(instant).date()
    if s == OVERNIGHT and to_et(instant).time() >= OVERNIGHT_OPEN:
        return d + timedelta(days=1)
    return d


def in_regular_minutes(instant: datetime, *, close_minute: bool = True) -> bool:
    """THE regular-hours test for the jobs that used to keep their own weekday clocks.

    R-IV.1611(c)3: `stable_jobs.is_rth`, `hermes_session.in_rth` and
    `job_status.is_market_hours` all read this, so they gain the holiday calendar and the half
    days and stop disagreeing with `session_at`. Their DECISIONS keep their old edges:

      * the open is inclusive (09:30:00 is in);
      * the CLOSE MINUTE is in -- all three compared `hour*60+minute <= 16*60` (or the time
        `<= 16:00`), so a tick at 16:00:xx still counts. `close_minute=False` keeps only the
        instant 16:00:00 itself, which is what `hermes_session.in_rth`'s `time <= 16:00` meant.

    A naive datetime is read as ET wall-clock time here, because that is what these three
    callers were handed (`now_et()`); the UTC reading belongs to `session_at`'s stored rows.
    Returns a plain bool. When the calendar cannot answer (past its horizon), it falls back to
    the weekday 09:30-16:00 window the three callers used before -- `calendar_health` already
    warns 60 days ahead, and a job that silently stopped running in 2028 would be worse.
    """
    et = instant.replace(tzinfo=ET) if instant.tzinfo is None else instant.astimezone(ET)
    t = et.time().replace(tzinfo=None)
    try:
        from stable_engine.market_calendar import is_trading_day_or_none, session_close

        trading = is_trading_day_or_none(et.date())
        close = session_close(et.date()) if trading else None
    except Exception:  # noqa: BLE001
        trading = None
        close = None
    if trading is None:                       # unanswerable: the old weekday clock
        trading, close = et.weekday() < 5, REGULAR_CLOSE
    if not trading or close is None:
        return False
    if REGULAR_OPEN <= t < close:
        return True
    if close_minute:
        return (t.hour, t.minute) == (close.hour, close.minute)
    return t == close


def is_rth(instant: Optional[datetime]) -> Optional[bool]:
    """True only during a regular session. None when the calendar cannot answer.

    Tri-state on purpose: a caller that needs a boolean must say which way an
    unreadable calendar falls, rather than inheriting whichever way this module
    happened to round.
    """
    s = session_at(instant)
    return None if s is None else s == REGULAR


def is_outside_regular_hours(instant: Optional[datetime]) -> Optional[bool]:
    """The question R-IV.565's drop/hold policy actually asks."""
    s = session_at(instant)
    return None if s is None else s != REGULAR


def envelope_session_fields(instant: Optional[datetime] = None) -> dict:
    """The current session, as a market-hours feed's read envelope carries it.

    `market_session` is the five-word vocabulary above. `session` is the two-word
    one the Agora health dot already reads ('open' | 'closed'): a feed that only
    runs in regular hours is correctly quiet in pre-market and after-hours alike,
    so both read 'closed' there. None stays None -- an unreadable calendar is not
    a closed market, and the screen falls through to its age test on it.
    """
    now = instant or datetime.now(timezone.utc)
    s = session_at(now)
    out = {
        "market_session": s,
        "session": None if s is None else ("open" if s == REGULAR else "closed"),
    }
    # R-IV.1611(e)2 (build 20): outside the regular session the pages name the DATE of the close
    # they are showing and of the next open, from the calendar -- never "today", never their own
    # clock. Additive; None when the calendar cannot answer.
    if s is not None and s != REGULAR:
        out["last_close_date"] = _iso_or_none(_last_close_date, now)
        out["next_regular_open"] = _iso_or_none(next_regular_open, now)
    return out


def _iso_or_none(fn, now):
    try:
        v = fn(now)
    except Exception:  # noqa: BLE001 -- past the calendar's horizon: no date, said by None
        return None
    return v.isoformat() if v is not None else None


def _last_close_date(instant: datetime) -> Optional[date]:
    """The trading date of the last regular close at or before `instant`."""
    from .market_calendar import last_settled_session
    return last_settled_session(instant)


def next_regular_open(instant: datetime) -> Optional[datetime]:
    """The next 09:30 ET regular open strictly after `instant` (a half day still opens 09:30)."""
    from .market_calendar import is_trading_day, next_trading_day
    et = to_et(instant)
    d = et.date()
    if is_trading_day(d) and et.time() < REGULAR_OPEN:
        return datetime.combine(d, REGULAR_OPEN, tzinfo=ET)
    return datetime.combine(next_trading_day(d), REGULAR_OPEN, tzinfo=ET)
