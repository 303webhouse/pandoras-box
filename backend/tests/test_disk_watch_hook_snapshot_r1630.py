"""R-IV.1630(c)3 the disk watch, and R-IV.1628(d)5 the 16:05 ET hook_exits snapshot.

Both ride the silence push's 5-minute loop. The disk watch is display plus one push a day; the
snapshot is one row per session. Made-up figures; real pure functions; the database stubbed.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone

from stable_engine import silence_push as sp
from stable_engine import storage_watch as sw

UTC = timezone.utc
MB = 1048576


def test_the_block_is_database_plus_wal_against_3900():
    now = datetime(2026, 12, 22, 13, 0, tzinfo=UTC)
    b = sw.block_from(2864 * MB, 688 * MB, now)
    assert (b["database_mb"], b["wal_mb"], b["total_mb"]) == (2864, 688, 3552)
    assert b["line_mb"] == 3900 and b["over_line"] is False and b["volume_mb"] == 5000
    assert sw.block_from(3200 * MB, 701 * MB, now)["over_line"] is True     # 3,901
    assert sw.block_from(3200 * MB, 700 * MB, now)["over_line"] is False    # exactly the line


def test_an_unreadable_size_is_none_never_zero(monkeypatch):
    import database.postgres_client as pg

    async def _boom():
        raise RuntimeError("down")

    monkeypatch.setattr(pg, "get_postgres_client", _boom)
    b = asyncio.run(sw.storage_summary())
    assert b["total_mb"] is None and b["over_line"] is None and b["error"] == "RuntimeError"
    assert sp.decide_disk(b, datetime(2026, 12, 22, 13, 0, tzinfo=UTC)) is None


def test_the_push_names_the_figure_and_carries_no_money():
    now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)                     # a Saturday: any day
    b = sw.block_from(3250 * MB, 700 * MB, now)
    a = sp.decide_disk(b, now)
    assert a["rule"] == "disk" and a["subject"] == "" and a["session_date"] == date(2026, 12, 26)
    assert "3950 MB" in a["text"] and "3250" in a["text"] and "700" in a["text"]
    from integrations import ntfy_push
    ntfy_push._assert_no_money(a["text"])                                # no figure to the cent
    assert sp.decide_disk(sw.block_from(1000 * MB, 100 * MB, now), now) is None


def test_the_disk_rule_fires_once_a_day_through_the_loop(monkeypatch):
    fired = []

    async def _fake_fire(alert, **k):
        fired.append(alert["rule"])
        return True

    async def _over(now=None):
        return sw.block_from(3300 * MB, 700 * MB, now)

    monkeypatch.setattr(sp, "fire", _fake_fire)
    monkeypatch.setattr(sw, "storage_summary", _over)

    async def _health():
        return {"status": "healthy"}

    w = sp.Watcher(_health)
    sat = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
    asyncio.run(w.tick(sat))
    asyncio.run(w.tick(sat.replace(minute=5)))
    assert fired == ["disk"]


def test_the_snapshot_window_is_1605_to_1630_on_a_trading_day():
    mon = datetime(2026, 12, 21, 21, 5, tzinfo=UTC)                     # 16:05 ET
    assert sp.hook_snapshot_due(mon, True)
    assert not sp.hook_snapshot_due(mon.replace(minute=4), True)        # 16:04
    assert not sp.hook_snapshot_due(mon.replace(minute=30), True)       # 16:30
    assert not sp.hook_snapshot_due(mon, False)


class _Cur:
    def __init__(self, store):
        self.store, self.last = store, None

    def __enter__(self):
        return self

    def __exit__(self, *e):
        return False

    def execute(self, sql, args=None):
        if sql.lstrip().startswith("INSERT INTO hook_exits_daily"):
            key = args[0]
            if key in self.store:
                self.last = None
            else:
                self.store[key] = args
                self.last = (key,)

    def fetchone(self):
        return self.last


class _Conn:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *e):
        return False

    def cursor(self):
        return _Cur(self.store)


def test_one_snapshot_row_per_session_with_its_counting_window(monkeypatch):
    from stable_engine import db
    from stable_engine import signals_freshness as sf
    store = {}
    monkeypatch.setattr(db, "connect", lambda: _Conn(store))
    monkeypatch.setattr(sf, "_HOOK_EXITS", {"tradingview": {"received": 66, "dedup_2h": 12}})
    now = datetime(2026, 12, 21, 21, 6, tzinfo=UTC)
    assert sp.write_hook_snapshot(now) is True
    assert sp.write_hook_snapshot(now.replace(minute=11)) is False      # the session has its row
    (d, taken, since, exits, persist), = store.values()
    assert d == date(2026, 12, 21) and since == sf.COUNTING_SINCE
    assert json.loads(exits)["tradingview"]["received"] == 66
