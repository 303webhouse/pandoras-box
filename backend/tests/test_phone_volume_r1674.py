"""R-IV.1674: VOLUME for the time of day, and the yen's all-day read. ALL FIGURES MADE UP; no network."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import ext_hours
from stable_engine import phone_volume as pv

ET = ZoneInfo("America/New_York")
UTC = timezone.utc
DAYS = [date(2026, 11, d) for d in (16, 17, 18, 19, 20, 23, 24, 25, 30)] + [date(2026, 12, d) for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14, 15)]
TODAY = date(2026, 12, 16)


@pytest.fixture(autouse=True)
def _clean():
    pv.reset_for_tests()
    ext_hours.note_clear()
    yield
    pv.reset_for_tests()
    ext_hours.note_clear()


def slots(n=78, per=100.0, skip=()):
    at = datetime(2026, 1, 1, 9, 30)
    return {(at + timedelta(minutes=5 * i)).time(): per for i in range(n) if i not in skip}


def when(h, m, d=TODAY):
    return datetime.combine(d, time(h, m), tzinfo=ET).astimezone(UTC)


# ── the figure ──────────────────────────────────────────────────────────────────────────────

def test_a_normal_day_is_one_at_every_hour():
    past = {d: slots() for d in DAYS}
    for h, m, n in ((9, 40, 2), (11, 0, 18), (15, 59, 77)):
        got = pv.times_normal(slots(n + 1), past, when(h, m))
        assert got["x"] == 1.0 and got["sessions"] == 20, (h, m, got)


def test_it_compares_the_same_minutes_and_not_the_whole_day():
    """A morning that is always heavy is normal, though it is far above the day's own average."""
    heavy = {t: (500.0 if t < time(10, 30) else 50.0) for t in slots()}
    past = {d: dict(heavy) for d in DAYS}
    today = {t: v * 1.4 for t, v in heavy.items() if t < time(10, 0)}
    assert pv.times_normal(today, past, when(10, 0))["x"] == 1.4


def test_the_bar_that_is_still_filling_is_not_counted():
    past = {d: slots() for d in DAYS}
    today = slots(6)                                    # 09:30 to 09:55
    today[time(9, 55)] = 3.0                            # two minutes old
    got = pv.times_normal(today, past, when(9, 57))
    assert got["x"] == 1.0 and got["until"] == when(9, 55).isoformat()


def test_nothing_before_two_finished_bars():
    past = {d: slots() for d in DAYS}
    assert pv.times_normal(slots(1), past, when(9, 36)) is None
    assert pv.times_normal(slots(2), past, when(9, 39)) is None
    assert pv.times_normal(slots(2), past, when(9, 40)) is not None


def test_a_gap_today_is_no_figure_and_never_a_quiet_day():
    past = {d: slots() for d in DAYS}
    assert pv.times_normal(slots(30, skip=range(5, 12)), past, when(12, 0)) is None
    assert pv.times_normal(slots(30, skip=(7,)), past, when(12, 0))["x"] == pytest.approx(29 / 30, abs=0.01)


def test_a_count_no_market_makes_is_the_sources_fault_and_no_figure():
    past = {d: slots() for d in DAYS}
    assert pv.times_normal(slots(30, per=24.0), past, when(12, 0)) is None                  # one exchange's own count
    assert pv.times_normal(slots(30, per=44.0), past, when(12, 0))["x"] == 0.44             # the week after Christmas


def test_short_and_broken_sessions_are_left_out_of_the_average():
    past = {d: slots() for d in DAYS}
    past[date(2026, 11, 27)] = slots(42, per=9000.0)            # the half day after Thanksgiving
    past[date(2026, 12, 14)] = slots(20, per=9000.0)            # most of its bars never came
    got = pv.times_normal(slots(13), past, when(10, 35))
    assert got["x"] == 1.0 and got["sessions"] == 19


def test_fewer_than_ten_sessions_are_no_normal_day():
    assert pv.times_normal(slots(13), {d: slots() for d in DAYS[:9]}, when(10, 35)) is None
    assert pv.times_normal(slots(13), {d: slots() for d in DAYS[:10]}, when(10, 35)) is not None


def test_today_is_never_part_of_its_own_average():
    past = {d: slots() for d in DAYS}
    past[TODAY] = slots(per=9000.0)
    assert pv.times_normal(slots(13), past, when(10, 35))["x"] == 1.0


# ── when it reads, and how much ─────────────────────────────────────────────────────────────

def frame(syms, days, n=78, per=100.0, price=157.0):
    idx, cols = [], {}
    for d in days:
        idx += [datetime.combine(d, time(9, 30), tzinfo=ET) + timedelta(minutes=5 * i) for i in range(n)]
    index = pd.DatetimeIndex(idx).tz_convert("UTC")
    for s in syms:
        for c, v in (("Close", price), ("Volume", per)):
            cols[(s, c)] = [v] * len(idx)
    out = pd.DataFrame(cols, index=index)
    out.columns = pd.MultiIndex.from_tuples(out.columns)
    return out


