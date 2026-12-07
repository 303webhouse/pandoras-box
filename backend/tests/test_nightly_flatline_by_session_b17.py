"""Build 17 (R-IV.1604(c)2, bound corrected in report 20261207-1525Z): the nightly feed is DEAD
only when the session its newest snapshot scored is older than the session BEFORE the last
settled one -- not by the hours since the row was written.

The replay below is the real write history of stable_theme_scores, 2026-11-27..12-07 (read
2026-12-07 15:1xZ): when each snapshot landed (ET) and which session it scored.
"""
import asyncio
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stable_engine import job_status as js  # noqa: E402
from stable_engine.market_calendar import last_settled_session  # noqa: E402

ET = ZoneInfo("America/New_York")


def et(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=ET)


# (landed ET, session scored) -- every write in the window, newest last.
WRITES = [
    ("2026-11-27 21:17", date(2026, 11, 27)),   # close
    ("2026-11-30 16:05", date(2026, 11, 27)),   # provisional (Mon wrote no close)
    ("2026-12-01 16:05", date(2026, 11, 30)),   # provisional
    ("2026-12-01 21:34", date(2026, 11, 30)),   # close
    ("2026-12-02 16:05", date(2026, 12, 1)),    # provisional
    ("2026-12-02 21:34", date(2026, 12, 1)),    # close
    ("2026-12-02 21:49", date(2026, 12, 2)),    # close
    ("2026-12-03 09:45", date(2026, 12, 2)),    # provisional (Thu wrote no close)
    ("2026-12-04 16:05", date(2026, 12, 3)),    # provisional
    ("2026-12-04 21:19", date(2026, 12, 3)),    # close
    ("2026-12-04 21:34", date(2026, 12, 4)),    # close
    ("2026-12-07 09:45", date(2026, 12, 4)),    # provisional
]


def _scored_at(t):
    latest = None
    for landed, sess in WRITES:
        if et(landed) <= t:
            latest = sess
    return latest


def _instants(start, end, step_min=15):
    t = start
    while t <= end:
        yield t
        t += timedelta(minutes=step_min)


def test_the_real_ten_days_never_read_dead():
    dead = [t for t in _instants(et("2026-11-27 22:00"), et("2026-12-07 10:15"))
            if js.feed_flatline("nightly", 10 ** 6, dt_et=t, session=_scored_at(t))]
    assert dead == [], dead[:3]


def test_the_ruled_bound_would_have_read_dead_every_weekday_evening():
    """Why the bound is the session before the last settled one: the last settled one itself
    is crossed at 16:00 ET on every weekday of the replay."""
    literal = [t for t in _instants(et("2026-11-27 22:00"), et("2026-12-07 10:15"))
               if _scored_at(t) < last_settled_session(t)]
    evenings = {t.date() for t in literal}
    assert {date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3),
            date(2026, 12, 4)} <= evenings


@pytest.mark.parametrize("now, scored, dead", [
    ("2026-12-06 10:00", date(2026, 12, 4), False),   # Sunday: the River's false alarm, gone
    ("2026-12-05 10:00", date(2026, 12, 3), False),   # Saturday holding Thursday: still alive
    ("2026-12-07 16:30", date(2026, 12, 4), False),   # Monday after the close, Friday's snapshot
    ("2026-12-02 16:40", date(2026, 11, 30), True),   # two sessions behind: dead
    ("2026-12-02 16:40", date(2026, 12, 1), False),
    ("2026-12-01 16:00", date(2026, 11, 27), False),  # the 16:05 provisional has not landed yet
    ("2026-12-01 16:34", date(2026, 11, 27), False),  # ... grace runs to 16:35
    ("2026-12-01 16:36", date(2026, 11, 27), True),   # ... and then it is dead
    ("2026-12-07 09:00", date(2026, 12, 2), True),    # Monday morning holding Wednesday
    ("2026-12-07 09:00", "2026-12-03", False),        # the envelope's string date reads too
])
def test_dead_by_session(now, scored, dead):
    assert js.feed_flatline("nightly", 10 ** 6, dt_et=et(now), session=scored) is dead


def test_a_fresh_row_scoring_an_old_session_is_dead():
    """The point of the change in the other direction: written a minute ago, but scoring a
    session two behind, is dead -- the clock rule called it alive."""
    t = et("2026-12-04 17:00")  # past the grace
    assert js.feed_flatline("nightly", 60, dt_et=t) is False
    assert js.feed_flatline("nightly", 60, dt_et=t, session=date(2026, 12, 1)) is True


def test_no_session_keeps_the_clock_rule():
    assert js.feed_flatline("nightly", 27 * 3600) is True
    assert js.feed_flatline("nightly", 25 * 3600) is False
    assert js.feed_flatline("nightly", None) is True


def test_an_unreadable_calendar_falls_back_to_the_clock(monkeypatch):
    monkeypatch.setattr(js, "required_session", lambda dt_et=None: None)
    assert js.feed_flatline("nightly", 27 * 3600, session=date(2026, 12, 4)) is True
    assert js.feed_flatline("nightly", 25 * 3600, session=date(2020, 1, 2)) is False


def test_other_feeds_ignore_a_session():
    t = et("2026-12-07 11:00")
    assert js.feed_flatline("strip", 31 * 60, dt_et=t, session=date(2026, 12, 4)) is True
    assert js.feed_flatline("strip", 10, dt_et=t, session=date(2020, 1, 2)) is False


# ── the readers pass the snapshot's session ────────────────────────────────────────────────
class _Conn:
    def __init__(self, snap):
        self.snap = snap

    async def fetchrow(self, *a, **k):
        return self.snap

    async def fetch(self, *a, **k):
        return []


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        pool = self

        class _Ctx:
            async def __aenter__(self_inner):
                return pool.conn

            async def __aexit__(self_inner, *exc):
                return False
        return _Ctx()


def test_get_themes_judges_by_the_snapshot_session(monkeypatch):
    from services.read_only import stable as S
    old = datetime.now(timezone.utc) - timedelta(hours=60)
    snap = {"date": date(2026, 12, 4), "anchor": "close", "as_of": old, "degraded": False}

    async def pool():
        return _Pool(_Conn(snap))
    monkeypatch.setattr(S, "get_postgres_client", pool)

    monkeypatch.setattr(js, "required_session", lambda dt_et=None: date(2026, 12, 3))
    assert asyncio.run(S.get_themes())["flatline"] is False      # 60 h old, session fine
    monkeypatch.setattr(js, "required_session", lambda dt_et=None: date(2026, 12, 7))
    assert asyncio.run(S.get_themes())["flatline"] is True       # session behind


def test_get_regime_passes_the_snapshot_session():
    """get_regime builds its envelope from the same snapshot; locate the call, not a window."""
    import ast
    import inspect
    from services.read_only import stable as S
    tree = ast.parse(inspect.getsource(S.get_regime).lstrip())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", None) == "_envelope"
             and any(k.arg == "regime_label" for k in n.keywords)
             and any(isinstance(a, ast.Name) and a.id == "as_of" for a in n.args)]
    assert len(calls) == 1
    kw = {k.arg: ast.unparse(k.value) for k in calls[0].keywords}
    assert kw.get("session") == "snap['date'] if snap else None"
