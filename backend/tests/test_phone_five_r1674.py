"""R-IV.1674: the five cards' server side. REPORTS, PLAN, VOLUME's place on LEVELS, VALUE of the last five
days, and the four rare alarms. EVERY FIGURE IS MADE UP (the repo is public); no database, no network."""
from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from jobs import report_moves_job as job
from models import phone_plan as pp
from models.accounts import CANONICAL_ACCOUNTS
from services.read_only import phone_book as book
from services.read_only import report_moves as rm
from stable_engine import ext_hours
from stable_engine import phone_home as ph
from stable_engine import phone_levels as pl
from stable_engine import phone_screens as ps
from stable_engine import rare_moves as ra
from tests.conftest import AsyncContextManager
from tests.test_phone_book_reads_r1662 import Conn, ROWS, wire

ET, UTC = ZoneInfo("America/New_York"), timezone.utc
BACK = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 23, 18, 0, tzinfo=UTC)                     # Wed 1:00 PM ET
KEY = {"X-API-Key": "test-api-key-12345"}


@pytest.fixture(autouse=True)
def _clean():
    for m in (ra, book, ph):
        m.reset_for_tests()
    ext_hours.note_clear()
    yield
    for m in (ra, book, ph):
        m.reset_for_tests()
    ext_hours.note_clear()


# ── REPORTS ─────────────────────────────────────────────────────────────────────────────────

def row(t, cap, day, timing="premarket", priced=0.04, usual=3.1, name=None, sp=True):
    return dict(ticker=t, company_name=name or t + " INC", report_date=day, timing=timing, market_cap=cap,
                expected_move_perc=priced, is_sp500=sp, usual_pct=usual)


JAN = [date(2027, 1, d) for d in (4, 5, 6, 7, 8)]


def test_the_six_largest_by_date_and_what_each_row_says():
    rows = [row("AAA", 900, JAN[2]), row("BBB", 800, JAN[0], "postmarket", 0.0612, 4.0), row("CCC", 700, JAN[1], None, None, 2.0),
            row("DDD", 600, JAN[1]), row("EEE", 500, JAN[1], "postmarket"), row("FFF", 400, JAN[4], usual=None), row("GGG", 300, JAN[0])]
    got = rm.pick(rows, NOW)
    assert [r["symbol"] for r in got] == ["BBB", "DDD", "CCC", "EEE", "AAA", "FFF"]          # GGG is the seventh in size
    assert got[0] == {"date": "2027-01-04", "when": "PM", "symbol": "BBB", "priced_pct": 6.1, "usual_pct": 4.0}
    assert got[2]["when"] is None and got[2]["priced_pct"] is None and got[5]["usual_pct"] is None


def test_two_share_classes_are_one_company_and_the_priced_one_stays():
    rows = [row("AAB", 900, JAN[0], priced=None, name="Aaa Holdings"), row("AAC", 900, JAN[0], name="AAA HOLDINGS "), row("BBB", 100, JAN[0])]
    assert [r["symbol"] for r in rm.pick(rows, NOW)] == ["AAC", "BBB"]


@pytest.mark.parametrize("h,m,timing,shown", [(9, 29, "premarket", True), (9, 30, "premarket", False), (16, 59, "postmarket", True),
                                              (17, 0, "postmarket", False), (11, 59, None, True), (12, 0, None, False)])
def test_a_report_leaves_the_card_once_it_is_out(h, m, timing, shown):
    at = datetime.combine(JAN[0], time(h, m), tzinfo=ET)
    assert bool(rm.pick([row("AAA", 9, JAN[0], timing)], at)) is shown


def test_the_open_card_never_asks_the_book():
    assert "unified_positions" not in (BACK / "services" / "read_only" / "report_moves.py").read_text(encoding="utf-8")
    assert "is_sp500 OR" in rm.LARGEST_SQL and "in_position" not in rm.LARGEST_SQL


def past(day, move):
    return {"report_date": day, "post_earnings_move_1d": move}


def test_the_usual_move_is_the_average_size_of_the_last_four():
    rows = [past("2027-01-20", None), past("2026-10-15", "-0.08"), past("2026-07-15", "0.02"), past("2026-04-15", "0.03"),
            past("2026-01-15", "-0.03"), past("2025-10-15", "0.90")]
    assert job.usual_move(rows, date(2026, 12, 23)) == {"usual_pct": 4.0, "reports": 4, "last_report": date(2026, 10, 15)}
    assert job.usual_move(rows[:3], date(2026, 12, 23))["usual_pct"] is None                # two are too few
    assert job.usual_move([], date(2026, 12, 23)) == {"usual_pct": None, "reports": 0, "last_report": None}


