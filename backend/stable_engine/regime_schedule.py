"""When the regime card's sessions get settled, written down once (R-IV.1604(c)1, build 16).

Three passes of the same labeller (`jobs.regime_job.run_nightly`), each from the server's own
calendar:

  * EVENING, 21:30 ET on a trading day D: targets the session BEFORE D (R-IV.1423(h)2 form (b)),
    because Polygon withholds a session for more than 6.1 h after its close.
  * PRE-OPEN, 08:45 ET on a trading day D: targets the last settled session, which at that hour
    is the session before D -- about 16.75 h after its close. Whether Polygon serves it that
    early is NOT known; every pass writes an audit row saying whether it did.
  * SATURDAY, 10:00 ET: targets the last settled session (Friday, or the week's last session),
    18 h after a 16:00 close. NOT "about 42 h" as my proposal said (that is Sunday 10:00), so it
    is no more certain to be served than the pre-open pass; if it is withheld, Monday's 08:45
    pass (64.75 h) is next. Its audit row measures it like the others.

The evening pass is unchanged. When a morning pass has already labelled its target, the evening
pass finds nothing after the newest labelled session and writes a `noop` audit row.

`next_settle_pass` answers the phone's "<session> settles <when>" line from this same table, so
the card and the scheduler cannot disagree.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Dict, Optional

EVENING_TIME = (21, 30)      # stable_jobs.REGIME_TIME reads this
PREOPEN_TIME = (8, 45)
PREOPEN_UNTIL = (9, 30)      # a pre-open pass not started by the open waits for the evening one
SATURDAY_TIME = (10, 0)
SATURDAY_UNTIL = (12, 0)

JOB_PREOPEN = "regime_preopen"   # the job_runs name; separate from regime_v1, so a morning pass
                                 # never marks the evening pass as done


def _cal():
    from stable_engine import market_calendar
    return market_calendar


def pass_due(now_et: datetime) -> Optional[str]:
    """'preopen' or 'saturday' when now (ET) is inside that pass's window, else None.

    A trading day the calendar cannot answer for is not one: UNKNOWN is not YES."""
    cal = _cal()
    hm = (now_et.hour, now_et.minute)
    d = now_et.date()
    if d.weekday() == 5:
        return "saturday" if SATURDAY_TIME <= hm < SATURDAY_UNTIL else None
    if d.weekday() < 5 and PREOPEN_TIME <= hm < PREOPEN_UNTIL:
        return "preopen" if cal.is_trading_day_or_none(d) is True else None
    return None


def _at(d: date, hm) -> datetime:
    return datetime.combine(d, time(*hm), tzinfo=_cal().MARKET_TZ)


def _target_on(d: date, kind: str) -> Optional[date]:
    """The session a pass on day d targets: the session before d for the evening and pre-open
    passes (d is a trading day), and the last session on or before Friday for Saturday's."""
    cal = _cal()
    if kind == "saturday":
        x = d - timedelta(days=1)
        for _ in range(10):
            if cal.is_trading_day_or_none(x) is True:
                return x
            x -= timedelta(days=1)
        return None
    return cal.previous_trading_day(d)


_WORDS = {"preopen": "morning", "saturday": "morning", "evening": "night"}


def next_settle_pass(session: date, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """The first scheduled pass AFTER `now` whose target is `session`, or None.

    Returns {"at": ISO datetime ET, "kind": "preopen"|"saturday"|"evening",
             "day": "YYYY-MM-DD", "words": "Sat morning" | "Mon night"}.
    A pass whose window has already started is past: once a morning pass has run and the
    session is still unsettled, the answer is that night's pass, which is when the next
    attempt really is."""
    cal = _cal()
    now = (now or datetime.now(cal.MARKET_TZ)).astimezone(cal.MARKET_TZ)
    d = session + timedelta(days=1)
    for _ in range(14):
        trading = cal.is_trading_day_or_none(d) is True
        candidates = []
        if d.weekday() == 5:
            candidates.append(("saturday", SATURDAY_TIME))
        if trading:
            candidates += [("preopen", PREOPEN_TIME), ("evening", EVENING_TIME)]
        for kind, hm in candidates:
            at = _at(d, hm)
            if at > now and _target_on(d, kind) == session:
                return {"at": at.isoformat(), "kind": kind, "day": d.isoformat(),
                        "words": "%s %s" % (d.strftime("%a"), _WORDS[kind])}
        d += timedelta(days=1)
    return None
