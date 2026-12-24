"""R-IV.1655(a): SPY's overnight volume, recorded when the last half hour is four times its usual. Never sent.
Made-up volumes; no database, no vendor, no push."""
import asyncio
import inspect
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stable_engine import overnight_volume as ov  # noqa: E402

ET = ZoneInfo("America/New_York")
NIGHTS = [date(2027, 1, d) for d in (4, 5, 6, 7, 8, 11, 12, 13, 14, 15)]       # the closes; Mon to Fri twice
TONIGHT = date(2027, 1, 19)


def night(close, per_half_hour, burst=None, off=1):
    """A night's reads, every five minutes from 9 PM to 9:29 AM ET, `off` minutes past the mark.
    `burst` = (minutes since 8 PM when it starts, shares it adds over the next 30 minutes)."""
    start = datetime(close.year, close.month, close.day, 20, 0, tzinfo=ET)
    out = []
    for m in range(60, 810, 5):
        v = per_half_hour * (m / 30.0)
        if burst and m > burst[0]:
            v += burst[1] * min(1.0, (m - burst[0]) / 30.0)
        out.append((close, (start + timedelta(minutes=m + off)).astimezone(timezone.utc), int(v)))
    return out


def book(n=10, per=20_000):
    return [r for c in NIGHTS[-n:] for r in night(c, per)]


def at(minutes):
    return (datetime(TONIGHT.year, TONIGHT.month, TONIGHT.day, 20, 0, tzinfo=ET) + timedelta(minutes=minutes)).astimezone(timezone.utc)


def test_the_clock_starts_at_8_pm_and_the_open_is_810():
    for h, m, want in ((21, 0, 60), (0, 0, 240), (4, 0, 480), (9, 30, 810)):
        d = 19 if h >= 20 else 20
        assert ov.clock_minutes(datetime(2027, 1, d, h, m, tzinfo=ET)) == want


def test_an_ordinary_night_records_nothing():
    reads = book() + night(TONIGHT, 20_000)
    assert all(ov.decide(reads, TONIGHT, at(m + 1)) is None for m in range(60, 810, 5))


def test_a_burst_of_four_times_the_usual_is_recorded_with_its_figures():
    reads = book() + night(TONIGHT, 20_000, burst=(240, 80_000))                # after midnight ET
    hits = [m for m in range(60, 810, 5) if ov.decide(reads, TONIGHT, at(m + 1))]
    assert hits and hits[0] == 265                                             # 5/6 of the burst in: 4.3 times
    e = ov.decide(reads, TONIGHT, at(271))
    assert e == {"shares": 100_000, "usual": 20_000.0, "nights": 10}


def test_the_floor_keeps_small_nights_quiet_and_is_higher_from_4_am():
    thin = book(per=5_000)
    assert ov.decide(thin + night(TONIGHT, 5_000, burst=(240, 45_000)), TONIGHT, at(271)) is None    # 10 times, 50,000 shares
    morning = night(TONIGHT, 20_000, burst=(600, 150_000))
    assert ov.decide(book() + morning, TONIGHT, at(631)) is None                                     # 8.5 times, 170,000 shares
    assert ov.decide(book() + night(TONIGHT, 20_000, burst=(600, 200_000)), TONIGHT, at(631))["shares"] == 220_000


def test_no_usual_before_five_nights():
    burst = night(TONIGHT, 20_000, burst=(240, 80_000))
    assert ov.decide(book(4) + burst, TONIGHT, at(271)) is None
    assert ov.decide(book(5) + burst, TONIGHT, at(271))["nights"] == 5


def test_only_the_last_ten_nights_and_never_a_later_read():
    old = [r for d in (date(2026, 12, 28), date(2026, 12, 29)) for r in night(d, 900_000)]
    reads = old + book() + night(TONIGHT, 20_000, burst=(240, 80_000))
    assert ov.decide(reads, TONIGHT, at(271))["usual"] == 20_000.0
    assert ov.decide(reads, TONIGHT, at(236)) is None                          # the burst has not happened yet


def test_a_gap_or_a_count_that_went_down_is_not_a_half_hour():
    tonight = [r for r in night(TONIGHT, 20_000, burst=(240, 80_000)) if r[1] != at(241)]
    gap = [r for r in tonight if not at(228) <= r[1] <= at(252)]
    assert ov.decide(book() + gap, TONIGHT, at(271)) is None
    assert ov.half_hour([(at(240), 90_000), (at(270), 80_000)], 270) is None


def test_the_first_half_hour_ends_at_half_past_nine():
    reads = book() + night(TONIGHT, 200_000)
    assert ov.decide(reads, TONIGHT, at(86)) is None
    assert ov.decide(reads, TONIGHT, at(91)) is not None
    assert ov.decide(reads, TONIGHT, at(810)) is None


# ── the check in the loop ────────────────────────────────────────────────────────────────────

def _row(minute, **kw):
    return dict({"symbol": "SPY", "base_date": TONIGHT, "session": "overnight", "volume": 1, "pct": -0.4, "read_at": at(minute)}, **kw)


def _check(row, reads, wrote, opened, already=False):
    return asyncio.run(ov.check([{"symbol": "QQQ"}, row], row["read_at"], history=lambda since: reads,
                                write=lambda e: not already and (wrote.append(e) or True),
                                at_open=lambda d, p: opened.append((d, p))))


def test_one_row_a_night_with_spys_move_then():
    reads, wrote, opened = book() + night(TONIGHT, 20_000, burst=(240, 80_000)), [], []
    e = _check(_row(271), reads, wrote, opened)
    assert e == wrote[0] and e["pct_then"] == -0.4 and e["base_date"] == TONIGHT and e["session"] == "overnight"
    assert _check(_row(276), reads, wrote, opened, already=True) is None and len(wrote) == 1 and opened == []


def test_the_open_is_noted_from_9_20_whatever_the_volume():
    opened = []
    _check(_row(795, session="pre_market"), book(), [], opened)
    assert opened == []
    _check(_row(801, session="pre_market", pct=0.7), book(), [], opened)
    assert opened == [(TONIGHT, 0.7)]


@pytest.mark.parametrize("row", [_row(271, session="after_hours"), _row(271, volume=None), _row(271, base_date=None)])
def test_a_read_it_cannot_use_is_left_alone(row):
    assert _check(row, book(), [], []) is None


def test_a_failure_never_reaches_the_loop():
    def boom(since):
        raise RuntimeError("db down")
    assert asyncio.run(ov.check([_row(271)], at(271), history=boom)) is None


def test_it_cannot_send_and_asks_no_vendor():
    code = inspect.getsource(ov)
    for word in ("ntfy", "webhook", "httpx", "requests", "uw_api", "yfinance", "push("):
        assert word not in code, word


def test_the_loop_runs_it_after_the_reads_are_stored():
    from jobs import stable_jobs as sj
    src = inspect.getsource(sj._overnight_tick)
    assert src.index("overnight_line.store") < src.index("offhours_alerts.check") < src.index("overnight_volume.check")
