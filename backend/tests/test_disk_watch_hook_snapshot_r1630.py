"""R-IV.1628(d)5: the 16:05 ET hook_exits snapshot, one row per session.

It rides the silence push's 5-minute loop. Made-up figures; real pure functions; the database stubbed.
The disk watch, which was tested here, is in test_disk_watch_r1666.py since it was rebuilt.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from stable_engine import silence_push as sp

UTC = timezone.utc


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
