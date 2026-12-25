"""`closed_positions.quantity` holds a number with decimals (R-IV.1672(b)1).

WHY. The column was INTEGER, and a sale is not always of whole shares. The driver turns a float
into an int for an integer column without a word, so a close of 12.345 shares was stored here as
12. The lots, the cash and the realized figure of that same close were right; only this table's
size was cut.

ONCE. The step runs while the live column is still a whole-number type. Every later boot reads one
row of the catalogue and leaves. A new database gets the decimal column from CREATE TABLE.

OLD ROWS ARE NOT TOUCHED: a stored 12 stays 12. A row that was cut before stays cut; its true size
is in its lots.

THE LOCK. Changing the type rewrites the table under an exclusive lock. It holds a few hundred
rows, so that is milliseconds; a lock that cannot be had within five seconds is given up, and the
next boot tries again. How many rows there were and how long the change took are recorded once, in
job_runs. Nothing here ever raises: a boot does not depend on it, and the insert in
`close_position` works on both kinds of column.
"""
from __future__ import annotations

import json
import logging
import time

logger = logging.getLogger(__name__)

TABLE = "closed_positions"
JOB = "closed_quantity_decimal"

#: What information_schema calls the types that cannot hold a fraction.
WHOLE_NUMBER_TYPES = ("smallint", "integer", "bigint")


async def ensure_closed_quantity_decimal(conn) -> str:
    """Make the live column NUMERIC if it is still a whole-number one. Returns what it did."""
    try:
        kind = await conn.fetchval(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = $1 AND column_name = 'quantity'",
            TABLE)
        if kind not in WHOLE_NUMBER_TYPES:
            return "unchanged"
        rows = await conn.fetchval("SELECT COUNT(*) FROM closed_positions")
        began = time.monotonic()
        async with conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '5s'")
            await conn.execute(
                "ALTER TABLE closed_positions ALTER COLUMN quantity TYPE NUMERIC USING quantity::numeric")
        took_ms = round((time.monotonic() - began) * 1000.0, 1)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[boot] closed_positions.quantity still whole numbers this boot: %s",
                       type(exc).__name__)
        return "failed: " + type(exc).__name__
    logger.warning("[boot] closed_positions.quantity takes decimals now (%s rows, %s ms)", rows, took_ms)
    try:
        await conn.execute(
            "INSERT INTO job_runs (job_name, session_date, status, finished_at, rows_touched, detail) "
            "VALUES ($1, CURRENT_DATE, 'ok', NOW(), $2, $3::jsonb)",
            JOB, int(rows or 0), json.dumps({"from": kind, "to": "numeric", "took_ms": took_ms}))
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[boot] closed_positions.quantity: the change is not on record: %s",
                       type(exc).__name__)
    return "changed: %s rows, %s ms" % (rows, took_ms)