def test_a_unit_in_doubt_gives_no_figure():
    """The vendor sends fractions. "8.2" would be read as 820%."""
    rows = [past("2026-10-15", "8.2"), past("2026-07-15", "-3.1"), past("2026-04-15", "2.2"), past("2026-01-15", "1.4")]
    assert job.usual_move(rows, date(2026, 12, 23))["usual_pct"] is None


class Db:
    """Answers by the first table a statement names; keeps what was written."""

    def __init__(self, **rows):
        self.rows, self.wrote, self.asked = rows, [], []

    async def fetch(self, sql, *a):
        t = re.search(r"FROM (\w+)", sql).group(1)
        self.asked.append((t, a))
        if t == "earnings_calendar" and "unified_positions" in sql:
            return [{"ticker": x} for x in self.rows.get("held", ())]
        return self.rows.get(t, [])

    async def fetchval(self, sql, *a):
        self.wrote.append((sql.split()[2], a))
        return self.rows.get("id", 7)

    async def execute(self, sql, *a):
        self.wrote.append((sql.split()[2] if sql.split()[0] == "INSERT" else sql.split()[1], a))


def pool_of(monkeypatch, db):
    class Pool:
        def acquire(self):
            return AsyncContextManager(db)

    async def get():
        return Pool()
    monkeypatch.setattr("database.postgres_client.get_postgres_client", get)
    return db


def test_the_evening_job_asks_once_a_quarter_and_names_nobody(monkeypatch):
    db = pool_of(monkeypatch, Db(earnings_calendar=[row("AAA", 9, JAN[0]), row("BBB", 8, JAN[1]), row("CCC", 7, JAN[1])],
                                 held=["ZZZ", "BBB"], report_moves=[{"ticker": "BBB"}]))
    asked = []

    async def get_past(t):
        asked.append(t)
        return None if t == "CCC" else [past("2026-%02d-15" % m, "0.05") for m in (1, 4, 7, 10)]
    got = asyncio.run(job.run(NOW, get_past))
    assert asked == ["AAA", "CCC", "ZZZ"] and got == {"asked": 3, "written": 2, "failed": 1, "without": 0}     # BBB is known
    assert [a[0] for t, a in db.wrote if t == "report_moves"] == ["AAA", "ZZZ"]
    line = next(a for t, a in db.wrote if t == "job_runs" and len(a) == 5)
    assert line[1] == "partial" and not re.search(r"AAA|BBB|CCC|ZZZ", str(line))


def test_the_evening_job_never_asks_for_more_than_it_may(monkeypatch):
    names = ["N%02d" % i for i in range(60)]
    pool_of(monkeypatch, Db(held=names))
    asked = []

    async def get_past(t):
        asked.append(t)
        return []
    asyncio.run(job.run(NOW, get_past))
    assert len(asked) == job.MAX_CALLS == 25


def test_the_evening_job_leaves_its_record_when_nobody_is_asked_and_when_its_first_read_fails(monkeypatch):
    """Found on a real database (12-25): a number inside CASE reaches Postgres as text unless it is cast, and
    the job stopped before it had written a word anywhere."""
    assert "$2::int" in job.FRESH_SQL and "$3::int" in job.FRESH_SQL
    db = pool_of(monkeypatch, Db())
    assert asyncio.run(job.run(NOW, None)) == {"asked": 0, "written": 0, "failed": 0, "without": 0}
    assert [a[1] for t, a in db.wrote if t == "job_runs" and len(a) == 5] == ["ok"]

    class Broken(Db):
        async def fetch(self, sql, *a):
            raise RuntimeError("made up ZZZ")
    db = pool_of(monkeypatch, Broken())
    assert asyncio.run(job.run(NOW, None))["error"] == "RuntimeError"
    (line,) = [a for t, a in db.wrote if t == "job_runs" and len(a) == 5]
    assert line[1] == "error" and "RuntimeError" in str(line) and "ZZZ" not in str(line)


# ── BOOK: the report on a line, and the plan ────────────────────────────────────────────────

