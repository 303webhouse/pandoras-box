"""R-IV.1646(d): the live 10-year, sectors against SPY, WHO LEADS, RATES' small bars, NEXT's reports
and last session's tide. Made-up numbers only; no network, no database."""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import phone_daily as pd_
from stable_engine import phone_home as ph
from stable_engine import phone_screens as ps

UTC, ET = timezone.utc, ZoneInfo("America/New_York")
DAY = datetime(2026, 12, 23, 16, 0, tzinfo=UTC)          # Wed 11:00 ET, regular session
NIGHT = datetime(2026, 12, 24, 3, 0, tzinfo=UTC)         # Wed 22:00 ET


@pytest.fixture(autouse=True)
def _clean():
    from stable_engine import ext_hours
    ext_hours.note_clear()                  # test_auth calls every open route; without a network one leaves the pause on
    ph.reset_for_tests()
    pd_.reset_for_tests()
    ps.reset_for_tests()
    yield
    ph.reset_for_tests()
    pd_.reset_for_tests()
    ps.reset_for_tests()


def _weekdays(end: date, n: int):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _rows(end: date, vals):
    return list(zip(_weekdays(end, len(vals)), [float(v) for v in vals]))


# ── the live yield ───────────────────────────────────────────────────────────

TNX = _rows(date(2026, 12, 22), [4.90, 4.95, 5.00])


def test_a_fresh_bar_is_the_yield_and_its_change_is_since_the_prior_close():
    b = {"last_pct": 5.03, "as_of": "2026-12-23T15:30:00+00:00"}
    y = pd_.live_yield(b, TNX, DAY, regular=True)
    assert y == {"state": "ok", "pct": 5.03, "approx": False, "change_bp": 3.0,
                 "as_of": "2026-12-23T15:30:00+00:00"}


def test_the_change_never_uses_a_close_from_the_bars_own_day():
    rows = TNX + [(date(2026, 12, 23), 5.02)]
    y = pd_.live_yield({"last_pct": 5.03, "as_of": "2026-12-23T19:50:00+00:00"}, rows,
                       datetime(2026, 12, 23, 20, 10, tzinfo=UTC), regular=True)
    assert y["change_bp"] == 3.0


def test_at_night_the_fund_carries_the_last_yield_and_says_it_is_an_estimate():
    b = {"last_pct": 5.03, "as_of": "2026-12-23T19:50:00+00:00"}
    note = {"pct": 0.10, "bar_ts": "2026-12-24T02:45:00+00:00", "base_session": "2026-12-23"}
    y = pd_.live_yield(b, TNX, NIGHT, regular=False, note=note)
    assert y["approx"] is True and y["state"] == "ok"
    assert y["change_bp"] == -1.4 and y["pct"] == pytest.approx(5.016)      # the fund up, the yield down
    assert y["as_of"] == "2026-12-24T02:45:00+00:00"


def test_a_fund_measured_from_an_earlier_close_starts_from_that_days_yield():
    # Wed morning before the index opens: the fund is measured from Monday's close.
    b = {"last_pct": 4.99, "as_of": "2026-12-22T19:50:00+00:00"}
    note = {"pct": -0.20, "bar_ts": "2026-12-23T12:40:00+00:00", "base_session": "2026-12-21"}
    y = pd_.live_yield(b, TNX, datetime(2026, 12, 23, 13, 0, tzinfo=UTC), regular=False, note=note)
    assert y["pct"] == pytest.approx(4.95 + 0.028)


@pytest.mark.parametrize("note", [None, {"pct": 0.1, "bar_ts": "2026-12-24T00:55:00+00:00",
                                         "base_session": "2026-12-23"}])
def test_with_no_fresh_note_the_last_yield_is_a_close(note):
    b = {"last_pct": 5.03, "as_of": "2026-12-23T19:50:00+00:00"}
    y = pd_.live_yield(b, TNX, NIGHT, regular=False, note=note)
    assert (y["state"], y["pct"], y["change_bp"], y["approx"]) == ("closed", 5.03, 3.0, False)


