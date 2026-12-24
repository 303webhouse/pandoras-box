"""R-IV.1641(g): one row a session of the four Home calls, written after the close.
Made-up payloads; the insert is a fake -- no database is touched."""
import asyncio
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from stable_engine import phone_calls_daily as pcd

ET = ZoneInfo("America/New_York")


def _et(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=ET).astimezone(timezone.utc)


PAYLOAD = {"calls": {
    "market_mix": {"state": "ok", "word": "URSA MINOR", "lean": "bear", "number": 38, "reason": "x"},
    "regime": {"state": "ok", "word": "CORRECTION", "lean": "bear", "number": 3},
    "crowd": {"state": "no_reading", "word": None, "reason": "CFTC late"},
    "premium": {"state": "ok", "word": "PREMIUM FAIR", "lean": "neutral",
                "fact": {"implied": 14.4, "realized": 13.9}},
}}


@pytest.fixture(autouse=True)
def _reset():
    pcd.reset_for_tests()
    yield
    pcd.reset_for_tests()


def test_window_opens_40_minutes_after_the_close_and_shuts_4_hours_after():
    assert pcd.window(_et(2026, 12, 22, 16, 39)) is None
    assert pcd.window(_et(2026, 12, 22, 16, 40)) == date(2026, 12, 22)
    assert pcd.window(_et(2026, 12, 22, 19, 59)) == date(2026, 12, 22)
    assert pcd.window(_et(2026, 12, 22, 20, 0)) is None
    assert pcd.window(_et(2026, 12, 22, 11, 0)) is None


def test_a_half_day_uses_its_own_close_and_a_holiday_has_no_row():
    assert pcd.window(_et(2026, 12, 24, 13, 40)) == date(2026, 12, 24)
    assert pcd.window(_et(2026, 12, 25, 16, 45)) is None


def test_row_holds_the_four_words_and_their_numbers_and_no_reason():
    r = pcd.row_from(PAYLOAD)
    assert r["words"] == {"market_mix": "URSA MINOR", "regime": "CORRECTION", "crowd": None,
                          "premium": "PREMIUM FAIR"}
    assert r["detail"]["market_mix"]["number"] == 38
    assert r["detail"]["premium"]["fact"] == {"implied": 14.4, "realized": 13.9}
    assert all("reason" not in v for v in r["detail"].values())


def test_written_once_per_session_and_a_failure_retries_after_five_minutes():
    calls = []

    def fake(session, now, row):
        calls.append(session)
        if len(calls) == 1:
            raise OSError("db down")
        return True

    t0 = _et(2026, 12, 22, 16, 45)

    async def go():
        assert await pcd.maybe_write(t0, PAYLOAD, insert=fake) is None             # failed
        assert await pcd.maybe_write(t0 + timedelta(seconds=60), PAYLOAD, insert=fake) is None
        assert len(calls) == 1
        assert await pcd.maybe_write(t0 + timedelta(seconds=301), PAYLOAD, insert=fake) is True
        assert await pcd.maybe_write(t0 + timedelta(seconds=400), PAYLOAD, insert=fake) is None
        assert len(calls) == 2
        assert await pcd.maybe_write(_et(2026, 12, 22, 11, 0), PAYLOAD, insert=fake) is None

    asyncio.run(go())