def test_a_line_that_lives_through_a_report_says_what_is_priced(monkeypatch):
    rows = dict(ROWS, earnings_calendar=[dict(ticker="AAA", report_date=date(2027, 1, 12), expected_move_perc=0.0614, usual_pct=4.23)])
    wire(monkeypatch, conn=Conn(rows))
    ln = asyncio.run(book.build(NOW))["lines"][0]
    assert ln["report"] == {"priced_pct": 6.1, "usual_pct": 4.2, "date": "2027-01-12"}
    rows["earnings_calendar"][0].update(expected_move_perc=None, usual_pct=None)
    wire(monkeypatch, conn=Conn(rows))
    assert "report" not in asyncio.run(book.build(NOW))["lines"][0]
    rows["earnings_calendar"][0].update(report_date=date(2027, 1, 19), usual_pct=4.2)          # after it expires
    wire(monkeypatch, conn=Conn(rows))
    assert "report" not in asyncio.run(book.build(NOW))["lines"][0]


PLAN = {"levels": [{"price": 90, "done": False}, {"price": 120.004}], "buys": [{"date": "2027-02-09", "share": "1/5"}, {"date": "2026-12-28", "share": "1/4", "done": False}]}


def test_the_plan_is_kept_in_order_and_nothing_else_is_accepted():
    got = pp.check(PLAN)
    assert got["levels"] == [{"price": 120.0, "done": False}, {"price": 90.0, "done": False}]
    assert [b["date"] for b in got["buys"]] == ["2026-12-28", "2027-02-09"]
    assert pp.check({"levels": [], "buys": []}) == {"levels": [], "buys": []}
    for bad in ({"levels": [{"price": -1}]}, {"levels": [{"price": "x"}]}, {"levels": [{"price": True}]}, {"levels": [{"price": float("nan")}]},
                {"levels": [{"price": 5}, {"price": 5}]}, {"levels": [{"price": i + 1} for i in range(7)]}, {"notes": "x"}, [], None,
                {"levels": [{"price": 5, "why": "x"}]}, {"buys": [{"date": "soon", "share": "1/4"}]}, {"buys": [{"date": "2027-01-07", "share": ""}]},
                {"buys": [{"date": "2027-01-07", "share": "a long sentence"}]}, {"buys": [{"date": "2027-01-07", "share": "1/4", "done": "yes"}]}):
        with pytest.raises((ValueError, TypeError)):
            pp.check(bad)


def test_the_plan_on_the_card():
    kept = pp.check(PLAN)
    got = pp.served(kept, 150.0, date(2026, 12, 23))
    assert got["state"] == "ok" and got["now"] == 150.0 and [b["soon"] for b in got["buys"]] == [True, False]
    kept["buys"][0]["done"] = True
    assert pp.served(kept, 150.0, date(2026, 12, 23))["buys"][0]["soon"] is False
    assert len(pp.served(kept, 150.0, date(2027, 1, 7))["buys"]) == 2 and len(pp.served(kept, 150.0, date(2027, 1, 8))["buys"]) == 1
    assert pp.served(kept, None, date(2026, 12, 23))["state"] == "no_reading"
    assert pp.served({"levels": [], "buys": []}, 150.0, date(2026, 12, 23)) is None and pp.served(None, 1.0, date(2026, 12, 23)) is None


def test_the_plan_reaches_its_own_account_and_no_other(monkeypatch):
    last = CANONICAL_ACCOUNTS[2]
    rows = dict(ROWS, phone_plan=[dict(account=last, plan=json.dumps(pp.check(PLAN)), updated_at=NOW), dict(account="GONE", plan="{}", updated_at=NOW)])
    monkeypatch.setitem(ph._screens, "levels", {"rows": [{"symbol": "SPY", "state": "ok", "now": 150.5}]})
    wire(monkeypatch, conn=Conn(rows))
    a = asyncio.run(book.build(NOW))
    assert a["scopes"][last]["plan"]["now"] == 150.5 and [k for k, s in a["scopes"].items() if "plan" in s] == [last]
    json.dumps(a, allow_nan=False)
    rows["phone_plan"][0]["plan"] = "not json"                      # a row that cannot be read costs its own card
    wire(monkeypatch, conn=Conn(rows))
    a = asyncio.run(book.build(NOW))
    assert "plan" not in a["scopes"][last] and a["lines"][0]["pnl"] == -38.0


def test_without_levels_the_plan_uses_spys_last_close(monkeypatch):
    rows = dict(ROWS, phone_plan=[dict(account=CANONICAL_ACCOUNTS[2], plan=pp.check(PLAN), updated_at=NOW)],
                book_daily=ROWS["book_daily"] + [dict(ticker="SPY", session_date=date(2026, 12, 22), close=149.0, prev_close=148.0, beta=1.0, rate=0.044)])
    wire(monkeypatch, conn=Conn(rows))
    assert asyncio.run(book.build(NOW))["scopes"][CANONICAL_ACCOUNTS[2]]["plan"]["now"] == 149.0


