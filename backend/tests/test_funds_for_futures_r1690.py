"""R-IV.1690: nine funds stand where ten futures stood. Yahoo closed the CME futures to readers who are not
signed in on 2026-12-29, and the funds trade 23 hours a day themselves.

Yahoo has bars of a fund from 4:00 to 20:00 ET; between 21:00 and 4:00 the overnight line's reads stand in.
Every price here is made up; no test reaches Yahoo, Unusual Whales or the database.
"""
from __future__ import annotations

import asyncio
import json
import types
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import ext_hours as eh
from stable_engine import overnight_line as ol
from stable_engine import phone_daily as pd_
from stable_engine import phone_levels as pl
from stable_engine import phone_screens as ps

ET, UTC = ZoneInfo("America/New_York"), timezone.utc


def et(d, h, m=0, month=12):
    return datetime(2026, month, d, h, m, tzinfo=ET)


class Yahoo:
    """5-minute bars at 100 (99.5 to 100.5) from Mon 12-21 9:30 to `end`: the funds from 4:00 to 20:00 ET of
    the weekdays, bitcoin always. `gone` came back empty."""
    shared = types.SimpleNamespace(_ERRORS={})

    def __init__(self, end, gone=()):
        self.end, self.gone, self.asked = end, set(gone), []

    def frame(self, sym):
        idx = pd.date_range(et(21, 9, 30), self.end, freq="5min")
        if sym in eh.FUNDS:
            idx = [t for t in idx if 4 <= t.hour < 20 and t.weekday() < 5]
        c = pd.Series(float("nan") if sym in self.gone else 100.0, index=pd.DatetimeIndex(idx).tz_convert("UTC"))
        return pd.DataFrame({"Close": c, "High": c + 0.5, "Low": c - 0.5})

    def download(self, syms, **kw):
        self.asked.append((list(syms), kw["interval"]))
        if kw["interval"] == "1d":
            idx = pd.DatetimeIndex([pd.Timestamp(date(2026, 12, d)) for d in (21, 22, 23)])
            return pd.concat({s: pd.DataFrame({"Close": pd.Series(100.0, index=idx)}) for s in syms}, axis=1)
        return pd.concat({s: self.frame(s) for s in syms}, axis=1, sort=True)

    @property
    def bars_asked(self):
        return [syms for syms, interval in self.asked if interval == "5m"]


@pytest.fixture(autouse=True)
def night(monkeypatch):
    """The module as after a restart; `night` holds what the overnight line has stored."""
    held: dict = {}
    monkeypatch.setattr(eh, "_levels", {})
    monkeypatch.setattr(eh, "_levels_at", None)
    monkeypatch.setattr(eh, "_credit", {})
    monkeypatch.setattr(eh, "_vix", {})
    monkeypatch.setattr(eh, "_daily_cache", {"session": None, "frame": None, "fetched_at": None})
    monkeypatch.setattr(eh, "_held", {"session": None, "read_at": None, "bars": {}})
    monkeypatch.setattr(ol, "reads_since", lambda start: {s: [r for r in rows if r[0] >= start] for s, rows in held.items()})
    monkeypatch.setitem(ol._night_only, "at", None)
    eh.note_clear()
    yield held
    eh.note_clear()


def reads(start, end, price=100.0, every=5, skip=()):
    """What the line stores: a read every `every` minutes, its trade a minute older, in UTC as the database
    gives it; none in the `skip` hours. A fund's price may be a function of the time."""
    out, t = [], start
    while t < end:
        if not any(a <= t < b for a, b in skip):
            out.append((t.astimezone(UTC), (t - timedelta(minutes=1)).astimezone(UTC), price(t) if callable(price) else price))
        t += timedelta(minutes=every)
    return out


def rows_of(out):
    return {r["symbol"]: r for r in out["rows"]}


NIGHT_FROM, NIGHT_TO = et(22, 21, 0), et(23, 4, 0)          # Tue 12-22 21:00 to Wed 12-23 4:00


# ── the night: Yahoo's bars end at 20:00, the line's reads go on ─────────────────────────────

