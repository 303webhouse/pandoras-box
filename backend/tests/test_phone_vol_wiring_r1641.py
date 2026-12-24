"""Build 35 (R-IV.1641(d)): EXIT COST, PUT MARKUP and CHEAPEST AND DEAREST wired into the phone's
VOL screen, and PUT MARKUP's once-a-day write. SPINE's own 51 tests cover the arithmetic and the
readers; these cover the timing, the states and the write. Made-up numbers only; no database, no
vendor."""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0])

from stable_engine import phone_calls_daily as pcd  # noqa: E402
from stable_engine import phone_home as ph  # noqa: E402
from stable_engine import phone_screens as ps  # noqa: E402

UTC = timezone.utc
WED_NOON = datetime(2026, 12, 16, 17, 0, tzinfo=UTC)          # 12:00 ET, a full session
WED_1700 = datetime(2026, 12, 16, 22, 0, tzinfo=UTC)          # 17:00 ET, the same session
SESSION = date(2026, 12, 16)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture(autouse=True)
def _clean():
    pcd.reset_for_tests()
    yield
    pcd.reset_for_tests()


def _src(session="regular", **kw):
    return {"index_strip": {"market_session": session}, **kw}


# ── the cards ────────────────────────────────────────────────────────────────────────────────
def _exit(as_of, value=1.7, notable=True):
    return {"state": "ok", "value": value, "notable": notable, "as_of": as_of.isoformat(),
            "by_ticker": {"SPY": value}, "basis": "x"}


def test_exit_cost_is_ok_when_fresh_stale_when_old_and_closed_outside_the_session():
    fresh = ps.exit_cost_card(_src(vol_exit=_exit(WED_NOON - timedelta(minutes=9))), WED_NOON)
    assert fresh == {"state": "ok", "value": 1.7, "notable": True,
                     "as_of": (WED_NOON - timedelta(minutes=9)).isoformat()}
    assert ps.exit_cost_card(_src(vol_exit=_exit(WED_NOON - timedelta(minutes=16))), WED_NOON)["state"] == "stale"
    assert ps.exit_cost_card(_src("closed", vol_exit=_exit(WED_NOON)), WED_NOON)["state"] == "closed"


def test_exit_cost_without_a_time_is_never_called_fresh():
    c = _exit(WED_NOON)
    c["as_of"] = None
    assert ps.exit_cost_card(_src(vol_exit=c), WED_NOON)["state"] == "stale"


@pytest.mark.parametrize("raw", [None, {"state": "no_reading", "reason": "a half day"},
                                 {"state": "ok", "value": None}])
def test_a_missing_exit_cost_is_no_reading_never_a_number(raw):
    out = ps.exit_cost_card(_src(vol_exit=raw), WED_NOON)
    assert out["state"] == "no_reading" and "value" not in out


@pytest.mark.parametrize("stored_for,state", [("2026-12-15", "ok"), ("2026-12-14", "ok"), ("2026-12-11", "stale")])
def test_put_markup_is_current_through_the_session_after_its_own(stored_for, state):
    # Wed 12-16 at noon: the newest settled session is Tue 12-15.
    out = ps.put_markup_card(_src(vol_markup={"state": "ok", "value": 6.4, "usual": 5.1,
                                              "stored_for": stored_for, "as_of": "t"}), WED_NOON)
    assert (out["state"], out["value"], out["usual"], out["as_of"]) == (state, 6.4, 5.1, "t")


def test_put_markup_before_any_row_is_no_reading():
    assert ps.put_markup_card(_src(), WED_NOON)["state"] == "no_reading"


def _list(session="2026-12-15"):
    row = {"symbol": "AAA", "pct": 71, "implied": 30.0, "realized": 42.0, "with_jump": 44.0,
           "biggest_day": 3.0, "earnings": None}
    return {"state": "ok", "universe": 151, "session": session, "cheap": [row],
            "dear": [dict(row, symbol="ZZZ", pct=188, earnings="2027-01-05")],
            "dropped": {"no_bars": 3}, "basis": "x"}


