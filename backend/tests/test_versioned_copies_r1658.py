"""R-IV.1658(f): nothing a nightly copy replaces is lost.

(A) The mirror moves the old copy of a changed file to mirror\\replaced\\<run> before the new one takes
its place. (B) A day Postgres changed after it was archived is archived again under a dated name beside
the first file. Temporary folders and a fake database only; nothing touches F:, D: or Railway.
"""
import json
import os
from datetime import date, datetime, timezone

import pytest

from tests.test_db_archive_b29 import (  # noqa: F401
    FakeDB, NoGuard, PlantedGuard, _archived, _night, _plan, _table, _tables, da, pm, root)
from tests.test_pandora_drive_mirror_r1614 import _run, _tree, world  # noqa: F401

quiet = lambda *a: None  # noqa: E731


def _runs(drive):
    out = []
    for p in sorted((drive / "mirror" / "runs").glob("*.tsv")):
        lines = p.read_text(encoding="utf-8").splitlines()
        cols = lines[0].split("\t")
        out.append([dict(zip(cols, ln.split("\t"))) for ln in lines[1:]])
    return out


def _again(monkeypatch, drive, rlist, last, run_no):
    """A run with an id of its own (the script's ids go by the second)."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 28, 21, 0, run_no, tzinfo=timezone.utc)
    monkeypatch.setattr(pm, "datetime", Clock)
    code, lines = _run(drive, rlist, last)
    return code, json.loads(last.read_text(encoding="utf-8")), "20261228T2100%02dZ" % run_no


# ── (A) the mirror ───────────────────────────────────────────────────────────────────────────

def test_the_old_copy_is_kept_and_the_run_says_where(world, monkeypatch):
    src, frozen, drive, rlist, last = world
    code, s, _ = _again(monkeypatch, drive, rlist, last, 1)
    assert code == pm.EXIT_VERIFIED and (s["kept_files"], s["kept_bytes"]) == (0, 0)
    old = (drive / "exports" / "MANIFEST.tsv").read_bytes()
    (src / "MANIFEST.tsv").write_bytes(b"kind\tpath\nmore\n")
    (src / "bars1d" / "SPY.parquet").write_bytes(b"BARS")                      # the same size, new bytes
    code, s, run = _again(monkeypatch, drive, rlist, last, 2)
    assert code == pm.EXIT_VERIFIED and s["copied"] == 2
    assert (s["kept_files"], s["kept_bytes"]) == (2, len(old) + 4)
    kept = drive / "mirror" / "replaced" / run / "exports"
    assert (kept / "MANIFEST.tsv").read_bytes() == old and (kept / "bars1d" / "SPY.parquet").read_bytes() == b"bars"
    assert (drive / "exports" / "MANIFEST.tsv").read_bytes() == b"kind\tpath\nmore\n"
    rows = {r["path"]: r for r in _runs(drive)[1]}
    assert rows["MANIFEST.tsv"]["kept_at"] == os.path.join("mirror", "replaced", run, "exports", "MANIFEST.tsv")
    assert (drive / rows["MANIFEST.tsv"]["kept_at"]).exists()
    assert rows[os.path.join("darkpool", "AAPL", "202612.parquet")]["kept_at"] == ""


def test_every_run_keeps_its_own_and_an_unchanged_night_keeps_none(world, monkeypatch):
    src, frozen, drive, rlist, last = world
    _again(monkeypatch, drive, rlist, last, 1)
    for n in (2, 3):
        (src / "MANIFEST.tsv").write_bytes(b"v%d" % n)
        _again(monkeypatch, drive, rlist, last, n)
    code, s, _ = _again(monkeypatch, drive, rlist, last, 4)
    assert s["kept_files"] == 0 and code == pm.EXIT_VERIFIED
    held = sorted(p.read_bytes() for p in (drive / "mirror" / "replaced").rglob("*") if p.is_file())
    assert held == [b"kind\tpath\n", b"v2"]
    assert s["only_on_drive"] == 0                                             # replaced\ is outside every mirrored tree


def test_a_run_cut_off_between_the_two_renames_loses_nothing(world, monkeypatch):
    src, frozen, drive, rlist, last = world
    _again(monkeypatch, drive, rlist, last, 1)
    (src / "MANIFEST.tsv").write_bytes(b"new")
    real = os.replace

    def cut(a, b):
        if str(b).endswith("MANIFEST.tsv"):
            raise OSError("the drive went away")
        return real(a, b)
    monkeypatch.setattr(pm.os, "replace", cut)
    code, _, run = _again(monkeypatch, drive, rlist, last, 2)
    assert code == pm.EXIT_INCOMPLETE and not (drive / "exports" / "MANIFEST.tsv").exists()
    assert (drive / "mirror" / "replaced" / run / "exports" / "MANIFEST.tsv").read_bytes() == b"kind\tpath\n"
    monkeypatch.setattr(pm.os, "replace", real)
    code, _, _ = _again(monkeypatch, drive, rlist, last, 3)
    assert code == pm.EXIT_VERIFIED and (drive / "exports" / "MANIFEST.tsv").read_bytes() == b"new"


def test_the_archives_day_files_are_the_one_exception(tmp_path, monkeypatch):
    arch, drive, last = tmp_path / "F" / "pandora-db-archive", tmp_path / "D", tmp_path / "last.json"
    drive.mkdir()
    _tree(arch, {"ledger.tsv": b"one\n", "signals/2026/2026-12-01.parquet": b"with the column"})
    rlist = [pm.Route(str(arch), "db-archive")]
    _again(monkeypatch, drive, rlist, last, 1)
    _tree(arch, {"ledger.tsv": b"one\ntwo\n", "signals/2026/2026-12-01.parquet": b"without"})
    code, s, run = _again(monkeypatch, drive, rlist, last, 2)
    assert code == pm.EXIT_VERIFIED and s["copied"] == 2 and s["kept_files"] == 1
    kept = [p.name for p in (drive / "mirror" / "replaced").rglob("*") if p.is_file()]
    assert kept == ["ledger.tsv"]
    assert (drive / "db-archive" / "signals" / "2026" / "2026-12-01.parquet").read_bytes() == b"without"


def test_a_ledger_from_before_gets_the_new_columns(world, monkeypatch):
    src, frozen, drive, rlist, last = world
    old = pm.LEDGER_COLS[:-2]
    led = drive / "mirror" / "ledger.tsv"
    led.parent.mkdir(parents=True)
    led.write_text("\t".join(old) + "\n" + "\t".join(["x"] * len(old)) + "\n", encoding="utf-8", newline="\n")
    _again(monkeypatch, drive, rlist, last, 1)
    lines = [ln.split("\t") for ln in led.read_text(encoding="utf-8").splitlines()]
    assert lines[0] == list(pm.LEDGER_COLS) and len(lines) == 3
    assert all(len(ln) == len(pm.LEDGER_COLS) for ln in lines) and lines[1][-2:] == ["", ""] and lines[2][-2:] == ["0", "0"]
    before = led.read_bytes()
    _again(monkeypatch, drive, rlist, last, 2)
    assert led.read_bytes().startswith(before)                                  # from then on only appended to


# ── (B) the archive ──────────────────────────────────────────────────────────────────────────

D3 = date(2026, 11, 3)


def _changed(root, monkeypatch, value="99"):
    db = _archived(root, monkeypatch)
    next(r for r in db.tables["t_test"]["rows"] if r["ts"].startswith("2026-11-03"))["val"] = value
    da.recheck(db, root, "rc", None, now=_night, say=quiet)
    return db


def _again_b(db, root, guard=None, now=_night, **kw):
    return da.rearchive(db, root, guard or NoGuard(), 60, "r2", say=quiet, now=now, **kw)


def test_a_changed_day_is_written_beside_the_first_copy(root, monkeypatch):
    db = _changed(root, monkeypatch)
    first = da.file_path(root, "t_test", D3)
    before = open(first, "rb").read()
    code, tot = _again_b(db, root)
    assert code == da.EXIT_OK and tot["VERIFIED"] == 1 and tot["fewer_rows"] == [] and tot["left"] == 0
    assert open(first, "rb").read() == before
    line = da.verified(root, "t_test")[D3]
    assert line["path"] == os.path.join("t_test", "2026", "2026-11-03.asof-2026-12-11.parquet")
    _, rows = da.read_day(os.path.join(root, line["path"]))
    assert "99" in {r[2] for r in rows}
    # the other two days, unchanged, were not read again, and neither run asks for this one now
    assert da.changed_days(root) == [] and _again_b(db, root)[1]["VERIFIED"] == 0


def test_the_new_version_has_a_recheck_of_its_own_and_may_be_followed(root, monkeypatch):
    db = _changed(root, monkeypatch)
    monkeypatch.setattr(da, "_utc", lambda: "2026-12-11T03:00:00Z")
    _again_b(db, root)
    monkeypatch.setattr(da, "_utc", lambda: "2026-12-19T03:00:00Z")
    later = lambda: datetime(2026, 12, 19, 3, 0, tzinfo=timezone.utc)  # noqa: E731
    next(r for r in db.tables["t_test"]["rows"] if r["ts"].startswith("2026-11-03"))["val"] = "100"
    _, tally = da.recheck(db, root, "rc2", None, now=later, say=quiet)
    assert tally["DB_CHANGED"] == 1 and tally["MATCH"] == 0
    _again_b(db, root, now=later)
    names = sorted(n for n in os.listdir(os.path.join(root, "t_test", "2026")) if n.startswith("2026-11-03"))
    assert names == ["2026-11-03.asof-2026-12-11.parquet", "2026-11-03.asof-2026-12-19.parquet", "2026-11-03.parquet"]


def test_a_taken_name_is_never_written_over(root):
    p = da.version_path(root, "t_test", D3, date(2026, 12, 11))
    os.makedirs(os.path.dirname(p))
    open(p, "wb").close()
    assert da.version_path(root, "t_test", D3, date(2026, 12, 11)).endswith("2026-11-03.asof-2026-12-11-2.parquet")


def test_a_day_that_is_gone_or_has_fewer_rows_is_not_taken(root, monkeypatch):
    db = _changed(root, monkeypatch)
    db.tables["t_test"]["rows"] = [r for r in db.tables["t_test"]["rows"] if r["id"] != "4"]      # one of the day's two
    lines = len(da.read_tsv(os.path.join(root, "ledger.tsv")))
    code, tot = _again_b(db, root)
    assert code == da.EXIT_OK and tot["VERIFIED"] == 0 and tot["fewer_rows"] == ["t_test 2026-11-03"]
    db.tables["t_test"]["rows"] = [r for r in db.tables["t_test"]["rows"] if not r["ts"].startswith("2026-11-03")]
    assert _again_b(db, root)[1]["fewer_rows"] == ["t_test 2026-11-03"]                           # gone since: the same
    assert len(da.read_tsv(os.path.join(root, "ledger.tsv"))) == lines
    assert os.listdir(os.path.join(root, "t_test", "2026")).count("2026-11-03.parquet") == 1


def test_a_gone_day_is_not_on_the_list(root, monkeypatch):
    db = _archived(root, monkeypatch)
    db.tables["t_test"]["rows"] = [r for r in db.tables["t_test"]["rows"] if not r["ts"].startswith("2026-11-03")]
    da.recheck(db, root, "rc", None, now=_night, say=quiet)
    assert da.changed_days(root) == []


def test_the_guard_reads_the_new_version_too(root, monkeypatch):
    db = _changed(root, monkeypatch)
    next(r for r in db.tables["t_test"]["rows"] if r["ts"].startswith("2026-11-03"))["note"] = "x " + PlantedGuard.PLANT
    code, tot = _again_b(db, root, guard=PlantedGuard())
    assert code == da.EXIT_OK and tot["guard_columns"] == ["t_test.note"]
    cols, _ = da.read_day(os.path.join(root, da.verified(root, "t_test")[D3]["path"]))
    assert "note" not in cols


def test_a_mismatch_leaves_the_good_file_under_its_name(root, monkeypatch):
    """The fault found on 12-24: written over the same path, a file that did not match took the good
    one's name first and was set aside after."""
    db = _archived(root, monkeypatch)
    path = da.file_path(root, "t_test", D3)
    good = open(path, "rb").read()
    da.add_guard_exclusion(root, "t_test", "note")                              # so the day is written over, by design
    db.corrupt_hash.add(("t_test", D3))
    code, _ = da.run_archive(db, root, _plan(), NoGuard(), 60, "r2", say=quiet, now=_night)
    assert code == da.EXIT_MISMATCH
    assert open(path, "rb").read() == good and os.path.exists(path + ".mismatch")


