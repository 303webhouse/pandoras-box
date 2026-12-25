"""R-IV.1662: BOOK's reads, its signed-in route, the nightly betas and the kept prices. ALL FIGURES MADE UP."""
import asyncio
import json
import logging
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from jobs import book_daily_job as job
from models.accounts import CANONICAL_ACCOUNTS
from services.read_only import phone_book as b
from tests.conftest import AsyncContextManager

BACK = Path(__file__).resolve().parent.parent
ET = ZoneInfo("America/New_York")
RH, SECOND, THIRD = CANONICAL_ACCOUNTS
NOW = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)                 # Wed 1:00 PM ET
JAN15 = date(2027, 1, 15)
KEY = {"X-API-Key": "test-api-key-12345"}


@pytest.fixture(autouse=True)
def _clean():
    b.reset_for_tests()
    yield
    b.reset_for_tests()


def position(ticker, **kw):
    d = dict(open_remainder=2.0, cost_at_remainder=182.0, market_value=144.0, unrealized_pnl=-38.0, unrealized_pnl_pct=-20.9)
    d.update(kw.pop("derived", {}))
    r = dict(position_id="P-" + ticker, ticker=ticker, asset_type="OPTION", structure="put_debit_spread", direction="LONG",
             account=RH, status="OPEN", quantity=2, long_strike=50.0, short_strike=45.0, expiry="2027-01-15",
             current_price=0.72, price_updated_at=(NOW - timedelta(minutes=6)).isoformat(), entry_date="2026-12-09", derived=d)
    r.update(kw)
    return r


ROWS = {
    "position_legs": [dict(position_id="P-AAA", leg_seq=1, option_type="PUT", side="LONG", strike=50, expiry=JAN15, qty=2),
                      dict(position_id="P-AAA", leg_seq=2, option_type="PUT", side="SHORT", strike=45, expiry=JAN15, qty=2)],
    "iv_snapshots": [dict(ticker="AAA", session_date=date(2026, 12, 22), iv_30d=0.4,
                          term_structure=json.dumps({"data": [{"expiry": "2027-01-15", "volatility": "0.45", "dte": 24}]}))],
    "book_daily": [dict(ticker="AAA", session_date=date(2026, 12, 22), close=49.0, prev_close=50.0, beta=1.6, rate=0.044)],
    "earnings_calendar": [dict(ticker="AAA", report_date=date(2027, 1, 12))],
    "balance_snapshots": [dict(account_name=a, snapshot_date=date(2026, 12, 22), balance=1000.0, partial=False) for a in CANONICAL_ACCOUNTS],
    "cash_flows": [dict(account_name=THIRD, flow_type="ACH", amount=50.0, activity_date=date(2026, 12, 23)),
                   dict(account_name=THIRD, flow_type="DIVIDEND", amount=4.0, activity_date=date(2026, 12, 23))],
}


class Conn:
    def __init__(self, rows=ROWS, broken=()):
        self.rows, self.broken, self.seen = rows, broken, []

    async def fetch(self, sql, *args):
        table = re.search(r"FROM (\w+)", sql).group(1)
        self.seen.append(table)
        if table in self.broken:
            raise RuntimeError("made up")
        return self.rows.get(table, [])


def wire(monkeypatch, conn=None, positions=None, balances=None, themes=None):
    conn = conn or Conn()

    class Pool:
        def acquire(self):
            return AsyncContextManager(conn)

    async def pool():
        return Pool()

    async def rows(status="OPEN", **_):
        return positions if positions is not None else [position("AAA")]

    async def bal(account=None):
        return balances if balances is not None else [
            {"account_name": a, "balance": v, "balance_partial": False, "balance_cash": 200.0}
            for a, v in ((RH, 1010.0), (SECOND, 990.0), (THIRD, 1060.0))]

    async def theme(_):
        return themes or {"AAA": {"theme": "AI"}}
    monkeypatch.setattr("database.postgres_client.get_postgres_client", pool)
    monkeypatch.setattr("services.read_only.positions.list_positions", rows)
    monkeypatch.setattr("services.read_only.balances.get_account_balances", bal)
    monkeypatch.setattr("api.stable.enrich_tickers_with_theme", theme)
    monkeypatch.setattr(b, "reports", lambda: [{"label": "JOBS", "date": date(2027, 1, 8)}])
    return conn


