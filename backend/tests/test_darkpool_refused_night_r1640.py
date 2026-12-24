"""R-IV.1640(c): a night the governor refused whole is not a walk. It is not marked as fired, the
loop asks again each minute until the window closes, and /health says in words that the night
collected nothing. What the walk STORES does not change: nothing in darkpool_backfill is edited, and
the stored run row carries no new key. Made-up rows only; no vendor, no database."""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0])

from jobs import darkpool_forward as fwd  # noqa: E402
from integrations import uw_governor as gov  # noqa: E402

ET = ZoneInfo("America/New_York")
REFUSED = ("error: governor blocked: UWUnavailable(reason=ACCOUNT_NEAR_LIMIT, caller=darkpool_forward, "
           "detail=backing STANDARD off for 10 min on measured refusal)")
RATE_LIMITED = "error: governor blocked: UWUnavailable(reason=RATE_LIMITED, caller=darkpool_forward)"
NAMES = ("SPY", "QQQ", "IWM", "SMH", "NVDA", "AAPL", "MSFT", "TSLA")


@pytest.fixture(autouse=True)
def _clean():
    fwd.reset_for_tests()
    yield
    fwd.reset_for_tests()


def _row(ticker, stop=REFUSED, calls=1, exhausted=False, pages=0):
    return {"ticker": ticker, "session": "2026-12-16", "pages": pages, "prints": pages * 500,
            "exhausted": exhausted, "stop": stop, "calls": calls, "reached_floor": exhausted}


# ── the rule ─────────────────────────────────────────────────────────────────────────────────
def test_every_name_refused_at_its_first_ask_is_a_refused_night():
    assert fwd.refused_every_name([_row(t) for t in NAMES], "partial") is True


def test_a_vendor_429_and_the_refusals_it_starts_count_as_one_refused_night():
    rows = [_row("SPY", stop=RATE_LIMITED)] + [_row(t) for t in NAMES[1:]]
    assert fwd.refused_every_name(rows, "partial") is True


def test_pages_held_from_an_earlier_night_do_not_make_tonight_a_walk():
    """A row's `pages` is what the table holds; `calls` is what this attempt asked."""
    assert fwd.refused_every_name([_row("SPY", pages=9)], "partial") is True


@pytest.mark.parametrize("rows,status,why", [
    ([_row("SPY", calls=4, pages=3)] + [_row(t) for t in NAMES[1:]], "partial", "one name stored pages first"),
    ([_row("SPY", stop="reached prints executed before", calls=9, exhausted=True, pages=9)], "partial", "a real walk"),
    ([_row("SPY", stop="error: TimeoutError: x")], "partial", "a vendor failure, not a refusal"),
    ([_row("SPY", stop="vendor returned no rows", exhausted=True)], "ok", "a finished night"),
    ([_row("SPY")], "ok", "the session itself was already complete"),
    ([], "partial", "nothing was asked"),
])
def test_anything_else_is_not(rows, status, why):
    assert fwd.refused_every_name(rows, status) is False, why


# ── the walk: flagged after the store, stored exactly as before ──────────────────────────────
class _Conn:
    def __init__(self, sink):
        self.sink = sink

    async def execute(self, sql, *a):
        if "UPDATE darkpool_backfill_runs" in sql:
            self.sink["stored"] = {"calls": a[0], "stop_reason": a[1], "summary": json.loads(a[2])}

    async def fetch(self, *a):
        return []

    async def fetchval(self, *a):
        return 20


class _Pool:
    def __init__(self, sink):
        self.sink = sink

    def acquire(self):
        conn = _Conn(self.sink)

        class _A:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False
        return _A()


def _wire(monkeypatch, collect, sink):
    import database.postgres_client as pg
    from jobs import darkpool_backfill as census
    from jobs import job_runs

    async def _start(job, session):
        return 7

    async def _finish(run_id, status, rows_touched=None, skip_reason=None, error=None):
        sink["job_row"] = (status, skip_reason)

    async def _pool():
        return _Pool(sink)

    async def _noop(*a, **k):
        return {}

    monkeypatch.setattr(job_runs, "start_run", _start)
    monkeypatch.setattr(job_runs, "finish_run", _finish)
    monkeypatch.setattr(census, "collect_one", collect)
    monkeypatch.setattr(census, "refresh_completeness", _noop)
    monkeypatch.setattr(census.Budget, "check_account", _noop)
    monkeypatch.setattr(pg, "get_postgres_client", _pool)
    monkeypatch.setattr(fwd, "catchup_sessions", lambda *a: [])
    monkeypatch.setitem(gov.FOREIGN_RESERVE_QUOTAS, fwd.CALLER_TAG, (400, gov.TIER_STANDARD))
    monkeypatch.setenv(fwd.ENV_FLAG, "true")


def _collector(kind):
    async def collect(pool, ticker, session, budget, caller=None):
        budget.spend()
        if kind["now"] == "refused":
            return _row(ticker)
        return _row(ticker, stop="reached prints executed before the 04:00 ET start", calls=9,
                    exhausted=True, pages=9)
    return collect


WED_2031 = datetime(2026, 12, 16, 20, 31, tzinfo=ET)


