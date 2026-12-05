"""R-IV.1580(c) -- build 7: the 12-03 pool deadlock cannot recur in notables, and a wedge shows.

On 2026-12-03 ten overlapping `/api/stable/notables` renders each held one pool connection and,
inside that hold, asked for a second one through `get_market_profile`. The pool has ten. Every
render waited for an eleventh that could never come free, and every database read and write in
the app queued behind them from 16:11Z until a restart at 05:56Z the next day. /health waited in
the same queue, so it gave no answer and nothing reported anything.

  1. notables reads the profiles BEFORE it takes its connection, so a render never holds one
     while it waits for another -- and many more overlapping renders than the pool has
     connections all finish (the test that would have hung on the old code).
  2. every pool acquire has a default timeout (`_TimedPool`), so a wait ends in an error.
  3. /health probes the pool first and, when no connection comes free, answers at once with
     `postgres:pool_exhausted` instead of queueing behind the wedge.
"""
from __future__ import annotations

import ast
import asyncio
import datetime as _dt
import inspect
import pathlib
import re
import textwrap

import pytest

_BACKEND = pathlib.Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------------------------
# A pool that behaves like asyncpg's where it matters: a fixed number of connections, an acquire
# that WAITS (forever by default, as asyncpg's does) until one is released, and a record of how
# many connections each task holds at once.
# --------------------------------------------------------------------------------------------
class _FakeConn:
    async def _tick(self):
        await asyncio.sleep(0.002)          # yield, so overlapping renders really interleave

    async def fetch(self, *a, **k):
        await self._tick()
        return []

    async def fetchrow(self, *a, **k):
        await self._tick()
        return None

    async def fetchval(self, *a, **k):
        await self._tick()
        return None

    async def execute(self, *a, **k):
        await self._tick()
        return "OK"


class _Acquire:
    def __init__(self, pool, timeout):
        self.pool, self.timeout, self.conn = pool, timeout, None

    async def __aenter__(self):
        if self.timeout is None:
            await self.pool.sem.acquire()
        else:
            await asyncio.wait_for(self.pool.sem.acquire(), self.timeout)
        task = asyncio.current_task()
        held = self.pool.held.get(task, 0) + 1
        self.pool.held[task] = held
        self.pool.max_per_task = max(self.pool.max_per_task, held)
        self.conn = _FakeConn()
        return self.conn

    async def __aexit__(self, *exc):
        task = asyncio.current_task()
        self.pool.held[task] -= 1
        self.pool.sem.release()
        return False


class _FakePool:
    def __init__(self, size):
        self.size = size
        self.sem = asyncio.Semaphore(size)
        self.held = {}
        self.max_per_task = 0

    def acquire(self, *, timeout=None):
        return _Acquire(self, timeout)

    def get_size(self):
        return self.size

    def get_idle_size(self):
        return self.sem._value

    def get_max_size(self):
        return self.size


def _wire_notables(monkeypatch, pool):
    async def get_pool():
        return pool
    monkeypatch.setattr("database.postgres_client.get_postgres_client", get_pool)
    # No vendor call in a test: the batched 15-minute bars come back empty.
    from integrations import yf_15m
    monkeypatch.setattr(yf_15m, "fetch", lambda *a, **k: {})


# --------------------------------------------------------------------------------------------
# 1. notables
# --------------------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_more_overlapping_notables_reads_than_the_pool_has_connections_all_finish(monkeypatch):
    """THE 12-03 SHAPE, REPLAYED. Thirty renders at once against a ten-connection pool.

    On the old code the first ten each took a connection, reached `get_market_profile`, and
    waited for an eleventh that no one would ever release: this gather never returned. Here it
    must finish well inside the bound, and no render may ever hold two connections at once."""
    from services.read_only import notables as rd

    pool = _FakePool(10)
    _wire_notables(monkeypatch, pool)
    when = _dt.datetime(2026, 10, 19, 11, 0, tzinfo=rd.ET)

    outs = await asyncio.wait_for(
        asyncio.gather(*(rd.payload(now_et=when, log=False) for _ in range(30))),
        timeout=20)

    assert len(outs) == 30
    assert all(o["hours_ok"] is True for o in outs)
    assert all("database" not in o["inputs_missing"] for o in outs), outs[0]["inputs_missing"]
    assert pool.max_per_task == 1, "a render held %d connections at once" % pool.max_per_task
    assert pool.sem._value == 10, "every connection is back in the pool"