def test_the_plans_route_is_signed_in_only_and_checks_what_it_takes(client, monkeypatch, caplog):
    db = pool_of(monkeypatch, Db())
    path = "/api/phone/plan/" + CANONICAL_ACCOUNTS[2]
    assert client.put(path, json=PLAN).status_code in (401, 403) and not db.wrote
    book._held.update(payload={"state": "ok"}, mono=1.0)
    r = client.put(path, json=PLAN, headers=KEY)
    assert r.status_code == 200 and r.json()["plan"] == pp.check(PLAN), r.text
    def plans():                                                     # the app's own jobs write through this pool too
        return [w for w in db.wrote if w[0] == "phone_plan"]
    (table, args), = plans()
    assert args[0] == CANONICAL_ACCOUNTS[2] and json.loads(args[1]) == pp.check(PLAN) and book._held["payload"] is None
    assert client.put("/api/phone/plan/NOBODY", json=PLAN, headers=KEY).status_code == 422
    assert client.put(path, json={"levels": [{"price": -5}]}, headers=KEY).status_code == 422 and len(plans()) == 1
    assert "120" not in caplog.text and "1/4" not in caplog.text


def test_no_figure_of_a_plan_stands_in_the_code():
    src = (BACK / "models" / "phone_plan.py").read_text(encoding="utf-8")
    assert not re.search(r"\b[5-9]\d\d(\.\d+)?\b", src) and "202" not in re.sub(r"R-IV\.\d+", "", src)


# ── LEVELS: five days of value ──────────────────────────────────────────────────────────────

def snap(day, val, vah, h=16):
    return {"ticker": "SPY", "alert_type": "eod_snapshot", "timestamp": datetime.combine(day, time(h, 0), tzinfo=ET), "val": val, "vah": vah, "poc": (val + vah) / 2}


def test_five_sessions_with_their_gaps_in_place():
    ev = [snap(date(2026, 12, d), 100 + d, 110 + d) for d in (16, 18, 21, 22)]                 # the 17th never came
    got = pl.value_days(ev, date(2026, 12, 22))
    assert [(r["date"][-2:], r["val"]) for r in got] == [("16", 116.0), ("17", None), ("18", 118.0), ("21", 121.0), ("22", 122.0)]
    assert pl.value_days(ev[:1], date(2026, 12, 22)) == [] and pl.value_days([], date(2026, 12, 22)) == []


def test_the_days_are_counted_over_christmas():
    got = pl.value_days([snap(date(2026, 12, 21), 1, 2), snap(date(2026, 12, 28), 1, 2)], date(2026, 12, 28))
    assert [r["date"][5:] for r in got] == ["12-21", "12-22", "12-23", "12-24", "12-28"]


def test_levels_carry_the_days_and_no_volume():
    """Yahoo's 5-minute bars hold up to twice the shares of a day (measured 2026-12-25): VOLUME waits for a sound count."""
    src = {"levels_in": {"bars": {"SPY": [{"date": date(2026, 12, 22), "h": 105.0, "l": 95.0, "c": 100.0}]},
                         "pythia": {"SPY": [snap(date(2026, 12, 21), 97, 101), snap(date(2026, 12, 22), 98, 102)]}},
           "index_strip": {"market_session": "regular", "indices": [{"symbol": "SPY", "extra": 101.0}]}}
    spy = next(r for r in ps.levels_rows(src, NOW) if r["symbol"] == "SPY")
    assert "volume_x" not in spy and len(spy["value_days"]) == 5 and spy["value_days"][-1]["vah"] == 102.0


def test_the_new_source_is_in_the_build_and_next_carries_the_reports():
    src = ph._sources()
    assert "reports" in src and "volume" not in src and ph.TTL["reports"] == 300
    out = ps.next_screen({"reports": {"state": "ok", "rows": [{"symbol": "AAA"}]}}, {"events": []}, NOW)
    assert out["reports"]["rows"] == [{"symbol": "AAA"}]
    assert "reports" not in ps.next_screen({"reports": {"state": "ok", "rows": []}}, {"events": []}, NOW)
    assert "reports" not in ps.next_screen({}, {"events": []}, NOW)


# ── the four rare alarms ────────────────────────────────────────────────────────────────────

