"""R-IV.1554(f), build 4 (R-IV.1548(j) Option A): the daily portfolio snapshot reads the open
positions from unified_positions, not the old trades table.

The column mapping is held here: direction LONG/SHORT (BULLISH/BEARISH mapped), quantity = the
size still held (open_quantity, the lots' sum; convention #29), the opened size only where a row
has no lots, and said so.
"""

import asyncio

import pytest

from analytics import portfolio_monitor as pm


class _Conn:
    def __init__(self, rows):
        self.rows, self.sql = rows, []

    async def fetch(self, sql, *args):
        self.sql.append(sql)
        return self.rows


ROWS = [  # made-up tickers and figures
    {"position_id": "P-AAA", "ticker": "AAA", "direction": "LONG", "quantity": 5, "entry_price": 10.0,
     "stop_loss": 8.0, "status": "OPEN", "account": "ACCT_X", "broker": None},
    {"position_id": "P-BBB", "ticker": "BBB", "direction": "BEARISH", "quantity": 4, "entry_price": 20.0,
     "stop_loss": 21.0, "status": "OPEN", "account": "ACCT_X", "broker": None},
    {"position_id": "P-CCC", "ticker": "CCC", "direction": "SHORT", "quantity": 3, "entry_price": 2.0,
     "stop_loss": None, "status": "OPEN", "account": "ACCT_Y", "broker": None},
]

LOTS = {
    # opened 5, sold 2: holds 3
    "P-AAA": [{"qty": 5, "price": 10.0, "fill_time": "2026-11-02T15:00:00Z"},
              {"qty": -2, "price": 12.0, "fill_time": "2026-11-09T15:00:00Z"}],
    "P-BBB": [{"qty": 4, "price": 20.0, "fill_time": "2026-11-03T15:00:00Z"}],
    # P-CCC: no lots
}


@pytest.fixture
def lots(monkeypatch):
    from services.read_only import positions

    async def fake_fetch(conn, ids):
        return {i: LOTS[i] for i in ids if i in LOTS}
    monkeypatch.setattr(positions, "fetch_lots_by_position", fake_fetch)


def test_open_positions_come_from_unified_positions_with_the_held_size(lots):
    conn = _Conn([dict(r) for r in ROWS])
    out = asyncio.run(pm._load_open_positions(conn))
    sql = " ".join(conn.sql)
    assert "FROM unified_positions" in sql and "status = 'OPEN'" in sql
    assert "FROM trades" not in sql and "FROM positions" not in sql
    by = {p["ticker"]: p for p in out}
    assert by["AAA"]["quantity"] == 3.0 and by["AAA"]["quantity_basis"] == "open_quantity (lots)"
    assert by["BBB"]["direction"] == "SHORT" and by["BBB"]["quantity"] == 4.0
    assert by["CCC"]["quantity"] == 3 and by["CCC"]["quantity_basis"].startswith("quantity opened")


def test_the_snapshot_math_reads_the_mapped_columns(lots):
    conn = _Conn([dict(r) for r in ROWS])
    rows = [p for p in asyncio.run(pm._load_open_positions(conn)) if p["account"] == "ACCT_X"]
    snap = pm._build_account_snapshot("ACCT_X", rows, {}, 1000.0)
    assert snap["total_positions"] == 2
    # AAA long 3 held: risk (10-8)*3 = 6; BBB short 4: risk (21-20)*4 = 4
    assert snap["total_risk"] == pytest.approx(10.0)
    assert snap["net_delta"] == pytest.approx(3 - 4)
    assert snap["direction_exposure"] == {"LONG": pytest.approx(30.0), "SHORT": pytest.approx(80.0)}


def test_no_open_positions_reads_no_lots(monkeypatch):
    from services.read_only import positions

    async def boom(conn, ids):
        raise AssertionError("no lot read for an empty book")
    monkeypatch.setattr(positions, "fetch_lots_by_position", boom)
    assert asyncio.run(pm._load_open_positions(_Conn([]))) == []
