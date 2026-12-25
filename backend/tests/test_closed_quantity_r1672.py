"""R-IV.1672(b)1: a closed trade keeps its fraction of a share.

`closed_positions.quantity` was INTEGER, and asyncpg turns a float into an int for an integer
column without a word: a close of 12.345 shares was stored as 12. The column takes decimals now --
changed once, at a start, while it is still a whole-number type -- and the close hands over the
exact figure that was typed. Every row here is made up.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from database import closed_quantity as CQ


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# --- the step at a start -------------------------------------------------------------------
class _Conn:
    """Answers the step's two questions and records, in order, what it does to the database."""

    def __init__(self, kind, rows=172, fail_on=None):
        self.kind, self.rows, self.fail_on = kind, rows, fail_on
        self.done = []

    async def fetchval(self, sql, *args):
        s = " ".join(sql.split())
        if "information_schema.columns" in s:
            assert args == ("closed_positions",)
            return self.kind
        assert s == "SELECT COUNT(*) FROM closed_positions"
        return self.rows

    async def execute(self, sql, *args):
        s = " ".join(sql.split())
        if self.fail_on and self.fail_on in s:
            raise RuntimeError("canceling statement due to lock timeout")
        self.done.append((s, args))

    def transaction(self):
        conn = self

        class _Txn:
            async def __aenter__(self): conn.done.append(("BEGIN", ()))
            async def __aexit__(self, exc_type, *a):
                conn.done.append(("ROLLBACK" if exc_type else "COMMIT", ()))
                return False
        return _Txn()


@pytest.mark.parametrize("kind", ["integer", "bigint", "smallint"])
def test_a_whole_number_column_is_changed_once_under_a_short_lock_and_put_on_record(kind):
    conn = _Conn(kind)
    said = _run(CQ.ensure_closed_quantity_decimal(conn))
    assert said.startswith("changed: 172 rows, ")
    steps = [s for s, _ in conn.done]
    assert steps[:4] == [
        "BEGIN", "SET LOCAL lock_timeout = '5s'",
        "ALTER TABLE closed_positions ALTER COLUMN quantity TYPE NUMERIC USING quantity::numeric",
        "COMMIT"]
    assert len(steps) == 5 and steps[4].startswith("INSERT INTO job_runs")
    job, rows, detail = conn.done[4][1]
    detail = json.loads(detail)
    assert (job, rows) == ("closed_quantity_decimal", 172)
    assert detail["from"] == kind and detail["to"] == "numeric" and detail["took_ms"] >= 0


@pytest.mark.parametrize("kind", ["numeric", "double precision", None])
def test_a_column_that_holds_decimals_or_no_table_at_all_is_left_alone(kind):
    """Every boot after the first, and a database that has no such table."""
    conn = _Conn(kind)
    assert _run(CQ.ensure_closed_quantity_decimal(conn)) == "unchanged"
    assert conn.done == []


def test_a_busy_table_is_given_up_and_the_boot_goes_on():
    conn = _Conn("integer", fail_on="ALTER TABLE")
    assert _run(CQ.ensure_closed_quantity_decimal(conn)) == "failed: RuntimeError"
    steps = [s for s, _ in conn.done]
    assert steps == ["BEGIN", "SET LOCAL lock_timeout = '5s'", "ROLLBACK"]     # nothing on record


def test_a_record_that_cannot_be_written_does_not_undo_the_change():
    conn = _Conn("integer", fail_on="INSERT INTO job_runs")
    assert _run(CQ.ensure_closed_quantity_decimal(conn)).startswith("changed: ")
    assert [s for s, _ in conn.done][-1] == "COMMIT"


def test_the_step_reads_no_row_and_changes_no_row():
    """Old rows are not touched, and nothing here says what Nick closed."""
    src = inspect.getsource(CQ)
    code = src[src.index("async def ensure_closed_quantity_decimal"):]
    assert not re.search(r"\b(UPDATE|DELETE|TRUNCATE)\b", code)
    assert "SELECT *" not in code and "ticker" not in code