def test_the_limit_is_the_furthest_a_day_goes_and_not_its_close():
    bars = [(date(2026, 1, 1) + timedelta(days=i), 101.0 if i != 5 else 108.0, 99.0, 100.0) for i in range(8)]
    assert ra.furthest(bars, "%") == [1.0, 1.0, 1.0, 1.0, 8.0, 1.0, 1.0]
    assert ra.furthest([(None, 4.2, 4.0, 4.1), (None, 4.25, 4.05, 4.1)], "bp") == [pytest.approx(15.0)]


def test_one_day_in_a_hundred_with_a_floor_and_a_ceiling():
    sizes = [1.0] * 248 + [5.0, 6.0, 7.0, 8.0]                       # of 252 days three go past it
    assert ra.limit(sizes, 1.0, 9.0) == 5.49 and sum(x > 5.49 for x in sizes) == 3 and ra.limit([0.1] * 252, 1.2, 9.0) == 1.2
    assert ra.limit([1.0] * 199, 1.0, 9.0) is None and ra.limit([9.0] * 100 + [1.0] * 252, 0.5, 9.0) == 1.0     # only the last 252


def test_a_year_with_a_shock_does_not_make_the_alarm_deaf():
    """Oil in 2026: three days of 19 to 31% put one day in a hundred at 17%. A day of 8% must still ring."""
    sizes = [2.0] * 240 + [6.0] * 9 + [19.0, 19.4, 31.4]
    assert ra.percentile(sizes) > 10 and ra.limit(sizes, *ra.SERIES["OIL"][1:]) == 7.0
    assert all(0 < lo < hi for _u, lo, hi in ra.SERIES.values())


def tiles(**kw):
    t = [dict(key="spx", state="ok", pct=-0.23, as_of=NOW.isoformat())]
    for k, v in kw.items():
        t.append(dict(dict(key=k, state="ok", as_of=(NOW - timedelta(minutes=12)).isoformat()), **v))
    return {"tiles": t}


class Moves:
    def __init__(self, sent=(), taken=False):
        self.sent, self.taken, self.wrote, self.noted, self.opened = list(sent), taken, [], [], 0

    @asynccontextmanager
    async def __call__(self):
        self.opened += 1
        yield self

    async def fetch(self, sql, *a):
        return self.sent

    async def fetchval(self, sql, *a):
        self.wrote.append(a)
        return None if self.taken else 1

    async def execute(self, sql, *a):
        self.noted.append(a)


def look(home, db, now=NOW, yen=None):
    out = []

    async def push(name, move, side):
        out.append((name, move, side))
        return {"sent": True}
    asyncio.run(ra.check(home, yen, now, db, push))
    return out


def later(home, minutes):
    out = json.loads(json.dumps(home))
    for t in out["tiles"]:
        t["as_of"] = (datetime.fromisoformat(t["as_of"]) + timedelta(minutes=minutes)).isoformat()
    return out


def test_two_readings_then_one_push_and_the_row_first():
    ra._year["limits"] = {"10-YEAR": 14.0}
    db, home = Moves(), tiles(tnx=dict(change_bp=16.2))
    assert look(home, db) == [] and look(home, db) == [] and db.opened == 0                  # the same reading twice is one
    assert look(later(home, 15), db, NOW + timedelta(minutes=15)) == [("10-YEAR", "+16 bp", "S&P \u22120.2%")]
    assert db.wrote[0][:5] == ("10-YEAR", date(2026, 12, 23), 16.2, "bp", 14.0) and db.noted == [(1, True, None)]


def test_a_single_bad_print_never_reaches_the_phone():
    ra._year["limits"] = {"OIL": 6.0}
    db, home = Moves(), tiles(oil=dict(pct=-9.0))
    look(home, db)
    ok = tiles(oil=dict(pct=-1.0))
    look(later(ok, 6), db, NOW + timedelta(minutes=6))
    assert look(later(home, 12), db, NOW + timedelta(minutes=12)) == []                      # it has to begin again
    other = tiles(oil=dict(pct=9.0))
    assert look(later(other, 18), db, NOW + timedelta(minutes=18)) == [] and db.opened == 0  # the other side is not a second


@pytest.mark.parametrize("tile", [dict(pct=-9.0, state="stale"), dict(pct=-9.0, state="closed"), dict(pct=None),
                                  dict(pct=-9.0, as_of=(NOW - timedelta(minutes=31)).isoformat())])
def test_late_closed_and_missing_say_nothing(tile):
    ra._year["limits"] = {"OIL": 6.0}
    assert ra.readings(tiles(oil=tile), None, NOW) == {}