def test_an_old_bar_while_the_index_trades_is_late_and_after_three_it_is_closed():
    b = {"last_pct": 5.03, "as_of": "2026-12-23T14:00:00+00:00"}
    assert pd_.live_yield(b, TNX, DAY, regular=True)["state"] == "stale"
    late = datetime(2026, 12, 23, 20, 55, tzinfo=UTC)                        # 15:55 ET
    assert pd_.live_yield(dict(b, as_of="2026-12-23T19:45:00+00:00"), TNX, late, regular=True)["state"] == "closed"


def test_no_bar_is_none_and_an_unverified_index_is_not_read():
    assert pd_.live_yield({}, TNX, DAY, regular=True) is None
    y = {"intraday": {"tenors": {"10Y": {"last_pct": 5.0, "as_of": DAY.isoformat(), "verified": False}}}}
    assert pd_.live_yields(y, {}, DAY, regular=True) == {}


def test_the_notes_basis_points_are_measured_and_kept_in_a_sane_range():
    n = pd_.N_CHANGES + 1
    zn = [100.0]
    tnx = [4.0]
    for i in range(n - 1):
        z = 0.2 if i % 2 else -0.15
        zn.append(zn[-1] * (1 + z / 100.0))
        tnx.append(tnx[-1] - z * 0.16)                                       # 16 bp for 1%
    end = date(2026, 12, 22)
    assert pd_.note_bp_per_pct(_rows(end, tnx), _rows(end, zn)) == pytest.approx(-16.0, abs=0.05)
    assert pd_.note_bp_per_pct(_rows(end, tnx[:20]), _rows(end, zn[:20])) == pd_.NOTE_BP_PER_PCT
    assert pd_.note_bp_per_pct(_rows(end, zn), _rows(end, zn)) == pd_.NOTE_BP_PER_PCT     # nonsense in


# ── the 10-year tile ─────────────────────────────────────────────────────────

def _yc(level=5.02, as_of="2026-12-22", **intraday):
    return {"tenors": [{"tenor": t, "level_pct": level, "change_bp": 0.0, "month_ago_pct": 4.9, "as_of": as_of}
                       for t in ("3M", "2Y", "5Y", "10Y", "30Y")],
            "spreads": {"2s10s": {"bp": 17.0, "as_of": "2026-12-23"}},
            "intraday": {"tenors": intraday}}


def test_home_shows_the_live_ten_year_not_freds():
    live = {"state": "ok", "pct": 5.031, "change_bp": 1.7, "as_of": DAY.isoformat(), "approx": False}
    t = ph.ten_year_tile(_yc(), None, DAY, live)
    assert (t["last"], t["change_bp"], t["state"], t["symbol"]) == (5.031, 1.7, "ok", "^TNX")


def test_freds_figure_is_the_fallback_and_is_late_once_it_is_old():
    now = datetime(2026, 12, 24, 15, 0, tzinfo=UTC)                          # last settled: 12-23
    assert ph.ten_year_tile(_yc(as_of="2026-12-22"), None, now)["state"] == "stale"
    assert ph.ten_year_tile(_yc(as_of="2026-12-23"), None, now)["state"] == "ok"
    assert ph.ten_year_tile(None, "boom", now)["state"] == "no_reading"


# ── sectors and leaders ─────────────────────────────────────────────────────

def _closes(**last20):
    """25 sessions at 100, the last one at 100 + the given percent."""
    end = date(2026, 12, 22)
    return {s: _rows(end, [100.0] * 24 + [100.0 + v]) for s, v in last20.items()}


def test_a_sector_is_ahead_behind_or_neither():
    side = pd_.vs_spy(_closes(SPY=2.0, XLK=5.0, XLF=1.0, XLE=2.1))
    assert (side["XLK"], side["XLF"]["side"], side["XLE"]["side"]) == ({"pts": 3.0, "side": "ahead"}, "behind", None)
    assert "XLU" not in side                                                  # no closes, no dot