# ── the build ───────────────────────────────────────────────────────────────────────────────

def test_one_answer_from_the_tables(monkeypatch):
    conn = wire(monkeypatch)
    a = asyncio.run(b.build(NOW))
    json.dumps(a, allow_nan=False)
    s, ln = a["scopes"]["ALL"], a["lines"][0]
    assert conn.seen == ["position_legs", "iv_snapshots", "book_daily", "earnings_calendar", "balance_snapshots", "cash_flows", "phone_plan"]
    assert (ln["ticker"], ln["what"], ln["held"], ln["pnl"], ln["beta"], ln["days"]) == ("AAA", "50/45 P", 2.0, -38.0, 1.6, 23)
    assert ln["one"]["now"] == 49.0 and ln["one"]["day_pct"] == -2.0 and [e["label"] for e in ln["events"]] == ["JOBS", "EARN"]
    assert ln["one"]["range"][1] == pytest.approx(49 + 49 * 0.45 * (23 / 365) ** 0.5, abs=0.01)       # that expiry's own volatility
    assert s["room"] == {"state": "ok", "usd": 124, "used_pct": 59, "ceiling": 306, "at_risk": 182}
    # a deposit is not performance and a dividend is; ALL is the sum of the three
    assert s["today"]["usd"] == round(10 - 10 + (60 - 50), 2) and s["today"]["label"] == "Wed 12/23"
    assert a["scopes"][THIRD]["today"]["usd"] == 10.0 and s["moves"]["lines"] == 1 and s["top"]["theme"] == "AI"


def test_the_day_is_the_figure_the_desktop_shows(monkeypatch):
    """/api/portfolio/pnl and BOOK read the same accounts, snapshots and flows: one number."""
    import api.portfolio as pf
    conn = wire(monkeypatch)
    mine = asyncio.run(b.build(NOW))["scopes"]["ALL"]["today"]

    class Pool:
        async def fetch(self, sql, *args):
            if "cash_flows" in sql:
                return [r for r in ROWS["cash_flows"] if r["activity_date"] > args[0]]
            return [r for r in ROWS["balance_snapshots"] if r["account_name"] in args[1]]

    async def pool():
        return Pool()
    monkeypatch.setattr(pf, "get_postgres_client", pool)
    real = pf.book_session
    monkeypatch.setattr(pf, "book_session", lambda now=None: real(NOW))
    theirs = asyncio.run(pf.get_portfolio_pnl())["daily"]
    assert (mine["usd"], mine["pct"], mine["label"]) == (theirs["dollar"], theirs["pct"], theirs["session_label"])
    assert conn.seen


@pytest.mark.parametrize("table", ["position_legs", "iv_snapshots", "book_daily", "earnings_calendar", "balance_snapshots", "cash_flows", "phone_plan"])
def test_a_missing_table_costs_its_own_tile_only(monkeypatch, table):
    wire(monkeypatch, conn=Conn(broken=(table,)))
    a = asyncio.run(b.build(NOW))
    assert a["lines"][0]["pnl"] == -38.0 and a["scopes"]["ALL"]["open"]["usd"] == -38.0
    if table == "book_daily":
        assert a["scopes"]["ALL"]["moves"]["state"] == "no_reading" and a["lines"][0]["one"]["now"] is None


def test_no_positions_read_is_an_error_and_not_an_empty_book(monkeypatch):
    wire(monkeypatch)

    async def nothing(*_, **__):
        return None
    monkeypatch.setattr("services.read_only.positions.list_positions", nothing)
    with pytest.raises(RuntimeError):
        asyncio.run(b.build(NOW))