@pytest.mark.asyncio
async def test_each_render_still_reads_one_profile_per_ticker(monkeypatch):
    """Moving the read must not drop it: every ticker's profile is still asked for, once."""
    from services.read_only import notables as rd

    pool = _FakePool(10)
    _wire_notables(monkeypatch, pool)
    asked = []

    async def profile(ticker):
        asked.append(ticker)
        return None
    monkeypatch.setattr(rd, "_market_profile", profile)

    await rd.payload(now_et=_dt.datetime(2026, 10, 19, 11, 0, tzinfo=rd.ET), log=False)
    from services.notables import UNIVERSE
    assert sorted(asked) == sorted(UNIVERSE)


def _payload_tree():
    from services.read_only import notables as rd
    return ast.parse(textwrap.dedent(inspect.getsource(rd.payload)))


def test_no_profile_is_read_inside_the_held_connection():
    """A LOCATOR on the code itself (AST, so prose cannot satisfy it): inside every
    `async with ... acquire()` block of `payload`, nothing calls `_market_profile` or
    `get_market_profile`."""
    inside = []
    for node in ast.walk(_payload_tree()):
        if isinstance(node, ast.AsyncWith) and any(
                isinstance(i.context_expr, ast.Call)
                and isinstance(i.context_expr.func, ast.Attribute)
                and i.context_expr.func.attr == "acquire" for i in node.items):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    f = sub.func
                    name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)
                    if name in ("_market_profile", "get_market_profile"):
                        inside.append(sub.lineno)
    assert not inside, "a profile is read while a connection is held (payload lines %s)" % inside


def test_the_profiles_are_read_before_the_connection_is_taken():
    """And the read did not just vanish: `_market_profile` is still called in `payload`, ahead
    of the acquire."""
    tree = _payload_tree()
    acquire_line = min(n.lineno for n in ast.walk(tree) if isinstance(n, ast.AsyncWith))
    calls = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name) and n.func.id == "_market_profile"]
    assert calls and max(calls) < acquire_line, (calls, acquire_line)


# --------------------------------------------------------------------------------------------
# 2. the acquire timeout
# --------------------------------------------------------------------------------------------
def _bare_timed_pool():
    import asyncpg
    from database import postgres_client as pc
    # Constructed, never awaited: no connection is opened.
    return pc._TimedPool(min_size=0, max_size=1, max_queries=1,
                         max_inactive_connection_lifetime=0.0, setup=None, init=None,
                         loop=None, connection_class=asyncpg.connection.Connection,
                         record_class=asyncpg.Record)


@pytest.mark.asyncio
async def test_every_acquire_carries_the_default_timeout_and_an_explicit_one_is_kept():
    from database import postgres_client as pc

    pool = _bare_timed_pool()
    assert pool.acquire().timeout == pc.ACQUIRE_TIMEOUT_S == 30.0
    assert pool.acquire(timeout=2.5).timeout == 2.5


def test_the_timeout_is_the_pools_own_statement_timeout():
    """The stated reason for 30 s: no single statement can hold a connection longer."""
    from database import postgres_client as pc

    src = inspect.getsource(pc.get_postgres_client)
    m = re.search(r"['\"]statement_timeout['\"]\s*:\s*['\"](\d+)['\"]", src)
    assert m, "statement_timeout not found in get_postgres_client"
    assert int(m.group(1)) == int(pc.ACQUIRE_TIMEOUT_S * 1000)


