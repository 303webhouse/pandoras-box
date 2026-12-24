"""Which libraries each build runs on, kept in job_runs (R-IV.1661(f)3).

Railway installs from the ROOT requirements.txt, where most lines say "this version or newer", so a
build can bring newer libraries than the tests ran with, and nothing said so: on 2026-12-24 the live
server turned out to run FastAPI 0.137 or newer, the tests 0.109. After each start the installed set
is compared with the newest row, and a row is written only when it differs. The rows are the history:
what changed, and on which build.

Read it in the database, or signed in at GET /api/monitoring/libraries. Never on /health.
"""
import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

JOB_NAME = "library_versions"
BOOT_DELAY_S = 90           # after the start-up reads

NEWEST_SQL = """SELECT detail FROM job_runs WHERE job_name = $1 AND status = 'ok' AND detail IS NOT NULL
                 ORDER BY started_at DESC LIMIT 1"""


def differences(old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> Dict[str, list]:
    """{library: [before, after]}, Python itself included; None where it was not there."""
    before = dict((old or {}).get("all") or {}, python=(old or {}).get("python"))
    after = dict(new.get("all") or {}, python=new.get("python"))
    return {k: [before.get(k), after.get(k)] for k in sorted(set(before) | set(after))
            if before.get(k) != after.get(k)}


async def record(now: Optional[datetime] = None) -> Optional[Dict[str, list]]:
    """Write a row if the installed set is new. Returns what changed; {} when nothing did; None when
    the last row could not be read (then nothing is written: a first row must not be guessed)."""
    import json

    from build_identity import installed_libraries
    from database.postgres_client import get_postgres_client
    from jobs.job_runs import STATUS_OK, finish_run, start_run

    here = await asyncio.to_thread(installed_libraries)
    if not here["all"]:
        return None
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        last = await conn.fetchval(NEWEST_SQL, JOB_NAME)
    if isinstance(last, str):
        last = json.loads(last)
    changed = differences(last, here)
    if not changed:
        return {}
    now = now or datetime.now(timezone.utc)
    run = await start_run(JOB_NAME, now.astimezone(ZoneInfo("America/New_York")).date())
    await finish_run(run, STATUS_OK, rows_touched=len(changed), detail=dict(
        here, build=(os.getenv("RAILWAY_GIT_COMMIT_SHA") or "")[:8] or None,
        changed=changed if last else None))
    return changed


async def run_once_after_boot() -> None:
    """Started once from main.py. Never raises."""
    try:
        await asyncio.sleep(BOOT_DELAY_S)
        changed = await record()
        logger.info("[library_record] %s", "unreadable" if changed is None else "%d changed" % len(changed))
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[library_record] not recorded: %s", type(exc).__name__)
