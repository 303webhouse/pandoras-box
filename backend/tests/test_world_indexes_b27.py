"""R-IV.1614(c)3 -- build 27: other markets (Nikkei 225, Hang Seng, DAX, FTSE 100, Euro Stoxx 50).

Every frame is MADE UP. The clock is passed in, never read.
1. Each index keeps its own calendar: sessions, lunch breaks, holidays, half days, early closes,
   unconfirmed hours, and the horizon (past it: unknown, never inferred).
2. The pure computation: each index against its OWN previous close, the lateness measured only
   while open, no bars -> NO READING.
3. The lines as served: open with lateness, stale, lunch break, closed with the next open, holiday.
4. The sharp figure: the 95th percentile of |moves| over 500 sessions, floored at 1.5%.
5. The alerts ship OFF: check() returns [] and calls nothing. With the switch forced on in a test,
   build 24's form: once per direction per session, quiet in US RTH, quiet when not open.
6. The six ETF proxies are named as ETFs.
7. Reads ride the futures loop on the exchanges' clocks.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import world_indexes as wi

UTC = timezone.utc
TOKYO, HK, BERLIN, LONDON = (ZoneInfo(z) for z in ("Asia/Tokyo", "Asia/Hong_Kong", "Europe/Berlin", "Europe/London"))


def at(tz, y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=tz).astimezone(UTC)


# ------------------------------------------------------------------ 1. calendars
def test_tokyo_session_lunch_and_close():
    assert wi.status_at("^N225", at(TOKYO, 2026, 12, 10, 10, 0))[0] == wi.OPEN
    st, nxt = wi.status_at("^N225", at(TOKYO, 2026, 12, 10, 12, 0))
    assert st == wi.BREAK and nxt == at(TOKYO, 2026, 12, 10, 12, 30)
    st, nxt = wi.status_at("^N225", at(TOKYO, 2026, 12, 10, 16, 0))
    assert st == wi.CLOSED and nxt == at(TOKYO, 2026, 12, 11, 9, 0)


def test_tokyo_new_years_eve_is_a_holiday_and_the_next_open_skips_the_weekend():
    st, nxt = wi.status_at("^N225", at(TOKYO, 2026, 12, 31, 10, 0))
    assert st == wi.HOLIDAY
    assert nxt == at(TOKYO, 2027, 1, 4, 9, 0)        # Jan 1 holiday, 2-3 a weekend


def test_hong_kong_half_day_has_no_afternoon():
    assert wi.status_at("^HSI", at(HK, 2026, 12, 24, 11, 0))[0] == wi.OPEN
    assert wi.status_at("^HSI", at(HK, 2026, 12, 24, 14, 0))[0] == wi.CLOSED
    assert wi.status_at("^HSI", at(HK, 2026, 12, 23, 14, 0))[0] == wi.OPEN


def test_london_early_close_and_boxing_day_substitute():
    assert wi.status_at("^FTSE", at(LONDON, 2026, 12, 24, 12, 0))[0] == wi.OPEN
    assert wi.status_at("^FTSE", at(LONDON, 2026, 12, 24, 13, 0))[0] == wi.CLOSED
    assert wi.status_at("^FTSE", at(LONDON, 2026, 12, 28, 10, 0))[0] == wi.HOLIDAY


def test_xetra_last_day_hours_are_not_guessed():
    assert wi.status_at("^GDAXI", at(BERLIN, 2026, 12, 30, 10, 0))[0] == wi.UNKNOWN
    assert wi.status_at("^STOXX50E", at(BERLIN, 2026, 12, 30, 10, 0))[0] == wi.OPEN


def test_past_the_horizon_is_unknown_never_inferred():
    assert wi.is_session_day("^GDAXI", date(2028, 1, 4)) is None
    assert wi.status_at("^GDAXI", at(BERLIN, 2028, 1, 4, 10, 0)) == (wi.UNKNOWN, None)


def test_every_listed_holiday_is_a_weekday_inside_the_horizon():
    for name in ("JPX_HOLIDAYS", "HKEX_HOLIDAYS", "HKEX_HALF_DAYS", "XETRA_HOLIDAYS", "LSE_HOLIDAYS",
                 "LSE_EARLY_CLOSE", "EUREX_HOLIDAYS", "XETRA_UNCONFIRMED"):
        for d in getattr(wi, name):
            assert d.weekday() < 5, (name, d)
            assert wi.CALENDAR_FIRST <= d <= wi.CALENDAR_LAST, (name, d)


# ------------------------------------------------------------------ 2. the pure computation
def _intra(bars: dict) -> pd.DataFrame:
    """{sym: [(utc datetime, close), ...]} as yfinance's grouped 5-minute frame."""
    frames = {}
    for sym, pts in bars.items():
        idx = pd.DatetimeIndex([t for t, _ in pts]).tz_convert("UTC")
        frames[sym] = pd.DataFrame({"Close": [v for _, v in pts]}, index=idx)
    return pd.concat(frames, axis=1)


