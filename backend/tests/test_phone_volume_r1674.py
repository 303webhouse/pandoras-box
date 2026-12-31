"""R-IV.1674, 1676(f), 1688: VOLUME for the time of day, from Yahoo's running count of the day. ALL FIGURES MADE UP
but the measured COUNT; no network."""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import ext_hours
from stable_engine import phone_home as ph
from stable_engine import phone_screens as ps
from stable_engine import phone_volume as pv

ET, UTC = ZoneInfo("America/New_York"), timezone.utc
DAYS = [date(2026, 11, d) for d in (16, 17, 18, 19, 20, 23, 24, 25, 30)] + [date(2026, 12, d) for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14, 15)]
TODAY = date(2026, 12, 16)
FROM_OPEN = pv.Count("regular", 0.0, {})
MEASURED = pv.COUNT                                                                         # before any test changes it
MARKS = {"regular": [0.1 * (i + 1) for i in range(8)], "with_premarket": [0.05 + 0.1 * (i + 1) for i in range(8)]}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    pv.reset_for_tests()
    ext_hours.note_clear()
    monkeypatch.setattr(pv, "COUNT", FROM_OPEN)
    yield
    pv.reset_for_tests()
    ext_hours.note_clear()


def when(h, m, d=TODAY):
    return datetime.combine(d, time(h, m), tzinfo=ET).astimezone(UTC)


def by(h, m, sym="SPY", start="regular"):
    return pv.share_by(pv.shares()[sym], start, (h - 9) * 60 + m - 30)


# ── the share of a day ──────────────────────────────────────────────────────────────────────

def test_the_measured_shares_are_whole_and_rise_all_day():
    got = pv.shares()
    assert set(got) == set(pv.FUNDS)
    for s, m in got.items():
        for k in ("regular", "with_premarket"):
            assert len(m[k]) == 78 and all(a < b for a, b in zip(m[k], m[k][1:])) and 0 < m[k][0] < m[k][-1] < 1, (s, k)
        extra = [b - a for a, b in zip(m["regular"], m["with_premarket"])]
        assert max(extra) - min(extra) < 0.001                                              # the pre-market is the same all day


def test_the_share_runs_straight_between_two_marks_from_the_right_start():
    assert [round(pv.share_by(MARKS, "regular", m), 3) for m in (0, 2.5, 5, 7.5, 40, 99)] == [0.0, 0.05, 0.1, 0.15, 0.8, 0.8]
    assert [round(pv.share_by(MARKS, "with_premarket", m), 3) for m in (-9, 0, 2.5, 5)] == [0.05, 0.05, 0.1, 0.15]
    assert pv.share_by(MARKS, "regular", -1) is None


# ── the figure ──────────────────────────────────────────────────────────────────────────────

def test_a_normal_day_is_one_at_every_hour_and_a_busy_one_is_not():
    past = [(d, 1000.0) for d in DAYS]
    for h, m in ((9, 45), (10, 2), (12, 0), (15, 59)):
        assert pv.times_normal("SPY", past + [(TODAY, 1000.0 * by(h, m))], when(h, m), FROM_OPEN) == 1.0
        assert pv.times_normal("QQQ", past + [(TODAY, 1400.0 * by(h, m, "QQQ"))], when(h, m), FROM_OPEN) == 1.4


def test_the_three_measured_things_change_the_figure():
    past = [(d, 1000.0) for d in DAYS]
    at, late = when(10, 0), pv.Count("with_premarket", 15.0, {"SPY": 0.02})
    today = 1000.0 * (0.02 + by(9, 45, start="with_premarket"))
    assert pv.times_normal("SPY", past + [(TODAY, today)], at, late) == 1.0
    assert pv.times_normal("SPY", past + [(TODAY, today)], at, FROM_OPEN) != 1.0


def test_the_count_is_the_one_that_was_measured():
    """Report 20261231-0610Z: from 4:00, not late, and ahead by the night's shares, the same number all day."""
    assert (MEASURED.start, MEASURED.behind_min) == ("with_premarket", 0.0)
    for sym, ahead, day in (("SPY", 314_725, 50_721_718), ("QQQ", 834_430, 42_007_234), ("IWM", 61_110, 22_298_199)):
        assert MEASURED.night[sym] == pytest.approx(ahead / day, abs=0.00011), sym


@pytest.mark.parametrize("sym", pv.FUNDS)
def test_a_usual_day_after_a_usual_night_is_one_from_the_first_minute(sym):
    past = [(d, 1000.0) for d in DAYS]
    for h, m in ((9, 45), (10, 30), (12, 0), (15, 59)):
        said = 1000.0 * (MEASURED.night[sym] + by(h, m, sym, "with_premarket"))              # what Yahoo's row holds then
        assert pv.times_normal(sym, past + [(TODAY, said)], when(h, m), MEASURED) == 1.0


def test_the_night_left_out_or_multiplied_would_read_a_busy_morning():
    """Why it is added: the same shares are a seventh of QQQ's day at 9:45 and a fortieth of it at the close."""
    past = [(d, 1000.0) for d in DAYS]
    said = lambda h, m: past + [(TODAY, 1000.0 * (MEASURED.night["QQQ"] + by(h, m, "QQQ", "with_premarket")))]   # noqa: E731
    bare = pv.Count("with_premarket", 0.0, {})
    assert pv.times_normal("QQQ", said(9, 45), when(9, 45), bare) == 1.16
    assert pv.times_normal("QQQ", said(15, 59), when(15, 59), bare) == 1.02


