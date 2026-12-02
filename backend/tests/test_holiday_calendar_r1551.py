"""Holiday-calendar tests for R-IV.1551 (holiday and early-close repair).

The repo's one calendar is stable_engine/market_calendar.py; these tests cover what
R-IV.1551 added to it and what the quote jobs, S8, the flow poller and /health read from it.

Covers:
  - stable_engine.market_calendar module correctness (R-IV.1524(f), R-IV.1536(e))
  - due_slot() zero-slot behaviour on a full closure (2026-11-26 Thanksgiving)
  - due_slot() early-close slot list on 2026-11-27 (13:00 ET close → 10:00–12:30)
  - Non-regression: dates in Oct–Nov 2026 before the holiday period give the
    same slot lists as a weekday rule would have produced
  - Calendar expiry state (R-IV.1536(g))
  - in_market_hours() shared session condition (R-IV.1536(h))
"""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

ET = ZoneInfo("America/New_York")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _et(d: date, h: int, m: int, s: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, s, tzinfo=ET)


THANKSGIVING_2026 = date(2026, 11, 26)   # full closure
BLACK_FRIDAY_2026 = date(2026, 11, 27)   # early close (13:00 ET)
XMAS_EVE_2026 = date(2026, 12, 24)       # early close (13:00 ET)
XMAS_2027 = date(2027, 12, 24)           # full closure (observed)

NORMAL_MONDAY = date(2026, 10, 26)       # plain trading day


# ---------------------------------------------------------------------------
# Part 1 — stable_engine.market_calendar module
# ---------------------------------------------------------------------------

class TestMarketCalendarModule:
    def test_thanksgiving_is_holiday(self):
        from stable_engine.market_calendar import is_market_holiday
        assert is_market_holiday(THANKSGIVING_2026) is True

    def test_black_friday_is_not_a_holiday(self):
        from stable_engine.market_calendar import is_market_holiday
        assert is_market_holiday(BLACK_FRIDAY_2026) is False

    def test_black_friday_is_early_close(self):
        from stable_engine.market_calendar import early_close_time
        assert early_close_time(BLACK_FRIDAY_2026) == time(13, 0)

    def test_xmas_eve_2026_is_early_close(self):
        from stable_engine.market_calendar import early_close_time
        assert early_close_time(XMAS_EVE_2026) == time(13, 0)

    def test_xmas_2027_is_full_closure_not_early_close(self):
        from stable_engine.market_calendar import is_market_holiday, early_close_time
        assert is_market_holiday(XMAS_2027) is True
        assert early_close_time(XMAS_2027) is None

    def test_the_list_is_nyse_s_list(self):
        """Every 2026-27 closure and early close, as NYSE's hours-calendars page listed them on 2026-12-02."""
        from stable_engine.market_calendar import MARKET_HOLIDAYS, EARLY_CLOSE_DATES
        assert frozenset(d for d in MARKET_HOLIDAYS if d.year >= 2026) == frozenset({
            date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
            date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
            date(2026, 11, 26), date(2026, 12, 25),
            date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
            date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6),
            date(2027, 11, 25), date(2027, 12, 24),
        })
        assert EARLY_CLOSE_DATES == frozenset({
            date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26),
        })

    def test_good_friday_2027_is_march_26_not_april_2(self):
        from stable_engine.market_calendar import is_market_holiday, is_trading_day
        assert is_market_holiday(date(2027, 3, 26)) is True
        assert is_trading_day(date(2027, 4, 2)) is True

    def test_dec_31_2027_is_not_a_holiday(self):
        """R-IV.1536(e): 2027-12-31 is NOT an NYSE holiday."""
        from stable_engine.market_calendar import is_market_holiday, is_trading_day
        assert is_market_holiday(date(2027, 12, 31)) is False
        assert is_trading_day(date(2027, 12, 31)) is True

    def test_thanksgiving_is_not_a_trading_day(self):
        from stable_engine.market_calendar import is_trading_day
        assert is_trading_day(THANKSGIVING_2026) is False

    def test_black_friday_is_a_trading_day(self):
        from stable_engine.market_calendar import is_trading_day
        assert is_trading_day(BLACK_FRIDAY_2026) is True

    def test_normal_monday_is_a_trading_day(self):
        from stable_engine.market_calendar import is_trading_day
        assert is_trading_day(NORMAL_MONDAY) is True

    def test_session_close_thanksgiving(self):
        from stable_engine.market_calendar import session_close
        assert session_close(THANKSGIVING_2026) is None

    def test_session_close_black_friday(self):
        from stable_engine.market_calendar import session_close
        assert session_close(BLACK_FRIDAY_2026) == time(13, 0)

    def test_session_close_normal_day(self):
        from stable_engine.market_calendar import session_close
        assert session_close(NORMAL_MONDAY) == time(16, 0)


# ---------------------------------------------------------------------------
# Part 2 — in_market_hours() shared session condition (R-IV.1536(h))
# ---------------------------------------------------------------------------