def _daily(closes: dict) -> pd.DataFrame:
    frames = {}
    for sym, pts in closes.items():
        idx = pd.DatetimeIndex([pd.Timestamp(d) for d, _ in pts])
        frames[sym] = pd.DataFrame({"Close": [v for _, v in pts]}, index=idx)
    return pd.concat(frames, axis=1)


NOW = at(TOKYO, 2026, 12, 10, 10, 20)     # Thu 10:20 Tokyo = Wed 20:20 ET


def test_each_index_against_its_own_previous_close_with_lateness_while_open():
    bar = at(TOKYO, 2026, 12, 10, 10, 0)          # starts 10:00, ends 10:05, fetched 10:20
    intra = _intra({"^N225": [(bar - timedelta(minutes=5), 50100.0), (bar, 50250.0)]})
    daily = _daily({"^N225": [(date(2026, 12, 8), 49000.0), (date(2026, 12, 9), 50000.0)]})
    rows = {r["symbol"]: r for r in wi.compute_rows(intra, daily, NOW)}
    n = rows["^N225"]
    assert n["prev_date"] == date(2026, 12, 9) and n["prev_close"] == 50000.0
    assert n["pct"] == pytest.approx(0.5) and n["status"] == wi.OPEN
    assert n["lateness_s"] == 15 * 60
    assert rows["^HSI"]["last"] is None and rows["^HSI"]["reason"] == "the vendor returned no bars"


def test_lateness_is_not_measured_while_closed():
    bar = at(BERLIN, 2026, 12, 9, 17, 25)
    intra = _intra({"^GDAXI": [(bar, 24000.0)]})
    daily = _daily({"^GDAXI": [(date(2026, 12, 8), 23800.0)]})
    rows = {r["symbol"]: r for r in wi.compute_rows(intra, daily, NOW)}
    assert rows["^GDAXI"]["status"] == wi.CLOSED and rows["^GDAXI"]["lateness_s"] is None
    assert rows["^GDAXI"]["prev_date"] == date(2026, 12, 8)


def test_the_previous_close_falls_back_to_the_intraday_frame():
    intra = _intra({"^N225": [(at(TOKYO, 2026, 12, 9, 15, 25), 50000.0), (at(TOKYO, 2026, 12, 10, 10, 0), 49500.0)]})
    rows = {r["symbol"]: r for r in wi.compute_rows(intra, None, NOW)}
    assert rows["^N225"]["prev_date"] == date(2026, 12, 9) and rows["^N225"]["pct"] == pytest.approx(-1.0)


# ------------------------------------------------------------------ 3. the lines
def _row(sym, last, prev, prev_date, bar_ts, late=None, status=wi.OPEN):
    return {"symbol": sym, "label": wi.INDEXES[sym]["label"], "last": last, "prev_close": prev,
            "prev_date": prev_date, "pct": round((last / prev - 1) * 100, 3), "bar_ts": bar_ts,
            "session_date": bar_ts.astimezone(wi.zone(sym)).date(), "lateness_s": late, "status": status,
            "reason": None, "fetched_at": bar_ts}


def test_open_line_has_price_change_time_and_lateness():
    r = _row("^N225", 50250.0, 50000.0, date(2026, 12, 9), at(TOKYO, 2026, 12, 10, 10, 0), late=900)
    line = wi.line_for("^N225", r, NOW)
    assert line["text"] == "Nikkei 225 · 50,250.00 · +0.5% vs Wed close · 8:05 PM ET · ~15 min late"
    assert line["state"] == "ok"


def test_a_stuck_price_is_stale_with_its_age():
    r = _row("^N225", 50250.0, 50000.0, date(2026, 12, 9), at(TOKYO, 2026, 12, 10, 9, 0), late=900)
    line = wi.line_for("^N225", r, at(TOKYO, 2026, 12, 10, 10, 0))
    assert line["state"] == "stale" and line["text"].endswith("55 min old")


