"""The disk watch (R-IV.1630(c)3). DISPLAY PLUS ONE PUSH; it changes no status.

Railway's Postgres volume is 5,000 MB and cannot grow on the Hobby plan. QUERY's reading at
02:20Z 12-20 was 4,085 MB used, of which the database (2,813 MB) plus its WAL (720 MB) was all
that SQL can see; about 550 MB more is outside them (filesystem overhead and anything SQL cannot
list). So the figure watched here is DATABASE PLUS WAL, and its line is 3,900 MB: with the ~550
MB outside them that is about 89% of the volume.

  /health -> storage: {database_mb, wal_mb, total_mb, line_mb, over_line, volume_mb, read_at}
  silence push -> one push a day while total_mb > LINE_MB, naming the figure (rule "disk").

READ, NOT CHANGED. pg_database_size(current_database()) and the sum of pg_ls_waldir(). The second
needs superuser or pg_monitor; the app connects as `postgres` (rolsuper, read 12-22). If either
read fails the block carries `error` and None figures -- never a made-up 0.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

LINE_MB = 3900          # R-IV.1630(c)3
VOLUME_MB = 5000        # Railway's Hobby limit for this volume
READ_TIMEOUT_S = 5

SQL = ("SELECT pg_database_size(current_database()) AS db_bytes,"
       " (SELECT COALESCE(sum(size), 0) FROM pg_ls_waldir()) AS wal_bytes")


def block_from(db_bytes, wal_bytes, now: datetime) -> dict:
    """The /health storage block from the two byte counts. Pure."""
    db_mb = round(int(db_bytes) / 1048576)
    wal_mb = round(int(wal_bytes) / 1048576)
    total = db_mb + wal_mb
    return {"database_mb": db_mb, "wal_mb": wal_mb, "total_mb": total,
            "line_mb": LINE_MB, "over_line": total > LINE_MB, "volume_mb": VOLUME_MB,
            "read_at": now.isoformat(),
            "note": "database plus WAL; about 550 MB of the volume lies outside them (12-20)"}


async def storage_summary(now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    try:
        from database.postgres_client import get_postgres_client

        async def _read():
            pool = await get_postgres_client()
            async with pool.acquire() as conn:
                return await conn.fetchrow(SQL)

        row = await asyncio.wait_for(_read(), timeout=READ_TIMEOUT_S)
        return block_from(row["db_bytes"], row["wal_bytes"], now)
    except Exception as e:                                          # noqa: BLE001
        logger.warning("[storage_watch] unreadable: %s", type(e).__name__)
        return {"database_mb": None, "wal_mb": None, "total_mb": None, "line_mb": LINE_MB,
                "over_line": None, "volume_mb": VOLUME_MB, "read_at": now.isoformat(),
                "error": type(e).__name__}
