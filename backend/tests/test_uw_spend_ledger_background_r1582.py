"""The UW spend ledger writes in the background -- R-IV.1582(e), build 8.

THE DEFECT. Every UW call awaited `uw_spend_ledger.record()`, which acquires a pool connection.
A caller that already held one when it made its UW call then waited for a SECOND, so a busy pool
could wedge on its own measurement (build 7's shape search found four such callers). Now the hot
path only counts; a drainer writes the counts on a connection no caller holds.

THE CONDITIONS, each with a test below:
  * a ledger row is never dropped silently: a failed write keeps its counts and is counted, and
    /health shows recorded / written / pending / failed_writes / dropped, with
    recorded == written + pending + dropped;
  * the governor's budget arithmetic reads the same totals as before: the Redis counters are
    still incremented in the same call, and the table receives every request, on the UW day the
    call was made.
"""
from __future__ import annotations

import ast
import asyncio
import os
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0])

from integrations import uw_spend_ledger as L  # noqa: E402

ET = ZoneInfo("America/New_York")
BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def _fresh_state():
    def clear():
        with L._lock:
            L._pending.clear()
            L._pending_since = None
            for k in ("recorded", "written", "failed_writes", "dropped"):
                L._stats[k] = 0
            for k in ("last_error", "last_failure", "last_write"):
                L._stats[k] = None
        L._drainer_loop = None
    clear()
    yield
    clear()


class _Conn:
    def __init__(self, fail_on_upsert=False, fail_after_commit=None):
        self.rows = []            # committed (day, caller, n, r)
        self._tx = None
        self.fail_on_upsert = fail_on_upsert
        self.fail_after_commit = fail_after_commit

    async def execute(self, sql, *a):
        if sql.startswith("INSERT INTO uw_caller_spend_daily"):
            if self.fail_on_upsert:
                raise ConnectionError("write refused")
            (self._tx if self._tx is not None else self.rows).append(a)
        return "OK"

    def transaction(self):
        conn = self

        class _Tx:
            async def __aenter__(self):
                conn._tx = []

            async def __aexit__(self, et, ev, tb):
                if et is None:
                    conn.rows.extend(conn._tx)
                conn._tx = None
                return False

        return _Tx()


class _Pool:
    """A pool of ONE connection: acquire waits while it is held, as a full asyncpg pool does."""

    def __init__(self, conn=None, raise_on_release=None):
        self.conn = conn or _Conn()
        self.sem = asyncio.Semaphore(1)
        self.acquired = 0
        self.raise_on_release = raise_on_release

    def acquire(self):
        pool = self

        class _Ctx:
            async def __aenter__(self):
                await pool.sem.acquire()
                pool.acquired += 1
                return pool.conn

            async def __aexit__(self, *a):
                pool.sem.release()
                if pool.raise_on_release is not None:
                    raise pool.raise_on_release
                return False

        return _Ctx()


def _totals(rows):
    out = {}
    for day, caller, n, r in rows:
        k = (day, caller)
        out[k] = (out.get(k, (0, 0))[0] + n, out.get(k, (0, 0))[1] + r)
    return out


def _invariant():
    h = L.health_block()
    return h["recorded"] == h["written"] + h["pending_requests"] + h["dropped"], h


# ── the defect, and the fix ────────────────────────────────────────────────────────────────────

def test_the_OLD_inline_write_waits_for_a_second_connection_while_the_caller_holds_one():
    """The defect shown, not asserted in prose: with the only connection held, record() hangs."""
    async def go():
        pool = _Pool()
        async with pool.acquire():
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(L.record("darkpool_forward", pool=pool), 0.3)
    asyncio.run(go())


def test_with_the_drainer_running_the_hot_path_takes_no_connection(monkeypatch):
    async def go():
        pool = _Pool()
        asked = []

        async def _getter():
            asked.append(1)
            return pool
        import database.postgres_client as pc
        monkeypatch.setattr(pc, "get_postgres_client", _getter)
        L._drainer_loop = asyncio.get_running_loop()
        async with pool.acquire():                      # the caller holds the only connection
            ok = await asyncio.wait_for(L.record_soon("darkpool_forward"), 0.3)
        return ok, asked, pool.acquired
    ok, asked, acquired = asyncio.run(go())
    assert ok is True
    assert asked == [] and acquired == 1, "the hot path must not ask the pool for anything"
    assert L.health_block()["pending_requests"] == 1


