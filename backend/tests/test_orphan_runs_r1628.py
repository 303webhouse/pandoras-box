"""R-IV.1628(d)4 -- job_runs rows left `running` past their hard stop, listed under stable_jobs
and named by the 08:30 ET push. DISPLAY ONLY: nothing that decides a status reads them.
Made-up rows; the real pure functions and the real health_summary with the database stubbed.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from stable_engine import job_status as js
from stable_engine import silence_push as sp

UTC = timezone.utc
NOW = datetime(2026, 12, 22, 13, 30, tzinfo=UTC)


def test_the_darkpool_collector_uses_its_own_deadline():
    st = datetime(2026, 12, 18, 21, 30, tzinfo=UTC)          # 16:30 ET Fri
    stop, src = js.hard_stop_for("darkpool_collector", st)
    # the earlier of 19:50 ET (00:50Z) and ten minutes before the 00:00Z reset
    assert stop == datetime(2026, 12, 18, 23, 50, tzinfo=UTC)
    assert src == "the job's own deadline"


def test_every_other_job_gets_two_hours():
    st = datetime(2026, 12, 16, 21, 41, tzinfo=UTC)
    stop, src = js.hard_stop_for("crypto_tape_health", st)
    assert stop == st + timedelta(hours=2) and "2 h" in src


def test_only_runs_past_their_hard_stop_are_listed_newest_first():
    rows = [
        {"job_name": "darkpool_collector", "started_at": datetime(2026, 12, 18, 21, 30, tzinfo=UTC)},
        {"job_name": "cta_scanner", "started_at": NOW - timedelta(minutes=30)},   # still inside
        {"job_name": "crypto_engine", "started_at": datetime(2026, 10, 15, 3, 8, tzinfo=UTC)},
        {"job_name": "x", "started_at": None},
    ]
    out = js.orphans_from(rows, NOW)
    assert [o["job"] for o in out] == ["darkpool_collector", "crypto_engine"]
    assert set(out[0]) == {"job", "started_at", "hard_stop", "hard_stop_from"}


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, sql, *a):
        if "status = 'running'" in sql:
            return self.rows
        return []


class _Acq:
    def __init__(self, c):
        self.c = c

    async def __aenter__(self):
        return self.c

    async def __aexit__(self, *e):
        return False


class _Pool:
    def __init__(self, c):
        self.c = c

    def acquire(self):
        return _Acq(self.c)


def _wire(monkeypatch, rows, jobs):
    import database.postgres_client as pg

    async def _pool():
        return _Pool(_Conn(rows))

    async def _all():
        return jobs

    async def _none():
        return []

    monkeypatch.setattr(pg, "get_postgres_client", _pool)
    monkeypatch.setattr(js, "get_all", _all)
    monkeypatch.setattr(js, "unrecorded_failures", _none)


def test_health_lists_them_and_no_status_changes(monkeypatch):
    jobs = [{"job_name": "cta_scanner", "last_success_at": NOW - timedelta(minutes=5),
             "consecutive_failures": 0, "last_error": None}]
    _wire(monkeypatch, [], jobs)
    clean = asyncio.run(js.health_summary(now=NOW))
    _wire(monkeypatch, [{"job_name": "darkpool_collector",
                         "started_at": datetime(2026, 12, 18, 21, 30, tzinfo=UTC)}], jobs)
    out = asyncio.run(js.health_summary(now=NOW))
    assert out["orphan_runs"]["count"] == 1
    assert out["orphan_runs"]["runs"][0]["job"] == "darkpool_collector"
    assert clean["orphan_runs"]["count"] == 0
    assert out["worst_status"] == clean["worst_status"] == "ok"
    assert out["any_flatline"] is clean["any_flatline"] is False


def test_an_unreadable_ledger_is_none_not_an_empty_list(monkeypatch):
    import database.postgres_client as pg

    async def _boom():
        raise RuntimeError("down")

    monkeypatch.setattr(pg, "get_postgres_client", _boom)
    assert asyncio.run(js.orphan_runs(NOW)) is None


def _health(orphans):
    return {"status": "degraded", "degraded_by": ["stable_jobs:flatline"],
            "stable_jobs": {"jobs": {}, "orphan_runs": orphans}}


def test_the_0830_push_names_them():
    at = datetime(2026, 12, 22, 13, 32, tzinfo=UTC)          # 08:32 ET
    runs = [{"job": "darkpool_collector", "started_at": "2026-12-18T21:30:00+00:00"},
            {"job": "crypto_engine", "started_at": "2026-10-15T03:08:00+00:00"}]
    a = sp.decide_preopen(_health({"count": 2, "runs": runs}), at, True)
    assert "left running past their hard stop: darkpool_collector (started 12-18 4:30 PM ET)" in a["text"]
    assert "crypto_engine" in a["text"] and "crypto_engine" in a["short"]


def test_the_push_counts_the_rest_past_five():
    runs = [{"job": "j%d" % i, "started_at": "2026-12-1%dT10:00:00+00:00" % i} for i in range(7)]
    line = sp.orphan_line(_health({"count": 7, "runs": runs}))
    assert line.endswith("and 2 more") and "j5" not in line


def test_no_orphans_no_line_and_no_push_on_a_healthy_morning():
    assert sp.orphan_line(_health({"count": 0, "runs": []})) is None
    assert sp.orphan_line(_health(None)) is None
    at = datetime(2026, 12, 22, 13, 32, tzinfo=UTC)
    healthy = {"status": "healthy", "stable_jobs": {"orphan_runs": {
        "count": 1, "runs": [{"job": "x", "started_at": "2026-12-18T21:30:00+00:00"}]}}}
    assert sp.decide_preopen(healthy, at, True) is None      # display only: they never cause a push
