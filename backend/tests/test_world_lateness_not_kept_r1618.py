"""R-IV.1618(b)5: a closed line no longer carries an old lateness.

The upsert kept the last measured lateness with COALESCE whenever a read had none, so after each
close every index's stored row (and its closed line) showed the lateness of its last open read.
The stored lateness is now the read's own, None included.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone

from stable_engine import db
from stable_engine import world_indexes as wi


class _Cur:
    def __init__(self, sink):
        self.sink = sink

    def execute(self, sql, params=None):
        self.sink.append((" ".join(sql.split()), params))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Conn:
    def __init__(self, sink):
        self.sink = sink

    def cursor(self):
        return _Cur(self.sink)


def _row(status, late):
    t = datetime(2026, 12, 15, 6, 25, tzinfo=timezone.utc)
    return {"symbol": "^N225", "label": "Nikkei 225", "last": 50000.0, "prev_close": 49900.0,
            "prev_date": date(2026, 12, 14), "pct": 0.2, "bar_ts": t, "session_date": date(2026, 12, 15),
            "lateness_s": late, "status": status, "reason": None, "fetched_at": t}


def _store(monkeypatch, rows):
    sink = []

    @contextmanager
    def connect():
        yield _Conn(sink)
    monkeypatch.setattr(db, "connect", connect)
    monkeypatch.setattr(db, "init_schema", lambda: None)
    wi.store(rows)
    return sink


def test_the_upsert_stores_the_reads_own_lateness(monkeypatch):
    sink = _store(monkeypatch, [_row(wi.CLOSED, None)])
    upsert = [s for s, _ in sink if s.startswith("INSERT INTO stable_world_indexes ")]
    assert len(upsert) == 1
    assert "lateness_s=EXCLUDED.lateness_s," in upsert[0]
    assert "COALESCE" not in upsert[0]


def test_a_closed_read_passes_none_and_an_open_read_its_measure(monkeypatch):
    sink = _store(monkeypatch, [_row(wi.CLOSED, None), _row(wi.OPEN, 780)])
    params = [p for s, p in sink if s.startswith("INSERT INTO stable_world_indexes ")]
    # (symbol, label, last, prev_close, prev_date, pct, bar_ts, session_date, lateness_s, ...)
    assert [p[8] for p in params] == [None, 780]


def test_every_read_is_still_appended_to_the_history(monkeypatch):
    sink = _store(monkeypatch, [_row(wi.CLOSED, None), _row(wi.OPEN, 780)])
    assert sum(1 for s, _ in sink if s.startswith("INSERT INTO stable_world_index_reads ")) == 2
