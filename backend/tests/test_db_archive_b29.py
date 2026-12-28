"""Build 29 (R-IV.1614(d)7) -- scripts/db_archive.py.

The REAL archive_chunk / run_archive / recheck / write_day, over a fake read-only connection that
answers the script's own SQL from in-memory rows (it computes the day hash the way the SQL does,
from the rows' text). The SQL itself is proven against Railway by the first proof run, whose
double hash compares Postgres's md5 with the file's. Made-up rows only; nothing touches F: or the
database.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import db_archive as da  # noqa: E402
import pandora_mirror as pm  # noqa: E402

UTC = timezone.utc
NIGHT = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)          # 22:00 ET: outside the window


def _night():
    return NIGHT


# ── the fake connection ────────────────────────────────────────────────────────────────────────

class FakeDB:
    def __init__(self, tables):
        self.tables = tables            # name -> {"cols": [(name, type)], "pk": [...], "part": c, "rows": [dict]}
        self.corrupt_hash = set()       # (table, day) whose Postgres hash is answered wrong
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self, name=None):
        return FakeCur(self)

    def close(self):
        pass


def _day(v):
    return date.fromisoformat(v[:10])


class FakeCur:
    itersize = 0

    def __init__(self, db):
        self.db, self.out = db, []

    def execute(self, sql, params=()):
        self.db.statements.append(sql)
        if sql == da.CATALOG_COLS_SQL:
            t = self.db.tables[params[0].split(".", 1)[1]]
            self.out = list(t["cols"])
            return
        if sql == da.CATALOG_PK_SQL:
            t = self.db.tables[params[0].split(".", 1)[1]]
            self.out = [(c,) for c in t["pk"]]
            return
        name = re.search(r'FROM "([^"]+)"', sql).group(1)
        t = self.db.tables[name]
        pk = t["pk"]
        if sql.startswith("/* keys */"):
            part = re.search(r'WHERE "([^"]+)" >=', sql).group(1)
            lo, hi = date.fromisoformat(params[0]), date.fromisoformat(params[1])
            rows = [r for r in t["rows"] if r[part] is not None and lo <= _day(r[part]) < hi]
            rows.sort(key=lambda r: tuple(r[c] for c in pk))
            self.out = [tuple(r[c] for c in pk) for r in rows]
            return
        if sql.startswith("/* rows */"):
            assert "ORDER BY" not in sql
            cols = re.findall(r'"([^"]+)"::text', sql)
            want = {tuple(params[i:i + len(pk)]) for i in range(0, len(params), len(pk))}
            hit = [r for r in t["rows"] if tuple(r[c] for c in pk) in want]
            # answered in REVERSE key order: the caller must put them back itself
            hit.sort(key=lambda r: tuple(r[c] for c in pk), reverse=True)
            self.out = [tuple(r[c] for c in pk) + tuple(r[c] for c in cols) for r in hit]
            return
        part = re.search(r'SELECT \("([^"]+)"\)::date', sql).group(1)
        lo, hi = date.fromisoformat(params[0]), date.fromisoformat(params[1])
        rows = [r for r in t["rows"] if r[part] is not None and lo <= _day(r[part]) < hi]
        rows.sort(key=lambda r: tuple(r[c] for c in t["pk"]))
        if "md5(string_agg" in sql:
            cols = re.findall(r'coalesce\("([^"]+)"::text', sql)
            by = {}
            for r in rows:
                by.setdefault(_day(r[part]), []).append(tuple(r[c] for c in cols))
            self.out = []
            for d in sorted(by):
                h = da.day_md5(by[d])
                if (name, d) in self.db.corrupt_hash:
                    h = "0" * 32
                self.out.append((d, len(by[d]), h))
            return
        cols = re.findall(r'"([^"]+)"::text', sql)
        rows.sort(key=lambda r: (_day(r[part]),) + tuple(r[c] for c in t["pk"]))
        self.out = [(_day(r[part]),) + tuple(r[c] for c in cols) for r in rows]

    def fetchall(self):
        return list(self.out)

    def fetchone(self):
        return self.out[0] if self.out else None

    def __iter__(self):
        return iter(list(self.out))

    def close(self):
        pass


class NoGuard:
    def find(self, text):
        return []


class PlantedGuard:
    """Stands in for the real matcher: 'matches' one invented digit string. Never a real number."""
    PLANT = "000111222333"

    def find(self, text):
        return [(1, "2333")] if self.PLANT in text else []


def _table(n_days=3, per_day=2, start=date(2026, 11, 2), extra=None):
    rows, i = [], 0
    for k in range(n_days):
        d = start + timedelta(days=k)
        for j in range(per_day):
            i += 1
            r = {"id": str(i), "ts": "%s 1%d:00:00+00" % (d.isoformat(), j), "val": "%d.5" % i,
                 "note": None if j else "n%d" % i, "blob": '{"k": %d}' % i}
            if extra:
                extra(r, d, j)
            rows.append(r)
    return {"cols": [("id", "integer"), ("ts", "timestamp with time zone"), ("val", "numeric"),
                     ("note", "text"), ("blob", "jsonb")], "pk": ["id"], "part": "ts", "rows": rows}


@pytest.fixture
def root(tmp_path):
    return str(tmp_path / "pandora-db-archive")


@pytest.fixture(autouse=True)
def _tables(monkeypatch):
    monkeypatch.setitem(da.TABLES, "t_test", "ts")


# ── the clock ──────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("et,inside", [((9, 29, 59), False), ((9, 30, 0), True),
                                       ((15, 59, 59), True), ((16, 0, 0), False),
                                       ((3, 0, 0), False)])
def test_the_market_window_every_day(et, inside):
    from zoneinfo import ZoneInfo
    for day in (date(2026, 12, 10), date(2026, 12, 12)):      # a Thursday and a Saturday
        t = datetime(day.year, day.month, day.day, *et, tzinfo=ZoneInfo("America/New_York"))
        assert da.in_market_window(t) is inside


def test_a_day_is_archived_only_once_settled():
    assert da.last_archivable_day(NIGHT) == date(2026, 12, 9)


def test_chunks_are_consecutive_and_capped():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(40)] + [date(2026, 3, 1)]
    c = da.chunks(days, max_days=31)
    assert c == [(date(2026, 1, 1), date(2026, 2, 1)), (date(2026, 2, 1), date(2026, 2, 10)),
                 (date(2026, 3, 1), date(2026, 3, 2))]
    assert da.pending_days(date(2026, 1, 1), date(2026, 1, 3), [date(2026, 1, 2)]) == \
        [date(2026, 1, 1), date(2026, 1, 3)]


# ── the canonical form ─────────────────────────────────────────────────────────────────────────

def test_the_hash_form_by_hand():
    r1, r2 = ("1", None, "x"), ("2", "a\tb", None)
    want = hashlib.md5((hashlib.md5("1\x1f\x1d\x1fx".encode()).hexdigest()
                        + hashlib.md5("2\x1fa\tb\x1f\x1d".encode()).hexdigest()).encode()).hexdigest()
    assert da.day_md5([r1, r2]) == want


def test_the_sql_hashes_and_reads_the_same_columns_in_the_same_order():
    cols, pk = ["id", "ts", "note"], ["id"]
    h = da.day_hash_sql("t", "ts", cols, pk)
    r = da.batch_sql("t", cols, pk, 2)
    k = da.keys_sql("t", "ts", pk)
    assert re.findall(r"coalesce\(\"([^\"]+)\"::text, E'\\x1d'\)", h) == cols
    assert "E'\\x1f'" in h and "md5(string_agg(h, '' ORDER BY s.k0)" in h
    assert '"t"."id" AS k0' in h and "OFFSET 0) s" in h
    assert re.findall(r'"([^"]+)"::text', r) == cols
    # QUALIFIED: a bare "id" would sort by an OUTPUT column "id"::text (1, 10, 2 ...), which
    # is what the first proof run's double hash caught on 2026-02-20.
    assert k.endswith('ORDER BY "t"."id"')
    assert r.endswith('WHERE ("t"."id") IN ((%s), (%s))')


def test_the_script_holds_no_statement_that_writes_to_the_database():
    """R-IV.1614(d)8. Every string literal in the module, docstrings stripped."""
    src = open(da.__file__, encoding="utf-8").read()
    tree = ast.parse(src)
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and ast.get_docstring(node):
            docs.add(node.body[0].value.value)
    lits = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
            and isinstance(n.value, str) and n.value not in docs]
    bad = [s for s in lits if re.search(r"\b(DELETE|UPDATE|INSERT|DROP|TRUNCATE|ALTER|CREATE|"
                                        r"GRANT|VACUUM|COPY)\b", s, re.I)]
    assert bad == []


def test_the_session_is_read_only_twice(monkeypatch):
    seen = {}

    class C:
        def set_session(self, **kw):
            seen["session"] = kw

    class P:
        @staticmethod
        def connect(dsn, **kw):
            seen["kw"] = kw
            return C()

    monkeypatch.setitem(sys.modules, "psycopg2", P)
    da.connect("postgresql://invented")
    assert "default_transaction_read_only=on" in seen["kw"]["options"]
    assert "TimeZone=UTC" in seen["kw"]["options"]
    assert seen["session"]["readonly"] is True


# ── a chunk ────────────────────────────────────────────────────────────────────────────────────

def _plan(first="2026-11-02"):
    return [{"table": "t_test", "partition": "ts", "first_day": first}]


def test_days_are_written_read_back_and_verified(root):
    db = FakeDB({"t_test": _table()})
    code, tot = da.run_archive(db, root, _plan(), NoGuard(), 60, "r1", say=lambda *a: None, now=_night)
    assert code == da.EXIT_OK
    led = da.read_tsv(os.path.join(root, "ledger.tsv"))
    real = [r for r in led if r["path"] != "-"]
    assert [r["day"] for r in real] == ["2026-11-02", "2026-11-03", "2026-11-04"]
    assert all(r["status"] == "VERIFIED" and r["pg_md5"] == r["file_md5"] for r in real)
    cols, rows = da.read_day(os.path.join(root, real[0]["path"]))
    assert cols == ["id", "ts", "val", "note", "blob"]
    assert rows == [("1", "2026-11-02 10:00:00+00", "1.5", "n1", '{"k": 1}'),
                    ("2", "2026-11-02 11:00:00+00", "2.5", None, '{"k": 2}')]
    assert real[0]["path"] == os.path.join("t_test", "2026", "2026-11-02.parquet")
    # the days after the data up to the settled day are recorded empty, once
    empty = [r["day"] for r in led if r["path"] == "-"]
    assert empty[0] == "2026-11-05" and empty[-1] == "2026-12-09"
    # a second night asks for nothing
    n = len(db.statements)
    da.run_archive(db, root, _plan(), NoGuard(), 60, "r2", say=lambda *a: None, now=_night)
    assert len(db.statements) == n


def test_a_hash_that_disagrees_is_a_mismatch_and_the_day_stays_pending(root):
    db = FakeDB({"t_test": _table()})
    db.corrupt_hash.add(("t_test", date(2026, 11, 3)))
    code, tot = da.run_archive(db, root, _plan(), NoGuard(), 60, "r1", say=lambda *a: None, now=_night)
    assert code == da.EXIT_MISMATCH and tot["MISMATCH"] == 1
    p = da.file_path(root, "t_test", date(2026, 11, 3))
    assert not os.path.exists(p) and os.path.exists(p + ".mismatch")
    assert date(2026, 11, 3) not in da.verified(root, "t_test")
    db.corrupt_hash.clear()
    code, _ = da.run_archive(db, root, _plan(), NoGuard(), 60, "r2", say=lambda *a: None, now=_night)
    assert code == da.EXIT_OK and date(2026, 11, 3) in da.verified(root, "t_test")


def test_an_account_number_leaves_its_column_out_and_is_never_printed(root):
    def plant(r, d, j):
        if d == date(2026, 11, 3) and j == 1:
            r["note"] = "statement " + PlantedGuard.PLANT
    db = FakeDB({"t_test": _table(extra=plant)})
    said = []
    code, tot = da.run_archive(db, root, _plan(), PlantedGuard(), 60, "r1",
                               say=lambda *a: said.append(" ".join(map(str, a))), now=_night)
    assert code == da.EXIT_OK
    assert tot["guard_columns"] == ["t_test.note"]
    assert "note" in da.guard_exclusions(root)["t_test"]
    for d in ("2026-11-03", "2026-11-04"):
        cols, rows = da.read_day(da.file_path(root, "t_test", date.fromisoformat(d)))
        assert "note" not in cols
        assert all(PlantedGuard.PLANT not in (v or "") for r in rows for v in r)
    blob = open(os.path.join(root, "ledger.tsv"), encoding="utf-8").read() + "\n".join(said)
    assert PlantedGuard.PLANT not in blob


def test_a_held_table_is_not_read(root, monkeypatch):
    monkeypatch.setitem(da.HELD, "t_test", "waits")
    db = FakeDB({"t_test": _table()})
    code, tot = da.run_archive(db, root, _plan(), NoGuard(), 60, "r1", say=lambda *a: None, now=_night)
    assert tot["held"] == ["t_test"] and db.statements == []


def test_a_ruled_exclusion_never_reaches_the_file(root, monkeypatch):
    monkeypatch.setitem(da.EXCLUDE, "t_test", {"blob": "ruled out"})
    db = FakeDB({"t_test": _table()})
    da.run_archive(db, root, _plan(), NoGuard(), 60, "r1", say=lambda *a: None, now=_night)
    cols, _rows = da.read_day(da.file_path(root, "t_test", date(2026, 11, 2)))
    assert "blob" not in cols
    assert all(r["excluded"] == "blob" for r in da.read_tsv(os.path.join(root, "ledger.tsv")))
    assert all('"blob"' not in s for s in db.statements if "::text" in s)


def test_the_window_opening_stops_the_run(root):
    from zoneinfo import ZoneInfo
    db = FakeDB({"t_test": _table()})
    at = datetime(2026, 12, 10, 9, 30, tzinfo=ZoneInfo("America/New_York"))
    with pytest.raises(da.WindowOpen):
        da.run_archive(db, root, _plan(), NoGuard(), 60, "r1", say=lambda *a: None, now=lambda: at)
    assert db.statements == []


def test_the_time_budget_stops_between_chunks(root):
    db = FakeDB({"t_test": _table(n_days=40, per_day=1)})
    ticks = iter([0, 0, 10_000, 10_000, 10_000])
    code, tot = da.run_archive(db, root, _plan(), NoGuard(), 1, "r1", say=lambda *a: None,
                               now=_night, clock=lambda: next(ticks))
    assert tot["stopped"] == "time budget"
    assert len(da.verified(root, "t_test")) == 31


def test_max_days_caps_a_proof_run(root):
    db = FakeDB({"t_test": _table(n_days=10, per_day=1)})
    plan = _plan()
    plan[0]["_last"] = "2026-11-04"
    da.run_archive(db, root, plan, NoGuard(), 60, "r1", say=lambda *a: None, now=_night)
    assert sorted(da.verified(root, "t_test")) == [date(2026, 11, 2), date(2026, 11, 3),
                                                  date(2026, 11, 4)]


# ── the re-check ───────────────────────────────────────────────────────────────────────────────

def _archived(root, monkeypatch):
    db = FakeDB({"t_test": _table()})
    monkeypatch.setattr(da, "_utc", lambda: "2026-11-20T03:00:00Z")
    da.run_archive(db, root, _plan(), NoGuard(), 60, "r1", say=lambda *a: None, now=_night)
    monkeypatch.undo()
    monkeypatch.setitem(da.TABLES, "t_test", "ts")
    return db


def test_a_recheck_a_week_later_matches(root, monkeypatch, tmp_path):
    db = _archived(root, monkeypatch)
    drive = tmp_path / "D"
    for r in da.read_tsv(os.path.join(root, "ledger.tsv")):
        if r["path"] != "-":
            dst = drive / "db-archive" / r["path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(open(os.path.join(root, r["path"]), "rb").read())
    code, tally = da.recheck(db, root, "rc", str(drive), now=_night, say=lambda *a: None)
    assert code == da.EXIT_OK and tally["MATCH"] == 3
    code, tally = da.recheck(db, root, "rc2", str(drive), now=_night, say=lambda *a: None)
    assert sum(tally.values()) == 0, "a day is re-checked once per archive"


def test_a_recheck_before_seven_days_does_nothing(root, monkeypatch):
    db = _archived(root, monkeypatch)
    early = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
    _code, tally = da.recheck(db, root, "rc", None, now=lambda: early, say=lambda *a: None)
    assert sum(tally.values()) == 0


def test_a_recheck_names_what_changed(root, monkeypatch):
    db = _archived(root, monkeypatch)
    p = da.file_path(root, "t_test", date(2026, 11, 2))
    with open(p, "ab") as f:
        f.write(b"x")
    db.tables["t_test"]["rows"][2]["val"] = "99"         # a 11-03 row changed in Postgres
    code, tally = da.recheck(db, root, "rc", None, now=_night, say=lambda *a: None)
    rows = {r["day"]: r["status"] for r in da.read_tsv(os.path.join(root, "rechecks.tsv"))}
    assert rows == {"2026-11-02": "FILE_CHANGED", "2026-11-03": "DB_CHANGED", "2026-11-04": "MATCH"}
    assert code == da.EXIT_MISMATCH


# ── R-IV.1628(c)3: the re-check made purge-grade ─────────────────────────────────────────────

def _copy_to_drive(root, drive):
    for r in da.read_tsv(os.path.join(root, "ledger.tsv")):
        if r["path"] != "-":
            dst = drive / "db-archive" / r["path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(open(os.path.join(root, r["path"]), "rb").read())


def test_a_recheck_stops_at_its_time_budget_and_the_next_night_resumes(root, monkeypatch):
    db = _archived(root, monkeypatch)
    ticks = iter([0, 0, 0, 10_000, 10_000])            # t0, day 1, day 2, then over budget
    _c, tally = da.recheck(db, root, "rc", None, now=_night, say=lambda *a: None, minutes=1,
                           clock=lambda: next(ticks))
    assert tally["MATCH"] == 2 and tally["due_left"] == 1
    _c, tally = da.recheck(db, root, "rc2", None, now=_night, say=lambda *a: None, minutes=60)
    assert tally["MATCH"] == 1 and tally["due_left"] == 0, "only the day not reached is read"
    days = [r["day"] for r in da.read_tsv(os.path.join(root, "rechecks.tsv"))]
    assert sorted(days) == ["2026-11-02", "2026-11-03", "2026-11-04"]


def test_a_day_postgres_no_longer_holds_is_db_gone_not_db_changed(root, monkeypatch):
    db = _archived(root, monkeypatch)
    rows = db.tables["t_test"]["rows"]
    db.tables["t_test"]["rows"] = [r for r in rows if not r["ts"].startswith("2026-11-02")]
    rows = db.tables["t_test"]["rows"]
    next(r for r in rows if r["ts"].startswith("2026-11-03"))["val"] = "99"
    code, tally = da.recheck(db, root, "rc", None, now=_night, say=lambda *a: None)
    got = {r["day"]: (r["status"], r["db"]) for r in da.read_tsv(os.path.join(root, "rechecks.tsv"))}
    assert got == {"2026-11-02": ("DB_GONE", "gone"), "2026-11-03": ("DB_CHANGED", "changed"),
                   "2026-11-04": ("MATCH", "ok")}
    assert code == da.EXIT_OK, "neither is the archive's fault: the file is still a true copy"


def test_neither_a_gone_nor_a_changed_day_is_archived_again(root, monkeypatch):
    db = _archived(root, monkeypatch)
    before = open(da.file_path(root, "t_test", date(2026, 11, 2)), "rb").read()
    db.tables["t_test"]["rows"] = [r for r in db.tables["t_test"]["rows"]
                                   if not r["ts"].startswith("2026-11-02")]
    da.recheck(db, root, "rc", None, now=_night, say=lambda *a: None)
    da.run_archive(db, root, _plan(), NoGuard(), 60, "r2", say=lambda *a: None, now=_night)
    assert open(da.file_path(root, "t_test", date(2026, 11, 2)), "rb").read() == before


def test_only_a_match_with_d_found_and_equal_is_purge_ready(root, monkeypatch, tmp_path):
    db = _archived(root, monkeypatch)
    drive = tmp_path / "D"
    _copy_to_drive(root, drive)
    later = lambda: NIGHT                                  # noqa: E731
    st = da.purge_status(root, now=lambda: datetime(2026, 11, 22, 3, 0, tzinfo=UTC))
    assert st["t_test"]["waiting"] == 3 and st["t_test"]["ready"] == []
    st = da.purge_status(root, now=later)
    assert st["t_test"]["due"] == 3 and st["t_test"]["ready"] == []
    db.tables["t_test"]["rows"][2]["val"] = "99"          # 11-03 changes in Postgres
    os.remove(drive / "db-archive" / da.read_tsv(os.path.join(root, "ledger.tsv"))[2]["path"])
    da.recheck(db, root, "rc", str(drive), now=later, say=lambda *a: None)
    st = da.purge_status(root, now=later)["t_test"]
    assert st["verified"] == 3 and st["due"] == 0
    assert st["ready"] == ["2026-11-02"]
    assert st["DB_CHANGED"] == 1 and st["DRIVE_MISSING"] == 1


def test_a_match_without_d_is_never_purge_ready(root, monkeypatch):
    db = _archived(root, monkeypatch)
    da.recheck(db, root, "rc", None, now=_night, say=lambda *a: None)
    st = da.purge_status(root, now=_night)["t_test"]
    assert st["ready"] == [] and st["MATCH_NO_DRIVE"] == 3 and st["MATCH"] == 0


def test_a_day_checked_while_the_drive_was_away_is_checked_again_when_it_is_back(root, monkeypatch, tmp_path):
    """2026-12-24: the drive was unplugged and 979 days were re-checked without it."""
    db, quiet = _archived(root, monkeypatch), (lambda *a: None)
    _c, tally = da.recheck(db, root, "rc", None, now=_night, say=quiet)
    assert tally["MATCH"] == 3 and da.purge_status(root, now=_night)["t_test"]["ready"] == []
    _c, tally = da.recheck(db, root, "rc2", None, now=_night, say=quiet)
    assert sum(tally.values()) == 0                                # still away: nothing to gain by looking again
    drive = tmp_path / "D"
    _copy_to_drive(root, drive)
    _c, tally = da.recheck(db, root, "rc3", str(drive), now=_night, say=quiet)
    assert tally["MATCH"] == 3
    st = da.purge_status(root, now=_night)["t_test"]
    assert len(st["ready"]) == 3 and st["MATCH_NO_DRIVE"] == 0
    _c, tally = da.recheck(db, root, "rc4", str(drive), now=_night, say=quiet)
    assert sum(tally.values()) == 0                                # and only once
    rows = da.read_tsv(os.path.join(root, "rechecks.tsv"))
    assert [r["drive"] for r in rows] == ["-"] * 3 + ["ok"] * 3    # the record keeps both


def test_a_day_whose_copy_is_not_on_the_drive_is_named_and_due_again(root, monkeypatch, tmp_path):
    """R-IV.1683(b)2: the drive is there and the mirror has not run. Such a day counted as looked at for ever."""
    db, quiet, drive = _archived(root, monkeypatch), (lambda *a: None), tmp_path / "D"
    _copy_to_drive(root, drive)
    copies = [drive / "db-archive" / r["path"] for r in da.read_tsv(os.path.join(root, "ledger.tsv")) if r["path"] != "-"][1:]
    kept = [c.read_bytes() for c in copies]
    for c in copies:
        os.remove(c)
    code, tally = da.recheck(db, root, "rc", str(drive), now=_night, say=quiet)
    assert code == da.EXIT_NOT_ON_DRIVE and (tally["MATCH"], tally["DRIVE_MISSING"]) == (1, 2)
    assert tally["not_on_drive"] == "t_test 2026-11-03..2026-11-04"
    copies[0].write_bytes(kept[0])                                 # the mirror ran, not to its end
    code, tally = da.recheck(db, root, "rc2", str(drive), now=_night, say=quiet)
    assert code == da.EXIT_NOT_ON_DRIVE and (tally["MATCH"], tally["DRIVE_MISSING"]) == (1, 1)
    assert tally["not_on_drive"] == "t_test 2026-11-04"
    copies[1].write_bytes(kept[1])
    code, tally = da.recheck(db, root, "rc3", str(drive), now=_night, say=quiet)
    assert code == da.EXIT_OK and tally["MATCH"] == 1 and "not_on_drive" not in tally
    assert len(da.purge_status(root, now=_night)["t_test"]["ready"]) == 3
    assert sum(da.recheck(db, root, "rc4", str(drive), now=_night, say=quiet)[1].values()) == 0


def test_a_copy_that_differs_weighs_more_than_one_that_is_missing(root, monkeypatch, tmp_path):
    db, drive = _archived(root, monkeypatch), tmp_path / "D"
    _copy_to_drive(root, drive)
    led = da.read_tsv(os.path.join(root, "ledger.tsv"))
    os.remove(drive / "db-archive" / led[0]["path"])
    (drive / "db-archive" / led[1]["path"]).write_bytes(b"other")
    code, tally = da.recheck(db, root, "rc", str(drive), now=_night, say=lambda *a: None)
    assert code == da.EXIT_MISMATCH and tally["DRIVE_DIFFERS"] == 1 and tally["not_on_drive"] == "t_test 2026-11-02"


def test_days_are_named_briefly():
    days = [("b", "2026-12-24"), ("a", "2026-12-31"), ("a", "2026-12-20"), ("a", "2027-01-01"), ("a", "2026-12-20")]
    assert da.day_ranges(days) == "a 2026-12-20, 2026-12-31..2027-01-01; b 2026-12-24" and da.day_ranges([]) == ""


def test_a_day_archived_again_waits_for_its_own_recheck(root, monkeypatch):
    db = _archived(root, monkeypatch)
    da.recheck(db, root, "rc", None, now=_night, say=lambda *a: None)
    led = da.read_tsv(os.path.join(root, "ledger.tsv"))
    again = dict(led[0], archived_utc="2026-12-10T03:00:00Z", run="r9")
    da._append(os.path.join(root, "ledger.tsv"), da.LEDGER_COLS, again)
    st = da.purge_status(root, now=_night)["t_test"]
    assert st["waiting"] == 1, "the old re-check covered the old copy, not this one"


def test_status_reads_f_only_no_database_no_lock_any_hour(monkeypatch, root, capsys):
    os.makedirs(root)
    monkeypatch.setattr(da, "ROOT", root)
    monkeypatch.setattr(da, "in_market_window", lambda now=None: True)
    monkeypatch.setattr(da, "connect", lambda *a, **k: pytest.fail("--status connected"))
    monkeypatch.setattr(da, "load_guard", lambda *a, **k: pytest.fail("--status loaded the guard"))
    assert da.main(["--status"]) == da.EXIT_OK


def test_main_passes_the_time_budget_to_the_recheck(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(da, "in_market_window", lambda now=None: False)
    monkeypatch.setattr(da, "ROOT", str(tmp_path / "pandora-db-archive"))
    monkeypatch.setattr(da, "LAST_RUN", str(tmp_path / "last.json"))
    monkeypatch.setattr(da, "load_guard", lambda *a, **k: NoGuard())
    monkeypatch.setattr(da, "connect", lambda *a, **k: FakeDB({}))
    os.makedirs(da.ROOT)
    with open(os.path.join(da.ROOT, "plan.json"), "w") as f:
        json.dump({"tables": []}, f)
    seen = {}

    def fake_recheck(conn, root, run, drive, **kw):
        seen.update(kw)
        return da.EXIT_OK, {}
    monkeypatch.setattr(da, "recheck", fake_recheck)
    import f_lock
    monkeypatch.setattr(f_lock, "acquire", lambda *a, **k: "tok")
    monkeypatch.setattr(f_lock, "release", lambda *a, **k: None)
    assert da.main(["--recheck", "--minutes", "45"]) == da.EXIT_OK
    assert seen["minutes"] == 45
    monkeypatch.setattr(da, "recheck", lambda *a, **k: (da.EXIT_NOT_ON_DRIVE, {"MATCH": 1, "not_on_drive": "t_test 2026-11-03"}))
    capsys.readouterr()
    assert da.main(["--recheck"]) == 7
    said = capsys.readouterr().out.strip().splitlines()
    assert said[-2].startswith("exit 7 ") and said[-1].startswith("NOT ON D:") and said[-1].endswith(": t_test 2026-11-03")
    assert json.load(open(da.LAST_RUN))["info"]["not_on_drive"] == "t_test 2026-11-03"


# ── main's refusals ────────────────────────────────────────────────────────────────────────────

def test_main_refuses_inside_the_window(monkeypatch):
    monkeypatch.setattr(da, "in_market_window", lambda now=None: True)
    assert da.main(["--plan"]) == da.EXIT_WINDOW


def test_main_fails_closed_without_the_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(da, "in_market_window", lambda now=None: False)
    monkeypatch.setattr(da, "ROOT", str(tmp_path / "pandora-db-archive"))

    def no_guard(*a, **k):
        raise RuntimeError("config missing")
    monkeypatch.setattr(da, "load_guard", no_guard)
    monkeypatch.setattr(da, "connect", lambda *a, **k: pytest.fail("connected without a guard"))
    assert da.main(["--run"]) == da.EXIT_GUARD


# ── the mirror carries it ──────────────────────────────────────────────────────────────────────

def test_the_mirror_routes_the_archive_to_db_archive(tmp_path):
    src, arc = tmp_path / "data", tmp_path / "arc"
    src.mkdir()
    arc.mkdir()
    rl = pm.routes(f_data=str(src), frozen=[], db_archive=str(arc))
    assert [(r.src, r.dest) for r in rl if r.dest == "db-archive"] == [(str(arc), "db-archive")]
    assert not [r for r in pm.routes(f_data=str(src), frozen=[], db_archive=None)
                if r.dest == "db-archive"]


def test_an_error_says_why_without_a_credential():
    e = RuntimeError('connection to server at "x.proxy.invented" failed: password authentication '
                     'failed for postgresql://u:secretpw@h:5432/db\nmore')  # secret-scan: allow invented URL; the test proves scrub() removes it
    w = da.scrub(e)
    assert "secretpw" not in w and "invented" not in w and "more" not in w
    assert w.startswith("connection to server at <quoted> failed")


# ── R-IV.1616(c): the order and the release ──────────────────────────────────────────────────

def test_the_grid_and_band_go_first_then_growth_order():
    plan = [{"table": t, "bytes_per_day": b, "total_bytes": b}
            for t, b in [("darkpool_pages", 900), ("option_quote_capture", 5),
                         ("option_quote_grid_band", 1), ("signals", 50),
                         ("option_quote_grid", 2), ("pythia_events", 3),
                         ("darkpool_backfill_pages", 4)]]
    assert [p["table"] for p in da.order_plan(plan)] == [
        "option_quote_grid", "option_quote_grid_band", "pythia_events",
        "darkpool_backfill_pages", "option_quote_capture", "darkpool_pages", "signals"]


def test_position_sync_audit_is_released_with_csv_paths_left_out(root):
    assert "position_sync_audit" not in da.HELD
    assert "position_sync_audit" in da.TABLES
    assert "csv_paths" in da.excluded_for(root, "position_sync_audit")


# ── 2026-12-11 21:43Z: a 31-day ORDER BY filled Railway's disk (DiskFull) ─────────────────────

def test_no_statement_sorts_whole_rows_and_every_session_caps_its_temp_files():
    cols, pk = ["page_no", "session_date", "ticker", "payload"], ["page_no", "session_date", "ticker"]
    r = da.batch_sql("t", cols, pk, 3)
    assert "ORDER BY" not in r and r.count("(%s, %s, %s)") == 3
    h = da.day_hash_sql("t", "session_date", cols, pk)
    inner = h.split("FROM (", 1)[1]
    assert inner.startswith('SELECT ("session_date")::date AS d, md5(')   # hashed in the scan
    assert "ORDER BY" not in inner.split(") s GROUP BY")[0]
    assert "-c temp_file_limit=200MB" in da.SESSION_OPTIONS


def test_rows_answered_out_of_order_are_put_back_in_key_order_and_verify(root, monkeypatch):
    monkeypatch.setattr(da, "BATCH_ROWS", 3)          # several batches in one day
    db = FakeDB({"t_test": _table(n_days=2, per_day=7)})
    code, tot = da.run_archive(db, root, _plan(), NoGuard(), 60, "r1", say=lambda *a: None,
                               now=_night)
    assert tot["MISMATCH"] == 0 and tot["VERIFIED"] == 2
    cols, rows = da.read_day(da.file_path(root, "t_test", date(2026, 11, 2)))
    ids = [r[cols.index("id")] for r in rows]
    assert ids == sorted(ids) and len(ids) == 7


# ── 2026-12-12 00:14Z: position_sync_audit, two columns hit; 13 days written before the hits ──

def test_two_columns_hit_in_one_chunk_both_are_left_out_and_the_run_finishes(root):
    def plant(r, d, j):
        if d == date(2026, 11, 3) and j == 1:
            r["note"] = "statement " + PlantedGuard.PLANT
            r["blob"] = '{"acct": "%s"}' % PlantedGuard.PLANT
    db = FakeDB({"t_test": _table(extra=plant)})
    code, tot = da.run_archive(db, root, _plan(), PlantedGuard(), 60, "r1", say=lambda *a: None,
                               now=_night)
    assert code == da.EXIT_OK and sorted(tot["guard_columns"]) == ["t_test.blob", "t_test.note"]
    cols, _rows = da.read_day(da.file_path(root, "t_test", date(2026, 11, 3)))
    assert "note" not in cols and "blob" not in cols


def test_a_day_written_before_a_column_was_dropped_is_written_again_without_it(root, monkeypatch):
    def plant(r, d, j):
        if d == date(2026, 11, 4) and j == 1:
            r["note"] = "statement " + PlantedGuard.PLANT
    db = FakeDB({"t_test": _table(extra=plant)})
    first = [dict(_plan()[0], _last="2026-11-03")]    # an earlier run's chunk: no hit in it
    da.run_archive(db, root, first, PlantedGuard(), 60, "r0", say=lambda *a: None, now=_night)
    da.run_archive(db, root, _plan(), PlantedGuard(), 60, "r1", say=lambda *a: None, now=_night)
    early = date(2026, 11, 2)
    assert "note" in da.read_day(da.file_path(root, "t_test", early))[0]     # written before the hit
    assert early not in da.current_days(root, "t_test")
    code, tot = da.run_archive(db, root, _plan(), PlantedGuard(), 60, "r2", say=lambda *a: None,
                               now=_night)
    assert code == da.EXIT_OK and tot["VERIFIED"] == 2                      # 11-02 and 11-03 again
    for d in (early, date(2026, 11, 3), date(2026, 11, 4)):
        assert "note" not in da.read_day(da.file_path(root, "t_test", d))[0]
        assert d in da.current_days(root, "t_test")


def test_status_marks_a_table_archived_without_some_columns_r1632(root, monkeypatch):
    # R-IV.1632(b): ready means the rows can go -- not that every column is on a drive
    _archived(root, monkeypatch)
    led = da.read_tsv(os.path.join(root, "ledger.tsv"))
    partial = dict(led[0], archived_utc="2026-12-10T03:00:00Z", run="r9", excluded="a_col,b_col")
    da._append(os.path.join(root, "ledger.tsv"), da.LEDGER_COLS, partial)
    st = da.purge_status(root, now=_night)["t_test"]
    assert st["partial"] == {"a_col,b_col"}
    lines = []
    da.print_status(root, say=lines.append, now=_night)
    assert any("PARTIAL" in x and "a_col, b_col" in x for x in lines)


def test_status_has_no_partial_mark_when_every_column_was_archived_r1632(root, monkeypatch):
    _archived(root, monkeypatch)
    st = da.purge_status(root, now=_night)["t_test"]
    assert "partial" not in st
    lines = []
    da.print_status(root, say=lines.append, now=_night)
    assert not any("PARTIAL" in x for x in lines)