def test_it_asks_no_vendor_and_writes_nothing():
    src = (BACK / "services/read_only/phone_book.py").read_text(encoding="utf-8")
    code = re.sub(r'""".*?"""', "", src, flags=re.S)
    for word in ("yfinance", "uw_api", "polygon", "requests.", "httpx", "INSERT", "UPDATE", "DELETE", ".execute("):
        assert word not in code, word
    for line in code.splitlines():                       # what is logged is the kind of error, never a name or a figure
        if "logger." in line:
            assert "ticker" not in line and "payload" not in line and "%r" not in line, line


def test_every_column_it_asks_for_exists():
    ddl = (BACK / "database/postgres_client.py").read_text(encoding="utf-8")
    from jobs.iv_snapshot import DDL as IV
    from jobs.report_moves_job import DDL as MOVES
    tables = {"iv_snapshots": IV, "book_daily": job.DDL, "report_moves": MOVES}
    for t in ("position_legs", "earnings_calendar", "cash_flows"):
        tables[t] = re.search(r"CREATE TABLE IF NOT EXISTS %s \((.*?)\n\s*\)\s*\"\"\"" % t, ddl, re.S).group(1)
    added = re.findall(r"ALTER TABLE earnings_calendar ADD COLUMN IF NOT EXISTS (\w+)", (BACK / "main.py").read_text(encoding="utf-8"))
    tables["earnings_calendar"] += " ".join(added)
    for name in ("LEGS_SQL", "VOL_SQL", "DAILY_SQL", "EARN_SQL", "FLOW_SQL"):
        sql = getattr(b, name)
        by = dict((alias or "", t) for t, alias in re.findall(r"(?:FROM|JOIN) (\w+)(?: ([a-z])\b)?", sql))      # R-IV.1674: two tables, e and m
        cols = re.sub(r"DISTINCT ON \([\w.]+\)|MIN\((\w+)\) AS \w+", r"\1", re.search(r"SELECT (.*?)\s+FROM", sql, re.S).group(1))
        for alias, c in re.findall(r"(?:([a-z])\.)?(\w+)", cols):
            assert re.search(r"\b%s\b" % c, tables[by[alias]]), (name, by[alias], c)


# ── prices the hub already has ──────────────────────────────────────────────────────────────

def bars(day, *closes, prev=None):
    out = []
    one = lambda at, c: {"start": at, "open": c, "high": c + 1, "low": c - 1, "close": c}       # noqa: E731
    if prev is not None:
        out.append(one(datetime(2026, 12, 22, 15, 45, tzinfo=ET), prev))
    return out + [one(datetime.combine(day, time(9, 30), tzinfo=ET) + timedelta(minutes=15 * i), c)
                  for i, c in enumerate(closes)]


def test_the_fifteen_minute_price_until_the_day_has_a_stored_close():
    day = date(2026, 12, 23)
    assert b.note_bars({"aaa": bars(day, 50.0, 51.0, prev=49.4), "BBB": []}, NOW) == 1
    held = b._prices["AAA"]
    yesterday = {"session_date": date(2026, 12, 22), "close": 49.5, "prev_close": 48.0}
    q = b.quote_for(held, yesterday, NOW)
    assert q["price"] == 51.0 and q["day_pct"] == round((51 / 49.5 - 1) * 100, 2)               # from the official close
    assert b.quote_for(held, dict(yesterday, session_date=date(2026, 12, 18)), NOW)["day_pct"] == round((51 / 49.4 - 1) * 100, 2)
    assert b.quote_for(held, {"session_date": day, "close": 52.0, "prev_close": 49.5}, NOW)["price"] == 52.0
    assert b.quote_for(None, yesterday, NOW)["at"] == "2026-12-22T21:00:00+00:00" and b.quote_for(None, None, NOW) is None
    assert q["closes"] == {date(2026, 12, 21): 48.0, date(2026, 12, 22): 49.5}                   # the stored close wins