def test_the_list_passes_on_symbol_pct_and_earnings_and_nothing_else():
    out = ps.cheap_dear_card(_src(vol_cd=_list()), WED_NOON)
    assert out["state"] == "ok" and out["universe"] == 151
    assert out["cheap"] == [{"symbol": "AAA", "pct": 71.0, "earnings": None}]
    assert out["dear"] == [{"symbol": "ZZZ", "pct": 188.0, "earnings": "2027-01-05"}]
    assert set(out) == {"state", "universe", "as_of", "cheap", "dear"}


def test_an_old_list_is_stale_and_a_missing_one_is_no_reading_with_empty_columns():
    assert ps.cheap_dear_card(_src(vol_cd=_list("2026-12-10")), WED_NOON)["state"] == "stale"
    out = ps.cheap_dear_card(_src(), WED_NOON)
    assert out["state"] == "no_reading" and out["cheap"] == [] and out["dear"] == []


def test_the_screen_carries_the_three_cards_beside_premium_and_curve():
    out = ps.vol_screen(_src(vol_exit=_exit(WED_NOON), vol_cd=_list()), {}, WED_NOON)
    assert set(out) == {"premium", "curve", "exit_cost", "put_markup", "cheap_dear"}


# ── which session EXIT COST reads, and how often ─────────────────────────────────────────────
@pytest.mark.parametrize("now,want", [
    (datetime(2026, 12, 16, 14, 29, tzinfo=UTC), date(2026, 12, 15)),    # 09:29 ET: yesterday's
    (datetime(2026, 12, 16, 14, 30, tzinfo=UTC), date(2026, 12, 16)),    # 09:30 ET: today's
    (datetime(2026, 12, 19, 17, 0, tzinfo=UTC), date(2026, 12, 18)),     # Saturday: Friday's
])
def test_exit_cost_reads_todays_session_from_the_open(now, want):
    assert ph.vol_session(now) == want


def test_the_three_sources_exist_with_their_cadence():
    assert (ph.TTL["vol_exit"], ph.TTL["vol_cd"], ph.TTL["vol_markup"]) == (300, 1800, 900)
    assert {"vol_exit", "vol_cd", "vol_markup"} <= set(ph._sources())


@pytest.mark.parametrize("session,want", [("regular", 300), ("overnight", 3600), ("closed", 3600)])
def test_exit_cost_is_read_every_five_minutes_only_in_the_session(monkeypatch, session, want):
    monkeypatch.setitem(ph._cache, "index_strip", (0.0, {"market_session": session}, None))
    assert ph.ttl_for("vol_exit") == want


# ── PUT MARKUP's one write a day ─────────────────────────────────────────────────────────────
def test_the_write_window_is_1650_to_2000_et_on_trading_days_half_days_included():
    at = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=UTC)          # noqa: E731
    assert pcd.markup_window(at(16, 21, 49)) is None
    assert pcd.markup_window(at(16, 21, 50)) == SESSION
    assert pcd.markup_window(at(17, 0, 59)) == SESSION                    # 19:59 ET
    assert pcd.markup_window(at(17, 1, 0)) is None
    assert pcd.markup_window(at(24, 22, 0)) == date(2026, 12, 24)         # a half day
    assert pcd.markup_window(at(25, 22, 0)) is None                       # a holiday
    assert pcd.markup_window(at(19, 22, 0)) is None                       # a Saturday


class FakeConn:
    """The daily row, the iv snapshot and its expiries; records every write."""

    def __init__(self, row="empty", iv=True, earlier=()):
        self.row, self.iv, self.earlier, self.writes, self.ddl = row, iv, list(earlier), [], 0

    async def execute(self, sql, *args):
        if sql.startswith("ALTER"):
            self.ddl += 1
            return
        assert sql.lstrip().startswith("UPDATE phone_calls_daily")        # never an INSERT
        assert "put_markup IS NULL" in sql                                # never over a stored card
        self.writes.append((args[0], json.loads(args[1])))
        self.row = "filled"

    async def fetchval(self, sql, *args):
        if "put_markup IS NULL" in sql:
            return {"none": None, "empty": True, "filled": False}[self.row]
        if "SELECT 1 FROM iv_snapshots" in sql:
            return 1 if self.iv else None
        return json.dumps({"data": [{"expiry": "2027-01-15"}]})           # one expiry, 30 days out

    async def fetch(self, sql, *args):
        return [{"v": v} for v in self.earlier]