@pytest.mark.asyncio
async def test_the_app_pool_is_the_timed_pool_with_the_same_settings(monkeypatch):
    from database import postgres_client as pc

    made = {}

    class Recorder:
        def __init__(self, **kw):
            made.update(kw)

        def __await__(self):
            if False:
                yield
            return self

    monkeypatch.setattr(pc, "_TimedPool", Recorder)
    monkeypatch.setattr(pc, "_db_pool", None)
    pool = await pc.get_postgres_client()
    assert isinstance(pool, Recorder)
    assert made["min_size"] == 2 and made["max_size"] == 10
    assert made["init"] is pc._init_connection
    assert made["server_settings"]["statement_timeout"] == "30000"


@pytest.mark.asyncio
async def test_a_wait_on_a_full_pool_now_ends(monkeypatch):
    """A real asyncpg pool's waiter, through the subclass, with NO timeout passed: with no free
    connection the plain `acquire()` raises a timeout instead of waiting forever. The default is
    shortened for the test and the pool's queue is emptied by hand, so no database is needed."""
    from database import postgres_client as pc

    monkeypatch.setattr(pc, "ACQUIRE_TIMEOUT_S", 0.2)
    pool = _bare_timed_pool()
    # Mark the pool initialised with an EMPTY queue: every holder is "taken".
    pool._initialized = True
    pool._queue = asyncio.LifoQueue(maxsize=1)
    with pytest.raises((asyncio.TimeoutError, TimeoutError)):
        await asyncio.wait_for(_enter(pool), timeout=5)


async def _enter(pool):
    async with pool.acquire():
        pass


# --------------------------------------------------------------------------------------------
# 3. /health on a wedged pool
# --------------------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_the_probe_says_exhausted_when_no_connection_comes_free(monkeypatch):
    from database import postgres_client as pc

    pool = _FakePool(2)
    monkeypatch.setattr(pc, "_db_pool", pool)
    for _ in range(2):
        await pool.sem.acquire()
    out = await asyncio.wait_for(pc.pool_probe(timeout=0.2), timeout=5)
    assert out["state"] == "exhausted" and out["idle"] == 0 and out["max"] == 2
    pool.sem.release()
    out = await pc.pool_probe(timeout=0.2)
    assert out["state"] == "ok"


@pytest.mark.asyncio
async def test_health_answers_at_once_on_a_wedged_pool_and_names_it(monkeypatch):
    """The route must not queue behind the wedge: it answers within seconds, degraded, naming
    the pool, with the build identity -- and never asks the wedged pool for a connection."""
    import main
    from database import postgres_client as pc

    asked = []

    class Wedged:
        def acquire(self, *a, **k):
            asked.append(1)
            raise AssertionError("a database block ran on a wedged pool")

    async def get_pool():
        return Wedged()

    async def exhausted(timeout=None):
        return {"state": "exhausted", "size": 10, "idle": 0, "max": 10, "waited_s": 5.0}

    monkeypatch.setattr(pc, "get_postgres_client", get_pool)
    monkeypatch.setattr(main, "get_postgres_client", get_pool, raising=False)
    monkeypatch.setattr(pc, "pool_probe", exhausted)

    resp = await asyncio.wait_for(main.health_check(), timeout=10)
    # R-IV.1590(c), build 10: the route returns a response carrying its status code, and a
    # wedged pool is one of the three entries that answer 503 -- with the same body as before.
    assert resp.status_code == 503
    import json
    out = json.loads(resp.body)
    assert out["status"] == "degraded"
    assert "postgres:pool_exhausted" in out["degraded_by"]
    assert out["postgres_pool"]["state"] == "exhausted"
    assert "build" in out
    assert not asked


def test_health_carries_the_pool_block_on_the_normal_path_too():
    """A LOCATOR (in code, not prose): the full answer also serves the probe's block."""
    import main

    tree = ast.parse(textwrap.dedent(inspect.getsource(main.health_check)))
    keys = [k.value for n in ast.walk(tree) if isinstance(n, ast.Dict)
            for k in n.keys if isinstance(k, ast.Constant)]
    assert keys.count("postgres_pool") == 2, "both answers (wedged and normal) carry it"