def test_a_price_says_whether_it_is_now_a_close_or_late():
    et = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=ET)                                 # noqa: E731
    held = {"price": 51.0, "day": date(2026, 12, 23), "at": et(23, 11, 0), "prev": 49.4, "prev_day": date(2026, 12, 22)}
    assert [b.quote_for(held, None, et(23, h, m))["kind"] for h, m in ((11, 0), (11, 35), (11, 36))] == ["now", "now", "late"]
    q = b.quote_for(dict(held, at=et(23, 16, 0)), None, et(23, 20, 0))
    assert q["kind"] == "close" and q["closes"][date(2026, 12, 23)] == 51.0
    half = {"price": 51.0, "day": date(2026, 12, 24), "at": et(24, 13, 0), "prev": 49.4, "prev_day": date(2026, 12, 23)}
    assert b.quote_for(half, None, et(24, 18, 0))["kind"] == "close"                             # a 1:00 PM close
    # the morning after: last night's close, and the day it was made, not a change of today
    q = b.quote_for(None, {"session_date": date(2026, 12, 24), "close": 50.0, "prev_close": 40.0}, et(28, 9, 31))
    assert (q["kind"], q["day"], q["day_pct"]) == ("close", date(2026, 12, 24), 25.0)


# ── the held copy ───────────────────────────────────────────────────────────────────────────

def test_one_build_at_a_time_and_the_last_answer_at_once(monkeypatch):
    n, clock = [0], [1000.0]

    async def build(now=None):
        n[0] += 1
        me = n[0]
        await asyncio.sleep(0.01)
        return {"n": me}
    monkeypatch.setattr(b, "build", build)
    monkeypatch.setattr(b, "_mono", lambda: clock[0])

    async def go():
        got = await asyncio.gather(*(b.current() for _ in range(5)))
        assert [g["n"] for g in got] == [1] * 5 and n[0] == 1
        clock[0] += 10
        assert (await b.current())["n"] == 1 and n[0] == 1                 # young: as it is
        clock[0] += 20
        old = await b.current()
        assert old["n"] == 1 and old["age_s"] == 30.0                       # older: at once, and a new one behind it
        await asyncio.sleep(0.05)
        assert n[0] == 2 and (await b.current())["n"] == 2
        assert (await b.current(fresh=True))["n"] == 3                      # after a close was recorded: waits
        clock[0] += 5000
        assert (await b.current())["n"] == 4                                # too old to show: waits
    asyncio.run(go())


def test_a_failed_build_is_an_error_and_the_next_request_tries_again(monkeypatch):
    n = [0]

    async def build(now=None):
        n[0] += 1
        if n[0] == 1:
            raise RuntimeError("made up")
        return {"n": n[0]}
    monkeypatch.setattr(b, "build", build)

    async def go():
        with pytest.raises(RuntimeError):
            await b.current()
        assert (await b.current())["n"] == 2
    asyncio.run(go())


# ── the route ───────────────────────────────────────────────────────────────────────────────

def test_the_route_is_for_a_signed_in_reader_only(client, monkeypatch):
    async def current(fresh=False):
        return {"state": "ok", "fresh": fresh}
    monkeypatch.setattr(b, "current", current)
    assert client.get("/api/phone/book").status_code == 401
    r = client.get("/api/phone/book?fresh=1", headers=KEY)
    assert r.status_code == 200 and r.json() == {"state": "ok", "fresh": True} and r.headers["cache-control"] == "no-store"
    assert client.get("/api/phone/home").status_code == 200                 # its neighbour stays open


def test_a_failure_is_a_503_and_names_nothing(client, monkeypatch, caplog):
    async def current(fresh=False):
        raise RuntimeError("KRE 50/45 P x2")
    monkeypatch.setattr(b, "current", current)
    with caplog.at_level(logging.DEBUG):
        r = client.get("/api/phone/book", headers=KEY)
    assert r.status_code == 503 and "KRE" not in r.text and "KRE" not in caplog.text


# ── the nightly closes and betas ────────────────────────────────────────────────────────────

def series(n, step, start=100.0, end=date(2026, 12, 23)):
    days, d = [], end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    out, v = [], start
    for i, d in enumerate(reversed(days)):
        v *= 1 + step(i)
        out.append((d, v))
    return out