def test_a_refused_night_is_flagged_and_its_stored_row_has_no_new_key(monkeypatch):
    sink = {}
    _wire(monkeypatch, _collector({"now": "refused"}), sink)
    out = asyncio.run(fwd.walk_night(now=WED_2031))
    assert out["refused"] is True and out["status"] == "partial"
    assert "refused" not in sink["stored"]["summary"]                    # stored exactly as before
    assert sink["stored"]["summary"]["pages"] == 0 and sink["job_row"][0] == "partial"


def test_a_real_night_is_not_flagged(monkeypatch):
    sink = {}
    _wire(monkeypatch, _collector({"now": "real"}), sink)
    out = asyncio.run(fwd.walk_night(now=WED_2031))
    assert out["refused"] is False and out["status"] == "ok" and out["pages"] == 72


# ── the loop ─────────────────────────────────────────────────────────────────────────────────
class _Stop(Exception):
    pass


def _drive(monkeypatch, kind, start, minutes):
    """Run the real loop on a fake clock, one tick a minute, and count the walks."""
    clock = {"now": start.astimezone(timezone.utc)}
    walks = []
    real_walk = fwd.walk_night

    class _DT(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"] if tz is None else clock["now"].astimezone(tz)

    async def walk(now=None, session=None):
        walks.append(now)
        kind["now"] = kind["plan"](len(walks))
        return await real_walk(now=now, session=session)

    ticks = {"n": 0}

    async def sleep(seconds):
        if seconds == 120:
            return
        ticks["n"] += 1
        clock["now"] += timedelta(seconds=seconds)
        if ticks["n"] >= minutes:
            raise _Stop

    async def no_load():
        return None

    monkeypatch.setattr(fwd, "datetime", _DT)
    monkeypatch.setattr(fwd, "walk_night", walk)
    monkeypatch.setattr(fwd, "load_last_night", no_load)
    monkeypatch.setattr(fwd.asyncio, "sleep", sleep)
    with pytest.raises(_Stop):
        asyncio.run(fwd.run_forever())
    return walks


def test_the_loop_asks_again_each_minute_and_stops_after_the_real_walk(monkeypatch):
    """12-23's own shape: refused through a ten-minute back-off, then served."""
    sink, kind = {}, {"plan": lambda n: "refused" if n <= 6 else "real"}
    _wire(monkeypatch, _collector(kind), sink)
    walks = _drive(monkeypatch, kind, WED_2031, minutes=30)
    assert len(walks) == 7                                               # six refused, one real, no more
    assert (walks[-1] - walks[0]) == timedelta(minutes=6)
    assert len(fwd._fired) == 1 and list(fwd._refused.values()) == [6]


def test_it_stops_asking_when_the_window_closes(monkeypatch):
    sink, kind = {}, {"plan": lambda n: "refused"}
    _wire(monkeypatch, _collector(kind), sink)
    walks = _drive(monkeypatch, kind, datetime(2026, 12, 16, 23, 55, tzinfo=ET), minutes=30)
    assert len(walks) == 5 and not fwd._fired                            # 23:55 to 23:59 ET


# ── /health's words ──────────────────────────────────────────────────────────────────────────
def _last(**kw):
    base = {"session": "2026-12-16", "status": "partial", "collected": 8, "pages": 0, "exhausted": 0,
            "catchup_collected": 0, "catchup_exhausted": 0, "already_done": 0,
            "status_reason": "cut mid-walk: SPY; stop: SPY: " + REFUSED}
    base.update(kw)
    return base


def test_the_words_name_the_night_the_cause_and_what_happens_next():
    trying = fwd.night_words(_last(refused=True), attempts=3, still_trying=True)
    assert trying == ("2026-12-16: NOTHING COLLECTED, no page was stored: the governor refused every name it "
                      "asked for; asked 3 times so far, trying again each minute until 23:59 ET")
    after = fwd.night_words(_last(refused=True), attempts=3)
    assert after.endswith("; the session waits in the backlog for the next night's walk")


@pytest.mark.parametrize("last", [{}, _last(status="ok", exhausted=8), _last(pages=4),
                                  _last(exhausted=1), _last(already_done=3)])
def test_no_words_when_something_was_collected(last):
    assert fwd.night_words(last) is None


def test_the_words_survive_a_restart_by_reading_the_stored_run(monkeypatch):
    """The stored run has no `refused` key: the words come from its own figures and reason."""
    import database.postgres_client as pg

    class _C(_Conn):
        async def fetchval(self, sql, *a):
            assert sql.lstrip().startswith("SELECT")
            return json.dumps(_last())

    class _P(_Pool):
        def acquire(self):
            conn = _C(self.sink)

            class _A:
                async def __aenter__(self):
                    return conn

                async def __aexit__(self, *a):
                    return False
            return _A()

    async def _pool():
        return _P({})
    monkeypatch.setattr(pg, "get_postgres_client", _pool)
    asyncio.run(fwd.load_last_night())
    assert fwd._last_result["read_from"] == "the stored run, after a restart"
    st = asyncio.run(fwd.status())
    assert "NOTHING COLLECTED" in st["words"] and "governor refused every name" in st["words"]


def test_an_unreadable_stored_run_is_logged_never_raised(monkeypatch):
    import database.postgres_client as pg

    async def _pool():
        raise RuntimeError("no database")
    monkeypatch.setattr(pg, "get_postgres_client", _pool)
    asyncio.run(fwd.load_last_night())
    assert fwd._last_result == {} and asyncio.run(fwd.status())["words"] is None