class FakePool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _C:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False
        return _C()


def _chain(put_iv=0.21, call_iv=0.15, calls=None):
    async def fetch(ticker, expiry, kind):
        if calls is not None:
            calls.append((ticker, expiry, kind))
        sign, iv = (-1, put_iv) if kind == "put" else (1, call_iv)
        return [{"details": {"contract_type": kind, "strike_price": k}, "implied_volatility": iv,
                 "greeks": {"delta": sign * d}} for k, d in ((90, 0.20), (95, 0.30))]
    return fetch


def test_one_write_of_six_calls_with_the_usual_from_its_own_earlier_values():
    conn, calls = FakeConn(earlier=[4, 5, 5, 6, 5, 4, 6, 5]), []
    assert _run(pcd.maybe_write_markup(WED_1700, FakePool(conn), _chain(calls=calls))) is True
    assert sorted(calls) == sorted((t, "2027-01-15", k) for t in ("SPY", "QQQ", "IWM") for k in ("put", "call"))
    (session, card), = conn.writes
    assert session == SESSION and card["state"] == "ok"
    assert card["value"] == pytest.approx(6.0) and card["usual"] == pytest.approx(5.0)
    assert card["as_of"] == WED_1700.isoformat()
    # done for the day: the next cycle reads nothing and calls nobody
    assert _run(pcd.maybe_write_markup(WED_1700 + timedelta(minutes=1), FakePool(conn), _chain(calls=calls))) is None
    assert len(calls) == 6 and len(conn.writes) == 1


@pytest.mark.parametrize("kw", [{"row": "none"}, {"iv": False}])
def test_it_waits_for_the_close_row_and_the_iv_snapshot_without_calling_anyone(kw):
    conn, calls = FakeConn(**kw), []
    assert _run(pcd.maybe_write_markup(WED_1700, FakePool(conn), _chain(calls=calls))) is None
    assert calls == [] and conn.writes == [] and pcd._mk["tries"] == 0
    conn.row, conn.iv = "empty", True                                     # a cycle later, both are there
    assert _run(pcd.maybe_write_markup(WED_1700 + timedelta(seconds=15), FakePool(conn), _chain(calls=calls))) is True


def test_a_stored_card_is_never_fetched_again_after_a_restart():
    conn, calls = FakeConn(row="filled"), []
    _run(pcd.maybe_write_markup(WED_1700, FakePool(conn), _chain(calls=calls)))
    assert calls == [] and conn.writes == [] and pcd._mk["session"] == SESSION


def test_an_empty_answer_is_tried_three_times_half_an_hour_apart_and_then_stored_as_no_reading():
    conn, calls = FakeConn(), []

    async def nothing(ticker, expiry, kind):
        calls.append(ticker)
        return None

    pool, t = FakePool(conn), WED_1700
    assert _run(pcd.maybe_write_markup(t, pool, nothing)) is False
    assert _run(pcd.maybe_write_markup(t + timedelta(minutes=29), pool, nothing)) is None    # not yet
    assert _run(pcd.maybe_write_markup(t + timedelta(minutes=30), pool, nothing)) is False
    assert conn.writes == []
    assert _run(pcd.maybe_write_markup(t + timedelta(minutes=60), pool, nothing)) is False
    (_, card), = conn.writes
    assert card["state"] == "no_reading" and len(calls) == 18            # three tries of six, no more


