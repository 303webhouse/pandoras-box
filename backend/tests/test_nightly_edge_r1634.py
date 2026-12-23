"""R-IV.1634(b) -- the nightly passed 12-22 without having it.

12-22 had no daily bar for any ticker. Bars, metrics and coverage all agreed on 12-21, so every
edge test (each compares the tables with EACH OTHER) passed and the night recorded `ok`; and
incomplete_sessions, a GROUP BY over stored rows, could not name a session with no rows. Two
checks: the newest bar must be the calendar's last settled session, and a settled trading day
with zero rows is named incomplete (so the catch-up asks for it again, five sessions, then
abandons it by name).

The five cases (b)5 names: an early close (12-24), a holiday (12-25), a Monday, one whole
missing day, one partial day (the 12-15 case). Every clock is fixed; made-up rows only.
"""
from __future__ import annotations

import importlib
from datetime import date, datetime, timezone

import pandas as pd
import pytest

sj = importlib.import_module("jobs.stable_jobs")
by = importlib.import_module("stable_engine.bars_yf")
db = importlib.import_module("stable_engine.db")
UTC = timezone.utc


def at(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=UTC)


def _res(nb, expected, **over):
    base = {"coverage": 100.0, "degraded": False, "newest_bar_date": nb,
            "newest_metrics_date": nb, "metrics_written": 674, "metrics_rows": 900000,
            "themes_stored": 24, "expected_bar_date": expected}
    base.update(over)
    return base


@pytest.fixture(autouse=True)
def _settled_by_the_test_clock(monkeypatch):
    # The R-IV.1176 test beside this one reads the REAL clock (is 12-24 closed yet?). It is
    # not the subject here, and these dates are the nightly's own future, so it is held at
    # "settled" -- the calendar dates below carry their own fixed clocks.
    monkeypatch.setattr(sj, "_newest_bar_is_unsettled", lambda nb: False)


def _check(res):
    sj.check_nightly_output(res)


# ── the calendar's expected edge, at the nightly's own hour (02:00Z) ──────────────────────────

@pytest.mark.parametrize("now, want", [
    (at(2026, 12, 23, 2), "2026-12-22"),     # Tue's session, the night it went missing
    (at(2026, 12, 25, 2), "2026-12-24"),     # the EARLY CLOSE (13:00 ET) is settled by then
    (at(2026, 12, 26, 2), "2026-12-24"),     # the HOLIDAY: 12-25 is no session to expect
    (at(2026, 12, 28, 2), "2026-12-24"),     # Sunday evening ET: still Thursday's
    (at(2026, 12, 29, 2), "2026-12-28"),     # MONDAY's session, the next night
])
def test_the_expected_bar_date_comes_from_the_calendar(now, want):
    assert sj._expected_bar_date(now) == want


# ── 1. the edge check ────────────────────────────────────────────────────────────────────────

def test_the_night_of_12_22_is_now_degraded():
    with pytest.raises(sj.NightlyDegraded) as e:
        _check(_res("2026-12-21", "2026-12-22"))
    assert "2026-12-21" in str(e.value) and "2026-12-22" in str(e.value)


def test_the_early_close_passes_when_held_and_fails_when_missing():
    _check(_res("2026-12-24", "2026-12-24"))
    with pytest.raises(sj.NightlyDegraded):
        _check(_res("2026-12-23", "2026-12-24"))


def test_the_holiday_is_not_a_missing_session():
    _check(_res("2026-12-24", sj._expected_bar_date(at(2026, 12, 26, 2))))


def test_monday_is_expected_on_monday_night_and_not_before():
    _check(_res("2026-12-24", sj._expected_bar_date(at(2026, 12, 28, 2))))
    with pytest.raises(sj.NightlyDegraded):
        _check(_res("2026-12-24", sj._expected_bar_date(at(2026, 12, 29, 2))))


def test_an_unreadable_calendar_fails_closed():
    with pytest.raises(sj.NightlyDegraded):
        _check(_res("2026-12-22", None))


def test_a_return_without_the_field_keeps_the_old_tests():
    res = _res("2026-10-14", None)
    del res["expected_bar_date"]
    _check(res)


def test_a_timestamp_shaped_edge_compares_as_a_date():
    _check(_res("2026-12-22 00:00:00", "2026-12-22"))


def test_the_nightly_return_carries_the_expected_date():
    from tests._srcscan import code_of_file
    code = code_of_file(sj.__file__)
    assert "'expected_bar_date': _expected_bar_date()" in code


# ── 2. zero-row sessions are named incomplete ────────────────────────────────────────────────

def _held(*days):
    return set(days)


def test_one_whole_missing_day_is_named():
    held = _held("2026-12-17", "2026-12-18", "2026-12-21")
    got = by.missing_sessions(held, 7, today=date(2026, 12, 23), now=at(2026, 12, 23, 2))
    assert got == ["2026-12-16", "2026-12-22"]          # 12-16 is in the window and unheld too


def test_weekends_holidays_and_tonight_are_never_named():
    held = _held("2026-12-22", "2026-12-23", "2026-12-24")
    got = by.missing_sessions(held, 6, today=date(2026, 12, 28), now=at(2026, 12, 28, 2))
    assert got == []                                   # 12-25 holiday, 12-26/27 weekend
    # Monday 12-28 mid-session is not settled, so not named either
    got = by.missing_sessions(held, 6, today=date(2026, 12, 28), now=at(2026, 12, 28, 18))
    assert got == []


def test_monday_missing_is_named_the_next_night():
    held = _held("2026-12-22", "2026-12-23", "2026-12-24")
    got = by.missing_sessions(held, 7, today=date(2026, 12, 29), now=at(2026, 12, 29, 2))
    assert got == ["2026-12-28"]


def _counts(monkeypatch, rows):
    monkeypatch.setattr(db, "read_df", lambda sql, params=None: pd.DataFrame(
        [{"date": date.fromisoformat(d), "n": n} for d, n in rows]))


def test_incomplete_sessions_names_the_zero_row_day_at_zero(monkeypatch):
    _counts(monkeypatch, [("2026-12-18", 674), ("2026-12-21", 674)])
    monkeypatch.setattr(by, "missing_sessions", lambda held, lb: ["2026-12-22"])
    got = by.incomplete_sessions(lookback_days=30)
    assert got == [("2026-12-22", 0, 539)]


def test_the_partial_day_is_named_as_before_and_once(monkeypatch):
    # 12-15: 2 of 674 -- a row exists, so it was always named; it must not be added twice
    _counts(monkeypatch, [("2026-12-12", 674), ("2026-12-15", 2)])
    seen = {}

    def _missing(held, lb):
        seen["held"] = set(held)
        return []
    monkeypatch.setattr(by, "missing_sessions", _missing)
    assert by.incomplete_sessions(lookback_days=30) == [("2026-12-15", 2, 539)]
    assert "2026-12-15" in seen["held"]


def test_an_empty_table_names_nothing(monkeypatch):
    monkeypatch.setattr(db, "read_df", lambda sql, params=None: pd.DataFrame())
    assert by.incomplete_sessions(lookback_days=30) == []


def test_the_retry_loop_abandons_a_zero_day_after_five_sessions():
    # the bound (b)4 relies on is the existing one, unchanged
    assert sj.INCOMPLETE_RETRY_SESSIONS == 5


# ── 3. the limits: fetch_batch and the shadow's path are untouched ──────────────────────────

def test_fetch_batch_is_not_called_by_the_new_code():
    import inspect
    assert "fetch_batch" not in inspect.getsource(by.missing_sessions)
    assert "fetch_batch" not in inspect.getsource(sj._expected_bar_date)
