"""R-IV.1665(e)2: the B2 cut is decided once, on its first gated mark, and never again.

Every position here is made up. The database is a small stand-in that keeps what the job writes.
"""
import asyncio
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from jobs import b2_cut_alert_job as job
from models import b2_cut_alert as b2
from services import b2_cut_record as rec

ET = ZoneInfo("America/New_York")
ENTRY = datetime(2027, 1, 4, 10, 0, tzinfo=ET)                          # Monday; the cut is Thursday's close
CUT = date(2027, 1, 7)


def at(day, hour=16, minute=15):
    return datetime(2027, 1, day, hour, minute, tzinfo=ET)


class DB:
    """unified_positions and b2_cut_verdicts, as far as the job sees them."""

    def __init__(self, *rows, broken_insert=False):
        self.rows = {r["position_id"]: r for r in rows}
        self.verdicts, self.held, self.marks_written, self.broken = {}, {r["position_id"]: r.pop("held", 2) for r in rows}, [], broken_insert

    def acquire(self):
        return self

    transaction = acquire

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def fetch(self, sql, *a):
        if sql == rec.SELECT:
            return [self.verdicts[i] for i in a[0] if i in self.verdicts]
        assert sql == job.SELECT_SQL
        return [dict(r) for r in self.rows.values()]

    async def fetchrow(self, sql, *a):
        assert sql == rec.INSERT
        if self.broken:
            raise OSError("no database")
        row = dict(zip(rec.COLS, a), decided_at=datetime.now(timezone.utc))
        if row["position_id"] in self.verdicts:
            return None
        self.verdicts[row["position_id"]] = row
        return row

    async def execute(self, sql, *a):
        if "SET mark = $2" in sql:
            self.marks_written.append(a[0])
            self.rows[a[0]].update(mark=a[1], mark_as_of=a[2], mark_integrity=a[3], mark_integrity_reason=a[4])
        elif "SET b2_cut_alerted_at" in sql:
            self.rows[a[0]]["b2_cut_alerted_at"] = datetime.now(timezone.utc)


def position(pid="P1", **over):
    r = {"position_id": pid, "ticker": "AAA", "bucket": "B2", "status": "OPEN", "entry_date": ENTRY, "expiry": date(2027, 3, 19),
         "unrealized_pnl": None, "entry_price": 1.00, "quantity": 2, "structure": "long_put", "orientation_at_entry": None,
         "long_strike": 50, "short_strike": None, "b2_cut_alerted_at": None, "cut_status": None, "created_at": ENTRY,
         "last_sold": None, "realized_pnl": 0}
    r.update(over)
    return r


@pytest.fixture
def world(monkeypatch):
    """A clock and a mark the test sets; every mark read and every push is counted."""
    w = {"mark": 1.5, "quality": "ok", "now": at(7), "reads": 0, "pushes": [], "push_works": True}

    async def read_mark_now(row):
        w["reads"] += 1
        return {"mark": w["mark"], "mark_as_of": w["now"], "mark_integrity": w["quality"], "mark_integrity_reason": None}

    async def deliver(v):
        w["pushes"].append((v["position_id"], v["verdict"], v["total_pnl"], str(v["mark"])))
        return w["push_works"]
    monkeypatch.setattr(job, "read_mark_now", read_mark_now)
    monkeypatch.setattr(job, "_deliver", deliver)
    monkeypatch.setenv(job.FLAG, "true")
    from services import open_quantity

    async def stamp(conn, rows):
        for r in rows:
            r["open_quantity"] = conn.held[r["position_id"]]
    monkeypatch.setattr(open_quantity, "stamp_open_quantity", stamp)

    def run(db, day, mark=None, quality="ok", **clock):
        w.update(now=at(day, **clock), quality=quality)
        if mark is not None:
            w["mark"] = mark
        return asyncio.run(job.run(w["now"], pool=db))
    w["run"] = run
    return w


# ── the two rules of November ────────────────────────────────────────────────────────────────

def test_a_profit_on_the_gated_mark_stays_a_profit_when_it_loses_the_next_day(world):
    db = DB(position())
    assert world["run"](db, 7, mark=1.5)["by_verdict"] == {"PROFITABLE": 1}
    for day in (8, 11, 12):
        assert world["run"](db, day, mark=0.2)["by_verdict"] == {"PROFITABLE": 1}
    assert world["pushes"] == [] and world["reads"] == 1                  # decided: no later mark is even read


def test_a_waiting_row_decides_on_its_first_gated_mark(world):
    db = DB(position())
    assert world["run"](db, 6)["by_verdict"] == {"NOT_YET": 1}
    assert world["run"](db, 7, quality="unknown")["by_verdict"] == {"UNDETERMINED": 1}
    assert db.verdicts == {} and world["pushes"] == []
    assert world["run"](db, 8, mark=0.9)["by_verdict"] == {"NOT_PROFITABLE": 1}
    assert db.verdicts["P1"]["mark_as_of"] == at(8) and [p[1] for p in world["pushes"]] == ["NOT_PROFITABLE"]