def test_the_night_yield_is_marked_as_an_estimate():
    ra._year["limits"] = {"10-YEAR": 14.0}
    db, home = Moves(), tiles(tnx=dict(change_bp=-17.0, approx=True), spx=dict(pct=None, state="closed"))
    home["tiles"] = [t for t in home["tiles"] if not (t["key"] == "spx" and t["state"] == "ok")]
    look(home, db)
    assert look(later(home, 10), db, NOW + timedelta(minutes=10)) == [("10-YEAR", "\u2248\u221217 bp", "S&P closed")]


def test_the_yen_is_measured_from_londons_last_day():
    ra._year.update(limits={"DOLLAR-YEN": 1.8}, yen=[(date(2026, 12, 21), 150.0), (date(2026, 12, 22), 160.0), (date(2026, 12, 23), 158.0)])
    y = lambda m, v: {"last": v, "bar_ts": NOW + timedelta(minutes=m)}                       # noqa: E731
    db = Moves()
    assert ra.yen_move(y(0, 156.8), ra._year["yen"]) == -2.0
    look(None, db, NOW, y(-5, 156.0))
    assert look(None, db, NOW + timedelta(minutes=10), y(5, 156.0)) == [("DOLLAR-YEN", "\u22122.5%", "S&P closed")]


@pytest.mark.parametrize("name,at,day", [
    ("OIL", datetime(2026, 12, 23, 15, 59, tzinfo=ET), date(2026, 12, 23)), ("OIL", datetime(2026, 12, 23, 16, 5, tzinfo=ET), date(2026, 12, 24)),
    ("10-YEAR", datetime(2026, 12, 24, 13, 5, tzinfo=ET), date(2026, 12, 25)),                # a half day closes at one
    ("OIL", datetime(2026, 12, 27, 19, 0, tzinfo=ET), date(2026, 12, 25)),                    # over Christmas nothing began anew
    ("OIL", datetime(2026, 12, 18, 18, 0, tzinfo=ET), date(2026, 12, 21)), ("OIL", datetime(2026, 12, 20, 19, 0, tzinfo=ET), date(2026, 12, 21)),
    ("DOLLAR-YEN", datetime(2026, 12, 22, 18, 55, tzinfo=ET), date(2026, 12, 22)), ("DOLLAR-YEN", datetime(2026, 12, 22, 19, 0, tzinfo=ET), date(2026, 12, 23)),
    ("DOLLAR-YEN", datetime(2026, 12, 20, 17, 30, tzinfo=ET), date(2026, 12, 21))])
def test_a_day_turns_where_its_moves_start_from_zero(name, at, day):
    assert ra.day_of(name, at) == day


def test_the_same_days_move_is_not_sent_again_in_the_evening():
    """Past the close the reading is still the old day's until a new one comes: larger or not, it was sent."""
    ra._year["limits"] = {"OIL": 6.0}
    db = Moves(sent=[dict(name="OIL", day=date(2026, 12, 23), move=6.5)])
    home = tiles(oil=dict(pct=9.0, as_of="2026-12-23T20:50:00+00:00"))
    look(home, db, datetime(2026, 12, 23, 21, 2, tzinfo=UTC))
    assert look(later(home, 5), db, datetime(2026, 12, 23, 21, 7, tzinfo=UTC)) == [] and db.opened == 1 and not db.wrote


def test_the_yens_night_is_measured_from_the_day_that_ended():
    """The daily bars were read at 06:45 ET. At 19:30 ET London has begun a new day, and the close of the last
    one is the last price the phone saw on it -- not the morning's price, and not the close before."""
    def at(h, m, day=22):
        return datetime(2026, 12, day, h, m, tzinfo=ET)
    bars = [(date(2026, 12, 18), 156.0), (date(2026, 12, 21), 150.0)]
    y = lambda v, t: {"last": v, "bar_ts": t}                                                # noqa: E731
    ra._year.update(limits={"DOLLAR-YEN": 1.8}, yen=bars)
    assert ra.yen_move(y(153.0, at(18, 0)), bars, ra._run["yen"]) == 2.0                      # still London's Tuesday: from Monday
    assert ra.yen_move(y(153.0, at(19, 30)), bars, ra._run["yen"]) is None                    # Tuesday's close is not known: no figure
    for v, t in ((151.0, at(6, 45)), (160.0, at(18, 50)), (155.0, at(12, 0))):
        ra.note_yen(y(v, t))
    assert ra.yen_move(y(156.8, at(19, 30)), bars, ra._run["yen"]) == -2.0
    ra._run["yen"].clear()
    ra.note_yen(y(151.0, at(6, 45)))                                                         # a price of the morning is no close
    assert ra.yen_move(y(156.8, at(19, 30)), bars, ra._run["yen"]) is None
    assert ra.yen_base(date(2026, 12, 20), bars, {}) == ra.yen_base(date(2026, 12, 21), bars, {}) == 156.0   # Sunday and Monday: from Friday
    assert ra.yen_base(date(2026, 12, 28), [(date(2026, 12, 24), 157.0)], {}) == 157.0        # Christmas may have no bar


