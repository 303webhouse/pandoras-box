"""R-IV.1634(c)3, R-IV.1653(e)6 -- the redacted archive of position_sync_audit's two states.

Over the same fake read-only connection as build 29's tests; here it answers regexp_replace the way
Postgres does (the pattern was proved in Postgres itself on made-up text, 2026-12-24). Made-up rows.
"""
import json
import re
from datetime import date, timedelta

import pytest

from tests import test_db_archive_b29 as b29
from tests.test_db_archive_b29 import NoGuard, PlantedGuard, _night, da

VIEW, SOURCE = "position_sync_audit_state", "position_sync_audit"
ID = PlantedGuard.PLANT                                  # an invented digit string, never a real number


class Cur(b29.FakeCur):
    def execute(self, sql, params=()):
        if sql.startswith("SELECT min("):
            self.out = [(min(date.fromisoformat(r["executed_at"][:10]) for r in self.db.tables[SOURCE]["rows"]),)]
            return
        super().execute(sql, params)
        if "regexp_replace(" not in sql:
            return
        pattern = re.search(r"regexp_replace\(\"[a-z_]+\"::text, '(.+?)', '\"\\1\"", sql).group(1)
        fix = lambda v: None if v is None else re.sub(pattern, '"\\1": "%s"' % da.REMOVED, v)   # noqa: E731
        t = self.db.tables[SOURCE]
        if "md5(string_agg" in sql:
            by = {}
            lo, hi = (date.fromisoformat(p) for p in params)
            for r in sorted(t["rows"], key=lambda r: r["id"]):
                d = date.fromisoformat(r["executed_at"][:10])
                if lo <= d < hi:
                    by.setdefault(d, []).append((r["id"], fix(r["before_state"]), fix(r["after_state"])))
            self.out = [(d, len(v), da.day_md5(v)) for d, v in sorted(by.items())]
        else:
            self.out = [r[:-2] + tuple(fix(v) for v in r[-2:]) for r in self.out]


class DB(b29.FakeDB):
    def cursor(self, name=None):
        return Cur(self)


def _db(before=None, after=None, days=3):
    rows, start = [], date(2026, 11, 2)
    for i in range(days * 2):
        d = start + timedelta(days=i // 2)
        rows.append({"id": "%03d" % i, "executed_at": d.isoformat() + " 15:00:00+00", "csv_paths": "C:/x/%s.csv" % ID,
                     "before_state": json.dumps(before or {"account": ID, "mark": 1.5, "legs": [{"account": 7, "qty": 1}]}),
                     "after_state": None if i % 2 else json.dumps(after or {"account": "NAME", "mark": 1.6})})
    return DB({SOURCE: {"cols": [("id", "bigint"), ("executed_at", "timestamptz"), ("csv_paths", "text"),
                                 ("before_state", "jsonb"), ("after_state", "jsonb")],
                        "pk": ["id"], "part": "executed_at", "rows": rows}})


def _run(root, db, guard=None):
    plan = [{"table": VIEW, "partition": da.TABLES[VIEW], "first_day": "2026-11-02", "_last": "2026-11-04"}]
    return da.run_archive(db, root, plan, guard or PlantedGuard(), 5, "run", say=lambda *a: None, now=_night)


@pytest.fixture
def root(tmp_path):
    return str(tmp_path / "db-archive")


def test_the_two_states_are_kept_without_the_account_and_verified_both_ways(root):
    code, totals = _run(root, _db())
    assert code == da.EXIT_OK and totals["VERIFIED"] == 3 and totals["MISMATCH"] == 0
    cols, rows = da.read_day(da.file_path(root, VIEW, date(2026, 11, 2)))
    assert cols == ["id", "before_state", "after_state"] and len(rows) == 2
    first = json.loads(rows[0][1])
    assert first == {"account": "[removed]", "mark": 1.5, "legs": [{"account": "[removed]", "qty": 1}]}
    assert rows[1][2] is None and ID not in str(rows)


def test_the_ledger_names_the_removed_keys_and_the_status_says_partial(root):
    _run(root, _db())
    lines = [r for r in da.read_tsv(root + "/ledger.tsv") if r["table"] == VIEW]
    assert {r["excluded"] for r in lines} == {"keys:account"} and {r["columns"] for r in lines} == {"3"}
    assert da.purge_status(root, now=_night)[VIEW]["partial"] == {"keys:account"}


def test_it_sits_beside_the_first_archive_and_reads_the_same_table(root):
    db = _db()
    _run(root, db)
    assert da.file_path(root, VIEW, date(2026, 11, 2)) != da.file_path(root, SOURCE, date(2026, 11, 2))
    read = [s for s in db.statements if s.startswith(("SELECT d", "/*"))]
    assert read and all('FROM "%s"' % SOURCE in s and "csv_paths" not in s for s in read)
    assert VIEW not in " ".join(db.statements)              # there is no such table to read


def test_a_number_under_another_key_stops_the_run_and_writes_nothing(root):
    with pytest.raises(da.GuardHit):
        _run(root, _db(before={"account": "NAME", "note": "acct " + ID}))
    assert da.guard_exclusions(root) == {} and da.verified(root, VIEW) == {}


def test_discover_names_that_key_and_never_the_value(root):
    said = []
    db = _db(before={"account": ID, "note": "acct " + ID, "deep": [{"ref": ID}]})
    found = da.discover(db, VIEW, PlantedGuard(), 5, say=said.append, now=_night)
    assert found == {"before_state.note": 6, "before_state.ref": 6}
    assert ID not in " ".join(said) and "account" not in str(found)


def test_an_object_under_a_removed_key_is_caught_by_the_parse(root):
    with pytest.raises(da.NotRedacted):
        _run(root, _db(before={"account": {"name": "NAME"}, "mark": 1}), guard=NoGuard())
    assert da.verified(root, VIEW) == {}


@pytest.mark.parametrize("value", ["plain", 'a "quoted" one', "back\\slash", "with, comma } and ]", "", 12, -1.5e3, True, None])
def test_every_kind_of_plain_value_is_replaced_and_the_rest_is_left(value):
    text = json.dumps({"account": value, "account_type": "keep", "z": 'the words "account": "x" in a note'})
    out = json.loads(re.sub(da.redact_pattern(("account",)), '"\\1": "%s"' % da.REMOVED, text))
    assert out == {"account": da.REMOVED, "account_type": "keep", "z": 'the words "account": "x" in a note'}


def test_a_key_that_is_not_a_plain_name_is_refused():
    for bad in ("", "a|b", "a'b", "A"):
        with pytest.raises(ValueError):
            da.redact_pattern((bad,))
    with pytest.raises(ValueError):
        da.redact_pattern(())


def test_the_other_archives_read_exactly_as_before():
    for table, part in da.TABLES.items():
        if table not in da.VIEWS:
            sql = da.day_hash_sql(table, part, ["a", "b"], ["a"]) + da.batch_sql(table, ["a", "b"], ["a"], 2)
            assert "regexp_replace" not in sql and '"b"::text' in sql and 'FROM "%s"' % table in sql
