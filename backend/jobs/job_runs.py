"""Durable job-run bookkeeping — T2 of the grader-precondition build.

R-IV.287(4): the schema is generic; THIS BUILD WIRES ONE JOB (the Triton grader).
A job absent from `job_runs` is NOT WIRED — it is never evidence that the job did
not run. See migrations/028_job_runs.sql.

WHY THIS EXISTS. `last_run` lived in process memory, so a restart re-armed the day
and a missed day left no trace. "Did it run?" was unanswerable; it is now a SELECT.

FAILURE POSTURE — deliberate, and the opposite of the metrics modules.
`signals_freshness.record_attempt` swallows everything because a metric must never
break a pipeline. This module is not a metric: `has_completed()` GATES the run, so
its failure mode decides whether work happens.

  - Write failures are swallowed. Bookkeeping must not kill the job it records.
  - `has_completed()` returns a TRI-STATE: True / False / None (unreadable).
  - The CALLER decides what unknown means, and for the grader unknown means RUN.

That last choice is the load-bearing one, so it is argued rather than assumed: the
grader is idempotent — it only touches rows with `graded_at IS NULL`, and grading a
row makes it ineligible — so a duplicate pass converges and costs one wasted query.
A SKIPPED pass is the defect this whole build exists to remove. Between an
idempotent repeat and a silent stop, the repeat is strictly safer, and it is bounded
by the loop's own 30-minute cadence.
"""

import logging
from datetime import date
from typing import Optional

logger = logging.getLogger(__name__)

# Wired in this build. Kept as a constant so the loop and the reader cannot drift.
JOB_TRITON_GRADER = "triton_grader"   # the string R-IV.295(a) rules
JOB_NIGHTLY = "stable_nightly"      # the string R-IV.360(1) rules
JOB_REGIME = "regime_v1"            # the v1 regime classifier (R-IV.1195(b))
# R-IV.1398(b)4. The F: archive export, which runs from a LOCAL scheduled task rather than in
# the hub -- F:/MANDARAX is a drive on Nick's machine and the hub can write neither it nor
# QUERY's complete.csv. `scripts/f_export_gate.py` imports this name so the two cannot drift;
# a test asserts its literal fallback matches.
JOB_F_EXPORT = "f_export"
# R-IV.1408(b)5. The 1-minute bars export, DE-COUPLED from the dark-pool gate into its own
# scheduled job. It was running inside `f_export.py` behind a gate keyed on
# `(latest_ended_run_id, eligible_count)` from the dark-pool backfill tables -- so the yfinance
# bars were gated on a dark-pool run counter, and when that counter stopped moving the bars
# stopped with it, reporting exit 0 the whole time.
JOB_F_EXPORT_BARS = "f_export_bars"
# R-IV.1415(c)3. The forward option bid/ask capture, recorded per SLOT ATTEMPT -- thirteen a
# session, not one a minute. Under the collector law a slot it fails to store is permanently
# absent, so "stored nothing" has to be a recorded fault rather than a log line.
JOB_OPTION_QUOTE_CAPTURE = "option_quote_capture"
# R-IV.1451(b). The forward dark-pool walk, one row per night, keyed on the session that just
# closed. It hit its call limit four nights running and recorded nothing anywhere but its own
# run table, so the failure was invisible.
JOB_DARKPOOL_FORWARD = "darkpool_forward"
# R-IV.1461(f)1: the earnings calendar, every page of the next 10 sessions (chronos_ingest).
JOB_EARNINGS_INGEST = "earnings_ingest"
# R-IV.1461(h)/R-IV.1472(b): the evening earnings push, one row per MT date (at most one a night).
JOB_EARNINGS_PUSH = "earnings_push"

# R-IV.1638(j): the one-shot vendor probe (seven endpoints, status code and row count each).
JOB_UW_PROBE = "uw_probe_r1638"

# Terminal statuses, enumerated. Anything else is not a completion.
STATUS_RUNNING = "running"
STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_TIMEOUT = "timeout"
STATUS_SKIPPED = "skipped"
# R-IV.426(b). The pass ran to the end but its OWN output check failed (e.g. the nightly
# downloaded and computed, then stored zero theme rows). It is a FAILURE — recorded with its
# reason — and it is a COMPLETED PASS, so the retry leaves it alone: a deterministic data
# defect does not heal on repetition, and each retry re-downloads the whole universe.
STATUS_COMPLETED_DEFECTIVE = "completed_defective"
# R-IV.1175(b). The pass ran, but its INPUT was short: bar coverage below the downloader's own
# 90% threshold, or a session whose bars arrived while its metrics did not. DISTINCT from
# `completed_defective`, and the distinction decides whether a retry happens:
#
#   completed_defective -> the download was fine and our computation produced nothing. A
#                          deterministic defect does not heal on repetition, so it is NOT retried.
#   degraded            -> the VENDOR was short. Vendor gaps DO heal on repetition -- measured
#                          2026-10-16, when the same request that returned 514 of 678 bars
#                          overnight returned all 164 missing names that afternoon.
#
# So `degraded` is deliberately kept OUT of PASS_COMPLETE_STATUSES below, which is what makes
# the retry re-attempt the session instead of leaving it for a ruling. 2026-10-15 recorded `ok`
# and sat two sessions stale until it was healed by hand; under this status it heals itself.
STATUS_DEGRADED = "degraded"
# R-IV.1451(b). The pass stopped (call limit, account shed, a vendor refusal) before it finished
# the session it exists to collect. NEVER `ok`; kept out of PASS_COMPLETE_STATUSES like
# `degraded`, because what it did not reach is still outstanding. skip_reason names the names.
STATUS_PARTIAL = "partial"
# What the RETRY question counts as "this session's pass is done". Not the same question as
# "this session produced good data" -- last_completed() below still counts only ok/skipped.
# NOTE `degraded` is absent ON PURPOSE: a short vendor day is not a completed pass.
PASS_COMPLETE_STATUSES = (STATUS_OK, STATUS_COMPLETED_DEFECTIVE)