def test_a_night_half_as_busy_again_moves_the_first_figure_by_no_more_than_seven_percent():
    past = [(d, 1000.0) for d in DAYS]
    for sym, most in (("SPY", 1.04), ("QQQ", 1.07), ("IWM", 1.01)):
        said = 1000.0 * (1.5 * MEASURED.night[sym] + by(9, 45, sym, "with_premarket"))
        assert 1.0 < pv.times_normal(sym, past + [(TODAY, said)], when(9, 45), MEASURED) <= most, sym


def test_the_average_is_of_twenty_full_sessions_and_never_of_today():
    half = date(2026, 11, 27)
    days = [(d, 1000.0) for d in DAYS] + [(half, 9.0), (date(2026, 11, 13), 9e9), (TODAY, 5e9)]
    assert pv.average_day(days, TODAY) == 1000.0                                            # the half day, the 21st and today stay out
    assert pv.average_day([(d, 1.0) for d in DAYS[:9]], TODAY) is None and pv.average_day([(d, 0.0) for d in DAYS], TODAY) is None


@pytest.mark.parametrize("at", [when(9, 44), when(16, 0), when(8, 0), when(11, 0, date(2026, 12, 24)), when(11, 0, date(2026, 12, 25)), when(11, 0, date(2026, 12, 19))])
def test_no_figure_outside_a_full_session(at):
    day = at.astimezone(ET).date()
    assert pv.times_normal("SPY", [(d, 1000.0) for d in DAYS] + [(day, 300.0)], at, FROM_OPEN) is None


def test_yesterdays_count_is_not_todays_and_a_fault_is_no_quiet_day():
    past = [(d, 1000.0) for d in DAYS]
    assert pv.times_normal("SPY", past, when(11, 0), FROM_OPEN) is None                       # Yahoo still answers with the day before
    assert pv.times_normal("SPY", past + [(TODAY, 250.0 * by(11, 0))], when(11, 0), FROM_OPEN) is None
    assert pv.times_normal("SPY", past + [(TODAY, 440.0 * by(11, 0))], when(11, 0), FROM_OPEN) == 0.44


# ── the read ────────────────────────────────────────────────────────────────────────────────

class Yahoo:
    def __init__(self, *frames, errors=None):
        self.frames, self.asked = list(frames), []
        self.shared = type("S", (), {"_ERRORS": errors or {}})

    def download(self, syms, **kw):
        self.asked.append((tuple(syms), kw["period"], kw["interval"]))
        return self.frames.pop(0) if self.frames else None


def frame(today):
    idx = pd.DatetimeIndex([datetime.combine(d, time(0)) for d in DAYS + [TODAY]])
    # A close beside the shares, as Yahoo sends it: an answer without closes is taken for a refusal (R-IV.1658(c)).
    out = pd.DataFrame({k: v for s in pv.FUNDS for k, v in (((s, "Volume"), [1000.0] * len(DAYS) + [today * by(11, 0, s)]),
                                                            ((s, "Close"), [100.0] * (len(DAYS) + 1)))}, index=idx)
    out.columns = pd.MultiIndex.from_tuples(out.columns)
    return out


def test_one_read_every_ten_minutes_makes_all_three():
    y = Yahoo(frame(1500.0))
    assert pv.due(when(11, 0)) and pv.fetch(when(11, 0), y) and y.asked == [(pv.FUNDS, "2mo", "1d")]
    assert pv.current(when(11, 1)) == {"SPY": 1.5, "QQQ": 1.5, "IWM": 1.5}
    assert not pv.due(when(11, 9)) and pv.due(when(11, 10))
    assert pv.current(when(11, 25)) and pv.current(when(11, 26)) == {}                       # too old to be said


def test_when_it_reads():
    assert [pv.due(when(*t)) for t in ((9, 44), (9, 45), (15, 59), (16, 0))] == [False, True, True, False]
    assert not pv.due(when(11, 0, date(2026, 12, 24))) and not pv.due(when(11, 0, date(2026, 12, 19)))


def test_a_failed_read_keeps_what_is_held_and_a_limit_stops_the_hubs_reads():
    pv.fetch(when(11, 0), Yahoo(frame(1500.0)))
    assert not pv.fetch(when(11, 10), Yahoo(None)) and pv.current(when(11, 11))["SPY"] == 1.5
    assert not pv.fetch(when(11, 20), Yahoo(None, errors={"SPY": "YFRateLimitError('Too Many Requests')"}))
    assert ext_hours.backoff_active(when(11, 31)) and not pv.due(when(11, 31))               # ten minutes are up, the back-off is not


def test_until_it_is_measured_nothing_is_read_and_nothing_is_shown(monkeypatch):
    pv.fetch(when(11, 0), Yahoo(frame(1500.0)))
    monkeypatch.setattr(pv, "COUNT", None)
    assert not pv.due(when(11, 30)) and pv.current(when(11, 1)) == {}


# ── on the phone ────────────────────────────────────────────────────────────────────────────

def test_levels_carry_it_in_the_session_only():
    src = {"levels_in": {"bars": {}, "pythia": {}}, "index_strip": {"market_session": "regular", "indices": [{"symbol": "SPY", "extra": 101.0}]},
           "volume": {"SPY": 1.42}}
    row = lambda: next(r for r in ps.levels_rows(src, when(11, 0)) if r["symbol"] == "SPY")   # noqa: E731
    assert row()["volume_x"] == 1.42
    src["index_strip"]["market_session"] = "closed"
    assert "volume_x" not in row()
    assert "volume" in ph._sources() and ph.TTL["volume"] == 60
