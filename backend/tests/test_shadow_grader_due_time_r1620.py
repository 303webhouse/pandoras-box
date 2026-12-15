"""R-IV.1620(b)3: shadow_grader's pass is due at backtest/job.py's RUN_TIME_ET plus 20 minutes.

The pass starts at 17:40 ET, but every session job was due from 17:00. On the first session
after a closed day the last pass was more than 26 hours old, so /health read shadow_grader
flatline from 17:00 to about 17:41 ET (12-14). Every other session job keeps the 17:00 rule.
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from stable_engine import signals_freshness as sf

ET = ZoneInfo("America/New_York")


def _et(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


def test_the_due_time_is_read_from_the_job():
    import backtest.job as job
    h, m = job.RUN_TIME_ET
    assert sf._session_due_minutes("shadow_grader") == h * 60 + m + 20


def test_a_moved_run_time_moves_the_due_time(monkeypatch):
    import backtest.job as job
    monkeypatch.setattr(job, "RUN_TIME_ET", (16, 5))
    assert sf._session_due_minutes("shadow_grader") == 16 * 60 + 25


def test_other_session_jobs_keep_the_17_rule():
    for cls in sorted(sf.SESSION_JOB_CLASSES - {"shadow_grader"}):
        assert sf._session_due_minutes(cls) is None


def test_an_unreadable_constant_falls_back_to_the_17_rule(monkeypatch):
    monkeypatch.setitem(sf.SESSION_JOB_DUE_FROM, "shadow_grader", ("backtest.job", "NO_SUCH", 20))
    assert sf._session_due_minutes("shadow_grader") is None


# Monday 2026-12-14; the last pass graded Friday 12-11. Due 18:00 ET (17:40 + 20).
DUE = 18 * 60


@pytest.mark.parametrize("hh,mm,overdue", [
    (17, 0, False),    # was the false flatline
    (17, 40, False),   # the pass is starting
    (17, 59, False),
    (18, 0, True),     # due and still missing
    (19, 30, True),
])
def test_monday_after_a_closed_weekend(hh, mm, overdue):
    assert sf._pass_overdue(date(2026, 12, 11), _et(2026, 12, 14, hh, mm), due_minutes=DUE) is overdue


def test_once_the_pass_lands_it_is_not_overdue():
    assert sf._pass_overdue(date(2026, 12, 14), _et(2026, 12, 14, 18, 5), due_minutes=DUE) is False


def test_the_17_rule_is_unchanged_without_a_due_time():
    assert sf._pass_overdue(date(2026, 12, 11), _et(2026, 12, 14, 17, 0)) is True
    assert sf._pass_overdue(date(2026, 12, 11), _et(2026, 12, 14, 16, 59)) is False


def test_the_status_asks_with_the_class_due_time(monkeypatch):
    seen = []

    def spy(last, now_et=None, next_morning=False, due_minutes=None):
        seen.append((next_morning, due_minutes))
        return False
    monkeypatch.setattr(sf, "_pass_overdue", spy)
    assert sf._class_status("shadow_grader", 72 * 3600, 0, last_session_date=date(2026, 12, 11)) == "ok"
    sf._class_status("triton_grader", 72 * 3600, 0, last_session_date=date(2026, 12, 11))
    sf._class_status("lab_registered", 72 * 3600, 0, last_session_date=date(2026, 12, 11))
    assert seen == [(False, sf._session_due_minutes("shadow_grader")), (False, None), (True, None)]
