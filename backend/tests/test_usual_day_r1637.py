"""R-IV.1637(b)1 and (b)2: the ordinary day for every Home tile, and live credit.

Made-up numbers only. No network: the Yahoo history and the 5-minute frame are built here."""
import math
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import usual_day as ud
from stable_engine import ext_hours
from stable_engine import phone_home as ph

ET = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _clean():
    ud.reset_for_tests()
    ext_hours._credit.clear()
    yield
    ud.reset_for_tests()
    ext_hours._credit.clear()


# ── arithmetic ────────────────────────────────────────────────────────────────────────────────

def test_options_rule_is_annual_iv_over_root_252_in_percent():
    assert ud.options_day_pct(0.126) == pytest.approx(12.6 / math.sqrt(252))
    assert ud.options_day_pct(None) is None and ud.options_day_pct(0) is None


def test_changes_by_kind():
    assert ud.changes([20.0, 21.0, 19.5], "points") == [1.0, -1.5]
    assert ud.changes([4.10, 4.15], "bp") == [pytest.approx(5.0)]
    assert ud.changes([100.0, 101.0], "pct") == [pytest.approx(1.0)]
    assert ud.changes([100.0, None, 101.0], "pct") == []          # a gap breaks both pairs


def test_stdev_needs_sixty_changes_and_uses_the_last_sixty():
    assert ud.stdev([1.0] * 59) is None
    xs = [100.0] * 40 + [1.0, -1.0] * 30                           # the last 60 alternate
    assert ud.stdev(xs) == pytest.approx(math.sqrt(60 / 59))


def test_move_in_usual_days_is_signed():
    assert ud.in_usual_days(-1.5, 0.75) == -2.0
    assert ud.in_usual_days(1.0, None) is None and ud.in_usual_days(1.0, 0) is None


def test_a_dividend_is_added_back_on_its_ex_day():
    # 80.00 -> 79.60 with a 0.40 payout is flat, not a 0.5% fall.
    assert ud.total_return_changes([80.0, 79.6], [0.0, 0.40]) == [pytest.approx(0.0)]


# ── the held history: today's live daily bar is not a close ──────────────────────────────────

def _hold(today: date, n: int = 70):
    days = pd.bdate_range(end=pd.Timestamp(today), periods=n + 1)
    closes = {}
    for key, (sym, kind) in ud.HISTORY.items():
        closes[sym] = [(d.date(), 100.0 + (i % 2)) for i, d in enumerate(days)]
    closes["HYG"] = [(d.date(), 80.0 + 0.1 * (i % 2)) for i, d in enumerate(days)]
    closes["IEI"] = [(d.date(), 118.0) for d in days]
    ud._cache.update(day=today, closes=closes, divs={}, fetched_at=datetime(2026, 12, 23, 15, tzinfo=timezone.utc))
    return days


def test_history_sizes_drop_todays_row_and_name_the_prior_close():
    now = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)      # 13:00 ET Wed
    days = _hold(now.astimezone(ET).date())
    h = ud.history_sizes(now)
    assert h["VIX"]["prior_date"] == days[-2].date().isoformat()  # not today's live bar
    assert h["VIX"]["unit"] == "pts" and h["TNX"]["unit"] == "bp" and h["GC"]["unit"] == "%"
    assert h["VIX"]["size"] is not None and h["CREDIT"]["size"] is not None


def test_no_fetch_while_the_futures_loop_backs_off(monkeypatch):
    now = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(ext_hours, "backoff_active", lambda n: True)
    assert ud.refresh_due(now) is False


def test_a_failed_fetch_waits_thirty_minutes(monkeypatch):
    monkeypatch.setattr(ext_hours, "backoff_active", lambda n: False)
    now = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    ud._cache["tried_at"] = now
    assert ud.refresh_due(now.replace(minute=29)) is False
    assert ud.refresh_due(now.replace(hour=18, minute=31)) is True


def test_one_fetch_a_day_once_held(monkeypatch):
    monkeypatch.setattr(ext_hours, "backoff_active", lambda n: False)
    now = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    _hold(now.astimezone(ET).date())
    ud._cache["tried_at"] = None
    assert ud.refresh_due(now) is False


def test_fetch_is_one_download_of_all_eight_symbols():
    calls = []

    class FakeYF:
        class shared:
            _ERRORS = {}

        @staticmethod
        def download(syms, **kw):
            calls.append((list(syms), kw))
            idx = pd.bdate_range(end="2026-12-22", periods=5)
            cols = pd.MultiIndex.from_product([syms, ["Close", "Dividends"]])
            return pd.DataFrame(1.0, index=idx, columns=cols)

    assert ud.fetch(datetime(2026, 12, 23, 18, tzinfo=timezone.utc), yf=FakeYF) is True
    assert len(calls) == 1 and sorted(calls[0][0]) == sorted(ud.SYMBOLS) and len(ud.SYMBOLS) == 8
    assert calls[0][1]["interval"] == "1d"


# ── live credit ───────────────────────────────────────────────────────────────────────────────