def test_lunch_break_and_closed_lines():
    r = _row("^HSI", 25100.0, 25000.0, date(2026, 12, 9), at(HK, 2026, 12, 10, 11, 55))
    line = wi.line_for("^HSI", r, at(HK, 2026, 12, 10, 12, 30))
    assert line["text"] == "Hang Seng · lunch break · 25,100.00 · +0.4% vs Wed close · resumes 12:00 AM ET"
    r = _row("^GDAXI", 24000.0, 24100.0, date(2026, 12, 8), at(BERLIN, 2026, 12, 9, 17, 25))
    line = wi.line_for("^GDAXI", r, NOW)
    assert line["text"] == "DAX · closed · 24,000.00 · −0.4% vs Tue close · opens Thu 3:00 AM ET"
    assert line["state"] == "closed"


def test_holiday_line_names_the_exchange_calendar():
    r = _row("^FTSE", 9800.0, 9750.0, date(2026, 12, 23), at(LONDON, 2026, 12, 24, 12, 25))
    line = wi.line_for("^FTSE", r, at(LONDON, 2026, 12, 28, 10, 0))
    assert line["text"].startswith("FTSE 100 · holiday (London calendar) · last 9,800.00")
    assert line["text"].endswith("opens Tue 3:00 AM ET")


def test_no_row_is_no_reading():
    line = wi.line_for("^STOXX50E", None, NOW)
    assert line["text"] == "Euro Stoxx 50 · NO READING" and line["state"] == "no_reading"


def test_payload_serves_five_lines_in_order_and_says_alerts_are_on():
    p = wi.payload(NOW, rows=[], sharp={})
    assert [l["symbol"] for l in p["lines"]] == list(wi.ORDER)
    assert p["alerts_on"] is True and p["display_only"] is False      # R-IV.1616(b)3


# ------------------------------------------------------------------ 4. sharp
def test_sharp_is_the_95th_percentile_floored_at_one_and_a_half():
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(601)]
    big = [100.0]
    for i in range(600):                       # 5% of moves at 3%, the rest at 0.5%
        big.append(big[-1] * (1.03 if i % 20 == 0 else 1.005))
    calm = [100.0 * (1.001 ** i) for i in range(601)]
    daily = _daily({"^N225": list(zip(days, big)), "^HSI": list(zip(days, calm))})
    f = wi.compute_sharp(daily, date(2026, 12, 10))
    assert f["^N225"]["n_moves"] == 500
    assert 0.5 <= f["^N225"]["p95_pct"] <= 3.0 and f["^N225"]["sharp_pct"] >= 1.5
    assert f["^HSI"]["sharp_pct"] == 1.5 and f["^HSI"]["p95_pct"] < 1.5
    assert f["^GDAXI"]["sharp_pct"] is None


def test_sharp_is_due_when_missing_or_a_month_old():
    fresh = {s: {"computed_on": date(2026, 12, 1)} for s in wi.ORDER}
    assert not wi.sharp_due(fresh, date(2026, 12, 10))
    assert wi.sharp_due(fresh, date(2026, 12, 31))
    assert wi.sharp_due({}, date(2026, 12, 10))


# ------------------------------------------------------------------ 5. alerts: ON (R-IV.1616(b)3)
def _open_line(pct, sharp=2.0):
    return {"symbol": "^N225", "label": "Nikkei 225", "exchange": "Tokyo", "status": wi.OPEN, "state": "ok",
            "pct": pct, "sharp_pct": sharp, "prev_date": "2026-12-09", "lateness_min": 15,
            "price_at": at(TOKYO, 2026, 12, 10, 10, 5).isoformat()}


def test_alerts_are_on_and_the_switch_reaches_check():
    """R-IV.1616(b)3: switched on 2026-12-14. check() with no override follows ALERTS_ON."""
    assert wi.ALERTS_ON is True
    rows = []

    async def push(a):
        return {"sent": True}
    out = asyncio.run(wi.check([_open_line(-3.0)], NOW, fired=lambda s, d: {},
                               write=lambda a: rows.append(a) or True, push=push, note=lambda a, r: None))
    assert len(out) == 1 and len(rows) == 1


def test_the_off_switch_still_touches_nothing():
    called = []
    out = asyncio.run(wi.check([_open_line(-3.0)], NOW, on=False,
                               fired=lambda *a: called.append("fired") or {},
                               write=lambda a: called.append("write") or True,
                               push=None, note=lambda *a: called.append("note")))
    assert out == [] and called == []


