"""Build 21 (R-IV.1611(f)): the loss alert says, on screen, when it cannot see. No push.
Fixed instants; made-up rows carry only a mark status and a time."""
from __future__ import annotations

import asyncio
import inspect
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from jobs import loss_alert as la

ET = ZoneInfo("America/New_York")


def et(mo, d, h, mi=0):
    return datetime(2026, mo, d, h, mi, tzinfo=ET).astimezone(timezone.utc)


def rows(*marks):
    return [{"mark_status": "OK", "mark_checked_at": m} for m in marks]


def test_at_night_it_says_paused_since_the_last_mark_and_when_it_resumes():
    v = la.vision(rows(et(12, 9, 16, 47), et(12, 9, 16, 32)), et(12, 9, 23, 0))
    assert v["state"] == "paused"
    assert v["words"] == ("Loss alert paused since the last mark, Wed 12/9 4:47 PM ET \u00b7 resumes at the "
                          "next session's first mark, Thu 12/10 9:02 AM ET \u00b7 T2 still reads the official close")


@pytest.mark.parametrize("now,resumes", [
    (et(12, 10, 2, 14), "Thu 12/10 9:02 AM ET"),     # overnight: this morning's first mark
    (et(12, 11, 21, 0), "Mon 12/14 9:02 AM ET"),     # Friday night
    (et(11, 25, 20, 0), "Fri 11/27 9:02 AM ET"),     # the eve of Thanksgiving
])
def test_it_resumes_at_the_next_sessions_first_mark(now, resumes):
    v = la.vision(rows(now.replace(hour=0) if now.month == 11 else et(12, 9, 16, 47)), now)
    assert v["state"] == "paused" and ("first mark, " + resumes) in v["words"]


def test_after_the_window_closes_a_30_minute_old_mark_is_a_pause():
    assert la.vision(rows(et(12, 9, 16, 47)), et(12, 9, 17, 20))["state"] == "paused"


def test_a_live_mark_is_watching_even_before_the_window():
    v = la.vision(rows(et(12, 10, 9, 2)), et(12, 10, 9, 10))
    assert v["state"] == "watching" and v["words"] == "Loss alert watching \u00b7 last mark Thu 12/10 9:02 AM ET"


def test_inside_the_window_a_missing_mark_is_a_fault_not_a_pause():
    v = la.vision(rows(et(12, 10, 10, 2)), et(12, 10, 11, 0))
    assert v["state"] == "waiting" and "the mark job is due" in v["words"]


def test_no_marks_at_all_still_says_paused():
    v = la.vision([], et(12, 9, 23, 0))
    assert v["state"] == "paused" and v["words"].startswith("Loss alert paused since the last mark \u00b7 resumes")


def test_the_run_carries_the_status_and_pushes_nothing_for_it(monkeypatch):
    sent = []

    async def post(*a, **k):
        sent.append(a)
        return 204
    monkeypatch.setattr(la, "_post", post)

    async def av(rows, acct):
        return {"value": None, "reason": "made-up: no value"}
    monkeypatch.setattr(la, "_account_value_now", av)

    async def claim(*a):
        return True
    monkeypatch.setattr(la, "_claim", claim)
    out = asyncio.run(la.run_loss_alert(injected_rows=[], now=et(12, 9, 23, 0)))
    assert out["vision"]["state"] == "paused"
    # The only posts are the run's existing UNMEASURABLE notices; none carries the pause.
    assert not any("paused" in str(a) for a in sent)


def test_the_status_never_pushes_and_carries_no_figure():
    src = inspect.getsource(la.vision) + inspect.getsource(la.vision_now)
    for banned in ("_post(", "_deliver(", "ntfy", "send(", "account_value", "threshold", "unrealized"):
        assert banned not in src
    assert "SELECT mark_status, mark_checked_at FROM unified_positions" in la.VISION_SQL


def test_the_route_is_served_before_any_parameterised_path():
    import api.portfolio as pf
    src = inspect.getsource(pf)
    assert src.index('@router.get("/loss-alert/status"') < src.index('"/cash-flows/{event_id}/correct"')