def _frame(prices: dict, base_day: date, today: date):
    idx = [pd.Timestamp(datetime.combine(base_day, datetime.min.time()).replace(hour=15, minute=55), tz=ET),
           pd.Timestamp(datetime.combine(today, datetime.min.time()).replace(hour=11, minute=0), tz=ET)]
    cols = pd.MultiIndex.from_product([list(prices), ["Close"]])
    data = [[prices[s][0] for s in prices], [prices[s][1] for s in prices]]
    return pd.DataFrame(data, index=pd.DatetimeIndex(idx).tz_convert("UTC"), columns=cols)


def test_credit_is_hyg_percent_minus_iei_percent():
    now = datetime(2026, 12, 23, 16, 5, tzinfo=timezone.utc)      # 11:05 ET Wed
    f = _frame({"HYG": (80.0, 79.6), "IEI": (118.0, 118.0)}, date(2026, 12, 22), date(2026, 12, 23))
    cr = ext_hours.compute_credit(f, now, divs={"HYG": 0.0, "IEI": 0.0})
    assert cr["state"] == "ok" and cr["pct"] == pytest.approx(-0.5)


def test_credit_adds_back_hyg_dividend_on_its_ex_day():
    now = datetime(2026, 12, 23, 16, 5, tzinfo=timezone.utc)
    f = _frame({"HYG": (80.0, 79.6), "IEI": (118.0, 118.0)}, date(2026, 12, 22), date(2026, 12, 23))
    cr = ext_hours.compute_credit(f, now, divs={"HYG": 0.40, "IEI": 0.0})
    assert cr["pct"] == pytest.approx(0.0)


def test_credit_rides_the_one_futures_request_in_the_regular_session(monkeypatch):
    monkeypatch.setattr(ext_hours, "include_etfs", lambda now: False)
    plan = ext_hours.request_plan(datetime(2026, 12, 23, 16, 5, tzinfo=timezone.utc))
    assert "HYG" in plan["intraday"] and "IEI" in plan["intraday"] and plan["daily"] == []
    monkeypatch.setattr(ext_hours, "include_etfs", lambda now: True)
    plan = ext_hours.request_plan(datetime(2026, 12, 23, 23, 5, tzinfo=timezone.utc))
    assert "HYG" not in plan["intraday"]


# ── on the Home tiles ─────────────────────────────────────────────────────────────────────────

def test_index_tile_uses_the_options_rule():
    t = ph.attach_usual({"name": "S&P", "pct": -0.83}, {"SPY": {"iv_30d": 0.126, "session_date": "2026-12-23"}}, {})
    assert t["usual"]["rule"] == "options" and t["usual"]["unit"] == "%"
    assert t["usual"]["move"] == pytest.approx(round(-0.83 / (12.6 / math.sqrt(252)), 2))


def test_ten_year_moves_in_basis_points_and_vix_in_points():
    hist = {"TNX": {"size": 5.0, "unit": "bp"}, "VIX": {"size": 1.2, "unit": "pts", "prior_close": 14.0,
                                                         "prior_date": "2026-12-22"},
            "fetched_at": "x"}
    t = ph.attach_usual({"name": "10-year yield", "pct": None, "change_bp": -7.5}, {}, hist)
    assert t["usual"]["move"] == -1.5 and t["usual"]["rule"] == "history"
    v = ph.attach_usual({"name": "VIX", "last": 15.8, "pct": None, "day": "2026-12-23"}, {}, hist)
    assert v["change_pts"] == 1.8 and v["usual"]["move"] == 1.5


def test_no_figure_says_why_and_guesses_nothing():
    t = ph.attach_usual({"name": "Gold", "pct": 0.4}, {}, {})
    assert t["usual"]["size"] is None and t["usual"]["move"] is None
    assert t["usual"]["reason"] == "the daily history has not been read yet"
    t = ph.attach_usual({"name": "Nasdaq", "pct": 0.4}, {}, {})
    assert t["usual"]["reason"] == "no recent QQQ implied volatility and no prior VIX close"


def test_credit_takes_bitcoins_tile_only_in_the_regular_session():
    reg = ph.tiles({"index_strip": {"market_session": "regular", "indices": []},
                    "credit": {"state": "ok", "pct": -0.14, "legs": {}, "base_session": "2026-12-22"}},
                   {}, datetime(2026, 12, 23, 16, 5, tzinfo=timezone.utc))
    assert reg[-1]["name"] == "Credit" and reg[-1]["pct"] == -0.14
    night = ph.tiles({"index_strip": {"market_session": "closed", "indices": []}}, {},
                     datetime(2026, 12, 24, 2, 5, tzinfo=timezone.utc))
    assert night[-1]["name"] == "Bitcoin" and len(night) == len(reg) == 9


def test_vix_curve_word_is_vix_over_vix3m():
    now = datetime(2026, 12, 23, tzinfo=timezone.utc)
    fp = {"curve": {"tenors": ["9D", "1M", "3M", "6M"], "values": [12.0, 15.0, 19.0, 21.0]}}
    assert ph.vix_tile(fp, None, now)["curve"]["word"] == "CALM"          # 0.789
    fp["curve"]["values"] = [17.0, 18.0, 19.0, 20.0]
    assert ph.vix_tile(fp, None, now)["curve"]["word"] == "FLAT"          # 0.947
    fp["curve"]["values"] = [21.0, 19.0, 19.0, 19.5]
    assert ph.vix_tile(fp, None, now)["curve"]["word"] == "STRESS"        # 1.000