def test_both_sides_are_measured_over_the_same_days():
    cl = _closes(SPY=2.0, XLK=5.0)
    cl["XLK"] = cl["XLK"][:-1]                                                # Yahoo is late on XLK
    assert pd_.vs_spy(cl)["XLK"]["pts"] == 0.0


def test_too_few_sessions_is_no_dot():
    cl = {"SPY": _rows(date(2026, 12, 22), [100] * 20), "XLK": _rows(date(2026, 12, 22), [100] * 20)}
    assert pd_.vs_spy(cl) == {}


def test_who_leads_is_the_regime_cards_own_block():
    from models import regime_sections_b8 as rs
    cl = _closes(SPY=2.0, RSP=2.0, IWM=1.0, XLY=4.0, XLP=1.0, SMH=-3.0, CPER=-1.0, GLD=2.0)
    got = {r["key"]: r["value"] for r in pd_.leads(cl)}
    card = {r["name"]: r["change_pct"] for r in
            rs.leadership_block({k: [v for _, v in rows] for k, rows in cl.items()})["rows"]}
    assert got == {ps.LEADS[k]: v for k, v in card.items()}
    assert set(got) == {"equal", "small", "spenders", "chips", "copper"}
    assert got["chips"] < 0 < got["spenders"]


def _tape():
    return {"sectors": {"state": "ok", "spy": 0.8, "as_of": "x", "rows": [{"symbol": "XLK", "pct": 1.2},
                                                                           {"symbol": "XLF", "pct": 0.4}]}}


def test_the_sectors_screen_has_dots_and_leaders_and_says_when_it_is_the_last_session():
    src = {"index_strip": {"market_session": "regular"}, "daily": {"closes": _closes(SPY=2.0, XLK=5.0, XLF=1.0, RSP=2.0)}}
    s = ps.sectors_screen(src, _tape())
    assert [r["vs_spy_20d"] for r in s["today"]["rows"]] == ["ahead", "behind"]
    assert s["today"]["state"] == "ok" and s["leads"]["rows"] == [{"key": "equal", "value": 0.0}]
    src["index_strip"]["market_session"] = "overnight"
    assert ps.sectors_screen(src, _tape())["today"]["state"] == "closed"


def test_with_no_daily_closes_the_card_is_left_out_not_invented():
    s = ps.sectors_screen({"index_strip": {"market_session": "regular"}}, _tape())
    assert "leads" not in s and [r["vs_spy_20d"] for r in s["today"]["rows"]] == [None, None]


# ── RATES ────────────────────────────────────────────────────────────────────

def test_freds_newest_daily_change_in_ordinary_days():
    end = date(2026, 12, 22)
    v = [4.0]
    for i in range(61):
        v.append(v[-1] + (0.05 if i % 2 else -0.05))
    rows = _rows(end, v)
    rows.insert(10, (rows[10][0], None))                                      # a hole is not a zero
    m = pd_.fred_moves({"DGS2": rows, "T10Y2Y": rows[-5:]})
    assert m["two"]["change_bp"] == 5.0 or m["two"]["change_bp"] == -5.0
    assert abs(m["two"]["ud"]) == pytest.approx(1.0, abs=0.02) and m["two"]["as_of"] == "2026-12-22"
    assert m["s2s10"]["ud"] is None and "credit" not in m                      # too short, and absent


def test_the_box_keeps_its_own_history_length(monkeypatch):
    """The FRED client caches by series id whatever length was asked for: DGS2 and T10Y2Y must be
    asked for as the yield-curve box asks, or its z-scores would run over two years, not six."""
    from api import regime_sections as rsec
    from integrations import fred_series as fred
    asked = []
    monkeypatch.setattr(fred, "fetch_series", lambda sid, **kw: asked.append((sid, kw)) or [])
    pd_.fred_now()
    assert {sid: kw for sid, kw in asked} == {
        "DGS2": {}, "T10Y2Y": {}, "BAMLH0A0HYM2": {"years": rsec.FRED_YEARS},
        "DFII10": {"years": rsec.FRED_YEARS}, "T10YIE": {"years": rsec.FRED_YEARS}}


