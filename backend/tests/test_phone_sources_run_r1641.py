"""The REAL reads behind the phone's Home and screens, run against a stand-in database.

Every other phone test replaces the sources with stand-ins, so a read that could not run at all
passed 350 focused tests and a full gate and failed on its first live call (build 34, 2026-12-24
05:31Z: the implied-volatility read asked a forward-only calendar helper to step back). These run
the sources' own bodies. Made-up numbers only; no database, no vendor."""
from __future__ import annotations

import asyncio
import sys
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0])

from stable_engine import phone_home as ph  # noqa: E402

UTC = timezone.utc
NIGHT = datetime(2026, 12, 24, 5, 31, tzinfo=UTC)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class FakeConn:
    """Answers every read with no rows unless `rows` names the table; records what was asked."""

    def __init__(self, rows=None):
        self.rows, self.asked = rows or {}, []

    def _for(self, sql):
        return next((v for k, v in self.rows.items() if k in sql), [])

    async def fetch(self, sql, *args):
        self.asked.append((sql, args))
        return self._for(sql)

    async def fetchrow(self, sql, *args):
        self.asked.append((sql, args))
        return next(iter(self._for(sql)), None)

    async def fetchval(self, sql, *args):
        self.asked.append((sql, args))
        return None

    async def execute(self, sql, *args):
        raise AssertionError("a phone read wrote to the database: " + sql[:60])


class FakePool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _C:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False
        return _C()


@pytest.fixture
def db(monkeypatch):
    import database.postgres_client as pg
    conn = FakeConn()
    monkeypatch.setattr(pg, "get_postgres_client", AsyncMock(return_value=FakePool(conn)))
    monkeypatch.setattr(ph, "_now", lambda: NIGHT)
    ph.reset_for_tests()
    yield conn
    ph.reset_for_tests()


@pytest.mark.parametrize("now,want", [
    (NIGHT, date(2026, 12, 17)),                                       # Wed 12-23 back to Thu 12-17
    (datetime(2026, 12, 28, 14, 0, tzinfo=UTC), date(2026, 12, 18)),   # over Christmas and a weekend
    (datetime(2027, 1, 4, 23, 0, tzinfo=UTC), date(2026, 12, 28)),     # over New Year
])
def test_the_last_five_sessions_are_counted_backwards_over_holidays(now, want):
    assert ph.recent_sessions_start(now) == want


#: Each source that reads our own database. A new one belongs in this list.
DB_SOURCES = ("trend", "iv", "tide_rows", "levels_in", "vol_exit", "vol_cd", "vol_markup", "tide_last", "reports")


@pytest.mark.parametrize("name", DB_SOURCES)
def test_every_database_read_runs_and_only_reads(db, name):
    _run(ph._sources()[name]())
    assert db.asked, "the source never reached the database"
    assert all(sql.lstrip().upper().startswith(("SELECT", "WITH")) for sql, _ in db.asked)


def test_the_implied_volatility_read_asks_for_five_sessions_and_returns_the_rows(db):
    db.rows = {"iv_snapshots": [{"ticker": "SPY", "iv_30d": 0.17, "session_date": date(2026, 12, 22)}]}
    assert _run(ph._sources()["iv"]()) == {"SPY": {"iv_30d": 0.17, "session_date": "2026-12-22"}}
    (_, args), = db.asked
    assert args == (list(ph.IV_TICKERS), date(2026, 12, 17))


def test_an_index_tile_takes_its_own_implied_volatility_through_the_real_read(db):
    """The whole path: the real read, then the tile. Not the VIX fallback."""
    db.rows = {"iv_snapshots": [{"ticker": "IWM", "iv_30d": 0.254, "session_date": date(2026, 12, 23)}]}
    data, err = _run(ph._read("iv", ph._sources()["iv"], 1000.0))
    assert err is None
    tile = ph._attach_usual({"name": "Russell", "pct": 0.8}, data, {"VIX": {"prior_close": 14.0}})
    assert tile["usual"]["rule"] == "options"
    assert tile["usual"]["size"] == pytest.approx(25.4 / 252 ** 0.5, abs=0.01)