def test_a_new_database_gets_the_decimal_column_and_the_step_runs_after_the_table():
    from database import postgres_client as PC
    src = inspect.getsource(PC.init_database)
    at = src.index("CREATE TABLE IF NOT EXISTS closed_positions (")
    table = src[at:src.index('"""', at)]
    assert re.search(r"^\s+quantity NUMERIC NOT NULL,$", table, re.M)
    assert at < src.index("await ensure_closed_quantity_decimal(conn)")


def test_the_reviewable_copy_says_the_same_statement():
    import pathlib
    sql = (pathlib.Path(__file__).resolve().parents[2] / "migrations"
           / "058_closed_positions_quantity_numeric.sql").read_text(encoding="utf-8")
    said = "ALTER TABLE closed_positions ALTER COLUMN quantity TYPE NUMERIC USING quantity::numeric"
    assert said in " ".join(sql.split())
    assert said in inspect.getsource(CQ.ensure_closed_quantity_decimal)


# --- the close hands over what was typed ---------------------------------------------------
STOCK = {
    "position_id": "p_made_up", "ticker": "ZZZZ", "asset_type": "EQUITY", "account": "ROBINHOOD",
    "status": "OPEN", "structure": "stock", "direction": "LONG", "quantity": 12.345,
    "entry_price": 10.0, "cost_basis": 123.45, "long_strike": None, "short_strike": None,
    "expiry": None, "entry_date": None, "created_at": None, "signal_id": None,
}


def _closed_row(monkeypatch, *, held, quantity):
    """Runs the real close route on a made-up row and returns the closed_positions insert's values."""
    from tests import test_partial_exit_scales_legs as H
    from api import unified_positions as U

    row = {**STOCK, "quantity": held}
    pool, conn = H._close_pool(row, has_lots=False, lots_sum=0.0, legs_shape={"n": 0, "shapes": 0})
    monkeypatch.setattr(U, "get_postgres_client", AsyncMock(return_value=pool))
    monkeypatch.setattr(U, "name_actor", AsyncMock())
    monkeypatch.setattr(U, "_adjust_account_cash_with_conn", AsyncMock(return_value=True))
    monkeypatch.setattr(U.manager, "broadcast_position_update", AsyncMock())
    monkeypatch.setattr(U.asyncio, "ensure_future", lambda coro, *a, **k: coro.close())
    out = _run(U.close_position("p_made_up", U.ClosePositionRequest(exit_price=11.0, quantity=quantity)))
    return out, [args for s, args in conn.executed if s.startswith("INSERT INTO closed_positions")]


@pytest.mark.parametrize("held, typed", [(12.345, "12.345"), (0.1, "0.1"), (7.0, "7")])
@pytest.mark.parametrize("sent", ["all", "nothing"])
def test_a_full_close_stores_the_size_to_the_last_digit(monkeypatch, held, typed, sent):
    out, rows = _closed_row(monkeypatch, held=held, quantity=held if sent == "all" else None)
    assert out["status"] == "closed" and len(rows) == 1
    stored = rows[0][3]
    assert isinstance(stored, Decimal), "a float would be stored with its fifty binary digits"
    assert stored == Decimal(typed)


def test_a_partial_close_still_writes_no_closed_row(monkeypatch):
    out, rows = _closed_row(monkeypatch, held=12.345, quantity=2.5)
    assert out["status"] == "partial_close" and rows == []


def test_a_column_that_is_still_whole_takes_the_same_value_as_before():
    """The boot's change can fail. The driver calls int() for an integer column, so the close still
    goes through and stores what it stored until now."""
    assert int(Decimal("12.345")) == int(12.345) == 12


# --- what the route answers ----------------------------------------------------------------
def test_positions_closed_answers_the_fraction_and_old_rows_read_as_before(monkeypatch):
    from api import portfolio as P

    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=[
        {"id": 2, "ticker": "ZZZZ", "quantity": Decimal("12.345")},
        {"id": 1, "ticker": "YYYY", "quantity": Decimal("12")}])
    monkeypatch.setattr(P, "get_postgres_client", AsyncMock(return_value=pool))
    out = json.loads(json.dumps(_run(P.get_closed_positions(ticker=None, limit=50))))
    assert [r["quantity"] for r in out] == [12.345, 12]