def _rates(session="regular", live=None, dxy_state="ok"):
    src = {"index_strip": {"market_session": session}, "yields": _yc(), "live_yields": live or {},
           "fx": {"fx": [{"symbol": "USDJPY", "level": 161.8, "day_change_pct": 0.5, "as_of": "t"}]},
           "sections": {"credit": {"available": True, "bp": 358.0, "change_20d_bp": -5.0, "as_of": "2026-12-22"},
                        "rates": {"rows": [{"key": "real_10y", "available": True, "pct": 2.86,
                                            "change_20d_bp": 9.0, "as_of": "2026-12-22"}]},
                        "moves": {"two": {"ud": -0.2}, "s2s10": {"ud": 0.1}, "credit": {"ud": 0.3}, "real": {"ud": 0.4}}},
           "daily": {"closes": {pd_.JPY: _rows(date(2026, 12, 22), [100 + (i % 2) for i in range(62)])}}}
    tiles = [{"key": "tnx", "state": "ok", "last": 5.031, "change_bp": 1.7, "ud": 0.3, "as_of": "t", "approx": True},
             {"key": "dxy", "state": dxy_state, "last": 106.3, "pct": 0.02, "ud": 0.05, "as_of": "t"},
             {"key": "gold", "state": "stale", "last": 3682.0, "pct": 0.5, "ud": 0.3, "as_of": "t"}]
    return ps.rates_screen(src, tiles)


def test_rates_ten_is_homes_ten_and_every_tile_has_its_bar():
    r = _rates(live={"30Y": {"state": "ok", "pct": 5.43, "change_bp": 1.6, "as_of": "t", "approx": False},
                     "10Y": {"pct": 5.031}, "5Y": {"pct": 4.87}})
    assert r["ten"] == {"state": "ok", "pct": 5.031, "change_bp": 1.7, "ud": 0.3, "approx": True, "as_of": "t"}
    assert r["thirty"]["pct"] == 5.43 and "ud" in r["thirty"]
    assert [r[k]["ud"] for k in ("two", "s2s10", "credit", "real")] == [-0.2, 0.1, 0.3, 0.4]
    assert r["yen"]["ud"] == pytest.approx(0.5, abs=0.01)
    assert all(r[k].get("as_of") for k in ("two", "s2s10", "credit", "real", "dollar", "yen", "gold"))
    curve = {t["tenor"]: t["today"] for t in r["curve"]["tenors"]}
    assert curve == {"3M": 5.02, "2Y": 5.02, "5Y": 4.87, "10Y": 5.031, "30Y": 5.43}   # 3M and 2Y stay FRED's


def test_the_yen_sleeps_with_the_dollar():
    assert _rates(session="overnight", dxy_state="closed")["yen"]["state"] == "closed"


# ── NEXT ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,label", [
    ("NFP — December 2026 Employment Situation", "Jobs report"), ("Nonfarm Payrolls", "Jobs report"),
    ("CPI — December 2026 Consumer Price Index", "CPI"), ("FOMC Decision — January Meeting", "FOMC 2pm"),
    ("Fed Minutes — December 8-9 Meeting", "Fed minutes"), ("FOMC Minutes", "Fed minutes"),
    ("PCE — December 2026 Personal Income and Outlays", "PCE"), ("GDP — Q4 2026 Advance Estimate", "GDP"),
    ("FOMC Day 1 — January Meeting", None), ("FOMC Member Smith Speaks", None),
    ("FOMC Strategy Meeting — October (no rate decision)", None),
    ("Quarter End — Q4 2026 (index rebalance, window dressing)", None),
    ("OPEX — January Monthly Options Expiration", None), ("Crude Oil Inventories", None), ("", None),
])
def test_the_phones_word_for_a_report(name, label):
    assert pd_.report_label(name) == label


