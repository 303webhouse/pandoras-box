"""R-IV.1626(c) -- the one-night targeted pass over 12-03's pending dark-pool windows.

On TARGETED_NIGHT only, after the night's own work, the pending (ticker, TARGETED_SESSION)
groups are paged on their OWN tag and their OWN budget, capped at TARGETED_CAP. The collector's
250 and the backlog are untouched; windows the cap or the deadline cuts off stay pending and are
counted. The REAL `collect`; only the vendor, Redis and the database are stubbed. Made-up rows.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import List

import pytest

import jobs.darkpool_collector as dc

UTC = timezone.utc
NIGHT = datetime(2026, 10, 8, 21, 0, tzinfo=UTC)     # Thu 17:00 EDT, after the close
TONIGHT = date(2026, 10, 8)
TARGET = date(2026, 10, 2)                           # stands in for 12-03


def _fire(rid, ticker, iso):
    return {"id": rid, "ticker": ticker, "fired_at": datetime.fromisoformat(iso)}


FIRES = [
    _fire(400001, "AAPL", "2026-10-08T15:30:00+00:00"),    # tonight (forward)
    _fire(390000, "MSFT", "2026-10-01T18:00:00+00:00"),    # an older backlog session
    _fire(391000, "NVDA", "2026-10-02T18:00:00+00:00"),    # the target session
    _fire(391001, "TSLA", "2026-10-02T18:30:00+00:00"),
    _fire(391002, "IWM", "2026-10-02T19:00:00+00:00"),
]


class _Conn:
    def __init__(self, fires, done=()):
        self.fires, self.done = fires, list(done)
        self.executed: List[tuple] = []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))

    async def fetch(self, sql, *args):
        if sql == dc.FIRES_SQL:
            return list(self.fires)
        if sql == dc.DONE_SQL:
            return [{"ticker": t, "session_date": d} for t, d in self.done]
        return []

    async def fetchval(self, sql, *args):
        if sql == dc.PROBE_DONE_SQL:
            return True
        return 1

    def windows(self):
        return [a for s, a in self.executed if s == dc.UPSERT_WINDOW]


class _Acq:
    def __init__(self, conn):
        self.conn = conn

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


def _prints(older_than_ms, n):
    top = datetime.fromtimestamp(older_than_ms / 1000, tz=UTC)
    return [{"executed_at": (top - timedelta(seconds=60 * (i + 1))).isoformat()} for i in range(n)]


class _Vendor:
    def __init__(self, gated=False):
        self.calls, self.gated = [], gated

    async def __call__(self, ticker, session, older_than_ms, limit):
        self.calls.append((ticker, session))
        if self.gated:
            from integrations.uw_governor import UWUnavailable
            return UWUnavailable("QUOTA_EXCEEDED")      # the collector's own 250, spent
        return {"data": _prints(older_than_ms, 3)}         # a short page: EXHAUSTED


@pytest.fixture
def wired(monkeypatch):
    import database.postgres_client as pg
    import database.redis_client as rc
    import integrations.uw_api_cache as cache

    state = {"conn": _Conn(FIRES)}

    class _Redis:
        async def get(self, key):
            return None

        async def setex(self, *a):
            return None

    async def _get_pool():
        class P:
            acquire = _Acq(state["conn"])
        return P()

    async def _get_redis():
        return _Redis()

    async def _count():
        return 1_000

    monkeypatch.setattr(cache, "get_daily_count", _count)
    monkeypatch.setattr(rc, "get_redis_client", _get_redis)
    monkeypatch.setattr(pg, "get_postgres_client", _get_pool)
    monkeypatch.setattr(dc, "TARGETED_SESSION", TARGET)
    monkeypatch.setattr(dc, "TARGETED_EXTRA", frozenset())
    return state


def _collect(main, targeted, budget=None):
    return asyncio.run(dc.collect(now_utc=NIGHT, fetch=main, budget=budget, targeted_fetch=targeted))


def test_not_the_named_night_means_no_pass(wired, monkeypatch):
    monkeypatch.setattr(dc, "TARGETED_NIGHT", None)
    tv = _Vendor()
    res = _collect(_Vendor(), tv)
    assert tv.calls == [] and "targeted" not in res

    monkeypatch.setattr(dc, "TARGETED_NIGHT", TONIGHT - timedelta(days=1))   # after its night
    res = _collect(_Vendor(), tv)
    assert tv.calls == [] and "targeted" not in res


def test_on_its_night_it_runs_after_the_collectors_quota_is_spent(wired, monkeypatch):
    """The main loop stops on its own 250 (QUOTA_EXCEEDED); the targeted pass still runs, on its
    own fetch, and collects exactly the target session's groups."""
    monkeypatch.setattr(dc, "TARGETED_NIGHT", TONIGHT)
    main, tv = _Vendor(gated=True), _Vendor()
    res = _collect(main, tv)
    assert len(main.calls) == 1 and "QUOTA_EXCEEDED" in res["stopped"]
    assert {c[0] for c in tv.calls} == {"NVDA", "TSLA", "IWM"}
    assert all(c[1] == "2026-10-02" or c[1] < "2026-10-02" for c in tv.calls)
    t = res["targeted"]
    assert (t["pending_before"], t["attempted"], t["finished"], t["still_pending"]) == (3, 3, 3, 0)
    assert t["caller"] == dc.TARGETED_CALLER and t["cap"] == dc.TARGETED_CAP
    assert res["rows_touched"] == t["pages"] > 0
    target_windows = [w for w in wired["conn"].windows() if w[1] == TARGET]
    assert {w[0] for w in target_windows} == {"NVDA", "TSLA", "IWM"}
    assert all(w[11] == dc.BACKFILL for w in target_windows)
    # nothing outside the target session was touched by the pass
    assert all(w[1] == TARGET for w in wired["conn"].windows() if w[0] in ("NVDA", "TSLA", "IWM"))