WAVE = lambda i: 0.01 * ((i * 7) % 5 - 2)                                                       # noqa: E731


def test_the_beta_is_raw_and_matched_by_date():
    spy = series(90, WAVE)
    assert job.raw_beta(series(90, lambda i: 2 * WAVE(i)), spy) == (pytest.approx(2.0), 60)
    assert job.raw_beta(series(90, lambda i: -3 * WAVE(i)), spy)[0] == pytest.approx(-3.0)
    # a day the name did not trade costs that day and the next, and shifts nothing
    name = [r for i, r in enumerate(series(90, lambda i: 2 * WAVE(i))) if i != 80]
    beta, n = job.raw_beta(name, spy)
    assert beta == pytest.approx(2.0) and n == 60
    assert job.raw_beta(series(40, WAVE), spy) == (None, 39)
    assert job.raw_beta(series(90, lambda i: 0.0), spy)[0] == pytest.approx(0.0)


def test_a_short_day_writes_nothing_and_each_row_has_its_own_date():
    spy, name = series(90, WAVE), series(90, WAVE)
    day = date(2026, 12, 23)
    assert job.rows_from({"SPY": spy[:-1], "AAA": name}, day) == []
    rows = {r["ticker"]: r for r in job.rows_from({"SPY": spy, "AAA": name[:-1]}, day)}
    assert rows["AAA"]["session_date"] == date(2026, 12, 22) and rows["SPY"]["beta"] == 1.0
    assert rows["SPY"]["close"] == spy[-1][1] and rows["SPY"]["prev_close"] == spy[-2][1]


@pytest.mark.parametrize("at,want", [
    (datetime(2026, 12, 23, 16, 39), date(2026, 12, 22)), (datetime(2026, 12, 23, 16, 40), date(2026, 12, 23)),
    (datetime(2026, 12, 24, 13, 39), date(2026, 12, 23)), (datetime(2026, 12, 24, 13, 40), date(2026, 12, 24)),
    (datetime(2026, 12, 25, 18, 0), date(2026, 12, 24)), (datetime(2026, 12, 27, 18, 0), date(2026, 12, 24)),
    (datetime(2026, 12, 28, 8, 50), date(2026, 12, 24))])
def test_which_session_is_due(at, want):
    assert job.session_due(at.replace(tzinfo=ET)) == want


def test_one_request_for_all_names_and_a_gap_in_one_is_only_its_own():
    import pandas as pd
    idx = pd.to_datetime(["2026-12-21", "2026-12-22", "2026-12-23"])
    frame = pd.DataFrame({("AAA", "Close"): [1.0, float("nan"), 3.0], ("SPY", "Close"): [4.0, 5.0, 6.0]}, index=idx)
    calls = []

    class YF:
        @staticmethod
        def download(syms, **kw):
            calls.append((syms, kw))
            return frame
    got = job.fetch(["aaa", "AAA", "ZZZ"], yf=YF)
    assert got == {"AAA": [(date(2026, 12, 21), 1.0), (date(2026, 12, 23), 3.0)],
                   "SPY": [(date(2026, 12, 21), 4.0), (date(2026, 12, 22), 5.0), (date(2026, 12, 23), 6.0)]}
    assert len(calls) == 1 and calls[0][0] == ["AAA", "SPY", "ZZZ"] and calls[0][1]["threads"] is False


def test_the_run_writes_one_row_a_name_and_fails_out_loud_on_a_short_day():
    day, wrote = date(2026, 12, 23), []

    class C:
        async def fetch(self, sql):
            return [{"ticker": "AAA"}]

        async def execute(self, sql, *a):
            wrote.append(a)
    got = asyncio.run(job.write_session(C(), day, lambda names: {"AAA": series(90, WAVE), "SPY": series(90, WAVE)}, lambda: 0.044))
    assert got == {"rows_touched": 2, "names": 1, "no_beta": 0} and [w[0] for w in wrote] == ["AAA", "SPY"]
    assert wrote[0][1] == day and wrote[0][6] == 0.044 and wrote[0][4] == pytest.approx(1.0)
    with pytest.raises(RuntimeError, match="no SPY bar"):
        asyncio.run(job.write_session(C(), day, lambda names: {"AAA": series(90, WAVE)}, lambda: None))


