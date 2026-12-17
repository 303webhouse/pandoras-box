"""R-IV.1626(b)1 -- P-A part 1: a restart can no longer make the capture job spend its quota twice.

Each slot starts its budget from the LARGER of the in-memory count (`_calls_used`, which a
restart sets to 0) and the governor's shared count for the tag (which does not reset). On
12-07 two in-session deploys let the job plan as if its ceiling were unspent, twice; the close
was refused at 320 of 320.

The REAL `capture_slot` and `slot_allowance`; only the edges are fakes (the vendor call, the pool,
the job_runs writer, the shared counter). Made-up rows only.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
from datetime import date, datetime, time

import pytest

from jobs import job_runs
from jobs import option_quote_capture as oqc
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
UTC = _dt.timezone.utc
SESSION = date(2026, 11, 13)                 # an invented weekday
MID = datetime.combine(SESSION, time(11, 30, 1), tzinfo=ET).astimezone(UTC)
CLOSE = datetime.combine(SESSION, time(15, 59, 5), tzinfo=ET).astimezone(UTC)


@pytest.fixture(autouse=True)
def _clean():
    oqc.reset_for_tests()
    yield
    oqc.reset_for_tests()


def _raw_chain(ticker, expiry, spot=100.0, width=8):
    out = []
    for i in range(-width, width + 1):
        k = spot + i
        for kind, delta in (("C", 0.5 if i == 0 else 0.3), ("P", -0.5 if i == 0 else -0.3)):
            out.append({"option_symbol": "%s%s%s%08d" % (ticker, expiry.strftime("%y%m%d"),
                                                         kind, int(round(k * 1000))),
                        "nbbo_bid": 1.0, "nbbo_ask": 1.1, "delta": delta,
                        "implied_volatility": 0.2, "volume": 1, "open_interest": 1})
    return out


class _Conn:
    async def execute(self, sql, *args):
        return None

    async def fetch(self, sql, *args):
        return []


class _Acq:
    async def __aenter__(self):
        return _Conn()

    async def __aexit__(self, *a):
        return False


class _Pool:
    def acquire(self):
        return _Acq()


def _counter(value=None, raises=False):
    async def fake(caller):
        assert caller == oqc.CALLER_TAG
        if raises:
            raise RuntimeError("redis down")
        return value
    return fake


def _run(counter, now=MID):
    """Run one real slot with the shared counter answering through `counter`."""
    import database.postgres_client as pg
    import integrations.uw_api_cache as cache

    calls = []

    async def fake_fetch(ticker, expiry):
        calls.append((ticker, expiry))
        raw = _raw_chain(ticker, expiry)
        return raw, len(raw)

    async def fake_pool():
        return _Pool()

    async def fake_start(job, session):
        return 1

    async def fake_finish(run_id, status, **kw):
        return None

    saved = (oqc.fetch_expiry, pg.get_postgres_client, job_runs.start_run, job_runs.finish_run,
             cache.get_caller_count_or_none)
    oqc.fetch_expiry, pg.get_postgres_client = fake_fetch, fake_pool
    job_runs.start_run, job_runs.finish_run = fake_start, fake_finish
    cache.get_caller_count_or_none = counter
    try:
        out = asyncio.run(oqc.capture_slot(now=now))
    finally:
        (oqc.fetch_expiry, pg.get_postgres_client, job_runs.start_run, job_runs.finish_run,
         cache.get_caller_count_or_none) = saved
    return out, calls


# ── the seed itself ────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("memory,shared,used", [
    (0, 250, 250),      # a fresh process after a restart: the governor's count wins
    (40, 12, 40),       # this process spent more than the counter shows: memory wins
    (90, 90, 90),
    (0, 0, 0),
])
def test_the_larger_count_is_used(memory, shared, used):
    import integrations.uw_api_cache as cache
    saved = cache.get_caller_count_or_none
    cache.get_caller_count_or_none = _counter(shared)
    try:
        seed = asyncio.run(oqc.calls_used_from_governor(memory))
    finally:
        cache.get_caller_count_or_none = saved
    assert seed == {"memory": memory, "shared": shared, "used": used}


@pytest.mark.parametrize("counter", [
    _counter(None),                 # Redis unreachable: the counter could not be READ
    _counter(raises=True),          # any error
    _counter(-3),                   # nonsense is not a count
    _counter(True),                 # a bool is not a count
    _counter("250"),                # nor is a string
])
def test_an_unreadable_counter_keeps_todays_behaviour(counter):
    import integrations.uw_api_cache as cache
    saved = cache.get_caller_count_or_none
    cache.get_caller_count_or_none = counter
    try:
        seed = asyncio.run(oqc.calls_used_from_governor(17))
    finally:
        cache.get_caller_count_or_none = saved
    assert seed["used"] == 17 and seed["shared"] is None


# ── through the real slot ──────────────────────────────────────────────────────────────────────
def test_after_a_restart_the_spent_quota_is_not_spent_again():
    """A fresh process (memory 0) whose tag has already spent the whole ceiling makes no call."""
    ceiling = oqc.session_ceiling()
    assert ceiling > 0
    out, calls = _run(_counter(ceiling))
    assert calls == []
    assert out["allowance"] == 0
    assert out["shed"] == out["planned"] > 0
    assert out["calls_seed"] == {"memory": 0, "shared": ceiling, "used": ceiling}
    assert out["calls_used_session"] == ceiling


def test_the_close_gets_only_what_the_governor_says_is_left():
    """The 12-07 shape: memory reset by a restart, the governor's count near the ceiling. The
    close slot (the only one remaining) is allowed exactly ceiling - shared, never more."""
    ceiling = oqc.session_ceiling()
    shared = ceiling - 5
    out, calls = _run(_counter(shared), now=CLOSE)
    assert out["slot"] == "15:59"
    assert out["allowance"] == 5
    assert len(calls) <= 5


def test_an_unreadable_counter_captures_as_before():
    out_none, calls_none = _run(_counter(None))
    oqc.reset_for_tests()
    out_zero, calls_zero = _run(_counter(0))
    assert out_none["allowance"] == out_zero["allowance"] > 0
    assert len(calls_none) == len(calls_zero) > 0
    assert out_none["calls_seed"]["shared"] is None


def test_the_count_carries_on_from_the_seed():
    """The calls this slot makes are added on top of the seeded count."""
    out, calls = _run(_counter(100))
    assert out["calls_used_session"] == 100 + len(calls)


def test_the_seed_runs_before_the_allowance():
    """Locator: inside capture_slot the seed is assigned before slot_allowance reads the count."""
    import inspect
    src = inspect.getsource(oqc.capture_slot)
    seed_at = src.index("_calls_used = seed[\"used\"]")
    allow_at = src.index("allowance = slot_allowance(_calls_used")
    assert seed_at < allow_at