def test_our_files_come_first_and_the_vendor_only_adds():
    own = [{"date": "2027-01-08", "event": "NFP — December 2026 Employment Situation"}, {"date": "bad", "event": "CPI"}]
    vendor = [{"date": date(2027, 1, 8), "name": "Nonfarm Payrolls"}, {"date": date(2027, 1, 14), "name": "PPI"}]
    got = pd_.merge_events(own, vendor)
    assert [(e["date"].isoformat(), e["label"]) for e in got] == [("2027-01-08", "Jobs report"), ("2027-01-14", "PPI")]


def test_the_real_files_give_the_drawings_five_dates():
    """The five rows Nick approved, from the hub's own files: no vendor, no quarter-end row."""
    now = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
    home = ph.next_block(pd_.merge_events(pd_.own_calendar(), []), None, now)
    rows = ps.next_dates(home, now)
    assert [(r["date"], r.get("label") or r["kind"]) for r in rows] == [
        ("2026-12-24", "half_day"), ("2026-12-25", "closed"), ("2026-12-30", "Fed minutes"),
        ("2027-01-01", "closed"), ("2027-01-08", "Jobs report")]
    assert home["fed"]["date"] == "2027-01-27" and home["macro"]["label"] == "Fed minutes"


def test_what_is_over_gives_up_its_place():
    ev = {"events": [{"date": "2026-12-24", "label": "CPI"}, {"date": "2026-12-24", "label": "Fed minutes"}]}
    at = lambda hh, mm: [(r["date"], r.get("label") or r["kind"]) for r in                   # noqa: E731
                         ps.next_dates(ev, datetime(2026, 12, 24, hh, mm, tzinfo=ET), 3)]
    assert at(9, 0)[:2] == [("2026-12-24", "half_day"), ("2026-12-24", "CPI, Fed minutes")]
    assert at(12, 30)[:2] == [("2026-12-24", "half_day"), ("2026-12-24", "Fed minutes")]
    assert at(13, 0)[:2] == [("2026-12-24", "Fed minutes"), ("2026-12-25", "closed")]


def test_two_reports_on_one_day_are_one_row_and_the_feds_hour_goes_last():
    now = datetime(2027, 1, 20, 15, 0, tzinfo=UTC)
    ev = [{"date": "2027-01-27", "label": "FOMC 2pm"}, {"date": "2027-01-27", "label": "CPI"},
          {"date": "2027-01-28", "label": "GDP"}, {"date": "2027-01-28", "label": "PCE"}]
    rows = ps.next_dates({"events": ev}, now)
    assert [(r["date"], r["label"]) for r in rows if r["kind"] == "report"] == [
        ("2027-01-27", "CPI, FOMC 2pm"), ("2027-01-28", "GDP, PCE")]


def test_a_date_carries_its_own_days_cost_and_a_joint_bar_gives_none(monkeypatch):
    asof = date(2027, 1, 5)
    bars = [{"date": date(2027, 1, 6), "size_pct": 0.8, "joint_to": None},
            {"date": date(2027, 1, 7), "size_pct": 1.2, "joint_to": date(2027, 1, 8)}]
    monkeypatch.setattr(ps.pl, "session_bars", lambda *a: bars)
    home = {"events": [{"date": "2027-01-06", "label": "ISM"}, {"date": "2027-01-08", "label": "Jobs report"}]}
    out = ps.next_screen({"levels_in": {"term": {"session_date": asof, "rows": []}}}, home,
                         datetime(2027, 1, 5, 22, 0, tzinfo=UTC))
    d = {r["date"]: r for r in out["dates"]}
    assert d["2027-01-06"]["size_pct"] == 0.8 and "size_pct" not in d["2027-01-08"]
    assert [x["event"] for x in out["days"]] == [True, True]


# ── FLOW ─────────────────────────────────────────────────────────────────────