def test_at_night_the_row_is_the_newest_read_measured_from_the_close(night):
    night["SPY"] = reads(NIGHT_FROM, et(23, 2, 15), lambda t: 100.4 if t < et(23, 2, 10) else 99.2)
    night["GLD"] = reads(NIGHT_FROM, et(23, 2, 15), 101.0, every=10)
    now = et(23, 2, 14)
    out = eh.fetch(now.astimezone(UTC), Yahoo(et(22, 19, 55)))
    r = rows_of(out)
    assert (r["SPY"]["last"], r["SPY"]["base"], r["SPY"]["pct"], r["SPY"]["ext_session"]) == (99.2, 100.0, -0.8, "overnight")
    assert r["SPY"]["base_session"] == date(2026, 12, 22) and out["base_label"] == "since 4 PM ET Tue"
    # a bar's time is its START, so the read of a trade at 2:09 is a bar from 2:04: served, it ends at 2:09
    assert r["SPY"]["bar_ts"] == et(23, 2, 4).astimezone(UTC) and eh.row_state("SPY", r["SPY"]["bar_ts"], now) == "ok"
    assert eh.minutes_late(r["SPY"]["bar_ts"], now) == 5.0
    assert r["GLD"]["pct"] == 1.0 and eh.row_state("GLD", r["GLD"]["bar_ts"], now) == "ok"
    assert r["SPY"]["spark"][-1] == -0.8 and max(r["SPY"]["spark"]) == 0.4
    # silver and natural gas are not read then: the evening's last price, and the row says closed
    for sym in ("SLV", "UNG"):
        assert r[sym]["bar_ts"] == et(22, 19, 55).astimezone(UTC) and eh.row_state(sym, r[sym]["bar_ts"], now) == "closed"
        assert r[sym]["pct"] == 0.0 and r[sym]["reason"] is None


def test_the_reads_and_the_bars_are_one_series_in_order():
    bars = eh._bars(Yahoo(et(23, 5, 0)).download(["SPY"], interval="5m"), "SPY")
    rs = reads(NIGHT_FROM, NIGHT_TO, 101.0)
    got = eh.with_reads(bars, rs + rs[-1:] + [(rs[-1][0] + timedelta(minutes=5), rs[-1][1], 101.0)])      # one trade read three times
    assert got.index.is_monotonic_increasing and got.index.is_unique and str(got.index.tz) == "America/New_York"
    assert len(got) == len(bars) + len(rs) and list(got.columns) == ["close", "high", "low"]
    assert float(got["close"].iloc[-1]) == 100.0 and got["close"].max() == 101.0
    alone = eh.with_reads(eh._bars(None, "SPY"), rs)
    assert len(alone) == len(rs) and alone.index[0].to_pydatetime() == rs[0][1] - timedelta(minutes=5)
    assert eh.with_reads(bars, None) is bars and eh.with_reads(bars, []) is bars


def test_the_first_trades_of_the_evening_do_not_count_for_the_regular_hours():
    """The line reads from the bell on: a jump at 4:00:40 PM is the evening's, not the day's high."""
    bars = eh._bars(Yahoo(et(22, 15, 55)).download(["SPY"], interval="5m"), "SPY")
    def trade(h, m, s, price):
        t = et(22, h, m).replace(second=s)
        return (t + timedelta(seconds=30), t, price)
    rs = [trade(16, 0, 40, 104.0), trade(16, 4, 50, 103.0), trade(16, 9, 30, 102.0)]
    got = eh.with_reads(bars, rs)
    assert [t.strftime("%H:%M:%S") for t in got.index[-3:]] == ["15:55:00", "16:00:00", "16:04:30"]
    lv = eh.compute_levels(got, et(22, 16, 10), rs)
    assert (lv["prior_rth_high"], lv["prior_rth_low"]) == (100.5, 99.5)
    assert (lv["overnight_low"], lv["overnight_high"]) == (102.0, 103.0)
    row = rows_of(eh.compute_rows(Yahoo(et(22, 15, 55)).download(["SPY"], interval="5m"), None, et(22, 16, 1), reads={"SPY": rs[:1]}))["SPY"]
    assert (row["last"], row["base"], row["ext_session"]) == (104.0, 100.0, "after_hours")
    # Yahoo's own bar of the same start stands: it holds the whole five minutes
    whole = eh.with_reads(eh._bars(Yahoo(et(22, 16, 0)).download(["SPY"], interval="5m"), "SPY"), rs[:1])
    assert len(whole) == len(bars) + 1 and float(whole["close"].iloc[-1]) == 100.0
    # and on a half day the bell is at 1 PM
    t = datetime(2026, 12, 24, 13, 2, tzinfo=ET)
    assert eh._as_bar(t.astimezone(UTC)) == datetime(2026, 12, 24, 13, 0, tzinfo=ET)