def test_a_refused_write_sends_nothing():
    """Every firing is logged before it is sent (R-IV.1616(b)4): no row, no push."""
    sent = []

    async def push(a):
        sent.append(a)
        return {"sent": True}
    out = asyncio.run(wi.check([_open_line(-3.0)], NOW, on=True, fired=lambda s, d: {},
                               write=lambda a: False, push=push, note=lambda a, r: None))
    assert out == [] and sent == []


def test_with_the_switch_forced_on_one_alert_per_direction():
    rows, sent = [], []

    async def push(a):
        sent.append(a["text"])
        return {"sent": True}
    out = asyncio.run(wi.check([_open_line(-3.0)], NOW, on=True, fired=lambda s, d: {},
                               write=lambda a: rows.append(a) or True, push=push, note=lambda a, r: None))
    assert len(out) == 1 and out[0]["direction"] == "down" and out[0]["base_date"] == date(2026, 12, 9)
    assert sent == ["Nikkei 225 −3.0% vs Wed close · Tokyo session · 8:05 PM ET · about 15 min late"
                    " · sharp line 2.0%"]
    again = asyncio.run(wi.check([_open_line(-3.5)], NOW, on=True, fired=lambda s, d: {"down": 1},
                                 write=lambda a: True, push=push, note=lambda a, r: None))
    assert again == []


def test_decide_is_quiet_in_us_rth_below_the_line_and_when_not_open():
    rth = datetime(2026, 12, 10, 10, 0, tzinfo=ZoneInfo("America/New_York")).astimezone(UTC)
    assert wi.decide(_open_line(-3.0), {}, rth) is None
    assert wi.decide(_open_line(-1.9), {}, NOW) is None
    assert wi.decide(dict(_open_line(-3.0), status=wi.CLOSED), {}, NOW) is None
    assert wi.decide(dict(_open_line(-3.0), state="stale"), {}, NOW) is None
    assert wi.decide(dict(_open_line(-3.0), lateness_min=None), {}, NOW) is None   # R-IV.1616(b)3


# ------------------------------------------------------------------ 6 and 7
def test_the_six_proxies_are_named_as_etfs():
    from api.macro_strip import MACRO_TICKERS
    for t in ("EWG", "EWU", "FXI", "EWY", "EWJ", "INDA"):
        assert MACRO_TICKERS[t]["label"] == t and "ETF" in MACRO_TICKERS[t]["name"]
    assert "DAX" not in MACRO_TICKERS["EWG"]["name"] and "Nikkei" not in MACRO_TICKERS["EWJ"]["name"]


def test_fetch_due_follows_the_exchanges_not_the_us_session():
    assert wi.fetch_due(NOW, None)                                             # first read after a restart
    assert wi.fetch_due(at(TOKYO, 2026, 12, 10, 10, 0), at(TOKYO, 2026, 12, 10, 9, 55))
    sat = at(BERLIN, 2026, 12, 12, 12, 0)                                      # Saturday: every market shut
    assert not wi.fetch_due(sat, sat - timedelta(minutes=5))
    assert wi.fetch_due(sat, sat - timedelta(hours=7))                         # but never idle past 6 h
    assert wi.fetch_due(at(LONDON, 2026, 12, 9, 16, 50), at(LONDON, 2026, 12, 9, 16, 45))  # the late tail


# ------------------------------------------------------------------ 8. the first minutes of a session
def test_before_todays_first_bar_no_lateness_is_measured():
    """12-11 00:04-00:14Z: Tokyo open, the feed's last bar still Thursday's close, measured as
    17.6 hours "late". Lateness waits for today's first bar."""
    fetched = at(TOKYO, 2026, 12, 11, 9, 5)
    intra = _intra({"^N225": [(at(TOKYO, 2026, 12, 10, 15, 25), 50250.0)]})
    daily = _daily({"^N225": [(date(2026, 12, 9), 50000.0)]})
    n = {r["symbol"]: r for r in wi.compute_rows(intra, daily, fetched)}["^N225"]
    assert n["status"] == wi.OPEN and n["lateness_s"] is None
    intra = _intra({"^N225": [(at(TOKYO, 2026, 12, 10, 15, 25), 50250.0), (at(TOKYO, 2026, 12, 11, 9, 0), 50300.0)]})
    n = {r["symbol"]: r for r in wi.compute_rows(intra, daily, at(TOKYO, 2026, 12, 11, 9, 20))}["^N225"]
    assert n["lateness_s"] == 15 * 60