class TestInMarketHours:
    def test_holiday_is_never_in_market_hours(self):
        from stable_engine.market_calendar import in_market_hours
        assert in_market_hours(_et(THANKSGIVING_2026, 10, 30)) is False
        assert in_market_hours(_et(THANKSGIVING_2026, 12, 0)) is False

    def test_before_open_is_not_in_market_hours(self):
        from stable_engine.market_calendar import in_market_hours
        assert in_market_hours(_et(NORMAL_MONDAY, 9, 29)) is False

    def test_at_open_is_in_market_hours(self):
        from stable_engine.market_calendar import in_market_hours
        assert in_market_hours(_et(NORMAL_MONDAY, 9, 30)) is True

    def test_at_normal_close_is_not_in_market_hours(self):
        from stable_engine.market_calendar import in_market_hours
        assert in_market_hours(_et(NORMAL_MONDAY, 16, 0)) is False

    def test_before_early_close_is_in_market_hours(self):
        from stable_engine.market_calendar import in_market_hours
        assert in_market_hours(_et(BLACK_FRIDAY_2026, 12, 59)) is True

    def test_at_early_close_is_not_in_market_hours(self):
        from stable_engine.market_calendar import in_market_hours
        assert in_market_hours(_et(BLACK_FRIDAY_2026, 13, 0)) is False

    def test_after_early_close_is_not_in_market_hours(self):
        from stable_engine.market_calendar import in_market_hours
        assert in_market_hours(_et(BLACK_FRIDAY_2026, 15, 0)) is False

    def test_weekend_is_not_in_market_hours(self):
        from stable_engine.market_calendar import in_market_hours
        sat = date(2026, 11, 28)
        assert in_market_hours(_et(sat, 11, 0)) is False


# ---------------------------------------------------------------------------
# Part 3 — OQC due_slot() on closure and early-close days
# ---------------------------------------------------------------------------

class TestOQCDueSlotHolidayAware:
    def test_thanksgiving_yields_no_slot(self):
        """Full closure → due_slot returns None at any time."""
        from jobs.option_quote_capture import due_slot
        assert due_slot(_et(THANKSGIVING_2026, 10, 30)) is None
        assert due_slot(_et(THANKSGIVING_2026, 12, 0)) is None
        assert due_slot(_et(THANKSGIVING_2026, 14, 0)) is None

    def test_black_friday_before_open_yields_no_slot(self):
        from jobs.option_quote_capture import due_slot
        assert due_slot(_et(BLACK_FRIDAY_2026, 9, 45)) is None

    def test_black_friday_10_30_yields_slot(self):
        from jobs.option_quote_capture import due_slot
        assert due_slot(_et(BLACK_FRIDAY_2026, 10, 35)) == time(10, 30)

    def test_black_friday_12_30_yields_slot(self):
        from jobs.option_quote_capture import due_slot
        assert due_slot(_et(BLACK_FRIDAY_2026, 12, 35)) == time(12, 30)

    def test_black_friday_after_early_close_yields_no_slot(self):
        """13:00 is the close — slots at or after it are excluded."""
        from jobs.option_quote_capture import due_slot
        assert due_slot(_et(BLACK_FRIDAY_2026, 13, 5)) is None
        assert due_slot(_et(BLACK_FRIDAY_2026, 15, 59, 30)) is None

    def test_black_friday_full_slot_list_is_10_to_12_30(self):
        """The six slots 10:00, 10:30, 11:00, 11:30, 12:00, 12:30 and nothing else."""
        from jobs.option_quote_capture import SLOT_TIMES_ET, CLOSE_SLOT
        from stable_engine.market_calendar import early_close_time, CALENDAR_HORIZON
        d = BLACK_FRIDAY_2026
        ec = early_close_time(d)
        assert ec is not None
        slots = [s for s in list(SLOT_TIMES_ET) + [CLOSE_SLOT] if s < ec]
        expected = [time(10, 0), time(10, 30), time(11, 0), time(11, 30),
                    time(12, 0), time(12, 30)]
        assert slots == expected

    def test_normal_day_includes_close_slot(self):
        """On a normal day 15:59 is the close slot."""
        from jobs.option_quote_capture import due_slot, CLOSE_SLOT
        assert due_slot(_et(NORMAL_MONDAY, 15, 59, 30)) == CLOSE_SLOT


# ---------------------------------------------------------------------------
# Part 4 — OQG due_slot() on closure and early-close days
# ---------------------------------------------------------------------------

class TestOQGDueSlotHolidayAware:
    def test_thanksgiving_yields_no_slot(self):
        from jobs.option_quote_grid import due_slot
        assert due_slot(_et(THANKSGIVING_2026, 10, 0)) is None
        assert due_slot(_et(THANKSGIVING_2026, 12, 0)) is None

    def test_black_friday_12_55_yields_slot(self):
        """Last 5-minute slot before 13:00 close."""
        from jobs.option_quote_grid import due_slot
        assert due_slot(_et(BLACK_FRIDAY_2026, 12, 57)) == time(12, 55)

    def test_black_friday_13_00_yields_no_slot(self):
        from jobs.option_quote_grid import due_slot
        assert due_slot(_et(BLACK_FRIDAY_2026, 13, 2)) is None

    def test_normal_day_15_55_yields_slot(self):
        from jobs.option_quote_grid import due_slot
        assert due_slot(_et(NORMAL_MONDAY, 15, 57)) == time(15, 55)


