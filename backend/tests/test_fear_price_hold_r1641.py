"""R-IV.1641(c)5: /api/fear-price's yfinance download is held -- 15 minutes in the session,
the close to the next open outside it (after a 30-minute settling window), and a failure
retries after 5 minutes. Made-up series only; no vendor call."""
import asyncio
import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from api import fear_price as fpr

ET = ZoneInfo("America/New_York")


def _et(y, m, d, hh, mm):
    return dt.datetime(y, m, d, hh, mm, tzinfo=ET).astimezone(dt.timezone.utc)


@pytest.fixture(autouse=True)
def _reset():
    fpr.reset_hold_for_tests()
    yield
    fpr.reset_hold_for_tests()


def test_hold_is_15_minutes_in_session():
    now = _et(2026, 12, 22, 11, 0)                       # a Tuesday, regular session
    assert fpr.hold_until(now) - now == dt.timedelta(seconds=900)


def test_hold_after_the_settling_window_runs_to_the_next_open():
    now = _et(2026, 12, 22, 17, 0)                       # Tuesday evening
    assert fpr.hold_until(now) == dt.datetime(2026, 12, 23, 9, 30, tzinfo=ET)


def test_the_first_30_minutes_after_a_close_stay_on_15_minutes():
    now = _et(2026, 12, 22, 16, 10)
    assert fpr.hold_until(now) - now == dt.timedelta(seconds=900)


def test_half_day_close_starts_its_own_settling_window():
    # Thu 12-24 closes 13:00 ET; 13:10 is inside the window, 14:00 holds to Monday's open.
    assert fpr.hold_until(_et(2026, 12, 24, 13, 10)) - _et(2026, 12, 24, 13, 10) == dt.timedelta(seconds=900)
    assert fpr.hold_until(_et(2026, 12, 24, 14, 0)) == dt.datetime(2026, 12, 28, 9, 30, tzinfo=ET)


def test_one_download_per_hold_and_concurrent_reads_share_it(monkeypatch):
    calls = []

    def fake():
        calls.append(1)
        return {s: [14.1, 14.4] for s in fpr._symbols()}               # one that lacks a symbol waits less (R-IV.1683)

    monkeypatch.setattr(fpr, "_series", fake)
    now = _et(2026, 12, 22, 11, 0)

    async def go():
        await asyncio.gather(*[fpr.held_series(now) for _ in range(5)])
        await fpr.held_series(now + dt.timedelta(seconds=899))
        assert len(calls) == 1
        await fpr.held_series(now + dt.timedelta(seconds=901))
        assert len(calls) == 2

    asyncio.run(go())


def test_a_failed_download_is_not_held_and_waits_five_minutes(monkeypatch):
    calls = []
    monkeypatch.setattr(fpr, "_series", lambda: calls.append(1) or {})
    now = _et(2026, 12, 22, 11, 0)

    async def go():
        assert await fpr.held_series(now) == {}
        assert await fpr.held_series(now + dt.timedelta(seconds=299)) == {}
        assert len(calls) == 1
        await fpr.held_series(now + dt.timedelta(seconds=301))
        assert len(calls) == 2

    asyncio.run(go())