# ── what must not move ───────────────────────────────────────────────────────────────────────

def test_the_gated_mark_is_the_same_after_three_more_runs(world):
    db = DB(position())
    world["run"](db, 7, mark=1.5)
    before = dict(db.verdicts["P1"])
    for day in (8, 11, 12):
        world["run"](db, day, mark=3.0)
    assert db.verdicts["P1"] == before and str(before["mark"]) == "1.5" and before["cut_session"] == CUT
    assert db.marks_written == ["P1"] and db.rows["P1"]["mark"] == 1.5     # nor on the position itself


def test_a_second_pass_and_a_restart_change_nothing(world):
    db = DB(position())
    world["run"](db, 7, mark=0.9)
    world["run"](db, 7, mark=2.0, minute=40)                               # the app started again at 4:40
    assert db.verdicts["P1"]["verdict"] == "NOT_PROFITABLE" and len(world["pushes"]) == 1


def test_when_two_passes_decide_at_once_the_first_one_stands(world, monkeypatch):
    db, real = DB(position()), rec.stored
    first = dict(zip(rec.COLS, ("P1", "PROFITABLE", CUT, None, None, 1.5, at(7, minute=14), "ok", None, "first")), decided_at=at(7))

    async def blind(conn, ids):                                            # this pass looked before the other one wrote
        if not db.verdicts:
            db.verdicts["P1"] = first
            return {}
        return await real(conn, ids)
    monkeypatch.setattr(rec, "stored", blind)
    assert world["run"](db, 7, mark=0.9)["by_verdict"] == {"PROFITABLE": 1} and world["pushes"] == []


# ── the alert follows the stored verdict ─────────────────────────────────────────────────────

def test_a_failed_push_is_sent_again_and_nothing_is_judged_again(world):
    db = DB(position())
    world["push_works"] = False
    assert world["run"](db, 7, mark=0.9)["fired"] == 0
    world["push_works"] = True
    assert world["run"](db, 8, mark=5.0)["fired"] == 1                     # in profit by now; the cut was not
    assert world["pushes"][0] == world["pushes"][1] == ("P1", "NOT_PROFITABLE", None, "0.9")
    assert world["run"](db, 11)["fired"] == 0 and world["reads"] == 1


def test_a_verdict_that_could_not_be_stored_is_not_alerted_on(world):
    db = DB(position(), broken_insert=True)
    assert world["run"](db, 7, mark=0.9) ["fired"] == 0 and world["pushes"] == []
    db.broken = False
    assert world["run"](db, 8, mark=0.8)["fired"] == 1 and str(db.verdicts["P1"]["mark"]) == "0.8"


def test_a_decided_row_that_is_sold_is_not_alerted_on(world):
    db = DB(position())
    world["push_works"] = False
    world["run"](db, 7, mark=0.9)
    db.held["P1"], world["push_works"] = 0, True
    assert world["run"](db, 8)["evaluated"] == 0 and len(world["pushes"]) == 1 and "P1" in db.verdicts


def test_an_expiry_inside_the_three_sessions_is_decided_at_once(world):
    db = DB(position(expiry=date(2027, 1, 6)))
    assert world["run"](db, 5)["by_verdict"] == {"EXPIRY_STOPPED": 1} and db.verdicts["P1"]["verdict"] == "EXPIRY_STOPPED"


# ── closed before its cut ────────────────────────────────────────────────────────────────────

def test_a_row_sold_before_its_cut_gets_its_word_from_the_lots(world):
    db = DB(position(held=0, status="CLOSED", last_sold=date(2027, 1, 6)))
    assert world["run"](db, 25)["evaluated"] == 0 and world["reads"] == 0  # imported weeks later
    assert db.verdicts["P1"]["verdict"] == "CLOSED_BEFORE_CUT" and db.verdicts["P1"]["cut_session"] == CUT


@pytest.mark.parametrize("why, over", [
    ("sold after the cut", {"held": 0, "last_sold": date(2027, 1, 8)}), ("still held", {"held": 1, "last_sold": date(2027, 1, 5)}),
    ("what is held is unknown", {"held": None, "last_sold": date(2027, 1, 5)}), ("no trade date", {"held": 0}),
    ("a word was typed", {"held": 0, "last_sold": date(2027, 1, 5), "cut_status": "LAPSED_UNEVALUATED"}),
    ("logged before this rule", {"held": 0, "last_sold": date(2026, 10, 9), "entry_date": datetime(2026, 10, 8, 10, tzinfo=ET),
                                 "created_at": datetime(2026, 10, 9, 10, tzinfo=ET)}),
    ("not a B2", {"held": 0, "last_sold": date(2027, 1, 5), "bucket": "B1"})])