def test_the_drainer_writes_on_its_own_connection_after_the_caller_lets_go():
    async def go():
        pool = _Pool()
        L._drainer_loop = asyncio.get_running_loop()
        for _ in range(5):
            await L.record_soon("strike_ib")
        await L.record_soon("stable_jobs", rate_limited=True)
        n = await L.flush(pool=pool)
        return n, pool
    n, pool = asyncio.run(go())
    day = L.uw_day()
    assert n == 6
    assert _totals(pool.conn.rows) == {(day, "strike_ib"): (5, 0), (day, "stable_jobs"): (1, 1)}
    assert pool.acquired == 1, "one connection for the whole batch"
    ok, h = _invariant()
    assert ok and h["written"] == 6 and h["pending_requests"] == 0, h


# ── no row dropped silently ──────────────────────────────────────────────────────────────────

def test_a_failed_write_keeps_every_count_and_is_counted_then_the_next_pass_writes_them():
    async def go():
        bad = _Pool(_Conn(fail_on_upsert=True))
        L.note("oracle", n=3)
        first = await L.flush(pool=bad)
        mid = L.health_block()
        L.note("oracle", n=2)                           # noted while the write was failing
        good = _Pool()
        second = await L.flush(pool=good)
        return first, mid, second, good
    first, mid, second, good = asyncio.run(go())
    assert first == 0 and mid["failed_writes"] == 1 and mid["pending_requests"] == 3
    assert mid["last_error"] == "ConnectionError" and mid["dropped"] == 0
    assert second == 5 and _totals(good.conn.rows) == {(L.uw_day(), "oracle"): (5, 0)}
    ok, h = _invariant()
    assert ok and h["recorded"] == 5 and h["written"] == 5, h


def test_a_pool_that_cannot_be_reached_keeps_the_counts(monkeypatch):
    async def go():
        async def _down():
            raise OSError("no route")
        import database.postgres_client as pc
        monkeypatch.setattr(pc, "get_postgres_client", _down)
        L.note("chronos", n=4)
        return await L.flush()
    assert asyncio.run(go()) == 0
    h = L.health_block()
    assert h["pending_requests"] == 4 and h["failed_writes"] == 1 and h["dropped"] == 0


def test_a_cancelled_write_gives_its_counts_back_and_reraises():
    async def go():
        pool = _Pool()
        L.note("triton", n=2)
        async with pool.acquire():                      # held, so the flush waits in acquire
            t = asyncio.ensure_future(L.flush(pool=pool))
            await asyncio.sleep(0.05)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t
    asyncio.run(go())
    ok, h = _invariant()
    assert ok and h["pending_requests"] == 2 and h["written"] == 0, h


def test_a_failure_AFTER_the_commit_is_not_given_back_so_nothing_is_counted_twice():
    async def go():
        pool = _Pool(raise_on_release=ConnectionError("release failed"))
        L.note("vwap", n=3)
        n = await L.flush(pool=pool)
        return n, pool
    n, pool = asyncio.run(go())
    assert n == 3 and _totals(pool.conn.rows) == {(L.uw_day(), "vwap"): (3, 0)}
    ok, h = _invariant()
    assert ok and h["pending_requests"] == 0 and h["written"] == 3, h


def test_shutdown_is_the_only_drop_and_it_is_counted():
    async def go():
        L.note("ohlc_bars", n=7)

        async def broken_flush(pool=None):
            raise ConnectionError("gone")
        real = L.flush
        L.flush = broken_flush
        try:
            await L.flush_at_shutdown(0.5)
        finally:
            L.flush = real
    asyncio.run(go())
    ok, h = _invariant()
    assert ok and h["dropped"] == 7 and h["pending_requests"] == 0, h


def test_an_inline_write_that_fails_is_counted_as_dropped(monkeypatch):
    async def go():
        async def _down():
            raise OSError("no route")
        import database.postgres_client as pc
        monkeypatch.setattr(pc, "get_postgres_client", _down)
        return await L.record_soon("backtest")            # no drainer: inline, as before
    assert asyncio.run(go()) is False
    h = L.health_block()
    assert h["mode"] == "inline" and h["dropped"] == 1 and h["last_error"] == "OSError", h


def test_health_names_counts_left_unwritten_for_ten_minutes():
    L.note("oracle")
    assert L.health_block()["unwritten_alarm"] is False
    with L._lock:
        L._pending_since = datetime.now(timezone.utc) - timedelta(seconds=L.UNWRITTEN_ALARM_S + 5)
    h = L.health_block()
    assert h["unwritten_alarm"] is True and h["oldest_pending_s"] >= L.UNWRITTEN_ALARM_S


# ── the same totals ──────────────────────────────────────────────────────────────────────────