def test_after_a_restart_in_the_night_one_read_brings_everything_back(night):
    night["SPY"] = reads(NIGHT_FROM, et(23, 1, 0), 100.7)
    yahoo = Yahoo(et(22, 19, 55))
    out = eh.fetch(et(23, 1, 0).astimezone(UTC), yahoo)
    assert rows_of(out)["SPY"]["pct"] == 0.7 and eh.levels_for("SPY")["overnight_high"] == 100.7
    assert yahoo.bars_asked == [list(eh.SHOWN)]
    # from then on Yahoo has nothing newer of the funds, so bitcoin alone is asked for, and every row still stands
    night["SPY"] = reads(NIGHT_FROM, et(23, 1, 6), 100.9)
    out = eh.fetch(et(23, 1, 6).astimezone(UTC), yahoo)
    assert yahoo.bars_asked[1:] == [["BTC-USD"]]
    assert rows_of(out)["SPY"]["pct"] == 0.9 and rows_of(out)["UNG"]["last"] == 100.0 and len(out["rows"]) == 10


def test_after_a_restart_on_a_saturday_everything_is_read_once_then_bitcoin_alone(monkeypatch):
    from jobs import stable_jobs as sj
    from stable_engine import world_indexes as wi
    saturday, yahoo, done = datetime(2026, 12, 19, 12, 0, tzinfo=ET), Yahoo(et(21, 9, 30)), []
    yahoo.frame = lambda sym: pd.DataFrame({c: pd.Series(100.0, index=pd.DatetimeIndex(pd.date_range(
        datetime(2026, 12, 18, 9, 30, tzinfo=ET), datetime(2026, 12, 18, 19, 55, tzinfo=ET), freq="5min"))) for c in ("Close", "High", "Low")})

    async def record(name, fn, session_date=None):
        now = (saturday + timedelta(minutes=6 * len(done))).astimezone(UTC)
        done.append((fn.__name__, (eh.fetch if fn is sj.run_ext_hours else eh.fetch_crypto)(now, yahoo)))
    monkeypatch.setattr(sj, "_record", record)
    monkeypatch.setattr(wi, "fetch_due", lambda now, last: False)
    state = {}
    for i in range(3):
        asyncio.run(sj._ext_hours_tick(state, (saturday + timedelta(minutes=6 * i)).astimezone(UTC), 360.0 * i))
    assert [name for name, _ in done] == ["run_ext_hours", "run_weekend_crypto", "run_weekend_crypto"]
    r = rows_of(done[0][1])
    assert len(r) == 10 and r["USO"]["last"] == 100.0 and eh.row_state("USO", r["USO"]["bar_ts"], saturday) == "closed"
    assert eh.levels_for("SPY")["prior_rth_session"] == "2026-12-18" and eh.levels_for("SPY")["overnight_reason"] is None
    # and Sunday night needs no second read of them
    eh.fetch(datetime(2026, 12, 20, 21, 2, tzinfo=ET).astimezone(UTC), yahoo)
    assert yahoo.bars_asked[-1] == ["BTC-USD"]


def test_the_funds_are_asked_for_again_at_four_and_once_more_after_eight(night):
    yahoo = Yahoo(et(22, 19, 55))
    asked = []
    for now in (et(22, 19, 58), et(22, 20, 4), et(22, 21, 2), et(22, 21, 8), et(23, 3, 50), et(23, 4, 2)):
        eh.fetch(now.astimezone(UTC), yahoo)
        asked.append(len(yahoo.bars_asked[-1]))
    assert asked == [10, 10, 1, 1, 2, 11]                                       # the VIX rides from 3:15
    eh._held.update(read_at=et(22, 19, 58))                                     # the last bars of the evening were not read
    eh.fetch(et(22, 21, 2).astimezone(UTC), yahoo)
    assert len(yahoo.bars_asked[-1]) == 10