# ── the delta the vendor does not send ───────────────────────────────────────────────────────
def _vendor(monkeypatch, spot=100.0, delta=None, log=None):
    """get_options_snapshot's real row shape: a volatility on every contract, `delta` as given."""
    from integrations import spot_price, uw_api

    async def snapshot(ticker, expiration_date=None, contract_type=None, **_):
        if log is not None:
            log.append(("chain", ticker, expiration_date, contract_type))
        # Puts dearer the lower the strike, calls flat: a plain index skew.
        return [{"details": {"contract_type": contract_type, "strike_price": float(k)},
                 "greeks": {"delta": delta, "gamma": None, "theta": None, "vega": None},
                 "implied_volatility": (0.20 + (100 - k) * 0.004) if contract_type == "put" else 0.18}
                for k in range(85, 116)]

    async def price(ticker, **_):
        if log is not None:
            log.append(("spot", ticker))
        return spot, "stock_state", None

    monkeypatch.setattr(uw_api, "get_options_snapshot", snapshot)
    monkeypatch.setattr(spot_price, "spot_now", price)


def test_with_no_delta_from_the_vendor_the_card_still_reads_at_25_delta(monkeypatch):
    """The live route sends delta: null. Read as sent, the card can never show a number."""
    log, conn = [], FakeConn()
    _vendor(monkeypatch, log=log)
    assert _run(pcd.maybe_write_markup(WED_1700, FakePool(conn))) is True
    (_, card), = conn.writes
    assert card["state"] == "ok" and card["delta_from"] == pcd.DELTA_FROM
    # 30 days out, the 25-delta put is struck near 96.3, where this skew's volatility is about
    # 21.5%; the calls are a flat 18%.
    assert 3.2 < card["value"] < 4.2
    assert len([x for x in log if x[0] == "chain"]) == 6                 # as SPINE budgeted
    assert sorted(x[1] for x in log if x[0] == "spot") == ["IWM", "QQQ", "SPY"]   # one price per fund


def test_read_as_the_vendor_sends_it_there_is_no_number(monkeypatch):
    """Why the fill exists: the same rows without it give no reading for every fund."""
    from integrations import uw_api
    _vendor(monkeypatch)

    async def raw(ticker, expiry, kind):
        return await uw_api.get_options_snapshot(ticker, expiration_date=expiry, contract_type=kind)
    conn = FakeConn()
    pcd._mk.update(tries=pcd.MARKUP_TRIES - 1)                          # the day's last try, so it is stored
    pcd._mk["for"] = SESSION
    assert _run(pcd.maybe_write_markup(WED_1700, FakePool(conn), raw)) is False
    (_, card), = conn.writes
    assert card["state"] == "no_reading"


def test_the_computed_delta_is_the_hubs_own_and_a_vendor_delta_is_kept(monkeypatch):
    from integrations.risk_free_rate import RISK_FREE_RATE_3M
    from utils.options_math import bs_greeks_from_iv
    _vendor(monkeypatch)
    rows = _run(pcd.chain_with_deltas(SESSION)("SPY", "2027-01-15", "put"))
    row = next(r for r in rows if r["details"]["strike_price"] == 95.0)
    want = bs_greeks_from_iv(100.0, 95.0, 30 / 365.0, RISK_FREE_RATE_3M, 0.22, "put")["delta"]
    assert row["greeks"]["delta"] == want and -0.25 < want < -0.15
    _vendor(monkeypatch, delta=-0.4321)
    rows = _run(pcd.chain_with_deltas(SESSION)("SPY", "2027-01-15", "put"))
    assert {r["greeks"]["delta"] for r in rows} == {-0.4321}


def test_with_no_share_price_there_is_no_delta_and_no_number(monkeypatch):
    _vendor(monkeypatch, spot=None)
    rows = _run(pcd.chain_with_deltas(SESSION)("SPY", "2027-01-15", "call"))
    assert {r["greeks"]["delta"] for r in rows} == {None}


def test_a_failure_is_logged_never_raised_and_waits_five_minutes():
    class Broken:
        def acquire(self):
            raise RuntimeError("no pool")
    assert _run(pcd.maybe_write_markup(WED_1700, Broken(), _chain())) is None
    assert pcd._mk["running"] is False
    assert pcd._mk["retry_at"] == WED_1700 + timedelta(seconds=pcd.RETRY_S)


def test_the_close_row_still_adds_the_column_to_a_table_made_before_it():
    import inspect
    assert "ADD COLUMN IF NOT EXISTS put_markup" in pcd.ADD_MARKUP
    assert "cur.execute(ADD_MARKUP)" in inspect.getsource(pcd._insert)