def test_the_UW_day_is_the_day_of_the_CALL_not_of_the_write():
    """A call at 19:59 ET and one at 20:01 ET belong to two UW days, however late the write."""
    async def go():
        L.note("darkpool_forward", now=datetime(2026, 12, 4, 19, 59, tzinfo=ET))
        L.note("darkpool_forward", now=datetime(2026, 12, 4, 20, 1, tzinfo=ET))
        pool = _Pool()
        await L.flush(pool=pool)
        return pool
    pool = asyncio.run(go())
    assert _totals(pool.conn.rows) == {(date(2026, 12, 4), "darkpool_forward"): (1, 0),
                                       (date(2026, 12, 5), "darkpool_forward"): (1, 0)}


def test_the_drainer_loop_writes_by_itself():
    async def go():
        pool = _Pool()

        async def _getter():
            return pool
        import database.postgres_client as pc
        real = pc.get_postgres_client
        pc.get_postgres_client = _getter
        try:
            t = asyncio.ensure_future(L.run_drainer(every_s=0.05))
            await asyncio.sleep(0.01)
            running = L.drainer_running()
            for _ in range(10):
                await L.record_soon("zeus")
            await asyncio.sleep(0.2)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t
        finally:
            pc.get_postgres_client = real
        return running, pool
    running, pool = asyncio.run(go())
    assert running is True and L.drainer_running() is False
    assert _totals(pool.conn.rows) == {(L.uw_day(), "zeus"): (10, 0)}


def test_the_governors_redis_counters_still_count_every_call(monkeypatch):
    """The governor's live budget reads Redis, not this table. The call still increments those
    counters, in the same order as before, and the ledger receives the same call."""
    from integrations import uw_api_cache as C

    class _Redis:
        def __init__(self):
            self.kv, self.h = {}, {}

        async def incr(self, k):
            self.kv[k] = self.kv.get(k, 0) + 1
            return self.kv[k]

        async def hincrby(self, k, f, n):
            self.h.setdefault(k, {}).setdefault(f, 0)
            self.h[k][f] += n

        async def expire(self, *a):
            return True

        async def get(self, k):
            return "1"                                  # every alert already fired: none posted

        async def setex(self, *a):
            return True

    r = _Redis()

    async def _gr():
        return r
    monkeypatch.setattr(C, "_get_redis", _gr)

    async def go():
        L._drainer_loop = asyncio.get_running_loop()
        return [await C.increment_daily_counter("darkpool_forward") for _ in range(3)]
    counts = asyncio.run(go())
    assert counts == [1, 2, 3]
    day_key = [k for k in r.kv if k.startswith("uw:daily_requests:")]
    assert len(day_key) == 1 and r.kv[day_key[0]] == 3
    by_caller = [v for k, v in r.h.items() if k.startswith("uw:daily_requests_by_caller:")]
    assert by_caller == [{"darkpool_forward": 3}]
    h = L.health_block()
    assert h["recorded"] == 3 and h["pending_requests"] == 3


# ── wiring: located in the code, comments and docstrings stripped ─────────────────────────────

def _code(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                and isinstance(getattr(body[0], "value", None), ast.Constant) \
                and isinstance(body[0].value.value, str):
            body[0] = ast.Pass()
    return tree


def test_the_hot_path_calls_record_soon_and_not_record():
    tree = _code(os.path.join(BACKEND, "integrations", "uw_api_cache.py"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "increment_daily_counter")
    names = [(a.name, a.asname) for n in ast.walk(fn) if isinstance(n, ast.ImportFrom)
             and n.module == "integrations.uw_spend_ledger" for a in n.names]
    assert names == [("record_soon", "_ledger_record")], names


def test_the_app_starts_the_drainer_and_flushes_before_the_pool_closes():
    tree = _code(os.path.join(BACKEND, "main.py"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")
    src = ast.unparse(fn)
    start = src.find("asyncio.create_task(_uw_ledger.run_drainer())")
    cancel = src.find("uw_ledger_task.cancel()")
    flush = src.find("await _uw_ledger.flush_at_shutdown()")
    close = src.find("await postgres_client.close()")
    assert -1 not in (start, cancel, flush, close), (start, cancel, flush, close)
    assert start < cancel < flush < close


def test_health_serves_the_ledger_block():
    tree = _code(os.path.join(BACKEND, "main.py"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "health_check")
    src = ast.unparse(fn)
    assert "'uw_spend_ledger': uw_ledger_block" in src
    assert "degraded_by.append('uw_spend_ledger:unwritten')" in src
