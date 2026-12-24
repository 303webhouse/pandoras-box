"""R-IV.1641(d), build 35: EXIT COST, PUT MARKUP, CHEAPEST AND DEAREST.

Every row here is made up. No clock, no database, no vendor.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from models import phone_vol_cards as pv                                    # noqa: E402
from services.read_only import phone_vol as reader                          # noqa: E402

WED = date(2026, 12, 23)
SLOTS = ("15:35", "15:40", "15:45")


def quote(ticker, session, slot, spread, mid=2.0, dte=0, roles=pv.ATM_ROLES):
    return [{"ticker": ticker, "session_date": session, "slot_et": slot, "dte": dte,
             "leg_role": r, "bid": mid - spread / 2, "ask": mid + spread / 2} for r in roles]


def days_before(n, start=WED):
    out, d = [], start
    while len(out) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return out


def grid(now=0.02, before=0.02, sessions=20, tickers=pv.EXIT_TICKERS, dte=0):
    earlier = days_before(sessions)
    rows = []
    for t in tickers:
        for s in SLOTS:
            rows += quote(t, WED, s, now, dte=dte)
            for d in earlier:
                rows += quote(t, d, s, before, dte=dte)
    return rows, earlier


# ── EXIT COST ────────────────────────────────────────────────────────────────────────────────
def test_width_is_the_pair_of_spreads_over_the_pair_of_prices():
    w = pv.straddle_width({"atm_call": (1.99, 2.01), "atm_put": (2.98, 3.02)})
    assert w == pytest.approx(0.06 / 5.0)


@pytest.mark.parametrize("legs", [
    {}, {"atm_call": (1.0, 1.1)}, {"atm_call": (0, 0.1), "atm_put": (1.0, 1.1)},
    {"atm_call": (1.2, 1.1), "atm_put": (1.0, 1.1)}, {"atm_call": (None, 1.1), "atm_put": (1.0, 1.1)},
    {"atm_call": (float("nan"), 1.1), "atm_put": (1.0, 1.1)}])
def test_a_dead_or_crossed_quote_is_no_width_rather_than_a_wide_one(legs):
    assert pv.straddle_width(legs) is None


def test_an_ordinary_day_reads_one():
    rows, earlier = grid()
    out = pv.exit_cost(rows, WED, earlier)
    assert (out["state"], out["value"], out["notable"], out["slot_et"]) == ("ok", 1.0, False, "15:45")
    assert out["sessions"] == {"SPY": 20, "QQQ": 20, "IWM": 20}


def test_three_times_as_wide_reads_three_and_is_notable():
    rows, earlier = grid(now=0.06)
    out = pv.exit_cost(rows, WED, earlier)
    assert out["value"] == pytest.approx(3.0) and out["notable"] is True


def test_one_fund_gone_wide_does_not_move_the_median_of_three():
    rows, earlier = grid()
    rows = [r for r in rows if not (r["ticker"] == "IWM" and r["session_date"] == WED)]
    for s in SLOTS:
        rows += quote("IWM", WED, s, 0.20)
    out = pv.exit_cost(rows, WED, earlier)
    assert out["value"] == 1.0 and out["by_ticker"]["IWM"] == pytest.approx(10.0)


def test_one_bad_night_does_not_move_normal():
    rows, earlier = grid()
    for t in pv.EXIT_TICKERS:
        for r in rows:
            if r["ticker"] == t and r["session_date"] == earlier[0]:
                r["bid"], r["ask"] = 1.0, 3.0
    assert pv.exit_cost(rows, WED, earlier)["value"] == 1.0


def test_one_tick_in_one_slot_is_averaged_over_three():
    rows, earlier = grid()
    for r in rows:
        if r["session_date"] == WED and r["slot_et"] == "15:45":
            r["bid"], r["ask"] = 1.98, 2.02
    assert pv.exit_cost(rows, WED, earlier)["value"] == pytest.approx(4 / 3, abs=0.01)


def test_seven_sessions_is_too_few_and_eight_is_enough():
    rows, earlier = grid(sessions=7)
    out = pv.exit_cost(rows, WED, earlier)
    assert out["state"] == "no_reading" and out["value"] is None and "7 earlier" in out["reason"]
    rows, earlier = grid(sessions=8)
    assert pv.exit_cost(rows, WED, earlier)["state"] == "ok"


def test_one_fund_alone_is_no_reading():
    rows, earlier = grid(tickers=("SPY",))
    out = pv.exit_cost(rows, WED, earlier)
    assert out["state"] == "no_reading" and "QQQ" in out["reason"]


def test_a_one_day_option_is_never_compared_with_a_same_day_one():
    rows, earlier = grid(dte=0)
    for r in rows:
        if r["session_date"] == WED:
            r["dte"] = 1
    assert pv.exit_cost(rows, WED, earlier)["state"] == "no_reading"


def test_no_rows_at_all():
    out = pv.exit_cost([], WED, days_before(20))
    assert out["state"] == "no_reading" and out["value"] is None


# ── PUT MARKUP ───────────────────────────────────────────────────────────────────────────────
def chain(put_iv=0.19, call_iv=0.14):
    rows = []
    for d, off in ((0.10, 0.03), (0.20, 0.01), (0.30, -0.01), (0.50, -0.03)):
        rows.append({"type": "put", "strike": 700, "iv": put_iv + off, "delta": -d})
        rows.append({"type": "call", "strike": 760, "iv": call_iv + off, "delta": d})
    return rows


def test_markup_is_put_minus_call_at_twenty_five_delta_in_points():
    out = pv.put_markup(chain())
    assert out["state"] == "ok" and out["value"] == pytest.approx(5.0)
    assert out["put_iv"] == pytest.approx(19.0) and out["call_iv"] == pytest.approx(14.0)


def test_a_listed_twenty_five_delta_is_used_as_it_is():
    iv, basis = pv.wing_iv([{"type": "put", "iv": 0.2, "delta": -0.25}], "put")
    assert (iv, basis) == (0.2, "exact")


def test_it_never_extrapolates():
    only_far = [r for r in chain() if abs(r["delta"]) < 0.25]
    out = pv.put_markup(only_far)
    assert out["state"] == "no_reading" and out["value"] is None and "both sides" in out["reason"]


def test_a_hole_around_the_target_is_no_reading():
    rows = [{"type": k, "iv": 0.2, "delta": d} for k in ("put", "call") for d in (0.05, 0.60)]
    assert "too far apart" in pv.put_markup(rows)["reason"]


@pytest.mark.parametrize("bad", [{"iv": None}, {"iv": 0}, {"iv": 9.0}, {"delta": None}, {"delta": 0}])
def test_a_bad_row_is_skipped_not_used(bad):
    rows = chain()
    rows.append({"type": "put", "strike": 1, "iv": 0.9, "delta": -0.25, **bad})
    assert pv.put_markup(rows)["value"] == pytest.approx(5.0)


def test_usual_needs_eight_days_and_is_a_median():
    r = pv.put_markup(chain())
    assert pv.with_usual(r, [4.0] * 7)["usual"] is None
    assert pv.with_usual(r, [4.0] * 7 + [40.0])["usual"] == 4.0
    assert pv.with_usual(r, [4.0] * 20 + [90.0] * 30)["usual"] == 4.0, "only the newest twenty"


def test_the_average_needs_two_funds():
    good = pv.put_markup(chain())
    none = pv.put_markup([])
    assert pv.average_markup({"SPY": good, "QQQ": none})["state"] == "no_reading"
    out = pv.average_markup({"SPY": good, "QQQ": pv.put_markup(chain(put_iv=0.21)), "IWM": none})
    assert out["value"] == pytest.approx(6.0) and set(out["by_ticker"]) == {"SPY", "QQQ"}


# ── CHEAPEST AND DEAREST ─────────────────────────────────────────────────────────────────────
def walk(step, n=22, start=100.0, jump=None):
    """Closes that alternate up and down by `step`, with one day replaced by `jump`."""
    c = [start]
    for i in range(n - 1):
        s = step if i % 2 else -step
        if jump is not None and i == 10:
            s = jump
        c.append(c[-1] * math.exp(s))
    return c


def book(n=14):
    names = ["N%02d" % i for i in range(n)]
    closes = {t: walk(0.01) for t in names}
    ivs = {t: 0.05 + 0.02 * i for i, t in enumerate(names)}
    return names, ivs, closes


def test_the_largest_day_is_left_out_and_shown():
    quiet, jumped = pv.steady_realized(walk(0.01)), pv.steady_realized(walk(0.01, jump=0.20))
    assert jumped["steady"] == pytest.approx(quiet["steady"], rel=0.05)
    assert jumped["with_jump"] > 3 * jumped["steady"]
    assert jumped["biggest_day"] == pytest.approx((math.exp(0.20) - 1) * 100)


def test_twenty_returns_are_needed():
    assert pv.steady_realized(walk(0.01, n=20)) is None
    assert pv.steady_realized(walk(0.01, n=21)) is not None


def test_lowest_and_highest_in_order():
    names, ivs, closes = book()
    out = pv.cheap_and_dear(ivs, closes, names)
    assert [r["symbol"] for r in out["cheap"]] == names[:5]
    assert [r["symbol"] for r in out["dear"]] == names[:-6:-1]
    assert out["universe"] == 14 and out["state"] == "ok"
    r = out["cheap"][0]
    assert r["pct"] == pytest.approx(r["implied"] / r["realized"] * 100, abs=2)


def test_a_name_held_but_not_in_the_public_universe_never_appears_and_is_never_counted():
    names, ivs, closes = book()
    ivs["HELD"], closes["HELD"] = 0.0301, walk(0.05)
    out = pv.cheap_and_dear(ivs, closes, names)
    assert "HELD" not in repr(out)
    assert out == pv.cheap_and_dear({k: v for k, v in ivs.items() if k != "HELD"},
                                    {k: v for k, v in closes.items() if k != "HELD"}, names)


def test_a_volatility_product_is_not_compared_with_stocks():
    names, ivs, closes = book()
    out = pv.cheap_and_dear({**ivs, "UVXY": 0.90}, {**closes, "UVXY": walk(0.01)}, [*names, "UVXY"])
    assert "UVXY" not in repr(out)


def test_a_report_inside_the_options_life_is_marked():
    names, ivs, closes = book()
    out = pv.cheap_and_dear(ivs, closes, names, {"N13": date(2027, 1, 6)})
    assert out["dear"][0]["symbol"] == "N13" and out["dear"][0]["earnings"] == "2027-01-06"
    assert out["cheap"][0]["earnings"] is None


def test_missing_figures_are_counted_not_guessed():
    names, ivs, closes = book()
    ivs["N00"] = None
    closes["N01"] = closes["N01"][:5]
    out = pv.cheap_and_dear(ivs, closes, names)
    assert out["dropped"] == {"no_implied": 1, "no_bars": 1} and out["universe"] == 12


def test_nine_names_are_too_few_for_two_lists_of_five():
    names, ivs, closes = book(9)
    out = pv.cheap_and_dear(ivs, closes, names)
    assert out["state"] == "no_reading" and out["cheap"] == out["dear"] == []


# ── the readers ──────────────────────────────────────────────────────────────────────────────
class Conn:
    """Answers each statement from a table of (a piece of the SQL, the rows)."""
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def _find(self, sql):
        for piece, rows in self.answers:
            if piece in sql:
                return rows(self.calls[-1][1]) if callable(rows) else rows
        raise AssertionError("no answer for: " + sql)

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return self._find(sql)

    async def fetchval(self, sql, *args):
        self.calls.append((sql, args))
        return self._find(sql)


def test_exit_cost_reads_its_own_slots_and_twenty_full_sessions():
    rows, _ = grid(sessions=40)
    conn = Conn([("DISTINCT slot_et", [{"slot_et": s} for s in reversed(SLOTS)]),
                 ("SELECT session_date, slot_et", rows)])
    out = asyncio.run(reader.exit_cost(conn, WED))
    assert out["state"] == "ok" and out["value"] == 1.0
    assert out["as_of"] == "2026-12-23T15:45:00-05:00" and out["session"] == "2026-12-23"
    asked = conn.calls[1][1][1]
    assert asked[0] == WED and len(asked) == 21
    assert date(2026, 11, 27) not in asked, "the half day after Thanksgiving is not an ordinary day"
    assert date(2026, 11, 26) not in asked, "Thanksgiving was not a session"


def test_exit_cost_says_so_on_a_half_day_and_reads_nothing():
    conn = Conn([])
    out = asyncio.run(reader.exit_cost(conn, date(2026, 12, 24)))
    assert out["state"] == "no_reading" and "half day" in out["reason"] and conn.calls == []


def test_exit_cost_before_the_first_slot():
    out = asyncio.run(reader.exit_cost(Conn([("DISTINCT slot_et", [])]), WED))
    assert out["state"] == "no_reading" and out["value"] is None


def _list_conn(names, ivs, closes, newest=WED, reports=()):
    bars = []
    for t, cs in closes.items():
        ds = [newest] + days_before(len(cs) - 1, newest)
        bars += [{"ticker": t, "date": d, "c": c} for d, c in zip(reversed(ds), cs)]
    return Conn([("GROUP BY session_date", WED),
                 ("SELECT ticker, iv_30d", [{"ticker": t, "iv_30d": v} for t, v in ivs.items()]),
                 ("FROM stable_daily_bars", bars),
                 ("FROM earnings_calendar", list(reports))])


def test_the_list_states_its_two_dates():
    names, ivs, closes = book()
    out = asyncio.run(reader.cheap_and_dear(
        _list_conn(names, ivs, closes, newest=date(2026, 12, 22)), names))
    assert (out["state"], out["session"], out["bars_through"]) == ("ok", "2026-12-23", "2026-12-22")


def test_a_series_that_stopped_is_dropped_and_two_nights_late_is_not():
    names, ivs, closes = book()
    late = asyncio.run(reader.cheap_and_dear(
        _list_conn(names, ivs, closes, newest=date(2026, 12, 21)), names))
    assert late["state"] == "ok"
    dead = asyncio.run(reader.cheap_and_dear(
        _list_conn(names, ivs, closes, newest=date(2026, 12, 18)), names))
    assert dead["state"] == "no_reading" and dead["bars_through"] is None


def test_no_session_with_enough_names():
    out = asyncio.run(reader.cheap_and_dear(Conn([("GROUP BY session_date", None)]), ["A"]))
    assert out["state"] == "no_reading" and out["cheap"] == []


def test_every_statement_for_the_list_is_limited_to_the_names_it_was_given():
    names, ivs, closes = book()
    conn = _list_conn(names, ivs, closes)
    asyncio.run(reader.cheap_and_dear(conn, names))
    assert len(conn.calls) == 4 and all(names in args for _sql, args in conn.calls)


def test_the_public_universe_is_the_registered_list_and_the_census_only():
    from jobs.iv_snapshot import TRITON_CENSUS
    from strategies.registered_shadow import UNIVERSE
    got = reader.public_universe()
    assert set(got) == set(TRITON_CENSUS) | set(UNIVERSE) and len(got) == len(set(got))


def test_markup_expiry_is_the_one_nearest_thirty_days():
    ex = [WED + timedelta(days=k) for k in (7, 20, 23, 29, 37, 58)]
    assert reader.markup_expiry(WED, ex) == WED + timedelta(days=29)
    assert reader.markup_expiry(WED, [WED + timedelta(days=60)]) is None


def test_contract_rows_match_the_vendor_wrappers_shape():
    snap = [{"details": {"contract_type": "put", "strike_price": 700.0}, "implied_volatility": 0.2,
             "greeks": {"delta": -0.25}}, None, {"details": None, "greeks": None}]
    assert reader.contract_rows(snap) == [
        {"type": "put", "strike": 700.0, "iv": 0.2, "delta": -0.25},
        {"type": None, "strike": None, "iv": None, "delta": None}]


def _term(*dtes):
    return {"data": [{"expiry": (WED + timedelta(days=k)).isoformat(), "dte": k, "volatility": "0.2"}
                     for k in dtes] + [{"expiry": "bad"}, None]}


def _snapshot(put_iv, call_iv, kind):
    return [{"details": {"contract_type": r["type"], "strike_price": r["strike"]},
             "implied_volatility": r["iv"], "greeks": {"delta": r["delta"]}}
            for r in chain(put_iv, call_iv) if r["type"] == kind]


def test_put_markup_makes_two_calls_a_fund_and_averages_them():
    asked = []

    async def fetch(ticker, expiry, kind):
        asked.append((ticker, expiry, kind))
        return _snapshot(0.19 if ticker != "IWM" else 0.22, 0.14, kind)

    out = asyncio.run(reader.put_markup(Conn([("term_structure", _term(5, 29, 58))]), WED, fetch,
                                        earlier=[4.0] * 9))
    assert out["state"] == "ok" and out["value"] == pytest.approx(6.0) and out["usual"] == 4.0
    assert len(asked) == 6 and {k for _t, _e, k in asked} == {"put", "call"}
    assert {e for _t, e, _k in asked} == {(WED + timedelta(days=29)).isoformat()}


def test_put_markup_keeps_the_other_two_when_one_fund_fails():
    async def fetch(ticker, expiry, kind):
        if ticker == "QQQ":
            raise RuntimeError("vendor")
        return _snapshot(0.19, 0.14, kind)

    out = asyncio.run(reader.put_markup(Conn([("term_structure", _term(30))]), WED, fetch))
    assert out["state"] == "ok" and set(out["by_ticker"]) == {"SPY", "IWM"} and out["usual"] is None


def test_put_markup_with_no_stored_structure_or_an_empty_chain_is_no_reading():
    async def nothing(ticker, expiry, kind):
        return None

    for stored in (None, json.dumps(_term(5)), _term(30)):
        out = asyncio.run(reader.put_markup(Conn([("term_structure", stored)]), WED, nothing))
        assert out["state"] == "no_reading" and out["value"] is None and out["usual"] is None


# ── the fences ───────────────────────────────────────────────────────────────────────────────
SRC = (BACKEND / "services/read_only/phone_vol.py").read_text(encoding="utf-8")
STATEMENTS = [v for k, v in vars(reader).items() if k.endswith("_SQL")]


def test_every_statement_is_a_select():
    assert len(STATEMENTS) == 7
    for sql in STATEMENTS:
        assert sql.strip().upper().startswith("SELECT")
        assert not re.search(r"\b(INSERT|UPDATE|DELETE|ALTER|CREATE|DROP|TRUNCATE)\b", sql, re.I)


def test_r2_exception_is_two_legs_of_three_funds_and_two_prices():
    """R-IV.1642(d): the one table of a registered test the phone may read, and how much of it."""
    grid_sql = [s for s in STATEMENTS if "option_quote_grid" in s]
    assert len(grid_sql) == 2 and all("leg_role IN ('atm_call', 'atm_put')" in s for s in grid_sql)
    cols = re.search(r"SELECT (.*?)\s+FROM", reader.EXIT_ROWS_SQL, re.S).group(1)
    assert [c.strip() for c in cols.split(",")] == [
        "session_date", "slot_et", "ticker", "dte", "leg_role", "bid", "ask"]
    assert pv.EXIT_TICKERS == ("SPY", "QQQ", "IWM")


def test_no_sealed_table_and_no_book_table_is_named_in_a_statement():
    text = " ".join(STATEMENTS).lower()
    for table in ("triton", "darkpool", "unified_positions", "option_quote_grid_band",
                  "option_quote_capture", "signal_outcomes", "in_position_book"):
        assert table not in text