def test_once_a_day_and_quiet_for_a_week_unless_it_is_larger():
    d = date(2026, 12, 23)
    sent = [dict(name="OIL", day=date(2026, 12, 17), move=-7.0)]
    assert ra.silent("OIL", 6.5, d, sent) and not ra.silent("OIL", 7.5, d, sent) and not ra.silent("CREDIT", 1.0, d, sent)
    assert not ra.silent("OIL", 6.5, d, [dict(name="OIL", day=date(2026, 12, 15), move=-7.0)])
    assert ra.silent("OIL", 20.0, d, [dict(name="OIL", day=d, move=7.0)])


def test_a_restart_cannot_send_it_twice():
    ra._year["limits"] = {"OIL": 6.0}
    db, home = Moves(taken=True), tiles(oil=dict(pct=8.0))
    look(home, db)
    assert look(later(home, 6), db, NOW + timedelta(minutes=6)) == [] and len(db.wrote) == 1 and not db.noted


def test_the_push_can_be_sent_as_it_is_written(monkeypatch):
    """The title is a header, plain letters only; the text passes the relay's money guard."""
    from integrations import ntfy_push
    got = {}

    async def send(ticker, kind, action, *, title=None, priority="default"):
        got.update(text=ntfy_push.build_message(ticker, kind, action), title=title)
        return {"sent": True}
    monkeypatch.setattr(ntfy_push, "send", send)
    asyncio.run(ra._push("10-YEAR", "\u2248+16 bp", "S&P \u22120.2%"))
    assert got["title"].encode("ascii") == b"Pandora: 10-YEAR" and got["text"].startswith("10-YEAR \u2014 \u2248+16 bp\nS&P \u22120.2%")


def year_frame(n=270):
    idx = pd.bdate_range(end="2026-12-23", periods=n)
    cols = {}
    for s, mid, wide in ((ra.TNX, 4.2, 0.05), (ra.YEN, 150.0, 1.0), (ra.OIL, 70.0, 1.5), (ra.HYG, 80.0, 0.3), (ra.IEI, 118.0, 0.2)):
        close = [mid + (0.002 * mid if i % 2 else 0) for i in range(n)]
        cols.update({(s, "Close"): close, (s, "High"): [c + wide for c in close], (s, "Low"): [c - wide for c in close], (s, "Dividends"): [0.0] * n})
    out = pd.DataFrame(cols, index=idx)
    out.columns = pd.MultiIndex.from_tuples(out.columns)
    return out


def test_one_request_a_day_makes_the_four_limits():
    class Y:
        n = 0

        class shared:
            _ERRORS: dict = {}

        def download(self, syms, **kw):
            Y.n += 1
            assert set(syms) == set(ra.SYMBOLS) and kw["interval"] == "1d" and kw["start"] == "2025-12-03"
            return year_frame()
    assert ra.year_due(NOW) and ra.fetch_year(NOW, Y())
    assert set(ra._year["limits"]) == set(ra.SERIES) and all(ra.SERIES[k][1] <= v <= ra.SERIES[k][2] for k, v in ra._year["limits"].items())
    assert not ra.year_due(NOW + timedelta(hours=5)) and ra.year_due(NOW + timedelta(days=1)) and Y.n == 1
    assert ra._year["yen"][-1][0] == date(2026, 12, 22)                                       # the running day is no close


@pytest.mark.parametrize("at,open_", [
    (datetime(2026, 12, 23, 3, 0, tzinfo=ET), True), (datetime(2026, 12, 24, 11, 0, tzinfo=ET), True), (datetime(2026, 12, 25, 3, 0, tzinfo=ET), True),
    (datetime(2026, 12, 18, 16, 59, tzinfo=ET), True), (datetime(2026, 12, 18, 17, 0, tzinfo=ET), False),        # Friday
    (datetime(2026, 12, 19, 12, 0, tzinfo=ET), False), (datetime(2026, 12, 20, 16, 59, tzinfo=ET), False), (datetime(2026, 12, 20, 17, 0, tzinfo=ET), True)])
