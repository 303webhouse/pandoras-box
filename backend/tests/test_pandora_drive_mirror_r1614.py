"""R-IV.1614(d)3: the Pandora drive is found by its identity file, and the mirror is one way.

pandora_drive.find_root:
  * answers only with a folder whose PANDORA_DRIVE.json carries the id;
  * never creates the root, never falls back to another drive, refuses two drives with one id;
  * a probe that hangs past the deadline counts as absent (a sleeping or dead USB letter).
pandora_mirror:
  * copies every file with SHA-256 on both sides; a second run copies nothing;
  * a file that changed on the source is copied again;
  * a file missing from the source is listed ONLY_ON_DRIVE and never deleted;
  * the reserve sets go to reserves\\ and are left out of exports\\;
  * the source is never written; a missing source root is INCOMPLETE, a missing drive exit 3
    with nothing written; a read-back that differs is MISMATCH, exit 1.
Every row here is made up, in pytest's tmp_path. Nothing touches D:, F: or C:\\lane-state.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import pandora_drive as pd_  # noqa: E402
import pandora_mirror as pm  # noqa: E402


# ---------------------------------------------------------------- pandora_drive

def _fake_probe(table):
    def probe(letter, out):
        out[letter] = table.get(letter)
    return probe


def test_find_root_answers_only_the_letter_with_the_id():
    probe = _fake_probe({"D": None, "E": {"drive_id": "other"}, "G": {"drive_id": pd_.DRIVE_ID}})
    assert pd_.find_root(letters="DEG", wait_s=2, probe=probe) == "G:\\pandora"


def test_find_root_no_id_anywhere_is_drive_not_found():
    probe = _fake_probe({"D": {"drive_id": "other"}, "F": {"something": 1}})
    with pytest.raises(pd_.DriveNotFound, match="DRIVE_NOT_FOUND"):
        pd_.find_root(letters="DF", wait_s=2, probe=probe)


def test_find_root_refuses_two_drives_with_one_id():
    probe = _fake_probe({"D": {"drive_id": pd_.DRIVE_ID}, "E": {"drive_id": pd_.DRIVE_ID}})
    with pytest.raises(pd_.DriveNotFound, match="2 drives"):
        pd_.find_root(letters="DE", wait_s=2, probe=probe)


def test_a_probe_that_hangs_counts_as_absent():
    gate = threading.Event()

    def probe(letter, out):
        if letter == "H":
            gate.wait(10)           # a dead letter: never answers inside the deadline
            out[letter] = {"drive_id": pd_.DRIVE_ID}
        else:
            out[letter] = None
    try:
        with pytest.raises(pd_.DriveNotFound):
            pd_.find_root(letters="DH", wait_s=0.3, probe=probe)
    finally:
        gate.set()


def test_c_is_never_a_candidate():
    assert "C" not in pd_.candidate_letters()
    assert "D" in pd_.candidate_letters()


def test_read_identity_tolerates_garbage(tmp_path):
    p = tmp_path / "id.json"
    p.write_text("not json", encoding="utf-8")
    assert pd_.read_identity(str(p)) is None
    p.write_text("[1, 2]", encoding="utf-8")
    assert pd_.read_identity(str(p)) is None
    assert pd_.read_identity(str(tmp_path / "absent.json")) is None


def test_find_root_never_creates_anything(tmp_path, monkeypatch):
    # The real probe on a path that does not exist must not make it exist.
    target = tmp_path / "nowhere"
    monkeypatch.setattr(pd_, "_id_path", lambda letter: str(target / "pandora" / pd_.ID_FILE))
    with pytest.raises(pd_.DriveNotFound):
        pd_.find_root(letters="Q", wait_s=2)
    assert not target.exists()


def test_main_exit_3_when_no_drive(monkeypatch, capsys):
    def boom(**kw):
        raise pd_.DriveNotFound("DRIVE_NOT_FOUND: test")
    monkeypatch.setattr(pd_, "find_root", boom)
    assert pd_.main([]) == pd_.EXIT_DRIVE_NOT_FOUND
    assert "DRIVE_NOT_FOUND" in capsys.readouterr().out


# ---------------------------------------------------------------- pandora_mirror

def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _tree(root: Path, files: dict):
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def _snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def world(tmp_path):
    src = tmp_path / "F" / "pandora-data"
    frozen = tmp_path / "C" / "pandora-archive"
    drive = tmp_path / "D" / "pandora"
    drive.mkdir(parents=True)
    _tree(src, {
        "MANIFEST.tsv": b"kind\tpath\n",
        "darkpool/AAPL/202612.parquet": b"A" * 5000,
        "bars1d/SPY.parquet": b"bars",
        "bars1m_polygon_reserve/SPY.parquet": b"reserve-1",
        "stable_metrics_archive/x.parquet": b"sma",
        "iv_snapshots_reserve_20260925_20261009/a.parquet": b"iv",
    })
    _tree(frozen, {"bars-r1603/SHA256SUMS": b"abc  x\n", "bars-r1603/x.parquet": b"frozen"})
    (src / "empty_dir").mkdir()
    rlist = pm.routes(f_data=str(src), frozen=[(str(frozen), r"frozen\pandora-archive")],
                      db_archive=None)
    last = tmp_path / "last.json"
    return src, frozen, drive, rlist, last


def _run(drive, rlist, last, say=None):
    lines = []
    code = pm.run(find_root=lambda: str(drive), route_list=rlist, lock=False,
                  last_run=str(last), say=say or lines.append)
    return code, lines


def test_routes_send_reserves_to_reserves_and_out_of_exports(world):
    src, frozen, drive, rlist, last = world
    dests = [r.dest for r in rlist]
    assert dests[0] == "exports"
    assert "reserves\\bars1m_polygon_reserve" in dests
    assert "reserves\\stable_metrics_archive" in dests
    assert "reserves\\iv_snapshots_reserve_20260925_20261009" in dests
    code, _ = _run(drive, rlist, last)
    assert code == pm.EXIT_VERIFIED
    assert (drive / "exports" / "darkpool" / "AAPL" / "202612.parquet").read_bytes() == b"A" * 5000
    assert not (drive / "exports" / "bars1m_polygon_reserve").exists()
    assert not (drive / "exports" / "stable_metrics_archive").exists()
    assert (drive / "reserves" / "bars1m_polygon_reserve" / "SPY.parquet").read_bytes() == b"reserve-1"
    assert (drive / "frozen" / "pandora-archive" / "bars-r1603" / "x.parquet").read_bytes() == b"frozen"
    assert (drive / "exports" / "empty_dir").is_dir()


def test_every_file_hashed_both_sides_and_second_run_copies_nothing(world):
    src, frozen, drive, rlist, last = world
    code, _ = _run(drive, rlist, last)
    assert code == pm.EXIT_VERIFIED
    s1 = json.loads(last.read_text(encoding="utf-8"))
    assert s1["files"] == 8 and s1["copied"] == 8 and s1["mismatch"] == 0
    run_tsv = drive / "mirror" / "runs" / (s1["run"] + ".tsv")
    rows = [l.split("\t") for l in run_tsv.read_text(encoding="utf-8").splitlines()[1:]]
    for r in rows:
        assert r[6] == "COPIED" and r[3] == r[4] and len(r[3]) == 64
    code, _ = _run(drive, rlist, last)
    s2 = json.loads(last.read_text(encoding="utf-8"))
    assert code == pm.EXIT_VERIFIED and s2["copied"] == 0 and s2["same"] == 8
    ledger = (drive / "mirror" / "ledger.tsv").read_text(encoding="utf-8").splitlines()
    assert ledger[0].split("\t") == list(pm.LEDGER_COLS) and len(ledger) == 3


def test_the_source_is_never_written(world):
    src, frozen, drive, rlist, last = world
    before = _snapshot(src), _snapshot(frozen)
    _run(drive, rlist, last)
    _run(drive, rlist, last)
    assert (_snapshot(src), _snapshot(frozen)) == before


def test_a_changed_source_file_is_copied_again(world):
    src, frozen, drive, rlist, last = world
    _run(drive, rlist, last)
    (src / "bars1d" / "SPY.parquet").write_bytes(b"BARS")          # same size, new bytes
    (src / "MANIFEST.tsv").write_bytes(b"kind\tpath\nmore\n")       # new size
    code, _ = _run(drive, rlist, last)
    s = json.loads(last.read_text(encoding="utf-8"))
    assert code == pm.EXIT_VERIFIED and s["copied"] == 2
    assert (drive / "exports" / "bars1d" / "SPY.parquet").read_bytes() == b"BARS"
    assert _sha(drive / "exports" / "MANIFEST.tsv") == _sha(src / "MANIFEST.tsv")


def test_a_file_gone_from_the_source_is_listed_never_deleted(world):
    src, frozen, drive, rlist, last = world
    _run(drive, rlist, last)
    (src / "bars1d" / "SPY.parquet").unlink()
    code, _ = _run(drive, rlist, last)
    s = json.loads(last.read_text(encoding="utf-8"))
    assert code == pm.EXIT_VERIFIED and s["only_on_drive"] == 1
    assert (drive / "exports" / "bars1d" / "SPY.parquet").read_bytes() == b"bars"
    rows = (drive / "mirror" / "runs" / (s["run"] + ".tsv")).read_text(encoding="utf-8")
    assert "bars1d\\SPY.parquet\t\t\t\tnone\tONLY_ON_DRIVE" in rows.replace("/", "\\")


def test_a_missing_drive_writes_nothing_and_exits_3(world, tmp_path):
    src, frozen, drive, rlist, last = world
    def gone():
        raise pm.pandora_drive.DriveNotFound("DRIVE_NOT_FOUND: test")
    lines = []
    code = pm.run(find_root=gone, route_list=rlist, lock=False, last_run=str(last), say=lines.append)
    assert code == pm.EXIT_DRIVE_NOT_FOUND
    assert any("mirror skipped: DRIVE_NOT_FOUND" in l for l in lines)
    assert not any(drive.iterdir()) and not last.exists()


def test_a_missing_source_root_is_incomplete_but_the_rest_is_mirrored(world, tmp_path):
    src, frozen, drive, rlist, last = world
    rlist = rlist + [pm.Route(str(tmp_path / "absent"), r"frozen\absent")]
    code, _ = _run(drive, rlist, last)
    s = json.loads(last.read_text(encoding="utf-8"))
    assert code == pm.EXIT_INCOMPLETE and s["routes_missing"] == [r"frozen\absent"]
    assert s["copied"] == 8


def test_a_read_back_that_differs_is_mismatch_exit_1(world, monkeypatch):
    src, frozen, drive, rlist, last = world
    real = pm.sha256_file

    def lying(path):
        h = real(path)
        if str(drive) in path and path.endswith("SPY.parquet") and "bars1d" in path:
            return "0" * 64
        return h
    monkeypatch.setattr(pm, "sha256_file", lying)
    code, _ = _run(drive, rlist, last)
    s = json.loads(last.read_text(encoding="utf-8"))
    assert code == pm.EXIT_MISMATCH and s["mismatch"] == 1


def test_a_lock_held_by_another_job_is_exit_6(world, monkeypatch, tmp_path):
    import f_lock
    src, frozen, drive, rlist, last = world
    lock_path = tmp_path / "f.lock"
    monkeypatch.setattr(f_lock, "LOCK_PATH", str(lock_path))
    held = f_lock.acquire("f_export_gate", say=lambda *a: None)
    try:
        monkeypatch.setattr(f_lock, "DEFAULT_WAIT_S", 0)
        lines = []
        code = pm.run(find_root=lambda: str(drive), route_list=rlist, lock=True,
                      last_run=str(last), say=lines.append)
        assert code == pm.EXIT_F_LOCKED
        assert any("F_LOCKED" in l for l in lines)
        assert not (drive / "exports").exists()
    finally:
        f_lock.release(held, say=lambda *a: None)


def test_the_mirror_takes_and_releases_the_f_lock(world, monkeypatch, tmp_path):
    import f_lock
    src, frozen, drive, rlist, last = world
    lock_path = tmp_path / "f.lock"
    monkeypatch.setattr(f_lock, "LOCK_PATH", str(lock_path))
    seen = {}
    real = pm.mirror_route

    def spy(route, root, rows, run):
        seen.setdefault("held", json.loads(lock_path.read_text(encoding="utf-8"))["holder"])
        return real(route, root, rows, run)
    monkeypatch.setattr(pm, "mirror_route", spy)
    code = pm.run(find_root=lambda: str(drive), route_list=rlist, lock=True,
                  last_run=str(last), say=lambda *a: None)
    assert code == pm.EXIT_VERIFIED and seen["held"] == "pandora_mirror"
    assert not lock_path.exists()
