"""The disk watch (R-IV.1630(c)3, rebuilt by R-IV.1666(d)). It changes no status.

ONE IDEA: A PUSH IS FOR SOMETHING HE HAS TO DO. Railway's Postgres volume is 5,000 MB and cannot grow
on the Hobby plan. Three things are on it:
  * the DATA, which only grows. It is what the lines are for;
  * the LOG FILES (WAL), which Postgres keeps for reuse up to max_wal_size and shrinks by itself. On
    2026-12-24 they grew by 288 MB in a day and the old line, data plus log files at 3,900, would have
    called that a full disk;
  * about 550 MB outside both, which Railway counts and no SQL can list (12-20, 12-22).

  data at 3,200, 3,300 and 3,400 MB   one push each, with the room left (silence_push, rule "disk_data")
  all three together at 4,850 MB      a push at once and once a day while it lasts, whichever part it is
  log files alone                     nothing

THE THREE LINES HANG ON max_wal_size as the server reads it. At 1,024 MB the data has 5,000 - 550 -
1,024 = 3,426 MB, and the lines stand 226, 126 and 26 before that. Lower the setting and they move up.

  /health -> storage: {database_mb, wal_mb, total_mb, outside_mb, used_mb, max_wal_mb, room_mb,
                       data_lines_mb, line_mb, over_line, volume_mb, read_at, note}
  line_mb is the next line the data has not reached; over_line says that it has reached one.

READ, NOT CHANGED. pg_database_size(current_database()), the sum of pg_ls_waldir() and the setting. The
second needs superuser or pg_monitor; the app connects as `postgres` (rolsuper, read 12-22). If a
read fails the block carries `error` and None figures -- never a made-up 0.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import List, Optional

logger = logging.getLogger(__name__)

VOLUME_MB = 5000        # Railway's Hobby limit for this volume
OUTSIDE_MB = 550        # on the volume, in neither the database nor its log files
FULL_MB = 4850          # R-IV.1666(d)3: all three parts together
#: R-IV.1666(d)1, for max_wal_size at 1,024 MB; data_lines() moves them with the setting.
DATA_LINES_MB = (3200, 3300, 3400)
MAX_WAL_THEN_MB = 1024
READ_TIMEOUT_S = 5
NOTE = ("the lines are for the data alone; the log files (WAL) shrink by themselves; about 550 MB of the volume "
        "lies outside both (12-20)")

SQL = ("SELECT pg_database_size(current_database()) AS db_bytes,"
       " (SELECT COALESCE(sum(size), 0) FROM pg_ls_waldir()) AS wal_bytes,"
       " (SELECT setting::bigint FROM pg_settings WHERE name = 'max_wal_size') AS max_wal_mb")


def data_lines(max_wal_mb: Optional[int]) -> List[int]:
    """The three lines for the data, moved by as much as the log files' limit has moved."""
    limit = MAX_WAL_THEN_MB if not max_wal_mb else int(max_wal_mb)
    return [line + MAX_WAL_THEN_MB - limit for line in DATA_LINES_MB]


def block_from(db_bytes, wal_bytes, now: datetime, max_wal_mb: Optional[int] = None) -> dict:
    """The /health storage block. Pure."""
    data = round(int(db_bytes) / 1048576)
    wal = round(int(wal_bytes) / 1048576)
    limit = MAX_WAL_THEN_MB if not max_wal_mb else int(max_wal_mb)
    lines = data_lines(max_wal_mb)
    return {"database_mb": data, "wal_mb": wal, "total_mb": data + wal, "outside_mb": OUTSIDE_MB,
            "used_mb": data + wal + OUTSIDE_MB, "max_wal_mb": limit, "room_mb": VOLUME_MB - OUTSIDE_MB - limit - data,
            "data_lines_mb": lines, "line_mb": next((x for x in lines if data < x), lines[-1]), "over_line": data >= lines[0],
            "volume_mb": VOLUME_MB, "read_at": now.isoformat(), "note": NOTE}


async def storage_summary(now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    try:
        from database.postgres_client import get_postgres_client

        async def _read():
            pool = await get_postgres_client()
            async with pool.acquire() as conn:
                return await conn.fetchrow(SQL)

        row = await asyncio.wait_for(_read(), timeout=READ_TIMEOUT_S)
        return block_from(row["db_bytes"], row["wal_bytes"], now, row["max_wal_mb"])
    except Exception as e:                                          # noqa: BLE001
        logger.warning("[storage_watch] unreadable: %s", type(e).__name__)
        return {"database_mb": None, "wal_mb": None, "total_mb": None, "used_mb": None, "room_mb": None,
                "line_mb": None, "over_line": None, "volume_mb": VOLUME_MB, "read_at": now.isoformat(),
                "error": type(e).__name__}
