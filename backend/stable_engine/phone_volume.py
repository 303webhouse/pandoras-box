"""VOLUME for the time of day (R-IV.1674, 1676(f)): how busy SPY, QQQ and IWM are today, on the phone's LEVELS.

THE FIGURE  the shares traded so far today, over what an average day has traded by this minute. 1.0 is a
normal day.

    so far today   Yahoo's daily bar of the running day, its running count;
    an average day the mean of the last 20 full sessions, from the same daily bars, times
    by this minute the usual share of a day that has traded by now: from 4:00 on
                   data/volume_share_by_minute.json (measured once from 62 sessions of another
                   vendor's minute bars), and before that the night (COUNT.night).

WHY NOT YAHOO'S OWN 5-MINUTE BARS. They hold shares that never traded: on some days they add up to almost
twice the day's volume (measured 2026-12-25, report 20261225-0838Z). The daily bars are sound.

WHAT THE RUNNING COUNT IS WAS MEASURED, NOT ASSUMED (COUNT below): 75 reads through Mon 2026-12-28 against
the minute bars of the same day (report 20261231-0610Z). It is not late, it holds the pre-market from 4:00,
and it is ahead of the minute bars by one fixed number of shares all day: SPY 315, QQQ 834, IWM 61 thousand.
That is the night, which begins at 20:00 ET the evening before. So the night is ADDED to the share, not
multiplied: early in the day it weighs most. Left out, QQQ would read a sixth too high at 9:45.

HOW FAR THE NIGHT CAN MISLEAD. It is one Monday's night over an average day. SPY's was a usual one: the
middle of ten nights in December is 324 thousand by 4:00, from 152 to 443. A night half as busy or half as
busy again moves SPY's figure by 3% at 9:45 and QQQ's by 7%; by noon by 1% and 2%. The page shows one
decimal. While COUNT is None the hub reads nothing and shows nothing.

  * a half day has nothing to be compared with: no figure on one, and none of them in the average;
  * nothing before 9:45 ET, where a minute more or less changes the figure by a fifth;
  * nothing under 0.3: so little is a fault of the source and not of the market.

YAHOO LOAD: three small requests every ten minutes of a full session, about 120 a day. Never while the
futures loop is backing off from a rate limit, and a limit met here starts that same back-off. Held in
process memory, never stored. Display only.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
UTC = timezone.utc
FUNDS = ("SPY", "QQQ", "IWM")
OPEN, CLOSE, FIRST = dtime(9, 30), dtime(16, 0), dtime(9, 45)
SESSIONS, MIN_SESSIONS = 20, 10
EVERY, FRESH = timedelta(minutes=10), timedelta(minutes=25)
LEAST = 0.3
SHARES = Path(__file__).resolve().parent.parent / "data" / "volume_share_by_minute.json"


class Count(NamedTuple):
    """What Yahoo's running count is. `start`: "regular" (from 9:30) or "with_premarket" (from 4:00).
    `night`: the share of an average day that trades before 4:00, which the count holds from the start."""
    start: str
    behind_min: float
    night: Dict[str, float]


#: Measured on Mon 2026-12-28 (R-IV.1688): the night's shares over the average day of the 30 sessions before.
#: SPY 0.315 of 50.7 million, QQQ 0.834 of 42.0, IWM 0.061 of 22.3.
COUNT: Optional[Count] = Count("with_premarket", 0.0, {"SPY": 0.0063, "QQQ": 0.0199, "IWM": 0.0027})

_state: Dict[str, Any] = {"tried_at": None, "at": None, "days": {}}
_shares: Dict[str, Dict[str, List[float]]] = {}


# ── the arithmetic (pure) ───────────────────────────────────────────────────────────────────

def _is_full(d: date) -> Optional[bool]:
    """A full regular session: True, a half day or no session: False, past the calendar: None."""
    from stable_engine import market_calendar as mc
    try:
        return bool(mc.is_trading_day(d)) and not mc.early_close_time(d)
    except Exception:                                               # noqa: BLE001
        return None


def shares() -> Dict[str, Dict[str, List[float]]]:
    if not _shares:
        _shares.update(json.loads(SHARES.read_text(encoding="utf-8"))["funds"])
    return _shares


def share_by(marks: Dict[str, Sequence[float]], start: str, minutes: float) -> Optional[float]:
    """The usual share of a day traded `minutes` after the open, straight between two 5-minute marks. The marks
    stand at the END of each 5 minutes; at the open itself the pre-market is all there is."""
    line = marks[start]
    before = marks["with_premarket"][0] - marks["regular"][0] if start == "with_premarket" else 0.0
    if minutes < 0:
        return before or None
    at = minutes / 5.0
    if at >= len(line):
        return line[-1]
    k = int(at)
    lo = before if k == 0 else line[k - 1]
    return lo + (line[k] - lo) * (at - k)


def average_day(days: Sequence[Tuple[date, float]], today: date) -> Optional[float]:
    """The mean of the last 20 full sessions before `today`; None with fewer than ten."""
    past = [v for d, v in sorted(days, reverse=True) if d < today and v > 0 and _is_full(d) is True][:SESSIONS]
    return sum(past) / len(past) if len(past) >= MIN_SESSIONS else None


def times_normal(sym: str, days: Sequence[Tuple[date, float]], at: datetime, count: Count) -> Optional[float]:
    et = at.astimezone(ET)
    today = et.date()
    if not (FIRST <= et.time() < CLOSE) or _is_full(today) is not True:
        return None
    so_far = next((v for d, v in days if d == today), None)
    usual = average_day(days, today)
    minutes = (et - datetime.combine(today, OPEN, tzinfo=ET)).total_seconds() / 60.0 - count.behind_min
    part = share_by(shares()[sym], count.start, minutes)
    if not so_far or not usual or not part:
        return None
    x = so_far / (usual * (part + count.night.get(sym, 0.0)))
    if x < LEAST:
        logger.warning("[phone_volume] %s at %.2f of a normal day by %s: not shown", sym, x, et.time())
        return None
    return round(x, 2)


# ── the read ────────────────────────────────────────────────────────────────────────────────

def due(now: datetime) -> bool:
    if COUNT is None:
        return False
    et = now.astimezone(ET)
    tried = _state["tried_at"]
    if _is_full(et.date()) is not True or not (FIRST <= et.time() < CLOSE) or (tried is not None and now - tried < EVERY):
        return False
    try:
        from stable_engine import ext_hours
        return not ext_hours.backoff_active(now)
    except Exception:                                               # noqa: BLE001
        return True


def days_of(frame, sym: str) -> List[Tuple[date, float]]:
    try:
        sub = frame[sym] if getattr(frame.columns, "nlevels", 1) > 1 else frame
        s = sub["Volume"].dropna()
    except Exception:                                               # noqa: BLE001
        return []
    return [(i.date() if hasattr(i, "date") else i, float(v)) for i, v in s.items()]


def fetch(now: Optional[datetime] = None, yf=None) -> bool:
    """Blocking: the caller runs it in a thread. A failed read keeps what is held until it is old."""
    now = now or datetime.now(UTC)
    _state["tried_at"] = now
    from stable_engine import ext_hours
    if yf is None:
        import yfinance as yf
    frame, limited = ext_hours._download(yf, list(FUNDS), period="2mo", interval="1d", auto_adjust=False, actions=False,
                                         group_by="ticker", progress=False, threads=True)
    if limited:
        ext_hours.note_rate_limit(now)
        return False
    days = {s: days_of(frame, s) for s in FUNDS} if frame is not None else {}
    if not any(days.values()):
        return False
    _state.update(at=now, days=days)
    return True


def current(now: Optional[datetime] = None) -> Dict[str, float]:
    """{SPY: 1.4, ...}: what the held read said when it was made. Memory only."""
    now = now or datetime.now(UTC)
    at = _state["at"]
    if COUNT is None or at is None or now - at > FRESH or now.astimezone(ET).time() >= CLOSE:
        return {}
    got = {s: times_normal(s, _state["days"].get(s) or [], at, COUNT) for s in FUNDS}
    return {s: x for s, x in got.items() if x is not None}


def reset_for_tests() -> None:
    _state.update(tried_at=None, at=None, days={})