def test_a_fund_that_comes_back_empty_keeps_the_bars_it_had():
    eh.fetch(et(22, 17, 0).astimezone(UTC), Yahoo(et(22, 16, 55)))
    out = eh.fetch(et(22, 17, 6).astimezone(UTC), Yahoo(et(22, 17, 0), gone=["QQQ", "GLD"]))
    r = rows_of(out)
    assert r["QQQ"]["last"] == 100.0 and r["QQQ"]["bar_ts"] == et(22, 16, 55).astimezone(UTC)
    assert r["SPY"]["bar_ts"] == et(22, 17, 0).astimezone(UTC) and not out.get("rate_limited")


def test_a_database_that_cannot_answer_costs_the_nights_prices_not_the_read(monkeypatch):
    def down(start):
        raise RuntimeError("the pool is gone")
    monkeypatch.setattr(ol, "reads_since", down)
    out = eh.fetch(et(23, 2, 0).astimezone(UTC), Yahoo(et(22, 19, 55)))
    r = rows_of(out)["SPY"]
    assert r["last"] == 100.0 and eh.row_state("SPY", r["bar_ts"], et(23, 2, 0)) == "stale"
    assert eh.levels_for("SPY")["overnight_reason"] == "no prices from 9:00 PM to 2:00 AM ET"


# ── the night's range: a whole night or none (R-IV.1653(d)) ──────────────────────────────────

def the_range(night_reads_, now):
    rows = eh.with_reads(eh._bars(Yahoo(now).download(["SPY"], interval="5m"), "SPY"), night_reads_)
    lv = eh.compute_levels(rows, now, night_reads_)
    return lv["overnight_low"], lv["overnight_high"], lv["overnight_complete"], lv["overnight_reason"]


def test_a_whole_night_has_its_range_and_keeps_it_all_day():
    rs = reads(NIGHT_FROM, NIGHT_TO, lambda t: {3: 103.0, 23: 97.0}.get(t.hour, 100.0))
    for now, whole in ((et(23, 9, 29), False), (et(23, 9, 52), True), (et(23, 15, 59), True)):
        assert the_range(rs, now) == (97.0, 103.0, whole, None), now


@pytest.mark.parametrize("skip,words", [
    ([(et(22, 21, 0), et(22, 23, 30))], "no prices from 9:00 PM to 11:30 PM ET"),
    ([(et(23, 0, 5), et(23, 1, 10))], "no prices from 12:00 AM to 1:10 AM ET"),
    ([(et(23, 0, 5), et(23, 1, 0))], None),                                      # an hour: still a night
    ([(et(23, 2, 0), NIGHT_TO)], "no prices from 1:55 AM to 4:00 AM ET"),
    ([(NIGHT_FROM, NIGHT_TO)], "no prices from 9:00 PM to 4:00 AM ET"),
])
def test_a_night_with_a_hole_has_none_and_says_which_hours(skip, words):
    low, high, complete, reason = the_range(reads(NIGHT_FROM, NIGHT_TO, skip=skip), et(23, 9, 52))
    assert reason == words and (high is None) == (words is not None) and complete is (words is None)


def test_the_evening_and_the_morning_need_no_read():
    assert the_range([], et(22, 20, 5)) == (100.0, 100.0, False, None)           # Yahoo's own bars
    assert the_range([], et(22, 21, 30))[3] is None                              # half an hour into the night
    assert the_range([], et(22, 22, 5))[3] == "no prices from 9:00 PM to 10:05 PM ET"


def test_over_a_weekend_the_night_before_monday_is_sundays():
    monday = datetime(2026, 12, 21, 8, 0, tzinfo=ET)
    start, end = eh.night_window(monday)
    assert (start, end) == (datetime(2026, 12, 18, 16, 0, tzinfo=ET), datetime(2026, 12, 21, 9, 30, tzinfo=ET))
    sunday = reads(datetime(2026, 12, 20, 21, 0, tzinfo=ET), datetime(2026, 12, 21, 4, 0, tzinfo=ET))
    assert eh.night_hole(sunday, end, monday) is None
    assert eh.night_hole([], end, monday) == (datetime(2026, 12, 20, 21, 0, tzinfo=ET), datetime(2026, 12, 21, 4, 0, tzinfo=ET))