def _one_run(monkeypatch, closes, broken=None):
    """What one nightly run leaves behind: (the job_runs endings, the failures /health would show)."""
    import database.postgres_client as pg
    import jobs.job_runs as jr
    import jobs.stable_jobs as sj
    from stable_engine import job_status
    ended, failed = [], []

    class C:
        async def fetch(self, sql, *a):
            return [{"ticker": "AAA"}]

        async def execute(self, sql, *a):
            if broken:
                raise broken

    class P:
        def acquire(self):
            return self

        async def __aenter__(self):
            return C()

        async def __aexit__(self, *a):
            return False

    async def pool():
        return P()

    async def not_done(name, session):
        return False

    async def start(name, session):
        return 7

    async def finish(run_id, status, error=None, rows_touched=None):
        ended.append((status, error))

    async def good(name):
        return None

    async def bad(name, err):
        failed.append(err)
        return False
    monkeypatch.setattr(pg, "get_postgres_client", pool)
    monkeypatch.setattr(jr, "has_completed", not_done)
    monkeypatch.setattr(jr, "start_run", start)
    monkeypatch.setattr(sj, "_finish_run", finish)
    monkeypatch.setattr(job_status, "mark_success", good)
    monkeypatch.setattr(job_status, "mark_failure", bad)
    monkeypatch.setattr(job.write_session, "__defaults__", (lambda names, yf=None: closes, lambda: 0.04, None))
    asyncio.run(job.run(datetime(2026, 12, 23, 16, 50, tzinfo=ET)))
    return ended, failed


def test_a_late_yahoo_is_degraded_and_raises_no_alarm(monkeypatch):
    ended, failed = _one_run(monkeypatch, {"AAA": series(90, WAVE)})
    assert [e[0] for e in ended] == ["degraded"] and "no SPY bar" in ended[0][1] and failed == []


def test_an_error_is_recorded_without_the_name_it_quotes(monkeypatch):
    """/health is open and shows a job's last error."""
    row = ValueError('null value in column "close"\nDETAIL:  Failing row contains (AAA, 2026-12-23, null)')
    ended, failed = _one_run(monkeypatch, {"AAA": series(90, WAVE), "SPY": series(90, WAVE)}, broken=row)
    assert ended == [("error", "book_daily 2026-12-23: ValueError")]
    assert failed == ["RuntimeError: book_daily 2026-12-23: ValueError"]


def test_a_good_run_is_ok(monkeypatch):
    ended, failed = _one_run(monkeypatch, {"AAA": series(90, WAVE), "SPY": series(90, WAVE)})
    assert ended == [("ok", None)] and failed == []


def test_it_is_made_at_startup_and_scheduled_after_the_close():
    main = (BACK / "main.py").read_text(encoding="utf-8")
    assert "from jobs.book_daily_job import DDL as _BD_DDL" in main and "_PCD_MARKUP, _BD_DDL" in main
    sched = (BACK / "scheduler/bias_scheduler.py").read_text(encoding="utf-8")
    block = sched[sched.index("run_book_daily_job,\n"):][:260]
    assert "hour='8-21', minute=50" in block and "id='book_daily'" in block
    assert "next_run_time=datetime.now(ET) + timedelta(seconds=90)" in block                     # and once after a start


def test_a_run_set_for_now_comes_before_the_first_ten_to():
    """APScheduler runs `next_run_time` first, whatever day it is, and only then follows the trigger."""
    pytest.importorskip("apscheduler")
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    import threading
    ran = threading.Event()
    s = BackgroundScheduler(timezone=ET)
    s.start()
    j = s.add_job(ran.set, CronTrigger(day_of_week="mon-fri", hour="8-21", minute=50, timezone=ET),
                  next_run_time=datetime.now(ET) + timedelta(milliseconds=50), misfire_grace_time=1800)
    try:
        assert ran.wait(5)
        for _ in range(100):
            if j.next_run_time and j.next_run_time.minute == 50:
                break
            threading.Event().wait(0.02)
        assert j.next_run_time.minute == 50 and j.next_run_time.weekday() < 5
    finally:
        s.shutdown(wait=False)