def _stored(day="2026-12-23"):
    t0 = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)
    return pd_.stored_tide([{"session_date": date.fromisoformat(day), "tick_at": t0 + timedelta(minutes=5 * i),
                             "c": 2e6 * i, "p": -1e6 * i} for i in range(81)])


def test_at_night_flow_shows_the_last_sessions_close_and_says_so():
    tide = {"tide": {"state": "closed", "reason": "options closed"}}
    s = ps.flow_screen(tide, None, _stored(), regular=False, today=date(2026, 12, 24))["tide"]
    assert (s["state"], s["word"], s["net"], s["day"]) == ("closed", "BULL FLOW", 240_000_000, "2026-12-23")
    assert len(s["calls"]) == len(s["puts"]) <= ps.TIDE_POINTS and s["calls"][-1] == 160_000_000
    assert ps.flow_screen(tide, None, None, regular=False)["tide"]["state"] == "closed"        # nothing stored


def test_after_a_restart_the_days_line_comes_from_the_table_and_ends_on_the_newest_reading():
    ps._tide_day.update(day=date(2026, 12, 23), calls=[170_000_000], puts=[-90_000_000], last_as_of="x")
    live = {"tide": {"state": "ok", "word": "BULL FLOW", "net": 260e6, "as_of": "t"}}
    s = ps.flow_screen(live, None, _stored(), today=date(2026, 12, 23))["tide"]
    assert s["state"] == "ok" and s["calls"][0] == 0 and s["calls"][-1] == 170_000_000
    # yesterday's rows are never joined to today's line
    s = ps.flow_screen(live, None, _stored("2026-12-22"), today=date(2026, 12, 23))["tide"]
    assert s["calls"] == [170_000_000]


def test_movers_outside_the_session_are_the_close():
    rows = [{"ticker": "SPY", "net_bought": 30e6}, {"ticker": "NVDA", "net_bought": -40e6}]
    assert ps.flow_screen({}, rows, regular=False)["movers"]["state"] == "closed"
    assert ps.flow_screen({}, rows)["movers"]["state"] == "ok"


# ── the alarm's BONDS ────────────────────────────────────────────────────────

def test_bonds_are_measured_from_yesterdays_close():
    tiles = [{"key": "spx", "state": "ok", "pct": -3.0, "ud": -3.5}]
    src = {"index_strip": {"market_session": "regular"}, "live_yields": {"30Y": {"change_bp": -9.0}},
           "yields": {"intraday": {"tenors": {"30Y": {"change_bp": 2.0}}}}}       # up since the open
    ps.alarm_block(src, tiles, {})
    a = ps.alarm_block(src, tiles, {})
    assert a["bonds"] == {"word": "CUSHION", "yield_30y_change_bp": -9.0}


# ── the one download a day ──────────────────────────────────────────────────

class _YF:
    def __init__(self, end=date(2026, 12, 22), missing=()):
        self.calls, self.end, self.missing = [], end, missing

    def download(self, syms, **kw):
        self.calls.append((list(syms), kw))
        idx = pd.DatetimeIndex([pd.Timestamp(d) for d in _weekdays(self.end, 70)])
        return pd.concat({s: pd.DataFrame({"Close": [float("nan") if s in self.missing else 100.0 + i
                                                     for i in range(70)]}, index=idx) for s in syms}, axis=1)


def _fetch(now, yf):
    return pd_.fetch(now, yf)


def test_one_request_for_every_symbol_and_none_are_named_twice():
    yf = _YF()
    assert _fetch(DAY, yf) is True and len(yf.calls) == 1
    assert yf.calls[0][0] == pd_.SYMBOLS and len(set(pd_.SYMBOLS)) == len(pd_.SYMBOLS) == 21


def test_when_it_is_due():
    assert pd_.refresh_due(DAY)                                                # nothing held
    _fetch(DAY, _YF())
    assert not pd_.refresh_due(DAY + timedelta(hours=4))                       # today's copy is whole
    assert not pd_.refresh_due(datetime(2026, 12, 24, 6, 0, tzinfo=UTC))       # 01:00 ET: the nightly's hours
    assert pd_.refresh_due(datetime(2026, 12, 24, 11, 40, tzinfo=UTC))         # 06:40 ET