async def start_run(job_name: str, session_date: date) -> Optional[int]:
    """Open a run row. Returns its id, or None if bookkeeping is unavailable."""
    try:
        from database.postgres_client import get_postgres_client

        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            return await conn.fetchval(
                "INSERT INTO job_runs (job_name, session_date, status) "
                "VALUES ($1, $2, $3) RETURNING id",
                job_name, session_date, STATUS_RUNNING,
            )
    except Exception as exc:
        logger.warning("[job_runs] start_run(%s) failed: %s", job_name, exc)
        return None


async def finish_run(run_id: Optional[int], status: str,
                     rows_touched: Optional[int] = None,
                     skip_reason: Optional[str] = None,
                     error: Optional[str] = None,
                     detail: Optional[dict] = None) -> None:
    """Close a run row. No-op when start_run could not open one.

    `detail` (a JSON-able dict) goes to job_runs.detail (R-IV.1443(b)6). Only a caller that
    passes it touches that column; every other caller runs exactly the statement it always ran.
    """
    if run_id is None:
        return
    try:
        from database.postgres_client import get_postgres_client

        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            if detail is None:
                await conn.execute(
                    "UPDATE job_runs SET finished_at = NOW(), status = $2, "
                    "rows_touched = $3, skip_reason = $4, error = $5 WHERE id = $1",
                    run_id, status, rows_touched,
                    (skip_reason or None), (error[:500] if error else None),
                )
            else:
                import json as _json
                await conn.execute(
                    "UPDATE job_runs SET finished_at = NOW(), status = $2, "
                    "rows_touched = $3, skip_reason = $4, error = $5, detail = $6::jsonb "
                    "WHERE id = $1",
                    run_id, status, rows_touched,
                    (skip_reason or None), (error[:500] if error else None),
                    _json.dumps(detail, default=str),
                )
    except Exception as exc:
        logger.warning("[job_runs] finish_run(%s) failed: %s", run_id, exc)


async def has_completed(job_name: str, session_date: date) -> Optional[bool]:
    """TRI-STATE. True = this session's PASS completed (ok, or completed_defective).
    False = none exists. None = the question could not be answered.

    completed_defective counts as completed on purpose (R-IV.426(b)): the retry exists for
    a pass that did not finish, not for one that finished and produced nothing.

    None is not False. A caller that collapses them has decided what an
    unreadable database means without saying so.
    """
    try:
        from database.postgres_client import get_postgres_client

        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            found = await conn.fetchval(
                "SELECT 1 FROM job_runs WHERE job_name = $1 AND session_date = $2 "
                "AND status = ANY($3::text[]) LIMIT 1",
                job_name, session_date, list(PASS_COMPLETE_STATUSES),
            )
        return found is not None
    except Exception as exc:
        logger.warning("[job_runs] has_completed(%s) unreadable: %s", job_name, exc)
        return None


async def last_completed(job_name: str) -> Optional[dict]:
    """The most recent run that COUNTS AS RAN, for the T3 sentinel (R-IV.295(a)).

    `ok` OR `skipped`. A pass that ran and skipped for a stated reason (T4) ran:
    **the sentinel measures the pass, not the grades.** `timeout` and `error` are
    excluded — those are the pass failing, which is precisely what must alarm.

    Returns None when there is no such run OR when the table cannot be read. The
    caller must not read None as "stale": see signals_freshness, which renders an
    unreadable age as unknown rather than as an age past its SLO.
    """
    try:
        from database.postgres_client import get_postgres_client

        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT session_date, finished_at, status FROM job_runs "
                "WHERE job_name = $1 AND status = ANY($2::text[]) "
                "AND finished_at IS NOT NULL "
                "ORDER BY finished_at DESC LIMIT 1",
                job_name, [STATUS_OK, STATUS_SKIPPED],
            )
        return dict(row) if row else None
    except Exception as exc:
        logger.warning("[job_runs] last_completed(%s) failed: %s", job_name, exc)
        return None


async def last_run(job_name: str) -> Optional[dict]:
    """The most recent run row for /health and the build report, or None."""
    try:
        from database.postgres_client import get_postgres_client

        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT session_date, started_at, finished_at, status, rows_touched, "
                "skip_reason, error FROM job_runs WHERE job_name = $1 "
                "ORDER BY started_at DESC LIMIT 1",
                job_name,
            )
        return dict(row) if row else None
    except Exception as exc:
        logger.warning("[job_runs] last_run(%s) failed: %s", job_name, exc)
        return None