def test_nothing_else_is_called_closed_before_its_cut(why, over):
    r = position(**over)
    r["open_quantity"] = r.pop("held", None)
    assert b2.closed_before_cut(r) is False, why
    r = position(open_quantity=0, last_sold=date(2027, 1, 7))
    assert b2.closed_before_cut(r) is True                                  # on the cut day itself, before the close


# ── what is served ───────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("verdict, word", [("PROFITABLE", "PASSED"), ("NOT_PROFITABLE", "TRIGGERED"),
                                           ("EXPIRY_STOPPED", "STRUCTURAL_EXPIRY_STOPPED"), ("CLOSED_BEFORE_CUT", "CLOSED_BEFORE_CUT")])
def test_the_word_the_readers_know_with_the_jobs_own_beside_it(verdict, word):
    got = rec.words({"verdict": verdict, "decided_at": at(7)}, "NOT_APPLICABLE")
    assert got == {"cut_status": word, "cut_verdict": verdict, "cut_decided_at": at(7).isoformat()}
    assert set(rec.TYPED_WORD) == set(rec.FINAL)


def test_without_a_verdict_the_typed_value_is_served_as_it_is():
    assert rec.words(None, "LAPSED_UNEVALUATED") == {"cut_status": "LAPSED_UNEVALUATED", "cut_verdict": None, "cut_decided_at": None}
    assert rec.words(None, None)["cut_status"] is None


def test_the_positions_carry_it_and_do_not_fail_for_it():
    rows = [{"position_id": "P1", "bucket": "B2", "cut_status": None}, {"position_id": "P2", "bucket": "B1", "cut_status": "NOT_APPLICABLE"}]
    asked = []

    class C:
        async def fetch(self, sql, ids):
            asked.append(ids)
            return [{"position_id": "P1", "verdict": "NOT_PROFITABLE", "decided_at": at(7)}]
    asyncio.run(rec.stamp(C(), rows))
    assert asked == [["P1"]] and rows[0]["cut_status"] == "TRIGGERED" and rows[1]["cut_status"] == "NOT_APPLICABLE"

    class Broken:
        async def fetch(self, *a):
            raise OSError("no such table")
    rows = [{"position_id": "P1", "bucket": "B2", "cut_status": "PASSED"}]
    asyncio.run(rec.stamp(Broken(), rows))
    assert rows[0]["cut_status"] == "PASSED" and rows[0]["cut_verdict"] is None


def test_only_a_final_verdict_can_be_stored_and_nothing_can_change_one():
    for word in ("NOT_YET", "UNDETERMINED", "NOT_EVALUABLE", "CUT_SESSION_PRECEDES_DEPLOY"):
        with pytest.raises(ValueError):
            asyncio.run(rec.store(None, {"position_id": "P1", "verdict": word}))
    import os
    here = os.path.dirname(os.path.dirname(os.path.abspath(rec.__file__)))
    for folder in ("services", "jobs", "api", "models", os.path.join("hub_mcp", "tools")):
        for name in os.listdir(os.path.join(here, folder)):
            if name.endswith(".py"):
                src = open(os.path.join(here, folder, name), encoding="utf-8").read()
                assert "UPDATE b2_cut_verdicts" not in src and "DELETE FROM b2_cut_verdicts" not in src, name
    assert "DO NOTHING" in rec.INSERT


def test_the_record_route_serves_the_mark_the_verdict_was_taken_on(client, monkeypatch):
    import os

    from api import b2_cut_status as route
    row = position(mark=9.9, mark_as_of=at(12), mark_integrity="ok", mark_integrity_reason=None)
    db = DB(row)
    db.verdicts["P1"] = dict(zip(rec.COLS, ("P1", "PROFITABLE", CUT, 100, 100, 1.5, at(7), "ok", None, "above zero")), decided_at=at(7))

    async def fetch(sql, *a):
        return [db.verdicts["P1"]] if sql == rec.SELECT else [dict(db.rows["P1"])]
    db.fetch = fetch

    async def pool():
        return db

    async def stamp(conn, rows):
        for r in rows:
            r["open_quantity"] = 2
    from services import open_quantity
    monkeypatch.setattr(route, "get_postgres_client", pool)
    monkeypatch.setattr(open_quantity, "stamp_open_quantity", stamp)
    assert client.get("/api/b2-cut/record").status_code == 401
    got = client.get("/api/b2-cut/record", headers={"X-API-Key": os.getenv("PIVOT_API_KEY") or ""}).json()["rows"][0]
    assert got["mark"] == "1.5" and got["mark_as_of"]["exchange_session"] == "2027-01-07"
    assert got["cut_status"] == "PASSED" and got["cut_verdict"] == "PROFITABLE" and got["verdict"]["cut_pnl"] == "100"