def test_the_cap_leaves_the_rest_pending_and_says_how_many(wired, monkeypatch):
    monkeypatch.setattr(dc, "TARGETED_NIGHT", TONIGHT)
    monkeypatch.setattr(dc, "TARGETED_CAP", 1)       # one page; each window here needs at least 1
    tv = _Vendor()
    res = _collect(_Vendor(gated=True), tv)
    t = res["targeted"]
    assert t["attempted"] == 1 and t["finished"] == 1
    assert t["still_pending"] == 2
    assert t["stopped"].startswith("targeted cap")


def test_the_deadline_stops_it_before_any_call(wired, monkeypatch):
    monkeypatch.setattr(dc, "TARGETED_NIGHT", TONIGHT)
    past = dc.Budget(deadline=NIGHT - timedelta(minutes=1), now=lambda: NIGHT)
    tv = _Vendor()
    res = _collect(_Vendor(), tv, budget=past)
    assert tv.calls == []
    assert res["targeted"]["still_pending"] == 3 and res["targeted"]["stopped"].startswith("deadline")


def test_windows_already_finished_are_not_paged_again(wired, monkeypatch):
    monkeypatch.setattr(dc, "TARGETED_NIGHT", TONIGHT)
    wired["conn"] = _Conn(FIRES, done=[("NVDA", TARGET)])
    tv = _Vendor()
    res = _collect(_Vendor(gated=True), tv)
    assert {c[0] for c in tv.calls} == {"TSLA", "IWM"}
    assert res["targeted"]["pending_before"] == 2


def test_the_default_fetch_is_charged_to_the_pass_tag(monkeypatch):
    import integrations.uw_api as uw
    seen = []

    async def fake_request(path, params=None, caller=None):
        seen.append(caller)
        return {"data": []}

    monkeypatch.setattr(uw, "_uw_request", fake_request)
    from functools import partial
    fetch = partial(uw.get_darkpool_ticker_page, caller=dc.TARGETED_CALLER)
    asyncio.run(fetch("NVDA", "2026-12-03", 0, 500))
    asyncio.run(uw.get_darkpool_ticker_page("NVDA", "2026-12-03", 0, 500))
    assert seen == [dc.TARGETED_CALLER, "darkpool_collector"]


