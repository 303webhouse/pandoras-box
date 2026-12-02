"""NYSE market calendar for capture-job gating (R-IV.1524(f), R-IV.1529(c), R-IV.1534, R-IV.1536).

ONE CALENDAR, NOT TWO. All jobs that need to know whether the market is open and when it closes
read from here. ``scripts/f_export.py`` imports ``EARLY_CLOSE_DATES`` and ``MARKET_HOLIDAYS``
from here (see R-IV.1529(c) and R-IV.1536(f) for the f_export proposal).

SOURCE OF DATES: NYSE Holiday Schedule, https://www.nyse.com/markets/hours-calendars
Full closures are the nine standard NYSE holidays observed each year. Early closes (13:00 ET) are
the day after Thanksgiving and Christmas Eve, when each falls on a weekday that is not itself a
holiday. Dates are listed through 31 December 2027; see CALENDAR_LAST_DATE and
calendar_expiry_state().

R-IV.1536(e): 2027-12-31 is NOT an NYSE holiday.
R-IV.1536(g): past CALENDAR_LAST_DATE both quote jobs fall back to the weekday rule; /health
carries a warning 60 calendar days before the list ends and an expiry notice after.
"""

from __future__ import annotations

from datetime import date, time, timedelta
from typing import Optional

# ---------------------------------------------------------------------------
# NYSE full closures (the market is closed all day)
# ---------------------------------------------------------------------------
#
# Source: NYSE Holiday Schedule 2026–2027.
# https://www.nyse.com/markets/hours-calendars
#
# Holiday          2026                  2027
# New Year's Day   Thu 2026-01-01        Fri 2027-01-01
# MLK Day          Mon 2026-01-19        Mon 2027-01-18
# Presidents Day   Mon 2026-02-16        Mon 2027-02-15
# Good Friday      Fri 2026-04-03        Fri 2027-04-02  (Easter: 2026-04-05, 2027-04-25)
# Memorial Day     Mon 2026-05-25        Mon 2027-05-31
# Juneteenth       Fri 2026-06-19        Fri 2027-06-18  (Jun 19 is Sat in 2027; observed prior Fri)
# Independence Day Fri 2026-07-03        Mon 2027-07-05  (Jul 4 is Sat in 2026, Sun in 2027)
# Labor Day        Mon 2026-09-07        Mon 2027-09-06
# Thanksgiving     Thu 2026-11-26        Thu 2027-11-25
# Christmas        Fri 2026-12-25        Fri 2027-12-24  (Dec 25 is Sat in 2027; observed prior Fri)

MARKET_HOLIDAYS: frozenset[date] = frozenset({
    # 2026
    date(2026,  1,  1),  # New Year's Day
    date(2026,  1, 19),  # Martin Luther King Jr. Day
    date(2026,  2, 16),  # Presidents Day (Washington's Birthday)
    date(2026,  4,  3),  # Good Friday
    date(2026,  5, 25),  # Memorial Day
    date(2026,  6, 19),  # Juneteenth National Independence Day
    date(2026,  7,  3),  # Independence Day (observed; Jul 4 is Saturday)
    date(2026,  9,  7),  # Labor Day
    date(2026, 11, 26),  # Thanksgiving Day
    date(2026, 12, 25),  # Christmas Day
    # 2027
    date(2027,  1,  1),  # New Year's Day
    date(2027,  1, 18),  # Martin Luther King Jr. Day
    date(2027,  2, 15),  # Presidents Day (Washington's Birthday)
    date(2027,  4,  2),  # Good Friday
    date(2027,  5, 31),  # Memorial Day
    date(2027,  6, 18),  # Juneteenth (observed; Jun 19 is Saturday)
    date(2027,  7,  5),  # Independence Day (observed; Jul 4 is Sunday)
    date(2027,  9,  6),  # Labor Day
    date(2027, 11, 25),  # Thanksgiving Day
    date(2027, 12, 24),  # Christmas Day (observed; Dec 25 is Saturday)
    # NOTE: 2027-12-31 is NOT a holiday (R-IV.1536(e)).
})