def test_a_name_bought_today_is_asked_for_once_and_not_every_hour(monkeypatch):
    day, wrote, asked = date(2026, 12, 23), [], []

    class C:
        async def fetch(self, sql, *a):
            assert sql == job.NEW_NAMES and a == (day,)
            return [{"ticker": "NEW"}, {"ticker": "NOTHING"}]

        async def execute(self, sql, *a):
            wrote.append(a[0])

    class P:
        def acquire(self):
            return self

        async def __aenter__(self):
            return C()

        async def __aexit__(self, *a):
            return False

    async def pool():
        return P()

    async def done(name, session):
        return True

    def fetch(names, yf=None):
        asked.append(names)
        return {"NEW": series(90, WAVE), "SPY": series(90, WAVE)}
    monkeypatch.setattr(job, "_asked", {date(2026, 12, 22): {"OLD"}})
    monkeypatch.setattr(job.write_session, "__defaults__", (fetch, lambda: 0.04, None))
    import database.postgres_client as pg
    import jobs.job_runs as jr
    monkeypatch.setattr(pg, "get_postgres_client", pool)
    monkeypatch.setattr(jr, "has_completed", done)
    at = datetime(2026, 12, 24, 10, 50, tzinfo=ET)
    got = asyncio.run(job.run(at))
    assert got["new"]["names"] == 2 and asked == [["NEW", "NOTHING"]] and wrote == ["NEW", "SPY"]
    assert asyncio.run(job.run(at)) == {"session": "2026-12-23", "done": "already"} and len(asked) == 1
    assert list(job._asked) == [day]                                                            # yesterday's list is let go


# ── Position Watch's one request ────────────────────────────────────────────────────────────

def test_position_watch_still_makes_one_request_and_keeps_what_it_saw(monkeypatch):
    from jobs import position_watch_job as pw_job
    book = [{"ticker": "SQQQ", "structure": "long_call", "classification": "TACTICAL"},
            {"ticker": "AAA", "structure": "put_debit_spread", "classification": "TACTICAL"},
            {"ticker": "CORE", "structure": "stock", "classification": "STRATEGIC"}]
    asked, looked = [], []

    async def load(conn):
        return book

    def fetch(names):
        asked.append(list(names))
        return {n: bars(date(2026, 12, 23), 10.0, 11.0, prev=9.0) for n in names}

    async def none(*_, **__):
        return None

    async def zero(*_, **__):
        return 0

    async def empty(*_, **__):
        return []
    monkeypatch.setattr(pw_job, "load_book", load)
    monkeypatch.setattr(pw_job.yf_15m, "fetch", fetch)
    monkeypatch.setattr(pw_job, "_current_regime", none)
    monkeypatch.setattr(pw_job.pwe, "pushes_today", zero)
    monkeypatch.setattr(pw_job.pwe, "recent_pushes", empty)
    monkeypatch.setattr(pw_job.pwe, "fired_sides", empty)
    monkeypatch.setattr(pw_job, "_maybe_cap_notice", none)
    monkeypatch.setattr(pw_job, "detect", lambda *a, **k: looked.append(1) or [])
    rep = asyncio.run(pw_job.run_cycle(None, now=NOW, send=False))
    watch = rep["set_b"]
    assert len(asked) == 1 and rep["calls"] == 1 and set(asked[0]) == set(watch) | {"SQQQ", "AAA"} and "CORE" not in asked[0]
    assert len(looked) == len(watch) and "SQQQ" not in watch                 # the watch itself is unchanged
    assert b._prices["SQQQ"]["price"] == 11.0 and b._prices["SQQQ"]["prev"] == 9.0
