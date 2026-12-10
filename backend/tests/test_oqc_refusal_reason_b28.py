"""Build 28 (R-IV.1614(c)4) -- the capture job records WHY a pair was refused, on the slot's
job_runs row: its own quota, the account shed, or other. No quota or shed changes.

The REAL `capture_slot` and `_finish`; only the edges are fakes (the vendor call, the pool, the
job_runs writer). The governor's sentinels are the REAL `UWUnavailable` with its real reasons.
Made-up rows only.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
from datetime import date, datetime, time

import pytest

from integrations import uw_governor as gov
from jobs import job_runs
from jobs import option_quote_capture as oqc
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
UTC = _dt.timezone.utc
#: An invented weekday mid-session, well inside a slot's grace.
MID = datetime.combine(date(2026, 11, 13), time(11, 30, 1), tzinfo=ET).astimezone(UTC)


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


def _run(answer, now=MID):
    """`answer(ticker)` -> raw chain, None, or a governor sentinel (returned as the real
    fetch_expiry returns it: the sentinel itself, count 0)."""
    import database.postgres_client as pg

    finished = []

    async def fake_fetch(ticker, expiry):
        raw = answer(ticker)
        if gov.is_unavailable(raw):
            return raw, 0
        return (raw, len(raw)) if raw is not None else (None, 0)

    async def fake_pool():
        return _Pool()

    async def fake_start(job, session):
        return 1

    async def fake_finish(run_id, status, **kw):
        finished.append((status, kw.get("error") or "", kw.get("detail")))

    saved = (oqc.fetch_expiry, pg.get_postgres_client, job_runs.start_run, job_runs.finish_run)
    oqc.fetch_expiry, pg.get_postgres_client = fake_fetch, fake_pool
    job_runs.start_run, job_runs.finish_run = fake_start, fake_finish
    try:
        out = asyncio.run(oqc.capture_slot(now=now))
    finally:
        (oqc.fetch_expiry, pg.get_postgres_client,
         job_runs.start_run, job_runs.finish_run) = saved
    return out, finished


def _sentinel(reason):
    return gov.UWUnavailable(reason, caller=oqc.CALLER_TAG, tier="STANDARD")


def test_the_account_shed_is_named_on_the_row():
    out, fin = _run(lambda t: _sentinel(gov.ACCOUNT_EXHAUSTED))
    status, error, detail = fin[0]
    n = out["planned"]
    assert detail["refusals"] == {"account_shed": n}
    assert error.endswith("; refused: account_shed %d" % n), error
    assert status == job_runs.STATUS_COMPLETED_DEFECTIVE


def test_its_own_quota_is_named_on_the_row():
    out, fin = _run(lambda t: _sentinel(gov.QUOTA_EXCEEDED))
    assert fin[0][2]["refusals"] == {"own_quota": out["planned"]}
    assert "refused: own_quota" in fin[0][1]


def test_mixed_reasons_are_counted_apart_largest_first():
    def ans(t):
        if t == "TSLA":
            return _sentinel(gov.QUOTA_EXCEEDED)
        if t == "AAPL":
            return None
        return _raw_chain(t, date(2026, 11, 13))
    out, fin = _run(ans)
    status, error, detail = fin[0]
    per = out["planned"] // 8
    assert detail["refusals"] == {"own_quota": per, "no_payload": per}
    assert "saved 6 of 8 tickers" in error
    assert error.endswith("; refused: no_payload %d, own_quota %d" % (per, per)), error


def test_an_unknown_reason_is_other_and_keeps_its_code():
    out, fin = _run(lambda t: _sentinel(gov.BREAKER_TRIPPED) if t == "SPY"
                    else (_sentinel("SOMETHING_NEW") if t == "QQQ"
                          else _raw_chain(t, date(2026, 11, 13))))
    r = fin[0][2]["refusals"]
    assert set(r) == {"account_limit", "other:SOMETHING_NEW"}


def test_a_full_slot_records_that_nothing_was_refused():
    _out, fin = _run(lambda t: _raw_chain(t, date(2026, 11, 13)))
    status, error, detail = fin[0]
    assert status == job_runs.STATUS_OK
    assert detail["refusals"] == {} and error == ""


def test_the_slot_allowance_is_its_own_word():
    """This job's own per-slot budgeting ('shed' in the summary) is not the account's shed."""
    oqc._roll_session("2026-11-13")                # the session first, or it resets the count
    oqc._calls_used = oqc.session_ceiling()        # nothing left for this slot
    out, fin = _run(lambda t: _raw_chain(t, date(2026, 11, 13)))
    assert out["shed"] == out["planned"]
    assert fin[0][2]["refusals"] == {"slot_allowance": out["planned"]}


def test_a_429_through_the_real_fetch_is_rate_limited_not_no_payload():
    """A 429 comes back as None and counts as a call (R-IV.1513(c)1); the reason survives."""
    import integrations.uw_api as uw

    async def fake_request(path, params=None, caller=None):
        return gov.UWUnavailable(gov.RATE_LIMITED, caller=caller)

    saved = uw._uw_request
    uw._uw_request = fake_request
    try:
        raw, n = asyncio.run(oqc.fetch_expiry("SPY", date(2026, 11, 13)))
        assert raw is None and n == 0
        assert oqc._last_refusal == "rate_limited"

        async def fake_ok(path, params=None, caller=None):
            return {"data": []}
        uw._uw_request = fake_ok
        asyncio.run(oqc.fetch_expiry("SPY", date(2026, 11, 13)))
        assert oqc._last_refusal is None, "a later answered call must not inherit the reason"
    finally:
        uw._uw_request = saved


def test_a_fetch_that_raises_names_the_exception_type():
    def boom(t):
        raise RuntimeError("x")
    _out, fin = _run(boom)
    assert set(fin[0][2]["refusals"]) == {"exception:RuntimeError"}
