"""R-IV.1559(b), build 5: the nightly export's gate, its F: write lock, and its read-back check.

1. The gate records a run as exported only when the export ended with 0 or 2. A crash (any
   other code) records nothing, says so, writes an error job record, and the next tick runs it
   again. The state file carries `status`, the real mismatch count and the exit code apart.
   RUN_IN_PROGRESS no longer shares 2 with the export's "read-back disagrees".
2. One lock file around the writes to F:, taken by the gate and by the bars task, with a wait,
   naming its holder (name, pid, start time) to whoever waits.
3. f_export's read-back check: a holiday is NOT A SESSION; slots after an early close are not
   checked; a daily-bar gap on the run's own unfinished day does not fail; acknowledged holes
   are printed every night and do not fail. The dates come from the one market calendar.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import types
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

_REPO = Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import f_lock  # noqa: E402


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, str(_REPO / rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def lockpath(tmp_path, monkeypatch):
    p = str(tmp_path / "f_drive_write.lock")
    monkeypatch.setattr(f_lock, "LOCK_PATH", p)
    monkeypatch.setattr(f_lock, "POLL_S", 0.01)
    return p


# ── 2. the lock ────────────────────────────────────────────────────────────────────────────

def test_the_lock_names_its_holder_and_is_released_by_it(lockpath):
    tok = f_lock.acquire("job_a", say=lambda m: None)
    held = json.load(open(lockpath, encoding="utf-8"))
    assert held["holder"] == "job_a" and held["pid"] == os.getpid() and held["started_utc"]
    f_lock.release(tok, say=lambda m: None)
    assert not os.path.exists(lockpath)


def test_a_second_job_waits_names_the_holder_then_gives_up(lockpath):
    tok = f_lock.acquire("job_a", say=lambda m: None)
    said = []
    with pytest.raises(f_lock.LockBusy) as ei:
        f_lock.acquire("job_b", wait_s=0.05, say=said.append)
    assert any("job_b" in m and "waits" in m and "job_a (pid %d, since " % os.getpid() in m
               for m in said), said
    assert "job_a" in str(ei.value)
    f_lock.release(tok, say=lambda m: None)


def test_release_never_removes_another_holders_lock(lockpath):
    tok = f_lock.acquire("job_a", say=lambda m: None)
    f_lock.release({"token": "not-mine"}, say=lambda m: None)
    assert os.path.exists(lockpath)
    f_lock.release(tok, say=lambda m: None)


def test_a_lock_left_by_a_dead_process_is_taken_over_and_said(lockpath):
    with open(lockpath, "w", encoding="utf-8") as fh:
        json.dump({"holder": "f_export_bars", "pid": 999999, "token": "x",
                   "started_epoch": 0, "started_utc": "then"}, fh)
    said = []
    tok = f_lock.acquire("f_export_gate", wait_s=0, say=said.append, alive=lambda pid: False)
    assert any("taking over" in m and "no longer running" in m for m in said), said
    f_lock.release(tok, say=lambda m: None)


def test_a_very_old_lock_is_stale_even_if_its_pid_seems_alive(lockpath):
    import time
    with open(lockpath, "w", encoding="utf-8") as fh:
        json.dump({"holder": "x", "pid": 1, "token": "t",
                   "started_epoch": time.time() - f_lock.STALE_AFTER_S - 10}, fh)
    tok = f_lock.acquire("y", wait_s=0, say=lambda m: None, alive=lambda pid: True)
    f_lock.release(tok, say=lambda m: None)


def test_pid_alive_tells_a_running_process_from_a_finished_one():
    assert f_lock.pid_alive(os.getpid()) is True
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert f_lock.pid_alive(p.pid) is False


# ── 1. the gate ────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def gate(tmp_path, monkeypatch, lockpath):
    g = _load("_f_export_gate_r1559", "scripts/f_export_gate.py")
    monkeypatch.setattr(g, "STATE", str(tmp_path / "f_export_last_run.json"))
    records = []
    monkeypatch.setattr(g, "_record_job_run",
                        lambda status, **kw: records.append((status, kw)))

    async def ledger():
        return None, (46, 120)
    monkeypatch.setattr(g, "_active_run", ledger)
    real_isdir = os.path.isdir
    monkeypatch.setattr(g.os.path, "isdir",
                        lambda p: True if p in ("F:\\", g.F_ROOT) else real_isdir(p))
    g._records = records
    return g


def _stand_in(tmp_path, monkeypatch, gate, body):
    """Point the gate at a stand-in export script whose body is `body`."""
    script = tmp_path / "stand_in_export.py"
    script.write_text(body, encoding="utf-8")
    real = gate.run_export
    monkeypatch.setattr(gate, "run_export",
                        lambda cmd=None: real([sys.executable, "-B", str(script)]))


def test_a_crashed_export_is_NOT_recorded_and_the_next_tick_retries(gate, tmp_path, monkeypatch,
                                                                    capsys, lockpath):
    _stand_in(tmp_path, monkeypatch, gate, "print('starting')\nraise RuntimeError('mid-run')\n")
    assert gate.main() == gate.EXIT_EXPORT_CRASHED
    out = capsys.readouterr().out
    assert "CRASHED run 46 (exit 1) -- NOT recorded; the next tick retries." in out
    assert "starting" in out                                   # the export's own output passed through
    assert not os.path.exists(gate.STATE)
    assert gate._records[-1][0] == gate.STATUS_ERROR
    assert not os.path.exists(lockpath)                        # the lock is released after a crash

    _stand_in(tmp_path, monkeypatch, gate,
              "print('  read-back mismatches: NONE')\n"
              "print('  >>> MATCH: every in-window date agrees. QUERY\\'s A0 may run.')\n")
    assert gate.main() == gate.EXIT_OK                         # retried, and recorded this time
    st = json.load(open(gate.STATE, encoding="utf-8"))
    assert st["run_id"] == 46 and st["status"] == "exported" and st["exit_code"] == 0
    assert st["mismatches"] == 0 and st["readback_mismatches"] == 0
    assert gate.main() == gate.EXIT_OK and "ALREADY_DONE" in capsys.readouterr().out


def test_an_export_that_finishes_disagreeing_records_the_real_count(gate, tmp_path, monkeypatch):
    _stand_in(tmp_path, monkeypatch, gate,
              "import sys\n"
              "print('  read-back mismatches: 6')\n"
              "print('  >>> on F: all-8 but NOT marked complete in complete.csv: "
              "2026-09-08, 2026-09-14, 2026-09-21')\n"
              "sys.exit(2)\n")
    assert gate.main() == 2
    st = json.load(open(gate.STATE, encoding="utf-8"))
    assert st["status"] == "exported_mismatch" and st["exit_code"] == 2
    assert st["mismatches"] == 3 and st["readback_mismatches"] == 6
    assert gate._records[-1][0] == gate.STATUS_COMPLETED_DEFECTIVE


def test_run_in_progress_no_longer_shares_2_with_the_exports_disagreement():
    g = _load("_f_export_gate_codes", "scripts/f_export_gate.py")
    codes = [g.EXIT_OK, g.EXIT_F_NOT_MOUNTED, g.EXIT_GATE_ERROR, g.EXIT_RUN_IN_PROGRESS,
             g.EXIT_F_LOCKED, g.EXIT_EXPORT_CRASHED]
    assert len(set(codes)) == len(codes) and 2 not in codes
    assert g.EXPORT_FINISHED_CODES == (0, 2)


def test_parse_counts_says_when_the_match_was_not_computed():
    g = _load("_f_export_gate_parse", "scripts/f_export_gate.py")
    c = g.parse_counts(["  QUERY's complete.csv is ABSENT at C:\\x", "  read-back mismatches: 2"])
    assert c["match_mismatches"] is None and "absent" in c["match_basis"]
    assert c["readback_mismatches"] == 2
    c = g.parse_counts(["  >>> MISMATCH: complete per complete.csv but NOT all-8 on F:: 2026-11-03",
                        "  >>> on F: all-8 but NOT marked complete in complete.csv: 2026-09-08"])
    assert c["match_mismatches"] == 2 and c["readback_mismatches"] is None


def test_the_gate_skips_when_the_bars_task_holds_the_lock(gate, tmp_path, monkeypatch, capsys,
                                                         lockpath):
    monkeypatch.setattr(f_lock, "DEFAULT_WAIT_S", 0.05)
    tok = f_lock.acquire("f_export_bars", say=lambda m: None)
    ran = []
    monkeypatch.setattr(gate, "run_export", lambda cmd=None: ran.append(1) or (0, []))
    assert gate.main() == gate.EXIT_F_LOCKED
    out = capsys.readouterr().out
    assert "waits for the F: write lock, held by f_export_bars (pid %d" % os.getpid() in out
    assert not ran and not os.path.exists(gate.STATE)
    assert gate._records[-1][0] == gate.STATUS_SKIPPED and "F_LOCKED" in gate._records[-1][1]["skip_reason"]
    f_lock.release(tok, say=lambda m: None)


def test_the_export_runs_inside_the_lock(gate, tmp_path, monkeypatch, lockpath):
    seen = []

    def fake_run(cmd=None):
        seen.append(json.load(open(lockpath, encoding="utf-8"))["holder"])
        return 0, ["  >>> MATCH: every in-window date agrees."]
    monkeypatch.setattr(gate, "run_export", fake_run)
    assert gate.main() == gate.EXIT_OK
    assert seen == ["f_export_gate"] and not os.path.exists(lockpath)


# ── 2. the bars task takes the same lock ──────────────────────────────────────────────────

@pytest.fixture
def bars(monkeypatch, lockpath):
    b = _load("_f_export_bars_r1559", "scripts/f_export_bars.py")
    records = []
    monkeypatch.setattr(b, "_record", lambda status, **kw: records.append((status, kw)))
    real_isdir = os.path.isdir
    monkeypatch.setattr(b.os.path, "isdir",
                        lambda p: True if p in ("F:\\", b.F_ROOT) else real_isdir(p))
    calls = []
    fake = types.ModuleType("f_export")
    fake.R1378C_HOLD_ACTIVE = True

    def bars1m():
        calls.append(("bars1m", json.load(open(lockpath, encoding="utf-8"))["holder"]))
        return {"files_written": 1, "sessions_written": ["2026-12-04"], "files_kept": 0}
    fake.export_bars1m = bars1m
    fake.export_bars1d = lambda: calls.append(("bars1d", os.path.exists(lockpath)))
    fake.export_polygon_bars1m = lambda: {"status": "ok", "files_written": 0, "calls": 0}
    monkeypatch.setitem(sys.modules, "f_export", fake)
    b._records, b._calls = records, calls
    return b


def test_the_bars_task_writes_inside_the_lock_and_releases_it(bars, lockpath):
    assert bars.main() == bars.EXIT_OK
    assert bars._calls == [("bars1m", "f_export_bars"), ("bars1d", True)]
    assert not os.path.exists(lockpath)


def test_the_bars_task_skips_when_the_gates_run_holds_the_lock(bars, monkeypatch, lockpath, capsys):
    monkeypatch.setattr(f_lock, "DEFAULT_WAIT_S", 0.05)
    tok = f_lock.acquire("f_export_gate", say=lambda m: None)
    assert bars.main() == bars.EXIT_F_LOCKED
    assert bars._calls == []
    assert "held by f_export_gate (pid %d" % os.getpid() in capsys.readouterr().out
    assert bars._records[-1][0] == bars.STATUS_SKIPPED
    f_lock.release(tok, say=lambda m: None)


# ── 3. the read-back check ────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def fx():
    return _load("_f_export_r1559", "scripts/f_export.py")


ALL = ["10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00", "13:30", "14:00",
       "14:30", "15:00", "15:30", "15:59"]


def test_the_dates_come_from_the_one_market_calendar(fx):
    cal = fx._market_calendar()
    assert cal.__file__.replace("\\", "/").endswith("backend/stable_engine/market_calendar.py")
    assert cal.is_market_holiday(date(2026, 11, 26))
    assert fx.expected_capture_slots(date(2026, 12, 24), ALL) == ALL[:6]   # from the calendar


def test_a_holiday_is_not_a_session(fx):
    whole, note = fx.readback_slot_verdict(date(2026, 11, 26), ALL[:9], 1584, 9, 8, ALL,
                                           fx._market_calendar())
    assert whole and note == "NOT A SESSION: 1584 rows kept, not checked"


def test_after_an_early_close_slots_are_not_checked_but_a_slot_before_it_still_fails(fx):
    cal = fx._market_calendar()
    whole, note = fx.readback_slot_verdict(date(2026, 11, 27), ALL, 4662, 13, 8, ALL, cal)
    assert whole and note == "6/6 slots, 8 tickers; after close: 7 slots, not checked"
    stored = [s for s in ALL if s != "11:00"]
    whole, note = fx.readback_slot_verdict(date(2026, 11, 27), stored, 1, 12, 8, ALL, cal)
    assert not whole and "missing 11:00" in note


def test_an_acknowledged_hole_does_not_fail_and_any_other_still_does(fx):
    cal = fx._market_calendar()
    whole, note = fx.readback_slot_verdict(date(2026, 11, 20), [s for s in ALL if s != "12:30"],
                                           4482, 12, 8, ALL, cal)
    assert whole and "missing 12:30 (ACKNOWLEDGED HOLE, R-IV.1558)" in note
    whole, note = fx.readback_slot_verdict(date(2026, 11, 20),
                                           [s for s in ALL if s not in ("12:30", "14:00")],
                                           1, 11, 8, ALL, cal)
    assert not whole and "missing 14:00" in note
    whole, _ = fx.readback_slot_verdict(date(2026, 12, 3), ALL[:3], 742, 3, 8, ALL, cal)
    assert not whole                                       # 12-03 is not acknowledged


def test_the_acknowledged_holes_list_is_printed_every_night(fx, monkeypatch, capsys):
    import asyncpg

    class _Q:
        async def fetch(self, sql, *a):
            if "GROUP BY session_date" in sql:
                return []
            return []

        async def close(self):
            return None

    async def connect(*a, **k):
        return _Q()
    monkeypatch.setattr(asyncpg, "connect", connect)
    monkeypatch.setattr(fx, "_pg_dsn", lambda: "unused")
    asyncio.run(fx.export_option_quotes())
    out = capsys.readouterr().out
    assert "ACKNOWLEDGED HOLES" in out and "2026-11-20  option_quotes  missing 12:30  (R-IV.1558)" in out
    assert fx.ACKNOWLEDGED_HOLES[0] == (date(2026, 11, 20), "option_quotes", ("12:30",), "R-IV.1558")


def test_a_gap_on_the_runs_own_unfinished_day_is_reported_not_failed(fx, capsys):
    df = pd.DataFrame(index=pd.to_datetime(["2026-12-02", "2026-12-03", "2026-12-05"]))
    assert fx._assert_daily_continuity(df, "BTC-USD", today=date(2026, 12, 4)) == ""
    assert "GAP on the run's own unfinished day (2026-12-04): 2026-12-04" in capsys.readouterr().out
    # The next night it is before the run's day, and fails as it always did.
    assert fx._assert_daily_continuity(df, "BTC-USD", today=date(2026, 12, 5)) == \
        "GAP: 1 missing date(s): 2026-12-04"
    # An earlier interior gap fails even on the night of an unfinished one.
    df2 = pd.DataFrame(index=pd.to_datetime(["2026-12-01", "2026-12-03", "2026-12-05"]))
    assert fx._assert_daily_continuity(df2, "BTC-USD", today=date(2026, 12, 4)) == \
        "GAP: 1 missing date(s): 2026-12-02"


def test_the_runs_day_turns_at_six_in_the_morning(fx):
    assert fx.run_day(datetime(2026, 12, 4, 19, 0)) == date(2026, 12, 4)
    assert fx.run_day(datetime(2026, 12, 5, 1, 0)) == date(2026, 12, 4)
    assert fx.run_day(datetime(2026, 12, 5, 6, 0)) == date(2026, 12, 5)
