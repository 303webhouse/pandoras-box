"""R-IV.1661(f)3: the installed versions, for a signed-in reader and the database, never on /health."""
import asyncio
import json
import os
import re

import pytest

import build_identity
from jobs import library_record as lr

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "requirements.txt"))


#: R-IV.1688(b): above this line of the file stand the libraries the hub asks for, under it the ones they bring along.
BELOW = "# brought along by the libraries above"


def _requirements():
    """([the lines above BELOW], [the lines under it]), without comments and blank lines."""
    with open(ROOT, encoding="utf-8") as f:
        text = f.read()
    assert text.count(BELOW) == 1
    return [[ln for ln in (raw.split("#")[0].strip() for raw in part.splitlines()) if ln] for part in text.split(BELOW)]


def _name(line):
    return build_identity.canonical(re.split(r"[\s<>=!~;\[]", line)[0])


def test_the_named_list_is_the_root_requirements_file():
    assert sorted(_name(ln) for ln in _requirements()[0]) == sorted(build_identity.NAMED)


def test_every_library_stands_there_once_and_at_exactly_one_version():
    """R-IV.1661(f)4: a build brings what the last one ran on. "This version or newer" let each one bring what was
    newest that hour. A new version is a change of this file, made on purpose and tested first."""
    named, along = _requirements()
    loose = [ln for ln in named + along if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*==\d[A-Za-z0-9.!+-]*$", ln)]
    assert not loose
    names = [_name(ln) for ln in named + along]
    assert len(names) == len(set(names)) and len(along) > 50
    assert not {"pip", "setuptools", "wheel"} & set(names)       # Railway's own tools, not the hub's


def test_it_lists_what_is_installed_here():
    got = build_identity.installed_libraries()
    assert re.match(r"3\.\d+", got["python"]) and len(got["all"]) > 20
    assert got["named"]["fastapi"] == got["all"]["fastapi"] and set(got["named"]) == set(build_identity.NAMED)


def test_a_stranger_gets_401(client):
    assert client.get("/api/monitoring/libraries").status_code == 401


def test_only_the_signed_in_route_and_the_record_read_the_list(client):
    """/health is open and names yfinance alone (R-IV.1658(c))."""
    import inspect

    import main
    from tests._routes import app_routes
    readers = [r.path for r in app_routes(main.app) if getattr(r, "endpoint", None)
               and "installed_libraries" in (inspect.getsource(inspect.unwrap(r.endpoint))
                                             if getattr(r.endpoint, "__module__", "") == "main" else "")]
    assert readers == ["/api/monitoring/libraries"]
    assert build_identity.LIBRARIES == ("yfinance",)


def test_the_hub_key_reads_it(client, monkeypatch):
    from utils import pivot_auth
    key = os.getenv("PIVOT_API_KEY")
    if not key:
        pytest.skip("no made-up key in this sandbox")
    r = client.get("/api/monitoring/libraries", headers={"X-API-Key": key})
    assert r.status_code == 200 and "fastapi" in r.json()["all"]


def test_differences_name_the_library_and_both_versions():
    a = {"python": "3.12.1", "all": {"fastapi": "0.109.0", "old": "1"}}
    b = {"python": "3.12.1", "all": {"fastapi": "0.168.4", "new": "2"}}
    assert lr.differences(a, b) == {"fastapi": ["0.109.0", "0.168.4"], "new": [None, "2"], "old": ["1", None]}
    assert lr.differences(b, b) == {}


class _Conn:
    def __init__(self, last):
        self.last, self.run = last, []

    async def fetchval(self, sql, *args):
        if sql.lstrip().startswith("INSERT INTO job_runs"):
            self.run.append(("start",) + args)
            return 7
        return self.last

    async def execute(self, sql, *args):
        self.run.append(("finish",) + args)


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        pool = self

        class _A:
            async def __aenter__(self):
                return pool.conn

            async def __aexit__(self, *a):
                return False
        return _A()


def _record(monkeypatch, last, here):
    from database import postgres_client
    conn = _Conn(last)

    async def get():
        return _Pool(conn)
    monkeypatch.setattr(postgres_client, "get_postgres_client", get)
    monkeypatch.setattr(build_identity, "installed_libraries", lambda: here)
    return asyncio.run(lr.record()), conn.run


HERE = {"python": "3.12.1", "named": {"fastapi": "0.168.4"}, "all": {"fastapi": "0.168.4"}}


def test_the_first_row_is_the_whole_list(monkeypatch):
    changed, run = _record(monkeypatch, None, HERE)
    assert len(changed) == 2 and [r[0] for r in run] == ["start", "finish"] and run[0][1] == lr.JOB_NAME
    detail = json.loads(run[1][-1])
    assert detail["all"] == HERE["all"] and detail["changed"] is None and run[1][2] == "ok"


def test_the_same_set_writes_nothing(monkeypatch):
    assert _record(monkeypatch, json.dumps(HERE), HERE) == ({}, [])


def test_a_newer_library_writes_a_row_that_says_which(monkeypatch):
    before = {"python": "3.12.1", "all": {"fastapi": "0.137.0"}}
    changed, run = _record(monkeypatch, json.dumps(before), HERE)
    assert changed == {"fastapi": ["0.137.0", "0.168.4"]}
    assert json.loads(run[1][-1])["changed"] == changed


def test_an_unreadable_database_is_quiet_and_writes_nothing(monkeypatch):
    from database import postgres_client

    async def down():
        raise OSError("no database")
    monkeypatch.setattr(postgres_client, "get_postgres_client", down)
    monkeypatch.setattr(lr, "BOOT_DELAY_S", 0)
    asyncio.run(lr.run_once_after_boot())