def test_a_fund_that_did_not_trade_for_an_hour_was_read_all_the_same():
    """The Dow's fund is quiet at night: the hole goes by the time of the read, not of the trade."""
    rs = [(t.astimezone(UTC), et(22, 21, 0).astimezone(UTC), 100.0) for t, _, _ in reads(NIGHT_FROM, NIGHT_TO, every=10)]
    assert eh.night_hole(rs, et(23, 9, 30), et(23, 9, 52)) is None


def test_what_is_served_is_plain_and_the_phone_draws_no_bracket_for_half_a_night(night):
    night["SPY"] = reads(et(23, 3, 0), NIGHT_TO)
    now = et(23, 9, 0)
    out = eh.fetch(now.astimezone(UTC), Yahoo(et(23, 8, 55)))
    json.dumps(out["levels"])
    row = dict(rows_of(out)["SPY"], levels=eh.levels_for("SPY"), bar_ts=rows_of(out)["SPY"]["bar_ts"].isoformat())
    assert set(pl.night_bracket(row).values()) == {None}
    drawn = ps.futures_screen({"futures": {"futures": [row]}}, now.astimezone(UTC))["indexes"]["rows"][0]
    assert drawn["night_low"] is None and drawn["night_high"] is None and drawn["y_high"] == 100.5 and drawn["last"] == 100.0


# ── the reads themselves: seven funds on one loop, under their own allowance ─────────────────

def test_four_more_funds_are_read_every_second_time_at_night_and_never_by_day():
    def names(now):
        return [t for t, _ in ol.names_now(now.astimezone(UTC))]
    seven = ["SPY", "QQQ", "IWM", "DIA", "USO", "GLD", "IEF"]
    assert [len(names(et(22, 21, 0) + timedelta(minutes=5 * i))) for i in range(5)] == [7, 3, 7, 3, 7]
    assert names(et(23, 1, 0)) == seven and names(et(23, 5, 0)) == names(et(22, 17, 0)) == seven[:3]
    assert {c for t, c in ol.names_now(et(23, 2, 0).astimezone(UTC)) if t in ol.NIGHT_ONLY} == {"overnight_funds"}


def test_a_nights_calls_fit_their_allowance():
    from integrations import uw_governor as g
    calls = sum(caller == ol.NIGHT_ONLY_CALLER for i in range(24 * 12)
                for _, caller in ol.names_now((et(22, 9, 30) + timedelta(minutes=5 * i)).astimezone(UTC)))
    assert calls == 168 and g.quota_for(ol.NIGHT_ONLY_CALLER) == (210, g.TIER_STANDARD)
    assert g.effective_quota(ol.NIGHT_ONLY_CALLER, et(23, 2, 14))[0] == 210
    assert g.QUOTAS[ol.CALLER] == (720, g.TIER_STANDARD)                         # the line and its alarm keep their own


def test_the_line_itself_still_draws_three_names():
    assert ol.NAMES == ("SPY", "QQQ", "IWM")
    night_ = [{"symbol": s, "read_at": et(23, 2, 0), "last": 1.0, "last_trade_at": et(23, 2, 0), "pct": 0.1, "base": 1.0,
               "base_date": date(2026, 12, 22), "reason": None} for s in ol.NIGHT_NAMES]
    assert [x["symbol"] for x in ol.payload(et(23, 2, 1).astimezone(UTC), night_)["lines"]] == ["SPY", "QQQ", "IWM"]


def test_the_stored_reads_come_back_by_fund_oldest_first(monkeypatch):
    from stable_engine import db
    said = {}

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, args): said.update(sql=" ".join(sql.split()), args=args)
        def fetchall(self): return [("GLD", 1, 2, 401), ("SPY", 1, 2, 600.5), ("SPY", 3, 4, 601)]

    class Conn(Cur):
        def cursor(self, **kw): return Cur()
    monkeypatch.undo()
    monkeypatch.setattr(db, "connect", Conn)
    start = et(22, 16, 0)
    assert ol.reads_since(start) == {"GLD": [(1, 2, 401.0)], "SPY": [(1, 2, 600.5), (3, 4, 601.0)]}
    assert said["args"] == (list(ol.NIGHT_NAMES), start, start) and "last IS NOT NULL" in said["sql"]
    assert said["sql"].startswith("SELECT") and said["sql"].endswith("ORDER BY symbol, read_at")