class Yahoo:
    class shared:
        _ERRORS: dict = {}

    def __init__(self, frames=(), errors=None):
        self.frames, self.asked = list(frames), []
        self.shared = type("S", (), {"_ERRORS": errors or {}})

    def download(self, syms, **kw):
        self.asked.append((tuple(syms), kw["period"], kw["interval"]))
        return self.frames.pop(0) if self.frames else None


def test_a_day_of_reads_and_the_figure_they_make():
    y = Yahoo([frame(pv.FUNDS, DAYS), frame(list(pv.FUNDS) + [pv.YEN], [TODAY], n=19, per=150.0)])
    now = when(11, 2)
    pv.refresh(now, y)
    assert y.asked == [(pv.FUNDS, "1mo", "5m"), (("SPY", "QQQ", "IWM", pv.YEN), "1d", "5m")]
    got = pv.current(now)
    assert {s: v["x"] for s, v in got["volume"].items()} == {"SPY": 1.5, "QQQ": 1.5, "IWM": 1.5}
    assert got["yen"]["last"] == 157.0
    pv.refresh(now + timedelta(minutes=9), y)                   # nothing is due
    assert len(y.asked) == 2


def test_the_price_of_the_reads_in_a_week():
    """Counted, not guessed: a week of five full sessions."""
    n, now, end = 0, datetime(2026, 12, 13, 22, 0, tzinfo=UTC), datetime(2026, 12, 20, 22, 0, tzinfo=UTC)
    tried = None
    while now < end:
        syms = pv.live_symbols(now)
        if syms and (tried is None or now - tried >= pv.EVERY):
            n, tried = n + len(syms), now
        now += timedelta(seconds=15)
    per_day = n / 5 + len(pv.FUNDS)
    assert 240 <= per_day <= 300, per_day


@pytest.mark.parametrize("now,want", [
    (when(11, 0), ["SPY", "QQQ", "IWM", pv.YEN]),
    (when(20, 0), [pv.YEN]),
    (when(3, 0), [pv.YEN]),
    (when(16, 59, date(2026, 12, 18)), [pv.YEN]),               # Friday, a minute before currencies shut
    (when(17, 0, date(2026, 12, 18)), []),
    (when(12, 0, date(2026, 12, 19)), []),                      # Saturday
    (when(16, 0, date(2026, 12, 20)), []),
    (when(17, 0, date(2026, 12, 20)), [pv.YEN]),                # Sunday evening
    (when(11, 0, date(2026, 12, 24)), [pv.YEN]),                # a half day is not compared
    (when(11, 0, date(2026, 12, 25)), [pv.YEN]),
])
def test_what_is_read_when(now, want):
    assert pv.live_symbols(now) == want


def test_the_twenty_sessions_are_read_once_a_trading_day_before_the_open():
    assert not pv.history_due(when(6, 29)) and pv.history_due(when(6, 30))
    assert not pv.history_due(when(11, 0, date(2026, 12, 24)))          # half day
    assert not pv.history_due(when(11, 0, date(2026, 12, 19)))
    pv.fetch_history(when(6, 30), Yahoo([frame(pv.FUNDS, DAYS)]))
    assert not pv.history_due(when(12, 0)) and pv.history_due(when(6, 31, date(2026, 12, 17)))


def test_a_failed_read_waits_half_an_hour_and_keeps_what_is_held():
    pv.fetch_history(when(6, 30), Yahoo([frame(pv.FUNDS, DAYS)]))
    held = pv._hist["bars"]
    nxt = date(2026, 12, 17)
    assert pv.fetch_history(when(6, 30, nxt), Yahoo([None])) is False
    assert pv._hist["bars"] is held and not pv.history_due(when(6, 59, nxt)) and pv.history_due(when(7, 0, nxt))


def test_a_rate_limit_stops_every_yahoo_read_of_the_hub():
    y = Yahoo([None], errors={"SPY": "YFRateLimitError('Too Many Requests')"})
    now = when(11, 0)
    pv.refresh(now, y)
    assert ext_hours.backoff_active(now + timedelta(minutes=5))
    n = len(y.asked)
    pv.refresh(now + timedelta(minutes=11), y)
    assert len(y.asked) == n


def test_yesterdays_bars_are_not_todays_volume():
    y = Yahoo([frame(pv.FUNDS, DAYS), frame(list(pv.FUNDS) + [pv.YEN], [DAYS[-1]])])
    pv.refresh(when(9, 45), y)                                  # Yahoo still answers with the day before
    assert pv.current(when(9, 46))["volume"] == {}


def test_outside_the_session_there_is_no_figure():
    y = Yahoo([frame(pv.FUNDS, DAYS), frame(list(pv.FUNDS) + [pv.YEN], [TODAY])])
    pv.refresh(when(15, 58), y)
    assert pv.current(when(15, 59))["volume"]["SPY"]["x"] == 1.0
    assert pv.current(when(16, 0))["volume"] == {} and pv.current(when(9, 0, date(2026, 12, 17)))["volume"] == {}