# ---------------------------------------------------------------------------
# NYSE early closes (market closes at 13:00 ET instead of 16:00 ET)
# ---------------------------------------------------------------------------
#
# The day after Thanksgiving (Black Friday) and Christmas Eve, when each falls
# on a weekday that is not itself a holiday. All at 13:00 ET.
#
# Holiday            2026                   2027
# Day after T'giving Fri 2026-11-27         Fri 2027-11-26
# Christmas Eve      Thu 2026-12-24         (2027-12-24 is the observed Christmas — full closure)

EARLY_CLOSE_ET = time(13, 0)   # the only early-close time NYSE uses
SESSION_CLOSE_ET = time(16, 0)  # normal session close

EARLY_CLOSE_DATES: frozenset[date] = frozenset({
    date(2026, 11, 27),  # Day after Thanksgiving 2026
    date(2026, 12, 24),  # Christmas Eve 2026
    date(2027, 11, 26),  # Day after Thanksgiving 2027
    # 2027-12-24 is the observed Christmas Day — FULL CLOSURE, not an early close.
})

# ---------------------------------------------------------------------------
# Calendar expiry tracking (R-IV.1536(g))
# ---------------------------------------------------------------------------

#: Last date explicitly listed above. Past this date both jobs fall back to the
#: weekday rule, and /health reports the calendar state.
CALENDAR_LAST_DATE: date = date(2027, 12, 31)

#: How many calendar days before CALENDAR_LAST_DATE /health starts warning.
CALENDAR_WARNING_DAYS = 60


def calendar_expiry_state(today: Optional[date] = None) -> str:
    """'ok', 'warning', or 'expired'.

    'warning'  — within CALENDAR_WARNING_DAYS of the last listed date.
    'expired'  — today is past CALENDAR_LAST_DATE; the jobs fall back to weekday rule.
    """
    if today is None:
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date()
    if today > CALENDAR_LAST_DATE:
        return "expired"
    if (CALENDAR_LAST_DATE - today).days <= CALENDAR_WARNING_DAYS:
        return "warning"
    return "ok"


def calendar_health(today: Optional[date] = None) -> dict:
    """The /health block (R-IV.1536(g), R-IV.1554(d)1). Never degrades /health by itself."""
    if today is None:
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date()
    state = calendar_expiry_state(today)
    days_left = (CALENDAR_LAST_DATE - today).days
    message = None
    if state == "warning":
        message = (f"market calendar ends {CALENDAR_LAST_DATE.isoformat()}, {days_left} days left: "
                   "add the next year's holidays and early closes to backend/jobs/market_calendar.py")
    elif state == "expired":
        message = (f"market calendar EXPIRED after {CALENDAR_LAST_DATE.isoformat()}: the quote jobs "
                   "use the weekday rule and will try to capture on holidays")
    return {
        "state": state,
        "last_date": CALENDAR_LAST_DATE.isoformat(),
        "days_left": days_left,
        "message": message,
    }


# ---------------------------------------------------------------------------
# Convenience query functions
# ---------------------------------------------------------------------------

def is_market_holiday(d: date) -> bool:
    """True when the NYSE is fully closed (d is in MARKET_HOLIDAYS)."""
    return d in MARKET_HOLIDAYS


def early_close_time(d: date) -> Optional[time]:
    """The early-close time (13:00 ET) if `d` is an early-close day, else None."""
    return EARLY_CLOSE_ET if d in EARLY_CLOSE_DATES else None


def is_trading_day(d: date) -> bool:
    """True when the market is open (even if only until 13:00 ET)."""
    return d.weekday() < 5 and d not in MARKET_HOLIDAYS


def session_close(d: date) -> Optional[time]:
    """The close time for trading day `d`, or None if the market is closed.

    Returns:
        time(13, 0)  on an early-close day
        time(16, 0)  on a normal trading day
        None         on a full closure or weekend
    """
    if not is_trading_day(d):
        return None
    ec = early_close_time(d)
    return ec if ec is not None else SESSION_CLOSE_ET


def in_market_hours(dt_et) -> bool:
    """True when the market is open at this ET datetime.

    Uses the calendar: returns False on a holiday, before 09:30, and at or
    after the session close (13:00 on early-close days, 16:00 otherwise).
    """
    from datetime import time as _time
    d = dt_et.date()
    if not is_trading_day(d):
        return False
    t = dt_et.time().replace(tzinfo=None)
    close = session_close(d)
    return _time(9, 30) <= t < close