def test_the_allowance_line():
    from integrations import uw_governor as gov
    assert gov.FOREIGN_RESERVE_QUOTAS[dc.TARGETED_CALLER] == (600, gov.TIER_STANDARD)
    assert dc.TARGETED_CALLER not in gov.QUOTAS, "from the reserve, not the hub table"
    assert gov.OFF_HOURS_FACTOR_BY_CALLER[dc.TARGETED_CALLER] == 1.0
    assert gov.quota_for("darkpool_collector") == (250, gov.TIER_STANDARD), "the 250 untouched"
    assert dc.TARGETED_CAP == 600
    assert dc.TARGETED_SESSION == date(2026, 12, 3)


# ── R-IV.1628(d)2 / R-IV.1630(c)1: named for Wed 12-23; 12-18's eight cut-off windows added ──
def test_the_pass_is_named_for_the_wednesday_run_with_the_eight_windows():
    assert dc.TARGETED_NIGHT == date(2026, 12, 23)
    assert dc.TARGETED_SESSION == date(2026, 12, 3) and dc.TARGETED_CAP == 600
    assert dc.TARGETED_EXTRA == {(t, date(2026, 12, 18)) for t in
                                 ("SPCX", "SPXW", "SPY", "STX", "TLT", "TSLA", "TSLL", "VLO")}


EXTRA_DAY = date(2026, 10, 1)


def test_named_extra_windows_ride_after_the_session_and_nothing_else_on_their_day(wired, monkeypatch):
    monkeypatch.setattr(dc, "TARGETED_NIGHT", TONIGHT)
    monkeypatch.setattr(dc, "TARGETED_EXTRA", frozenset({("MSFT", EXTRA_DAY)}))
    wired["conn"] = _Conn(FIRES + [_fire(390001, "QQQ", "2026-10-01T18:10:00+00:00")])
    tv = _Vendor()
    res = _collect(_Vendor(gated=True), tv)
    tickers = [c[0] for c in tv.calls]
    assert "QQQ" not in tickers                         # same day, not named: untouched
    assert tickers.index("MSFT") > max(tickers.index(t) for t in ("NVDA", "TSLA", "IWM"))
    t = res["targeted"]
    assert (t["pending_before"], t["extra_pending_before"], t["finished"]) == (4, 1, 4)
    assert t["writes"] == ["darkpool_windows", "darkpool_pages"]


def test_the_pass_writes_only_the_two_darkpool_tables(wired, monkeypatch):
    """QUERY's GO rests on this: every write the PASS itself makes goes to darkpool_windows or
    darkpool_pages. The pass is run alone on its own connection, so the night's other work and
    the job's DDL are not in the record."""
    monkeypatch.setattr(dc, "TARGETED_NIGHT", TONIGHT)
    monkeypatch.setattr(dc, "TARGETED_EXTRA", frozenset({("MSFT", EXTRA_DAY)}))
    conn = _Conn(FIRES)
    groups = dc.group_fires(FIRES)
    main = dc.Budget(deadline=NIGHT + timedelta(hours=3), now=lambda: NIGHT)
    out = asyncio.run(dc.targeted_pass(conn, groups, TONIGHT, main, _Vendor()))
    assert out["finished"] == 4 and conn.executed
    import re
    tables = set()
    for sql, _a in conn.executed:
        found = re.findall(r"(?is)\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(?!SET\b)([a-z_]+)", sql)
        assert found, sql                               # every statement the pass runs is a write
        tables.update(t.lower() for t in found)
    assert tables == {"darkpool_windows", "darkpool_pages"}