def test_it_stops_at_its_time_budget_and_says_how_many_are_left(root, monkeypatch):
    db = _archived(root, monkeypatch)
    for r in db.tables["t_test"]["rows"]:
        r["val"] = "7"
    da.recheck(db, root, "rc", None, now=_night, say=quiet)
    ticks = iter([0, 0, 10_000])
    _, tot = _again_b(db, root, clock=lambda: next(ticks))
    assert tot["VERIFIED"] == 1 and tot["left"] == 2 and tot["stopped"] == "time budget"


@pytest.mark.parametrize("flag", ["--rearchive"])
def test_the_command_takes_the_minutes(monkeypatch, tmp_path, flag):
    import f_lock
    seen = {}
    monkeypatch.setattr(da, "ROOT", str(tmp_path / "x" / "arch"))
    monkeypatch.setattr(da, "LAST_RUN", str(tmp_path / "last.json"))
    monkeypatch.setattr(da, "in_market_window", lambda now=None: False)
    monkeypatch.setattr(da, "load_guard", lambda: NoGuard())
    monkeypatch.setattr(da, "connect", lambda: FakeDB({}))
    monkeypatch.setattr(da, "measure", lambda conn: [])
    monkeypatch.setattr(f_lock, "acquire", lambda *a, **k: "t")
    monkeypatch.setattr(f_lock, "release", lambda *a, **k: None)
    monkeypatch.setattr(da, "rearchive", lambda conn, root, matcher, minutes, run: seen.update(minutes=minutes) or (0, {"VERIFIED": 0}))
    (tmp_path / "x").mkdir()
    assert da.main([flag, "--minutes", "12"]) == 0 and seen == {"minutes": 12.0}
