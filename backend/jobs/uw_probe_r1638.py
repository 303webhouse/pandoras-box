"""The one-shot vendor probe -- R-IV.1638(j).

WHAT IT IS FOR. To learn what the Unusual Whales plan Nick already pays for includes. The hub
makes ONE call to each of seven endpoints, once, and records for each only the HTTP status code
and the number of rows that came back. No new spending: eight calls at most, from the foreign
reserve, through the governor.

WHAT IT RECORDS, AND WHAT IT NEVER DOES. `job_runs.detail` = {endpoint name: {"status": int|None,
"rows": int|None}}. Never a response body, never a key, never a header, never a parameter value
beyond what is in this file. Nothing here logs a body either: the log line carries the endpoint
name, the status code and the row count.

ONCE EVER. The guard is a `job_runs` row for this job in ANY state but `skipped`. A run that
died half way left a row behind, and a second run could then spend calls the first already
spent -- so a crashed probe is re-armed by hand (delete the row), never by the next boot. A
pass that made no HTTP call at all (no key, the governor refused every one, the breaker was
open) is closed as `skipped`, which does NOT block: nothing was spent, so nothing is repeated.

GOVERNOR. Every call goes through `integrations.uw_api._uw_request` with `caller=CALLER_TAG`, so
the governor's precheck, the breaker, the token bucket and the per-caller counter all apply.
`status_out` makes it one attempt per call (no retry), so the call count is the call count.
The tag is registered in FOREIGN_RESERVE_QUOTAS at 8, BACKGROUND (shed first), with an off-hours
factor of 1.0 so it runs whenever the first boot after the deploy lands.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
CALLER_TAG = "uw_probe_r1638"
JOB_NAME = "uw_probe_r1638"          # == jobs.job_runs.JOB_UW_PROBE (a test asserts they match)
MAX_CALLS = 8
#: Wait after boot before the one call each: the pools, the governor and the breaker are warm.
BOOT_DELAY_S = 180
PAUSE_BETWEEN_CALLS_S = 2.0
SYMBOL = "SPY"
SECTOR = "Technology"                 # one of the vendor's eleven sector names (api_spec.yaml)
SKEW_DELTA = "25"                     # the spec allows a delta of 25 or 10

#: (name recorded in job_runs.detail, path). `{expiry}` is filled in at run time.
#: Paths are from api_spec.yaml, the vendor's own spec in this repo.
ENDPOINTS: Tuple[Tuple[str, str, Dict[str, str]], ...] = (
    ("top_net_impact", "/api/market/top-net-impact", {}),
    ("oi_change", "/api/market/oi-change", {}),
    ("sector_tide", "/api/market/%s/sector-tide" % SECTOR, {}),
    ("net_flow_expiry", "/api/net-flow/expiry", {}),
    ("historical_risk_reversal_skew",
     "/api/stock/%s/historical-risk-reversal-skew" % SYMBOL,
     {"expiry": "{expiry}", "delta": SKEW_DELTA}),
    ("greek_flow", "/api/stock/%s/greek-flow" % SYMBOL, {}),
    ("spot_exposures_strike", "/api/stock/%s/spot-exposures/strike" % SYMBOL, {}),
)
assert len(ENDPOINTS) <= MAX_CALLS


def row_count(payload: Any) -> Optional[int]:
    """How many rows a response carries. None when there is no usable payload.

    A list is its length. A dict with a `data` list is that list's length; a dict with a `data`
    dict is 1 (one record). Anything else is None -- not zero, because zero would read as "the
    endpoint answered and had nothing".
    """
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return len(data)
        if isinstance(data, dict):
            return 1
    return None


def probe_expiry(today: Optional[date] = None) -> date:
    """The skew endpoint needs one expiry: the first Friday at least a week out, or the trading
    day before it when that Friday is a holiday. Weeklies on SPY always exist."""
    today = today or datetime.now(ET).date()
    d = today + timedelta(days=7)
    d += timedelta(days=(4 - d.weekday()) % 7)
    try:
        from stable_engine.market_calendar import is_trading_day
        for _ in range(4):
            if is_trading_day(d):
                break
            d -= timedelta(days=1)
    except Exception:                                               # noqa: BLE001
        pass
    return d


async def _already_ran() -> Optional[bool]:
    """True = a row exists in any state but `skipped`. None = the table could not be read; the
    caller must NOT run on None -- an unreadable guard is not a licence to spend."""
    try:
        from database.postgres_client import get_postgres_client
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            found = await conn.fetchval(
                "SELECT 1 FROM job_runs WHERE job_name = $1 AND status <> 'skipped' LIMIT 1",
                JOB_NAME)
        return found is not None
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[uw_probe] guard unreadable: %s", type(exc).__name__)
        return None


def tag_is_registered() -> bool:
    try:
        from integrations.uw_governor import FOREIGN_RESERVE_QUOTAS, QUOTAS
        return CALLER_TAG in QUOTAS or CALLER_TAG in FOREIGN_RESERVE_QUOTAS
    except Exception:                                               # noqa: BLE001
        return False


async def _call_one(name: str, path: str, params: Dict[str, str]) -> Dict[str, Optional[int]]:
    """ONE call through the governor. Returns {"status", "rows"} and nothing else."""
    from integrations import uw_api
    from integrations.uw_governor import is_unavailable

    out: Dict[str, Any] = {}
    try:
        payload = await uw_api._uw_request(path, params=params or None, caller=CALLER_TAG,
                                           status_out=out)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[uw_probe] %s raised %s", name, type(exc).__name__)
        return {"status": out.get("status"), "rows": None}
    status = out.get("status")            # None when no HTTP request left this process
    rows = None if (payload is None or is_unavailable(payload)) else row_count(payload)
    logger.info("[uw_probe] %s status=%s rows=%s", name, status, rows)
    return {"status": status, "rows": rows}


async def run_probe(now_et: Optional[datetime] = None) -> Dict[str, Any]:
    """Run the probe once. Returns a small result dict; the record is the job_runs row."""
    if not tag_is_registered():
        return {"ran": False, "reason": "caller tag %s is not in the governor's table" % CALLER_TAG}
    done = await _already_ran()
    if done is None:
        return {"ran": False, "reason": "job_runs unreadable"}
    if done:
        return {"ran": False, "reason": "already ran"}

    from jobs.job_runs import (STATUS_OK, STATUS_PARTIAL, STATUS_SKIPPED, finish_run,
                               start_run)
    now_et = now_et or datetime.now(ET)
    run_id = await start_run(JOB_NAME, now_et.date())
    if run_id is None:
        # No row means no guard on the next boot. Do not spend calls that cannot be recorded.
        return {"ran": False, "reason": "job_runs row could not be opened"}

    expiry = probe_expiry(now_et.date()).isoformat()
    detail: Dict[str, Dict[str, Optional[int]]] = {}
    calls = 0
    try:
        for i, (name, path, params) in enumerate(ENDPOINTS):
            if calls >= MAX_CALLS:
                break
            if i:
                await asyncio.sleep(PAUSE_BETWEEN_CALLS_S)
            p = {k: v.replace("{expiry}", expiry) for k, v in params.items()}
            detail[name] = await _call_one(name, path, p)
            calls += 1
    except Exception as exc:                                        # noqa: BLE001
        from jobs.job_runs import STATUS_ERROR
        await finish_run(run_id, STATUS_ERROR, rows_touched=calls,
                         error=type(exc).__name__, detail=detail)
        return {"ran": True, "detail": detail, "error": type(exc).__name__}

    answered = sum(1 for v in detail.values() if v["status"] is not None)
    if answered == 0:
        status, note = STATUS_SKIPPED, "no call reached the vendor (key, breaker or governor)"
    elif answered < len(ENDPOINTS):
        status, note = STATUS_PARTIAL, "%d of %d calls reached the vendor" % (answered, len(ENDPOINTS))
    else:
        status, note = STATUS_OK, None
    await finish_run(run_id, status, rows_touched=answered, skip_reason=note, detail=detail)
    return {"ran": True, "status": status, "detail": detail}


async def run_once_after_boot() -> None:
    """Started once from main.py. Waits, runs the probe if no row says it ran, then returns."""
    try:
        await asyncio.sleep(BOOT_DELAY_S)
        res = await run_probe()
        logger.info("[uw_probe] %s", {k: v for k, v in res.items() if k != "detail"})
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[uw_probe] loop error: %s", type(exc).__name__)