# ---------------------------------------------------------------------------
# Part 5 — Non-regression: Oct 26 to Nov 20 slot lists unchanged
# ---------------------------------------------------------------------------

class TestNonRegressionPreHoliday:
    """Dates before Thanksgiving must yield the same slots they would under a
    pure weekday rule — no calendar-driven truncation on normal sessions."""

    @pytest.mark.parametrize("d", [
        date(2026, 10, 26),  # Monday
        date(2026, 10, 27),  # Tuesday
        date(2026, 11, 2),   # Monday
        date(2026, 11, 20),  # Friday (last Friday before Thanksgiving week)
    ])
    def test_oqc_full_session_includes_15_59(self, d):
        from jobs.option_quote_capture import due_slot, CLOSE_SLOT
        result = due_slot(_et(d, 15, 59, 30))
        assert result == CLOSE_SLOT, f"Expected CLOSE_SLOT on {d}, got {result}"

    @pytest.mark.parametrize("d", [
        date(2026, 10, 26),
        date(2026, 10, 27),
        date(2026, 11, 2),
        date(2026, 11, 20),
    ])
    def test_oqg_full_session_includes_15_55(self, d):
        from jobs.option_quote_grid import due_slot
        result = due_slot(_et(d, 15, 57))
        assert result == time(15, 55), f"Expected time(15,55) on {d}, got {result}"

    def test_weekends_still_yield_no_slot_oqc(self):
        from jobs.option_quote_capture import due_slot
        assert due_slot(_et(date(2026, 11, 7), 12, 0)) is None   # Saturday

    def test_weekends_still_yield_no_slot_oqg(self):
        from jobs.option_quote_grid import due_slot
        assert due_slot(_et(date(2026, 11, 7), 12, 0)) is None   # Saturday


# ---------------------------------------------------------------------------
# Part 6 — Calendar expiry state (R-IV.1536(g))
# ---------------------------------------------------------------------------

class TestCalendarExpiryState:
    def test_ok_well_before_end(self):
        from stable_engine.market_calendar import calendar_expiry_state
        assert calendar_expiry_state(date(2026, 12, 1)) == "ok"

    def test_warning_within_60_days(self):
        from stable_engine.market_calendar import calendar_expiry_state, CALENDAR_HORIZON
        from datetime import timedelta
        near = CALENDAR_HORIZON - timedelta(days=59)
        assert calendar_expiry_state(near) == "warning"

    def test_warning_at_exactly_60_days(self):
        from stable_engine.market_calendar import calendar_expiry_state, CALENDAR_HORIZON
        from datetime import timedelta
        boundary = CALENDAR_HORIZON - timedelta(days=60)
        assert calendar_expiry_state(boundary) == "warning"

    def test_ok_at_61_days(self):
        from stable_engine.market_calendar import calendar_expiry_state, CALENDAR_HORIZON
        from datetime import timedelta
        just_outside = CALENDAR_HORIZON - timedelta(days=61)
        assert calendar_expiry_state(just_outside) == "ok"

    def test_expired_the_day_after_last_date(self):
        from stable_engine.market_calendar import calendar_expiry_state, CALENDAR_HORIZON
        from datetime import timedelta
        after = CALENDAR_HORIZON + timedelta(days=1)
        assert calendar_expiry_state(after) == "expired"

    def test_expired_well_after_last_date(self):
        from stable_engine.market_calendar import calendar_expiry_state
        assert calendar_expiry_state(date(2028, 6, 1)) == "expired"


# ---------------------------------------------------------------------------
# Part 7 — the /health block (R-IV.1554(d)1)
# ---------------------------------------------------------------------------

class TestCalendarHealthBlock:
    def test_ok_has_no_message(self):
        from stable_engine.market_calendar import calendar_health
        b = calendar_health(date(2026, 12, 2))
        assert b["state"] == "ok"
        assert b["message"] is None
        assert b["last_date"] == "2027-12-31"
        assert b["days_left"] == 394

    def test_warning_says_how_many_days(self):
        from stable_engine.market_calendar import calendar_health
        b = calendar_health(date(2027, 11, 1))
        assert b["state"] == "warning"
        assert "60 days left" in b["message"]

    def test_expired_says_weekday_rule(self):
        from stable_engine.market_calendar import calendar_health
        b = calendar_health(date(2028, 1, 1))
        assert b["state"] == "expired"
        assert "EXPIRED" in b["message"] and "weekday rule" in b["message"]

    def test_health_serves_the_block(self, client):
        body = client.get("/health").json()
        assert body["market_calendar"]["state"] in ("ok", "warning", "expired")
        assert body["market_calendar"]["last_date"] == "2027-12-31"

    def test_block_does_not_degrade_health(self, client):
        body = client.get("/health").json()
        assert not any("calendar" in d for d in body.get("degraded_by", []))