def test_the_yen_is_read_while_currencies_trade(at, open_):
    assert ra.yen_due(at) is open_


def yen_frame(last, end, n=5):
    idx = pd.DatetimeIndex([end - timedelta(minutes=5 * i) for i in range(n)][::-1])
    out = pd.DataFrame({(ra.YEN, "Close"): [150.0] * (n - 1) + [last], (ra.YEN, "Volume"): [0.0] * n}, index=idx)
    out.columns = pd.MultiIndex.from_tuples(out.columns)
    return out


def test_the_yen_is_one_small_read_every_ten_minutes():
    class Y:
        shared = type("S", (), {"_ERRORS": {}})

        def __init__(self, *frames):
            self.frames, self.asked = list(frames), []

        def download(self, syms, **kw):
            self.asked.append((tuple(syms), kw["period"], kw["interval"]))
            return self.frames.pop(0)
    y = Y(yen_frame(157.25, NOW), yen_frame(140.0, NOW - timedelta(hours=1)), None, pd.DataFrame())
    assert ra.yen_due(NOW) and ra.fetch_yen(NOW, y) and ra._yen["now"] == {"last": 157.25, "bar_ts": NOW}
    assert not ra.yen_due(NOW + timedelta(minutes=9)) and ra.yen_due(NOW + timedelta(minutes=10))
    assert not ra.fetch_yen(NOW, y) and ra._yen["now"]["last"] == 157.25                      # an older bar than the one held
    assert not ra.fetch_yen(NOW, y) and not ra.fetch_yen(NOW, y) and ra._yen["now"]["last"] == 157.25
    assert set(y.asked) == {((ra.YEN, ra.DOLLAR), "5d", "5m")}                                  # one request, two currencies (R-IV.1680)
    limited = Y(None)
    limited.shared._ERRORS = {ra.YEN: "YFRateLimitError('Too Many Requests')"}
    assert not ra.fetch_yen(NOW, limited) and ext_hours.backoff_active(NOW + timedelta(minutes=2))
    assert not ra.yen_due(NOW + timedelta(minutes=11)) and not ra.year_due(NOW + timedelta(minutes=11))     # the hub's own back-off


def test_the_tick_runs_whole_and_never_raises(monkeypatch):
    db = Moves()

    class Pool:
        def acquire(self):
            return db()

    async def get():
        return Pool()
    monkeypatch.setattr("database.postgres_client.get_postgres_client", get)
    monkeypatch.setattr(ra, "fetch_year", lambda now: ra._year.update(day=now.date(), tried_at=now, limits={"OIL": 6.0}))
    monkeypatch.setattr(ra, "fetch_yen", lambda now: ra._yen.update(tried_at=now, now={"last": 157.0, "bar_ts": now}))
    sent = []

    async def push(*a):
        sent.append(a)
        return {"sent": True}
    monkeypatch.setattr(ra.check, "__defaults__", (push,))
    home = tiles(oil=dict(pct=8.0))
    asyncio.run(ra.tick(home, NOW))
    asyncio.run(ra.tick(later(home, 6), NOW + timedelta(seconds=30)))                       # not a minute yet
    assert not sent
    asyncio.run(ra.tick(later(home, 6), NOW + timedelta(minutes=6)))
    assert sent == [("OIL", "+8.0%", "S&P \u22120.2%")] and not ra._run["busy"]
    assert ra._run["yen"][date(2026, 12, 23)][0] == 157.0                                     # kept for the evening

    async def broken():
        raise RuntimeError("made up")
    monkeypatch.setattr("database.postgres_client.get_postgres_client", broken)
    ra._run["first"].clear()
    asyncio.run(ra.tick(later(home, 12), NOW + timedelta(minutes=12)))
    asyncio.run(ra.tick(later(home, 18), NOW + timedelta(minutes=18)))
    assert not ra._run["busy"]


# ── the start ───────────────────────────────────────────────────────────────────────────────

def test_every_new_table_is_made_at_start_up():
    main = (BACK / "main.py").read_text(encoding="utf-8")
    for name in ("jobs.report_moves_job import DDL", "models.phone_plan import DDL", "stable_engine.rare_moves import DDL"):
        assert name in main
    assert "_RM_DDL, _PP_DDL, _RA_DDL" in main and main.count("await run_report_moves()") == 2
