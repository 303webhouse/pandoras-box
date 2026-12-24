"""Stable Engine job-status ledger + freshness SLOs (flatline detection).

CRITICAL: everything here writes via the hub's ASYNC pool (asyncpg / get_postgres_client),
NOT the engine's synchronous psycopg2. The whole point of this module is to detect the
disease that killed the pipe 2026-07-04 — the psycopg2 writer failing silently. If the
status ledger used psycopg2 too, it would die with the same illness and record nothing.

Two coupled signals:
  * job-status ledger (stable_job_status): last_success_at, last_error, consecutive_failures,
    alerted. Every scheduled job records success/failure here so a thrown exception is a
    counter increment, not a silent retry.
  * freshness SLOs: per-feed max data-age. When a feed ages past its SLO the read envelope
    escalates degraded -> flatline:true (a DEAD state, distinct from ordinary gray stale).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

import pytz

logger = logging.getLogger(__name__)
ET = pytz.timezone("America/New_York")

# Per-feed freshness SLOs (seconds). tide is deliberately absent -> exempt (event-warmed
# UW cache, not a scheduled writer). RTH-only feeds only flatline during market hours.
SLO_SECONDS = {
    "nightly": 26 * 3600,   # close theme scores: nightly recompute every ~24h (+2h grace)
    "strip": 30 * 60,       # index/rates/fx live strip: 10-min cadence, 30-min SLO (RTH)
    "movers": 30 * 60,      # movers screener: 10-min cadence, 30-min SLO (RTH)
    "ext_hours": 30 * 60,   # futures/metals/bitcoin: 6-min cadence, 30-min SLO (every session, R-IV.1635(e))
    # R-IV.864(d): Hermes phase 2's session alarm. 60-second cadence, 10-minute SLO (RTH) --
    # wide enough that a handful of failed UW marks is not an incident, tight enough that an
    # alarm which has stopped evaluating is noticed inside the session it stopped in. An alarm
    # that is silently not running is indistinguishable from a calm market, which is the whole
    # failure this registration exists to make visible.
    "hermes_session": 10 * 60,
}
RTH_ONLY_FEEDS = {"strip", "movers", "hermes_session"}
# Written whenever the futures window is open -- since R-IV.1635(e) the regular session
# included -- and never over the weekend, when futures themselves are shut. Quiet over the
# weekend is expected; quiet in RTH no longer is. (The name is historical.)
OFF_HOURS_FEEDS = {"ext_hours"}
FAILURE_ALERT_THRESHOLD = 2  # consecutive failures before a flatline alert fires

# The scheduled jobs we track (job_name -> which feed it freshens).
JOB_FEEDS = {
    "nightly": "nightly",
    "provisional": "nightly",  # provisional snapshots also write theme_scores
    "strip": "strip",
    "movers": "movers",
    "ext_hours": "ext_hours",
    "hermes_session_poll": "hermes_session",
}


def now_et() -> datetime:
    return datetime.now(ET)


def is_market_hours(dt_et: datetime | None = None) -> bool:
    """Regular hours by THE calendar (R-IV.1611(c)3), so a holiday is not "market hours" and a
    half day ends at 13:00. Edges unchanged: 09:30 in, the whole close minute in."""
    from stable_engine.sessions import in_regular_minutes

    return in_regular_minutes(dt_et or now_et())


# Build 17 (R-IV.1604(c)2, with the bound corrected in report 20261207-1525Z): a feed whose
# cadence is the market calendar is judged by the SESSION its newest snapshot scored, not by the
# hours since the row was written. By clock age the nightly read DEAD from about 26 h after
# Friday night's run until Monday night's -- every weekend, with nothing wrong (the River's
# "Themes feed flatlined", walk 20261206-1137Z item 9).
# The bound is the session BEFORE the last settled one, not the last settled one itself: the last
# settled session moves at 16:00 ET, but no snapshot scores a session at its close (the 16:05
# provisional scores the session before; the close snapshot lands 21:30 that night at the
# earliest, often the next evening). Measured on 2026-11-27..12-07, that bound is never crossed;
# the last settled one would have read DEAD every weekday evening.
SESSION_FEEDS = {"nightly"}
# The bound moves only once the 16:05 ET provisional (which scores the session before) has had
# time to land: 16:00 close + 35 minutes. Without it the replay of 12-01 and 12-04 read DEAD
# from 16:00 to 16:05, on a night that had skipped its close run, until that provisional wrote.
SESSION_ADVANCE_GRACE = timedelta(minutes=35)


def _as_session_date(session):
    if isinstance(session, datetime):
        return session.date()
    if isinstance(session, date):
        return session
    if isinstance(session, str) and len(session) >= 10:
        try:
            return date.fromisoformat(session[:10])
        except ValueError:
            return None
    return None


def required_session(dt_et: datetime | None = None):
    """The oldest session a calendar-cadence snapshot may score and still be alive. None when
    the calendar cannot say, which falls back to the clock rule rather than declaring health."""
    try:
        from stable_engine.market_calendar import last_settled_session, previous_trading_day
        now = dt_et or datetime.now(timezone.utc)
        return previous_trading_day(last_settled_session(now - SESSION_ADVANCE_GRACE))
    except Exception:                                               # noqa: BLE001
        return None


def feed_flatline(feed: str, age_seconds: float | None, dt_et: datetime | None = None,
                  session=None) -> bool:
    """True when a feed has aged past its SLO (DEAD). RTH-only feeds are exempt outside
    market hours (a movers feed that stops at the close is expected, not dead). A session
    feed given the session its snapshot scored is judged by that session instead (build 17)."""
    slo = SLO_SECONDS.get(feed)
    if slo is None:
        return False  # tide / unknown -> exempt
    if feed in SESSION_FEEDS and session is not None:
        scored = _as_session_date(session)
        need = required_session(dt_et)
        if scored is not None and need is not None:
            return scored < need
    if feed in OFF_HOURS_FEEDS:
        return _off_hours_flatline(age_seconds, slo)
    if age_seconds is None:
        # No data at all is only "dead" when the feed should be flowing.
        return (feed not in RTH_ONLY_FEEDS) or is_market_hours(dt_et)
    if feed in RTH_ONLY_FEEDS and not is_market_hours(dt_et):
        return False
    return age_seconds > slo


def _off_hours_flatline(age_seconds: float | None, slo: float) -> bool:
    """The futures feed is dead only when it should be flowing and has not: the fetch
    window is open (every session since R-IV.1635(e), the regular one included) and the
    feed has been quiet past its SLO -- measured from when the window last re-opened,
    so the first minutes after the Sunday open never read as dead. An unreadable
    calendar exempts rather than accuses."""
    try:
        from stable_engine.ext_hours import window_open
        from stable_engine.sessions import session_at
        now = datetime.now(timezone.utc)
        if session_at(now) is None or not window_open(now):
            return False
        # Quiet time that falls inside the weekend is expected; only the part since
        # the flow window re-opened counts.
        since = now - timedelta(seconds=slo)
        if not window_open(since):
            return False
    except Exception:
        return False
    return age_seconds is None or age_seconds > slo


async def _ensure_table(conn) -> None:
    await conn.execute(
        """CREATE TABLE IF NOT EXISTS stable_job_status (
               job_name TEXT PRIMARY KEY,
               last_success_at TIMESTAMPTZ,
               last_run_at TIMESTAMPTZ,
               last_error TEXT,
               consecutive_failures INT NOT NULL DEFAULT 0,
               alerted BOOLEAN NOT NULL DEFAULT FALSE,
               updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
           )"""
    )


async def mark_success(job_name: str) -> None:
    """Record a clean run: reset the failure counter and the one-shot alert flag."""
    try:
        from database.postgres_client import get_postgres_client
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            await _ensure_table(conn)
            await conn.execute(
                """INSERT INTO stable_job_status
                     (job_name, last_success_at, last_run_at, last_error, consecutive_failures, alerted, updated_at)
                   VALUES ($1, now(), now(), NULL, 0, FALSE, now())
                   ON CONFLICT (job_name) DO UPDATE SET
                     last_success_at = now(), last_run_at = now(), last_error = NULL,
                     consecutive_failures = 0, alerted = FALSE, updated_at = now()""",
                job_name,
            )
        await clear_unrecorded_failure(job_name)
    except Exception as e:
        logger.warning("[job_status] mark_success(%s) failed: %s", job_name, e)


async def mark_failure(job_name: str, err: str) -> bool:
    """Record a failed run. Returns True exactly once per incident — when the job first
    crosses into flatline (>= FAILURE_ALERT_THRESHOLD consecutive failures) and hasn't yet
    alerted. The caller fires the single Hermes alert on a True return."""
    try:
        from database.postgres_client import get_postgres_client
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            await _ensure_table(conn)
            row = await conn.fetchrow(
                """INSERT INTO stable_job_status
                     (job_name, last_run_at, last_error, consecutive_failures, alerted, updated_at)
                   VALUES ($1, now(), $2, 1, FALSE, now())
                   ON CONFLICT (job_name) DO UPDATE SET
                     last_run_at = now(), last_error = $2,
                     consecutive_failures = stable_job_status.consecutive_failures + 1,
                     updated_at = now()
                   RETURNING consecutive_failures, alerted""",
                job_name, (err or "")[:2000],
            )
            fails = row["consecutive_failures"]
            if fails >= FAILURE_ALERT_THRESHOLD and not row["alerted"]:
                await conn.execute(
                    "UPDATE stable_job_status SET alerted = TRUE WHERE job_name = $1", job_name
                )
                return True
    except Exception as e:
        # THE CASE THIS EXISTS FOR: the database that the job failed against is
        # the database this write needs. Do not let the incident vanish.
        logger.warning("[job_status] mark_failure(%s) failed: %s", job_name, e)
        await _mark_failure_out_of_band(job_name, err)
    return False


# ── R-IV.360(1) / conventions #15 ───────────────────────────────────────────
# mark_failure() writes to Postgres. On 2026-09-10 the nightly failed BECAUSE
# Postgres went into recovery, so the write that would have recorded the failure
# failed too -- the incident left no row, and /health showed an AGE rather than
# an error. An error channel that shares a dependency with the thing it watches
# is silent exactly when it matters.
#
# Redis is a SEPARATE SERVICE and stayed `ok` throughout that outage. It is not a
# better database; it is a DIFFERENT dependency, which is the only property being
# bought here. If both are down the log still has it, and the age-based SLO --
# which needs nothing from either -- remains the backstop.
REDIS_FAILURE_KEY = "jobstatus:unrecorded_failure:{job_name}"
REDIS_FAILURE_TTL_S = 48 * 3600


async def _mark_failure_out_of_band(job_name: str, err: str) -> bool:
    """Record a failure Postgres could not. Returns True if it was recorded."""
    try:
        from database.redis_client import get_redis_client
        client = await get_redis_client()
        if not client:
            return False
        import json as _json
        from datetime import datetime as _dt, timezone as _tz
        await client.setex(
            REDIS_FAILURE_KEY.format(job_name=job_name),
            REDIS_FAILURE_TTL_S,
            _json.dumps({
                "job_name": job_name,
                "error": (err or "")[:500],
                "at": _dt.now(_tz.utc).isoformat(),
                "note": "postgres could not record this failure -- see conventions #15",
            }),
        )
        logger.warning("[job_status] %s failure recorded OUT OF BAND (redis): %s",
                       job_name, (err or "")[:200])
        return True
    except Exception as exc:
        # Both channels down. The log is what is left, and it is said plainly.
        logger.error("[job_status] %s failure UNRECORDED on both channels: %s / %s",
                     job_name, (err or "")[:200], exc)
        return False


async def unrecorded_failures() -> list[dict]:
    """Failures Redis holds that Postgres never got. Read by /health."""
    out: list[dict] = []
    try:
        from database.redis_client import get_redis_client
        client = await get_redis_client()
        if not client:
            return out
        import json as _json
        for job in JOB_FEEDS:   # the tracked-job roster
            raw = await client.get(REDIS_FAILURE_KEY.format(job_name=job))
            if raw:
                try:
                    out.append(_json.loads(raw))
                except Exception:
                    out.append({"job_name": job, "error": "unparseable marker"})
    except Exception as exc:
        logger.warning("[job_status] unrecorded_failures read failed: %s", exc)
    return out


async def clear_unrecorded_failure(job_name: str) -> None:
    """A later success clears the out-of-band marker -- otherwise a one-off outage
    would show as a standing failure and become another alarm nobody reads."""
    try:
        from database.redis_client import get_redis_client
        client = await get_redis_client()
        if client:
            await client.delete(REDIS_FAILURE_KEY.format(job_name=job_name))
    except Exception:
        pass


async def get_all() -> list[dict]:
    try:
        from database.postgres_client import get_postgres_client
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            await _ensure_table(conn)
            rows = await conn.fetch("SELECT * FROM stable_job_status ORDER BY job_name")
            return [dict(r) for r in rows]
    except Exception as e:
        logger.warning("[job_status] get_all failed: %s", e)
        return []


async def degraded_attempts(jobs: list[dict]) -> dict[str, dict] | None:
    """R-IV.1624(f), display only: per stable_jobs entry, the job_runs rows recorded `degraded`
    since its last success, and the newest one's reason and time.

    A degraded pass touches neither mark_success nor mark_failure (stable_jobs._record), so until
    this the entry showed nothing at all while the nightly retried 45 times on 12-15/16: its
    consecutive_failures stayed 0 and only the growing age said anything. The job_runs name is the
    ledger name _record writes (the nightly's is JOB_NIGHTLY); a job that never writes `degraded`
    reads 0. None when the ledger cannot be read -- never a fabricated 0.
    """
    if not jobs:
        return {}
    try:
        import asyncio

        from database.postgres_client import get_postgres_client
        from jobs.job_runs import JOB_NIGHTLY, STATUS_DEGRADED

        ledger = {j["job_name"]: (JOB_NIGHTLY if j["job_name"] == "nightly" else j["job_name"])
                  for j in jobs}
        names = [ledger[j["job_name"]] for j in jobs]
        since = [j.get("last_success_at") for j in jobs]

        async def _read():
            pool = await get_postgres_client()
            async with pool.acquire() as conn:
                return await conn.fetch(
                    """SELECT j.name, count(r.id) AS n,
                              (array_agg(r.error ORDER BY r.started_at DESC)
                                   FILTER (WHERE r.id IS NOT NULL))[1] AS reason,
                              max(r.started_at) AS last_at
                       FROM unnest($1::text[], $2::timestamptz[]) AS j(name, since)
                       LEFT JOIN job_runs r ON r.job_name = j.name AND r.status = $3
                            AND (j.since IS NULL OR r.started_at > j.since)
                       GROUP BY j.name""",
                    names, since, STATUS_DEGRADED)

        rows = await asyncio.wait_for(_read(), timeout=5)
        by_ledger = {r["name"]: r for r in rows}
        out: dict[str, dict] = {}
        for name, lname in ledger.items():
            r = by_ledger.get(lname)
            out[name] = {
                "degraded_attempts_since_success": int(r["n"]) if r else 0,
                "last_degraded_reason": (r["reason"] if r else None) or None,
                "last_degraded_at": (r["last_at"].isoformat() if r and r["last_at"] else None),
            }
        return out
    except Exception as e:                                          # noqa: BLE001
        logger.warning("[job_status] degraded attempts unreadable: %s", type(e).__name__)
        return None


#: R-IV.1628(d)4: a run's HARD STOP. A job that declares its own is read from it (the dark-pool
#: collector's `deadline_for`: 19:50 ET, or ten minutes before the next 00:00Z reset). Every
#: other job gets DEFAULT_RUN_LIMIT after its start: no job_runs job has run longer than about
#: four minutes in 30 days (stable_nightly's worst, 249 s), and two hours is the window the
#: pre-push check already uses (R-IV.1628(b)).
DEFAULT_RUN_LIMIT = timedelta(hours=2)
ORPHANS_SHOWN = 20


def hard_stop_for(job: str, started_at: datetime) -> tuple[datetime, str]:
    """(hard stop, where it comes from) for one job_runs row. Pure."""
    if job == "darkpool_collector":
        try:
            from jobs.darkpool_collector import deadline_for
            return deadline_for(started_at), "the job's own deadline"
        except Exception:                                           # noqa: BLE001
            pass
    return started_at + DEFAULT_RUN_LIMIT, "default %d h after its start" % (
        DEFAULT_RUN_LIMIT.total_seconds() // 3600)


def orphans_from(rows: list[dict], now: datetime) -> list[dict]:
    """job_runs rows still `running` after their hard stop, newest first. Pure."""
    out = []
    for r in rows:
        st = r["started_at"]
        if st is None:
            continue
        stop, src = hard_stop_for(r["job_name"], st)
        if now > stop:
            out.append({"job": r["job_name"], "started_at": st.isoformat(),
                        "hard_stop": stop.isoformat(), "hard_stop_from": src})
    out.sort(key=lambda o: o["started_at"], reverse=True)
    return out


async def orphan_runs(now: datetime) -> dict | None:
    """R-IV.1628(d)4, DISPLAY ONLY: job_runs rows left `running` past their hard stop -- a run a
    restart cut off (the old process cannot mark it failed). Nothing decides a status from this.
    None when the ledger cannot be read -- never a fabricated empty list."""
    try:
        import asyncio

        from database.postgres_client import get_postgres_client

        async def _read():
            pool = await get_postgres_client()
            async with pool.acquire() as conn:
                return await conn.fetch(
                    "SELECT job_name, started_at FROM job_runs"
                    " WHERE status = 'running' AND finished_at IS NULL")

        rows = await asyncio.wait_for(_read(), timeout=5)
        found = orphans_from([dict(r) for r in rows], now)
        return {"count": len(found), "runs": found[:ORPHANS_SHOWN],
                "note": "display only: a run left `running` past its hard stop; no status reads it"}
    except Exception as e:                                          # noqa: BLE001
        logger.warning("[job_status] orphan runs unreadable: %s", type(e).__name__)
        return None


async def health_summary(*, now: datetime | None = None) -> dict:
    """Worst job status + oldest tracked feed age, for the /health stable_jobs block.

    `now` exists so a test can state WHICH instant it is asserting about. Reading the
    real clock made the weekend-calm test pass all weekend and fail from 16:05 ET on the
    next session day -- a verdict that changes with the hour it is read is not evidence.
    Production passes nothing and gets the real clock.
    """
    jobs = await get_all()
    now = now or datetime.now(timezone.utc)
    degraded = await degraded_attempts(jobs)
    out_jobs: dict[str, dict] = {}
    worst = "ok"
    rank = {"ok": 0, "stale": 1, "flatline": 2}
    oldest_age = None
    for j in jobs:
        name = j["job_name"]
        ls = j["last_success_at"]
        age = (now - ls).total_seconds() if ls else None
        feed = JOB_FEEDS.get(name, name)
        fails = j["consecutive_failures"] or 0
        # R-IV.871(c): for a job whose cadence is the market calendar, "how many hours old" is
        # the wrong unit -- it made nightly/provisional read flatline every weekend, when they
        # had not failed and had not been due. The calendar answers "has it run for the most
        # recent session that expected it" instead. It returns None past the horizon, and None
        # falls back to the hour-based SLO rather than silently declaring health.
        overdue_reason = None
        try:
            from models.feed_calendar_age import is_overdue
            overdue, overdue_reason = is_overdue(name, ls, now_et=now.astimezone(ET))
        except Exception:                                           # noqa: BLE001
            overdue = None
        if overdue is None:
            flat = fails >= FAILURE_ALERT_THRESHOLD or feed_flatline(feed, age)
        else:
            # A recorded failure still flatlines regardless of the calendar: a weekday failure
            # must stay visible, which is the half of (c) that matters.
            flat = fails >= FAILURE_ALERT_THRESHOLD or bool(overdue)
        status = "flatline" if flat else ("stale" if fails > 0 else "ok")
        if rank[status] > rank[worst]:
            worst = status
        # Track the oldest age among feeds that should be flowing.
        if age is not None and (feed not in RTH_ONLY_FEEDS or is_market_hours()):
            oldest_age = age if oldest_age is None else max(oldest_age, age)
        out_jobs[name] = {
            "status": status,
            "consecutive_failures": fails,
            "last_success_age_s": round(age) if age is not None else None,
            "last_error": (j["last_error"] or None),
        }
        # R-IV.1624(f): display only -- read by nothing that decides a status.
        _d = (degraded or {}).get(name) if degraded is not None else None
        out_jobs[name].update(_d or {"degraded_attempts_since_success": None,
                                     "last_degraded_reason": None, "last_degraded_at": None})
        if overdue_reason and overdue is not None:
            # Carried onto the surface so a reader can tell "quiet because it is Sunday" from
            # "quiet because it died on Wednesday" without going to the logs.
            out_jobs[name]["session_cadence"] = overdue_reason
    # R-IV.360(1): failures Postgres could not record. A channel nobody reads is
    # not a channel -- it is a different place to be silent. These escalate the
    # verdict, because a failure that could not be written down is strictly worse
    # evidence than one that could: the row's absence is not evidence of health.
    unrecorded = await unrecorded_failures()
    if unrecorded and worst == "ok":
        worst = "stale"

    return {
        "worst_status": worst,
        "oldest_feed_age_s": round(oldest_age) if oldest_age is not None else None,
        "any_flatline": worst == "flatline",
        "unrecorded_failures": unrecorded,
        "jobs": out_jobs,
        # R-IV.1628(d)4: display only, read by nothing that decides `worst`.
        "orphan_runs": await orphan_runs(now),
    }