def test_open_without_todays_bar_says_so_and_cannot_alert():
    r = _row("^N225", 50250.0, 50000.0, date(2026, 12, 9), at(TOKYO, 2026, 12, 10, 15, 25), late=63291)
    line = wi.line_for("^N225", r, at(TOKYO, 2026, 12, 11, 9, 5))
    assert line["text"] == "Nikkei 225 · open · first bar not in yet · last 50,250.00 (Thu close)"
    assert line["state"] == "waiting" and line["lateness_min"] is None
    line["sharp_pct"] = 0.1                       # far below Thursday's move: would fire if "ok"
    assert wi.decide(line, {}, at(TOKYO, 2026, 12, 11, 9, 5)) is None


# ------------------------------------------------------------------ 12-11, first full night (R-IV.1616(b))
def test_the_previous_close_is_the_later_of_the_daily_and_the_intraday_frame():
    """12-11 01:49-02:30Z: Yahoo's daily frame had no Thursday bar for Hang Seng (or Nikkei), so
    Friday was measured against WEDNESDAY's close; the 5-minute frame held Thursday's last bar."""
    fetched = at(HK, 2026, 12, 11, 10, 0)
    intra = _intra({"^HSI": [(at(HK, 2026, 12, 10, 15, 55), 22424.43), (at(HK, 2026, 12, 11, 9, 40), 21906.5)]})
    daily = _daily({"^HSI": [(date(2026, 12, 8), 22300.0), (date(2026, 12, 9), 22443.29)]})
    n = {r["symbol"]: r for r in wi.compute_rows(intra, daily, fetched)}["^HSI"]
    assert n["prev_date"] == date(2026, 12, 10) and n["prev_close"] == 22424.43
    assert n["pct"] == pytest.approx((21906.5 / 22424.43 - 1) * 100, abs=1e-3)
    # Once the daily frame has Thursday, ITS close (the official one) wins the tie.
    daily = _daily({"^HSI": [(date(2026, 12, 9), 22443.29), (date(2026, 12, 10), 22420.0)]})
    n = {r["symbol"]: r for r in wi.compute_rows(intra, daily, fetched)}["^HSI"]
    assert n["prev_date"] == date(2026, 12, 10) and n["prev_close"] == 22420.0


def test_after_the_lunch_break_no_lateness_until_the_afternoons_first_bar():
    """12-11 03:30Z: Tokyo back from lunch, the last bar the morning's, measured as 3,630 s."""
    morning = at(TOKYO, 2026, 12, 11, 11, 25)
    intra = _intra({"^N225": [(at(TOKYO, 2026, 12, 10, 15, 25), 59830.0), (morning, 57900.0)]})
    fetched = at(TOKYO, 2026, 12, 11, 12, 35)
    n = {r["symbol"]: r for r in wi.compute_rows(intra, None, fetched)}["^N225"]
    assert n["status"] == wi.OPEN and n["lateness_s"] is None
    line = wi.line_for("^N225", n, fetched)
    assert line["state"] == "waiting" and line["lateness_min"] is None
    assert line["text"].startswith("Nikkei 225 · open · first bar after the lunch break not in yet · last 57,900.00")
    line["sharp_pct"] = 0.1
    assert wi.decide(line, {}, fetched) is None
    # The afternoon's first bar arrives: lateness is measured again, the line is ok.
    intra = _intra({"^N225": [(morning, 57900.0), (at(TOKYO, 2026, 12, 11, 12, 30), 57850.0)]})
    fetched = at(TOKYO, 2026, 12, 11, 12, 46)
    n = {r["symbol"]: r for r in wi.compute_rows(intra, None, fetched)}["^N225"]
    assert n["lateness_s"] == 11 * 60
    assert wi.line_for("^N225", n, fetched)["state"] == "ok"


def test_the_mornings_bars_are_not_after_a_break():
    assert wi.after_break_start("^N225", at(TOKYO, 2026, 12, 11, 10, 0)) is None
    assert wi.after_break_start("^N225", at(TOKYO, 2026, 12, 11, 13, 0)) == at(TOKYO, 2026, 12, 11, 12, 30)
    assert wi.after_break_start("^GDAXI", at(BERLIN, 2026, 12, 11, 13, 0)) is None