# ── what the pages are given ─────────────────────────────────────────────────────────────────

def test_the_route_serves_the_ten_rows_and_none_of_the_old_futures(monkeypatch):
    from api import stable as api
    now, asked = datetime.now(UTC), {}

    class Conn:
        async def fetch(self, sql, *args):
            asked.update(sql=sql, args=args)
            return [{"symbol": s, "kind": "crypto" if s in eh.CRYPTO else "fund", "label": "x", "leads": None, "last": 1.0,
                     "base": 1.0, "pct": None if s == "UNG" else 0.0, "bar_ts": now - timedelta(minutes=m), "base_session": eh.base_session(now),
                     "ext_session": None, "reason": "none" if s == "UNG" else None, "spark": "[0.0]", "fetched_at": now}
                    for m, s in ((1, "BTC-USD"), (9, "UNG"), (6, "SPY"))]

    class Pool:
        def acquire(self): return self
        async def __aenter__(self): return Conn()
        async def __aexit__(self, *a): return False

    async def pool():
        return Pool()
    monkeypatch.setattr("database.postgres_client.get_postgres_client", pool)
    monkeypatch.setattr(api, "get_postgres_client", pool, raising=False)
    out = asyncio.run(api.get_futures())
    assert asked["args"] == (list(eh.SHOWN),) and "symbol = ANY($1)" in asked["sql"]
    assert [r["symbol"] for r in out["futures"]] == ["SPY", "UNG", "BTC-USD"] and out["etfs"] == []
    assert out["unresolved"] == ["UNG"] and out["data_delay_minutes"] == 0
    assert "levels" in out["futures"][0] and "levels" not in out["futures"][1]
    # the feed's age is the newest FUND's price, not bitcoin's
    assert datetime.fromisoformat(str(out["as_of"]).replace("Z", "+00:00")) == now - timedelta(minutes=6)


# ── the 10-year at night, by the Treasury fund ───────────────────────────────────────────────

@pytest.mark.parametrize("now,pays", [
    (et(30, 22, 0, month=11), True),       # Mon evening: the night already trades as 1 December, without the payout
    (et(1, 12, 0), True), (et(1, 21, 30), False), (et(30, 17, 0, month=11), False),
    (datetime(2027, 1, 3, 22, 0, tzinfo=ET), False), (datetime(2027, 1, 4, 8, 0, tzinfo=ET), False),   # January has none
    (datetime(2027, 2, 1, 8, 0, tzinfo=ET), True), (datetime(2027, 1, 31, 22, 0, tzinfo=ET), True),    # a Sunday night
])
def test_the_day_the_treasury_fund_pays_it_does_not_carry_the_yield(now, pays):
    assert pd_.fund_goes_ex(now) is pays
    y = {"intraday": {"tenors": {"10Y": {"last_pct": 4.5, "as_of": (now - timedelta(hours=8)).isoformat(), "verified": True}}}}
    note = {"pct": -0.3, "bar_ts": (now - timedelta(minutes=6)).isoformat(), "base_session": eh.base_session(now).isoformat()}
    pd_.reset_for_tests()
    ten = pd_.live_yields(y, {pd_.TNX: [(eh.base_session(now), 4.5)]}, now.astimezone(UTC), regular=False, note=note)["10Y"]
    pd_.reset_for_tests()
    assert ten["approx"] is not pays and (ten["pct"] == 4.5) is pays


def test_the_fund_and_the_funds_bars_agree_on_one_symbol():
    assert pd_.NOTE in eh.FUNDS and pd_.NOTE in ol.NIGHT_NAMES and pd_.NOTE in pd_.SYMBOLS
    assert set(pl.NAMES) <= set(eh.LEVEL_SYMBOLS) and set(ol.NIGHT_NAMES) <= set(eh.FUNDS)
    assert set(ps.FUND_INDEX + ps.FUND_OTHER) == set(eh.SHOWN)