def test_a_late_vendor_is_asked_again_every_three_hours_at_most():
    _fetch(DAY, _YF(end=date(2026, 12, 21)))                                   # 12-22 has not arrived
    assert not pd_.refresh_due(DAY + timedelta(hours=2))
    assert pd_.refresh_due(DAY + timedelta(hours=3, minutes=1))


def test_never_while_the_futures_loop_backs_off(monkeypatch):
    from stable_engine import ext_hours
    monkeypatch.setattr(ext_hours, "backoff_active", lambda now: True)
    assert not pd_.refresh_due(DAY)


def test_a_symbol_that_comes_back_empty_keeps_what_is_held():
    _fetch(DAY, _YF())
    _fetch(DAY + timedelta(hours=1), _YF(missing=("XLK",)))
    assert len(pd_._cache["closes"]["XLK"]) == 70


def test_todays_live_bar_is_not_a_close():
    _fetch(DAY, _YF(end=date(2026, 12, 23)))
    assert pd_.closes(DAY)["SPY"][-1][0] == date(2026, 12, 22)


# ── end to end ───────────────────────────────────────────────────────────────

def test_home_and_every_screen_build_with_the_new_reads():
    from tests.test_phone_home_r1635 import _payloads, _sources
    p = _payloads("regular")
    p["yields"] = _yc(**{"10Y": {"last_pct": 5.03, "as_of": "2026-12-23T17:45:00+00:00", "verified": True},
                         "30Y": {"last_pct": 5.43, "as_of": "2026-12-23T17:45:00+00:00", "verified": True}})
    p["daily"] = {"closes": dict(_closes(SPY=2.0, XLK=5.0, RSP=1.0),
                                 **{pd_.TNX: TNX, pd_.TYX: _rows(date(2026, 12, 22), [5.40, 5.41])})}
    p["tide_last"] = _stored()
    p["usual"] = {"TNX": {"size": 5.6, "unit": "bp"}, "fetched_at": "x"}
    now = datetime(2026, 12, 23, 18, 0, tzinfo=UTC)
    out = asyncio.run(ph.build(now=now, sources=_sources(p)))
    assert "r2" not in out["source_errors"], out["source_errors"]
    ten = next(t for t in out["tiles"] if t["key"] == "tnx")
    assert (ten["last"], ten["change_bp"], ten["ud"], ten["approx"]) == (5.03, 3.0, 0.54, False)
    rates = ph.screen("rates", now)
    assert rates["ten"]["pct"] == ten["last"] and rates["ten"]["ud"] == ten["ud"]
    assert rates["thirty"]["change_bp"] == 2.0
    assert ph.screen("flow", now)["tide"]["calls"][-1] is not None
    for name in ph.SCREENS:
        assert len(json.dumps(ph.screen(name, now))) < 20_000, name
    assert len(json.dumps(out)) < 20_000


def test_the_new_module_reads_no_registered_tests_table():
    from tests._srcscan import code_of_file
    code = code_of_file(Path(__file__).resolve().parents[1] / "stable_engine" / "phone_daily.py").lower()
    for t in ("triton_flow_shadow", "darkpool", "dark_pool", "option_quote_grid", "option_quote_capture",
              "unified_positions"):
        assert t not in code, t


def test_the_minutes_are_three_weeks_after_each_decision():
    rows = {(r["date"], r["event"]) for r in pd_.own_calendar()}
    decisions = sorted(d for d, e in rows if e.startswith("FOMC Decision") and d >= "2027")
    minutes = sorted(d for d, e in rows if e.startswith("Fed Minutes"))
    want = ["2026-12-30"] + [(date.fromisoformat(d) + timedelta(days=21)).isoformat() for d in decisions]
    assert minutes == want and len(minutes) == 8
