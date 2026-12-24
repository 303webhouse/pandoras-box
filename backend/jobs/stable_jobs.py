"""Stable Engine scheduled jobs (nightly close recompute + provisional snapshots).

Adapted from Stable Market Board by Ryan Scott (shared within The Stable, 2026).
yfinance-only (zero UW calls). The engine is synchronous/pandas-heavy, so every job
runs the work in a worker thread (asyncio.to_thread) to avoid blocking the event loop.

Schedule (ET, trading days best-effort — weekday gate):
  - Nightly full recompute ~21:00 ET: incremental bar refresh + full metrics +
    theme scores (anchor='close').
  - Provisional snapshots 08:00 / 09:45 / 16:05 ET: live-price theme scores
    (anchor='provisional'); structural metrics stay anchored to last close.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import pytz

from jobs.poller_pause import check_paused

logger = logging.getLogger(__name__)
ET = pytz.timezone("America/New_York")

# Snapshot targets (hour, minute) ET.
PROVISIONAL_TIMES = [(8, 0), (9, 45), (16, 5)]
NIGHTLY_TIME = (21, 0)


def now_et() -> datetime:
    return datetime.now(ET)


def is_weekday(dt: datetime) -> bool:
    return dt.weekday() < 5


def _all_tickers() -> list[str]:
    from stable_engine import universe, config
    return sorted(set(universe.universe_tickers()) | set(config.BENCHMARK_SYMBOLS))


# R-IV.517(b) — an incomplete session is re-requested, but not forever.
#
# A vendor that dropped a session sometimes fills it in over the following days:
# on 2026-09-22 Yahoo went from 1 ticker to 135 to partial coverage that varied
# between identical requests. So the nightly re-asks, and stops asking after a
# stated number of sessions rather than retrying until the end of time.
#
# Past the horizon the date keeps its MUST-NOT-ANCHOR mark **for good**. That is
# the point: a hole that never fills must stay a named hole, not an open retry
# that quietly looks like progress.
INCOMPLETE_RETRY_SESSIONS = 5


def _newest_bar_is_unsettled(newest_bar_date) -> bool:
    """True when the newest bar's session has NOT closed -- INCLUDING when that cannot be
    determined, which is the whole fail-closed point. A date the calendar cannot speak for is
    not a date to score on."""
    from datetime import date as _d

    from stable_engine.market_calendar import is_session_settled

    try:
        d = _d.fromisoformat(str(newest_bar_date)[:10])
    except Exception:                                               # noqa: BLE001
        return True
    return is_session_settled(d) is not True


def _settlement_reason(newest_bar_date) -> str:
    from datetime import date as _d

    from stable_engine.market_calendar import settlement_reason

    try:
        return settlement_reason(_d.fromisoformat(str(newest_bar_date)[:10]))
    except Exception:                                               # noqa: BLE001
        return "%r is not a readable date" % (newest_bar_date,)


def _newest_edge():
    """(newest bar date, newest metrics date, rows of metrics on the newest BAR date).

    Read straight from the two tables rather than inferred from the pass's own counters: the
    counters are what missed this, and a figure that reports on itself cannot catch itself.
    """
    from stable_engine import db
    try:
        rows = db.read_df(
            "SELECT (SELECT MAX(date) FROM stable_daily_bars) AS b,"
            "       (SELECT MAX(date) FROM stable_metrics) AS m,"
            "       (SELECT COUNT(*) FROM stable_metrics"
            "          WHERE date = (SELECT MAX(date) FROM stable_daily_bars)) AS n")
        r = rows.iloc[0]
        # TO YYYY-MM-DD, both of them, before anything compares them. The driver may hand
        # these back as `date` or as a pandas Timestamp depending on the query shape, and
        # "2026-10-15 00:00:00" < "2026-10-15" is TRUE lexicographically -- a mixed pair
        # would report a healthy session as behind. Same slice on both, or neither.
        def _d(v):
            return str(v)[:10] if v is not None else None
        return (_d(r["b"]), _d(r["m"]), int(r["n"] or 0))
    except Exception as exc:                                        # noqa: BLE001
        # Unreadable is NOT "fine": returned as None so the checker says it could not tell
        # rather than passing the run.
        logger.warning("[stable_jobs] newest-edge read failed: %s", exc)
        return (None, None, None)


def _expected_bar_date(now=None):
    """last_settled_session() as an ISO date, or None when the calendar cannot answer (the
    checker then fails closed). Read when the pass ends, the same moment as the edge."""
    from stable_engine.market_calendar import CalendarHorizonError, last_settled_session
    try:
        return last_settled_session(now).isoformat()
    except CalendarHorizonError:
        return None


def _nightly_work() -> dict:
    from datetime import date as _date, timedelta
    from stable_engine import bars_yf, metrics, scoring
    from stable_engine.market_calendar import trading_days_between, CalendarHorizonError
    tickers = _all_tickers()
    coverage = bars_yf.download_and_store(tickers, days=15)   # incremental refresh

    # Re-request any session the gate marked incomplete, while it is still inside
    # the retry horizon. Counted in TRADING days off the calendar, never in
    # calendar days — five weekdays and five sessions differ across every holiday.
    retried, abandoned = [], []
    # R-IV.535(c)3: which sessions were incomplete BEFORE the re-requests, so a heal
    # can be detected by difference afterwards. No new table and no remembered state
    # between passes -- the gate itself is the record, asked twice.
    incomplete_before = {d for d, _h, _r in (bars_yf.incomplete_sessions(lookback_days=30) or [])}
    for d, held, required in (bars_yf.incomplete_sessions(lookback_days=30) or []):
        try:
            gap = trading_days_between(_date.fromisoformat(d), _date.today())
        except (CalendarHorizonError, ValueError):
            gap = None
        if gap is None or gap > INCOMPLETE_RETRY_SESSIONS:
            abandoned.append({"date": d, "bars": held, "required": required})
            logger.warning("[stable_jobs] %s is %s sessions past its retry horizon — it keeps "
                           "MUST NOT ANCHOR for good; no further re-requests", d, gap)
            continue
        logger.info("[stable_jobs] re-requesting incomplete session %s (%d/%d bars, %s "
                    "session(s) old)", d, held, required, gap)
        one = bars_yf.download_and_store(tickers, days=2, end=_date.fromisoformat(d) + timedelta(days=1))
        retried.append({"date": d, "bars_before": held, "rows_written": one.get("rows_written", 0)})

    m = metrics.compute_metrics()

    # R-IV.535(c)3: A HEALED SESSION MAKES EVERY WINDOW OVER IT STALE.
    #
    # `compute_metrics()` above reads each ticker's whole history and UPSERTs, so the
    # metrics have already healed themselves. The SCORES have not: the backfill below
    # only fills a date with NO scores, so a date that already has some keeps the
    # figures it got while the session was missing.
    healed = sorted(incomplete_before - {
        d for d, _h, _r in (bars_yf.incomplete_sessions(lookback_days=30) or [])})
    recomputed = []
    for d in healed:
        spanning = scoring.score_dates_spanning(d, anchor="close")
        logger.warning("[stable_jobs] session %s HEALED -- recomputing %d score date(s) "
                       "whose windows span it", d, len(spanning))
        recomputed.extend([{"healed": d, "date": str(dd), "rows": rows}
                           for dd, rows in scoring.recompute_theme_scores(
                               spanning, anchor="close", degraded=coverage["degraded"])])

    scores = scoring.compute_theme_scores()
    stored = scoring.store_theme_scores(scores, anchor="close", degraded=coverage["degraded"])
    # R-IV.435(e): any COMPLETE metrics date with no scores is filled here, so a gap closes
    # itself the night after the anchor is fixed instead of waiting for a hand-run script.
    backfilled = scoring.backfill_missing_theme_scores(anchor="close",
                                                       degraded=coverage["degraded"])
    # R-IV.1175(b): THE NEWEST EDGE, because a whole-history total cannot see a hole in it.
    # `metrics_rows` below is every row written across all history and is always large; these
    # two answer the question that actually matters -- did the session whose bars just arrived
    # also get metrics?
    newest_bar, newest_metrics, metrics_written = _newest_edge()
    return {"coverage": coverage["coverage_pct"], "degraded": coverage["degraded"],
            "newest_bar_date": newest_bar, "newest_metrics_date": newest_metrics,
            # R-IV.1634(b)1: what the newest bar SHOULD be, from the calendar, not the tables.
            "expected_bar_date": _expected_bar_date(),
            "metrics_written": metrics_written,
            "metrics_rows": m.get("rows_written", 0), "themes_stored": stored,
            "held_dates": m.get("held_dates") or [],
            "themes_backfilled": backfilled,
            # R-IV.517(b): both lists on the face. `abandoned` is the one that
            # matters — a hole nobody is retrying any more, named rather than
            # silently dropped off the end of a loop.
            "incomplete_retried": retried,
            "incomplete_abandoned": abandoned,
            # R-IV.535(c)3: named, so a heal is visible as work done rather than as a
            # figure that quietly changed overnight.
            "healed_sessions": [str(d) for d in healed],
            "recomputed_after_heal": recomputed}


def _provisional_work() -> dict:
    from stable_engine import live
    tickers = _all_tickers()
    return live.run_provisional_snapshot(tickers)


def _strip_work() -> dict:
    from stable_engine import strip
    return strip.run_strip_update()


def is_rth(dt: datetime) -> bool:
    """Regular trading hours, by THE calendar (R-IV.1611(c)3): holidays and half days included.

    It used to keep its own weekday clock and ran the strip on Thanksgiving. The edges are
    unchanged: 09:30 in, and the whole 16:00 minute in (13:00 on a half day).
    """
    from stable_engine.sessions import in_regular_minutes

    return in_regular_minutes(dt)


# ── Flatline detection: record every run on the async pool (never psycopg2) ──────
async def _record(job_name: str, coro_fn, session_date=None):
    """Run a job, recording success/failure to the job-status ledger. A thrown exception
    becomes a counter increment (no more silent retry loops) and, once per incident, one
    Hermes flatline alert. Never re-raises — the loop keeps ticking.

    R-IV.360(1): when `session_date` is given the run is ALSO written to `job_runs`,
    the durable per-session ledger the retry reads back. That write is what makes
    "did this session's pass complete?" survive a process restart -- the in-process
    `fired` set could not, and a restart at the wrong moment either lost the session
    or double-fired it."""
    from stable_engine import job_status

    run_id = None
    if session_date is not None:
        try:
            from jobs.job_runs import JOB_NIGHTLY, start_run
            ledger_name = JOB_NIGHTLY if job_name == "nightly" else job_name
            run_id = await start_run(ledger_name, session_date)
        except Exception as exc:
            # A supervision write must never stop the work it supervises.
            logger.warning("[stable_jobs] job_runs start_run(%s) failed: %s", job_name, exc)

    try:
        res = await coro_fn()
        await job_status.mark_success(job_name)
        # THE CONVENTION: a job that knows how much it touched returns a dict carrying
        # `rows_touched`, and only that key is read. Guessing a per-job key here would be a
        # second place to keep each job's return shape, which is how the two drift apart.
        # A job that returns anything else records NULL, as before — honestly absent rather
        # than a fabricated zero.
        rows = res.get("rows_touched") if isinstance(res, dict) else None
        await _finish_run(run_id, "ok", rows_touched=rows if isinstance(rows, int) else None)
        return res
    except NightlyDegraded as e:
        # R-IV.1175(b): a short vendor day. Recorded as `degraded`, which is deliberately NOT a
        # PASS_COMPLETE status, so the retry re-attempts the session rather than leaving a
        # two-day-stale regime for someone to notice.
        #
        # job_status IS DELIBERATELY NOT TOUCHED HERE -- neither mark_success nor
        # mark_failure. Not success, because the pass did not produce a whole session. Not
        # failure, because the retry is expected to heal it within the same session and a
        # flatline alert on the first short attempt would cry wolf every time the vendor was
        # slow. What stays honest is that `mark_success` is NOT called, so the
        # last-successful-run age keeps growing and the staleness sentinel still fires if the
        # degradation persists.
        logger.warning("[stable_jobs] %s DEGRADED: %s", job_name, e)
        from jobs.job_runs import STATUS_DEGRADED
        await _finish_run(run_id, STATUS_DEGRADED, str(e))
        return None
    except OutputCheckFailed as e:
        # A FAILURE (job_status, alert) that is a COMPLETED PASS (job_runs) -- R-IV.426(b).
        logger.warning("[stable_jobs] %s produced no output: %s", job_name, e)
        from jobs.job_runs import STATUS_COMPLETED_DEFECTIVE
        await _finish_run(run_id, STATUS_COMPLETED_DEFECTIVE, str(e))
        should_alert = await job_status.mark_failure(job_name, f"OutputCheckFailed: {e}")
        if should_alert:
            await _fire_flatline_alert(job_name, e)
        return None
    except Exception as e:
        logger.warning("[stable_jobs] %s failed: %s", job_name, e)
        await _finish_run(run_id, "error", str(e))
        should_alert = await job_status.mark_failure(job_name, f"{type(e).__name__}: {e}")
        if should_alert:
            await _fire_flatline_alert(job_name, e)
        return None


async def _finish_run(run_id, status: str, error: str = None,
                      rows_touched: int = None) -> None:
    """Close the job_runs row. Swallows everything: this is the supervision
    channel, and it must not be able to fail the job it is supervising.

    `rows_touched` — R-IV.629(b). `finish_run` has always accepted it and this wrapper
    never passed it, so EVERY run of every job routed through `_record` recorded NULL.
    Measured on the expiry sweep: eight consecutive `ok` runs, `rows_touched` NULL on all
    eight, so the run record could not answer whether the pass had ended anything. A job
    whose own record cannot report what it did leaves a reader inferring.
    """
    if run_id is None:
        return
    try:
        from jobs.job_runs import finish_run
        await finish_run(run_id, status, rows_touched=rows_touched,
                         error=(error or "")[:500] or None)
    except Exception as exc:
        logger.warning("[stable_jobs] job_runs finish_run failed: %s", exc)


async def _fire_flatline_alert(job_name: str, err: Exception) -> None:
    """One Hermes catalyst alert per flatline incident (dedup guaranteed by the ledger's
    alerted flag, not by poll cadence)."""
    try:
        from webhooks.hermes import _store_catalyst_event
        await _store_catalyst_event(
            event_type="stable_flatline", tier=1, trigger_ticker="STABLE",
            sector_velocity={
                "headline": f"Stable Engine '{job_name}' job flatlined — no successful run "
                            f"({type(err).__name__}). Data pipe is DEAD, not just stale.",
                "source": "stable_watchdog", "scenario": "flatline", "direction": "down",
            },
        )
        logger.error("[stable_jobs] FLATLINE alert fired for job=%s", job_name)
    except Exception as e:
        logger.warning("[stable_jobs] could not fire flatline alert for %s: %s", job_name, e)


async def run_index_rates_strip() -> dict:
    res = await asyncio.to_thread(_strip_work)
    return res


# R-IV.512(c)3 — 600s -> 120s, approved on the R-IV.490 measurement.
#
# This costs NO UW budget. The strip is yfinance-only and an open screen never
# reaches it: the browser reads stable_live_strip out of Postgres, this loop is
# the only thing that calls a vendor, and the number of open screens cannot
# change the call count. So the cost is one batched yfinance request per tick —
# roughly 39 batches a day at 600s, roughly 195 at 120s — against UW's ~12,000
# of 40,000, untouched either way.
#
# The screen's own poll is ABACUS's file and is being relayed, not edited here.
# Until it lands, worst-case staleness is the poll period, not this one: halving
# the client relative to the job is what removes the doubled window, and the job
# cadence alone cannot.
STRIP_REFRESH_SECONDS = 120


async def stable_strip_loop():
    """Refresh the index/rates live strip every 2 min during RTH (market-days)."""
    while True:
        try:
            if is_rth(now_et()):
                await _record("strip", run_index_rates_strip)
        except Exception as e:
            logger.warning("[stable_jobs] strip loop error: %s", e)
        await asyncio.sleep(STRIP_REFRESH_SECONDS)


def _ext_hours_work() -> dict:
    from stable_engine import ext_hours
    return ext_hours.run_ext_hours_update()


async def run_ext_hours() -> dict:
    return await asyncio.to_thread(_ext_hours_work)


def _weekend_crypto_work() -> dict:
    from stable_engine import ext_hours
    return ext_hours.run_ext_hours_update(ext_hours.fetch_crypto)


async def run_weekend_crypto() -> dict:
    """R-IV.1649(c)1: bitcoin alone while the futures loop rests, one request."""
    return await asyncio.to_thread(_weekend_crypto_work)


async def run_world_indexes() -> dict:
    """Build 27: read the five indexes, store them, then the alert check (OFF: it returns at once)."""
    from stable_engine import world_indexes

    res = await asyncio.to_thread(world_indexes.run_world_indexes)
    lines = (await asyncio.to_thread(world_indexes.payload))["lines"]
    res["alerts"] = len(await world_indexes.check(lines))
    return res


# Futures, metals, energy, bitcoin and pre/after-hours ETFs (stable_engine/ext_hours.py), zero UW.
# R-IV.1635(e): it reads in EVERY session now, the regular one included (in the weekend window it
# reads bitcoin alone, one request, R-IV.1649(c)1), on its OWN clock of EXT_HOURS_REFRESH_SECONDS. 360 s, not the old 300 s, is what
# keeps Yahoo's hourly count at or under what this loop sent before: per read it sends ONE
# yf.download of 15 symbols (11 in the regular session, when the ETFs are left out), and yfinance
# makes one chart request per symbol inside that call. Before: 2 calls of 10 + 4 symbols every
# 300 s = 12 x 14 = 168 symbol requests (24 calls) an hour. After: at most 10 reads an hour =
# 10 x 15 = 150, plus the ETFs' daily frame only when due (at most 2 x 4 = 8) = 158 (12 calls);
# 10 x 11 = 110 (10 calls) in the regular session. On a rate-limit answer this loop backs off
# (ext_hours.note_rate_limit) -- the futures read AND the world indexes beside it -- so the
# nightly run and the registered shadow keep the vendor.
EXT_HOURS_REFRESH_SECONDS = 360
# Build 27's world indexes keep their own 300 s check, unchanged.
WORLD_INDEXES_REFRESH_SECONDS = 300
EXT_LOOP_TICK_SECONDS = 60


def _ext_loop_due(state: dict, key: str, mono: float, period: float) -> bool:
    """Is `key` due at monotonic time `mono`? Due on the first tick, then once `period` seconds
    have passed since it last ran; marks it as run. Never more often than once per period."""
    last = state.get(key)
    if last is not None and mono - last < period:
        return False
    state[key] = mono
    return True


async def _ext_hours_tick(state: dict, now: datetime, mono: float) -> dict:
    """One pass of the loop: what ran. Separated so the schedule can be checked on a fake clock."""
    from stable_engine import ext_hours

    ran = {"ext_hours": False, "crypto": False, "world_indexes": False,
           "held": ext_hours.backoff_active(now)}
    if _ext_loop_due(state, "ext_hours", mono, EXT_HOURS_REFRESH_SECONDS):
        # In the regular session too (R-IV.1635(e)1); at the weekend bitcoin alone (R-IV.1649(c)1);
        # held only by a back-off.
        if not ran["held"]:
            if ext_hours.should_fetch(now):
                await _record("ext_hours", run_ext_hours)
                ran["ext_hours"] = True
            else:
                await _record("ext_hours", run_weekend_crypto)
                ran["crypto"] = True
    # Build 27 (R-IV.1614(c)3): other markets ride the same loop on their OWN clock -- the
    # five exchanges' calendars, not the US session -- so Europe's morning is read in RTH too.
    if _ext_loop_due(state, "world_indexes", mono, WORLD_INDEXES_REFRESH_SECONDS):
        try:
            from stable_engine import world_indexes
            if (not ext_hours.backoff_active(datetime.now(timezone.utc))
                    and world_indexes.fetch_due(datetime.now(timezone.utc), world_indexes._last_fetch)):
                await _record("world_indexes", run_world_indexes)
                ran["world_indexes"] = True
        except Exception as e:
            logger.warning("[stable_jobs] world-indexes error: %s", type(e).__name__)
    return ran


async def stable_ext_hours_loop():
    """Refresh futures, metals, energy and bitcoin every 6 min; at the weekend, bitcoin alone."""
    import time as _time

    await asyncio.sleep(90)  # let the DB pool settle after boot
    state: dict = {}
    while True:
        try:
            await _ext_hours_tick(state, datetime.now(timezone.utc), _time.monotonic())
        except Exception as e:
            logger.warning("[stable_jobs] ext-hours loop error: %s", e)
        await asyncio.sleep(EXT_LOOP_TICK_SECONDS)


# Build 23 (R-IV.1613(c)): the overnight line. One UW /stock-state read per name (SPY, QQQ,
# IWM) every 5 minutes, ONLY in pre-market, after hours and overnight (THE calendar). Display only.
async def _overnight_tick() -> dict:
    """One read of the line, stored, then build 24's SPY rule over the same reads (no second
    vendor call), then SPY's volume record (R-IV.1655(a)): a row, never a push. Neither check can
    stop the read from being stored."""
    from stable_engine import offhours_alerts, overnight_line, overnight_volume

    now = datetime.now(timezone.utc)
    rows = await overnight_line.read_all(now)
    n = await asyncio.to_thread(overnight_line.store, rows)
    fired = await offhours_alerts.check(rows, now)
    volume = await overnight_volume.check(rows, now)
    return {"read": n, "alerts": [f"{a['direction']} {a['level']}%" for a in fired],
            "volume_recorded": volume is not None}


async def stable_overnight_line_loop():
    from stable_engine import overnight_line

    await asyncio.sleep(120)
    while True:
        try:
            if overnight_line.should_read(datetime.now(timezone.utc)):
                await _record("overnight_line", _overnight_tick)
        except Exception as e:
            logger.warning("[stable_jobs] overnight-line loop error: %s", e)
        await asyncio.sleep(overnight_line.READ_EVERY_SECONDS)


def _movers_work() -> dict:
    from stable_engine import movers
    return movers.run_movers_update()


async def run_movers() -> dict:
    return await asyncio.to_thread(_movers_work)


async def stable_movers_loop():
    """Movers screener every 10 min during RTH + one best-effort premarket pull ~08:00 ET."""
    fired_premarket: set[str] = set()
    while True:
        try:
            et = now_et()
            if is_weekday(et):
                pkey = et.strftime("%Y-%m-%d") + "-premarket"
                if et.hour == 8 and et.minute < 10 and pkey not in fired_premarket:
                    fired_premarket.add(pkey)
                    await _record("movers", run_movers)
                elif is_rth(et):
                    await _record("movers", run_movers)
                if et.hour == 0:
                    fired_premarket = {k for k in fired_premarket if k.startswith(et.strftime("%Y-%m-%d"))}
        except Exception as e:
            logger.warning("[stable_jobs] movers loop error: %s", e)
        await asyncio.sleep(600)  # 10 minutes


async def _warm_tide() -> None:
    """Pull the UW market-tide and stash the latest entry in a longer-lived redis key so the
    v2 tide cell stays lit past the 60s UW cache TTL. Reuses the existing get_market_tide
    caller (Nick-approved 2026-07-09) — one UW call per warm."""
    import json
    from integrations.uw_api import get_market_tide
    from database.redis_client import get_redis_client
    raw = await get_market_tide()
    if not raw:
        return {"rows_touched": 0, "skip_reason": "no payload: the vendor returned nothing"}

    # R-IV.675(b): PERSIST THE WHOLE SERIES BEFORE TAKING THE LAST ROW. This function has
    # fetched the full session series every five minutes for months and kept `series[-1]`,
    # cached three scalars in Redis under a 1,800 s TTL, and dropped the rest -- so the tide leg
    # of the principal's confluence gate had never persisted a row to test against. The Redis
    # warming below is unchanged; this only stops throwing the series away on the way past.
    persisted = {"rows_touched": 0, "skip_reason": "not attempted"}
    try:
        from database.postgres_client import get_postgres_client
        from jobs.market_tide_sink import persist_series
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            persisted = await persist_series(conn, raw, source="warmer")
    except Exception as exc:  # noqa: BLE001
        # The sink must never take the warmed cell down with it: the v2 tide cell is what the
        # principal reads, and a failed WRITE is not a reason to withhold a good READING.
        logger.warning("[stable_jobs] market_tide_history write failed: %s", exc)
        persisted = {"rows_touched": 0, "skip_reason": "write failed: %s" % type(exc).__name__}

    td = raw.get("data", raw) if isinstance(raw, dict) else raw
    if isinstance(td, list) and td:
        td = td[-1]
    if not isinstance(td, dict):
        return
    client = await get_redis_client()
    if not client:
        return
    payload = {
        "net_call_premium": td.get("net_call_premium"),
        "net_put_premium": td.get("net_put_premium"),
        "net_volume": td.get("net_volume"),
        "warmed_at": datetime.now(timezone.utc).isoformat(),
    }
    await client.setex("board:tide:latest", 1800, json.dumps(payload))
    return persisted


async def stable_tide_warmer_loop():
    """Keep the v2 tide cell lit during RTH by warming the market-tide every 5 min (RTH only,
    ~1 UW call each). Matches the legacy /app market-intel cadence; board /tide prefers the
    warmed key so the cell no longer goes dark between the 60s UW cache windows."""
    await asyncio.sleep(120)  # let the DB/redis pools settle after boot
    while True:
        try:
            # R-IV.273(c) spend pause. Checked BEFORE the RTH gate so the paused
            # state is observable off-hours, not only during a session.
            if check_paused("tide"):
                # §5.4: an enumerated skip, not a silent pass.
                logger.debug("[stable_jobs] tide: %s",
                             "paused: R-IV.273(c) tide spend pause is on")
            elif is_rth(now_et()):
                # R-IV.675(b) §5.1: through _record, so a tide collector that goes dark shows
                # as a flatlined job in /health instead of as a table nobody thought to query.
                await _record("market_tide", _warm_tide)
        except Exception as e:
            logger.warning("[stable_jobs] tide warmer error: %s", e)
        await asyncio.sleep(300)  # 5 minutes


class NightlyDegraded(RuntimeError):
    """The pass ran but its INPUT was short, so it is retryable (R-IV.1175(b)).

    Its own type, because `_record` chooses the recorded status by exception class: without
    this it would land in the generic `except Exception` and be recorded as `error` and
    alerted as a crash, which is a different claim about a different fault.
    """


class OutputCheckFailed(RuntimeError):
    """R-IV.426. The pass completed, but the step's own output says it produced nothing.
    Recorded as a failure with its reason; NOT retried (see job_runs.STATUS_COMPLETED_DEFECTIVE)."""


def check_nightly_output(res: dict) -> None:
    """R-IV.426(c) — the step's OWN OUTPUT is the success predicate.

    Before this, "no exception" was success, so a night that stored zero theme rows reported
    `ok` for eight days while the regime and themes panels read DEAD. The fields checked are
    the ones the pass itself returns.

    Download degraded (coverage < 90%) + no output -> ordinary RuntimeError: the retry exists
    for exactly that. Download fine + no output -> OutputCheckFailed: deterministic, not retried.
    """
    # R-IV.1175(b): THE NEWEST EDGE FIRST, and it is a DEGRADED verdict rather than a defect.
    #
    # 2026-10-15 wrote 514 of 678 bars and 0 metrics and recorded `ok`, because the two tests
    # below both passed: `metrics_rows` was 887,320 (the whole-history UPSERT) and
    # `themes_stored` was fine. Neither can see one missing session at the newest edge, so the
    # edge is asked about directly.
    nb = res.get("newest_bar_date")
    nm = res.get("newest_metrics_date")
    mw = res.get("metrics_written")
    cov = res.get("coverage")
    short = []
    # FAIL CLOSED ON AN UNREADABLE EDGE. An earlier draft of this returned None on a failed
    # read and then skipped every test, because `None == 0` is False and `None is not None` is
    # False -- so an unreadable edge PASSED the run. "I could not tell" is not "fine", and a
    # check that cannot answer must say so rather than wave the pass through.
    if nb is None or nm is None or mw is None:
        short.append("the newest-edge read failed, so this pass cannot be verified "
                     "(newest_bar=%s, newest_metrics=%s, metrics_written=%s)" % (nb, nm, mw))
    elif _newest_bar_is_unsettled(nb):
        # R-IV.1176(b)2, THE RECIPROCAL TEST. The test above catches bars running AHEAD of
        # metrics -- a session that went missing. This one catches bars running ahead of the
        # CLOCK -- a session that has not finished. Both mean the newest edge is not a day
        # anything should be scored on, and the first version of this check passed the second
        # case cleanly: bars 10-16, metrics 10-16, count non-zero, all three agreeing on a
        # day with eighty minutes left to run.
        short.append("the newest bar date %s is not a settled session (%s)"
                     % (nb, _settlement_reason(nb)))
    elif "expected_bar_date" in res and (res["expected_bar_date"] is None
                                         or str(nb)[:10] < str(res["expected_bar_date"])[:10]):
        # R-IV.1634(b)1, THE CALENDAR TEST. The tests around this one compare the tables with
        # EACH OTHER; 12-22 had no bar for any ticker, so bars, metrics and coverage all agreed
        # on 12-21 and the night recorded `ok`. An edge older than the last settled session is
        # a missing session. Bounded by the calendar itself: the next settled session moves the
        # edge on, and a session still missing then is incomplete_sessions' to retry (five
        # sessions) and then to abandon, named in incomplete_abandoned.
        if res["expected_bar_date"] is None:
            short.append("the calendar could not name the last settled session, so the newest "
                         "bar date %s cannot be verified" % nb)
        else:
            short.append("the newest bar date %s is older than the last settled session %s: "
                         "that session is missing" % (nb, res["expected_bar_date"]))
    elif str(nm) < str(nb):
        short.append("bars reach %s but metrics stop at %s" % (nb, nm))
    elif mw == 0:
        short.append("metrics_written=0 for the newest bar date %s" % nb)
    if res.get("degraded"):
        short.append("download degraded, coverage %s%%" % cov)
    if short:
        # RETRYABLE, because the shortfall is upstream: the vendor filled 10-15 the next
        # afternoon and a re-run then healed it completely.
        raise NightlyDegraded(
            "%s (coverage %s%%, metrics_written=%s, newest_bar=%s, newest_metrics=%s)"
            % ("; ".join(short), cov, mw, nb, nm))

    problems = []
    if not res.get("metrics_rows"):
        problems.append("metrics_rows=%s" % res.get("metrics_rows"))
    if not res.get("themes_stored"):
        problems.append("themes_stored=%s" % res.get("themes_stored"))
    if not problems:
        return
    detail = "%s (coverage %s%%, degraded=%s)" % (
        ", ".join(problems), res.get("coverage"), res.get("degraded"))
    if res.get("degraded"):
        raise RuntimeError("nightly download degraded and produced no output: " + detail)
    raise OutputCheckFailed(
        "nightly pass completed but produced no output: " + detail
        + " — not retried (R-IV.426: the download succeeded, so a retry repeats it for nothing)")


async def run_nightly_close_recompute() -> dict:
    logger.info("[stable_jobs] nightly close recompute starting")
    res = await asyncio.to_thread(_nightly_work)
    logger.info("[stable_jobs] nightly close recompute done: %s", res)
    check_nightly_output(res)
    return res


async def run_provisional_snapshot() -> dict:
    logger.info("[stable_jobs] provisional snapshot starting")
    res = await asyncio.to_thread(_provisional_work)
    logger.info("[stable_jobs] provisional snapshot done: %s", res)
    return res


# R-IV.360(1). Retry cadence and cut-off, named rather than inlined.
NIGHTLY_RETRY_EVERY_S = 15 * 60          # a failed pass is re-attempted every 15 min
NIGHTLY_RETRY_UNTIL_HOUR_ET = 23         # ...until 23:59 ET; past that it is tomorrow's
_nightly_attempted_at: dict = {}         # session key -> last attempt (rate limit only)

#: R-IV.1513(c)3: ...AND A SESSION STILL NOT COMPLETE AT MIDNIGHT IS CARRIED until 09:00 ET the
#: next morning, still every NIGHTLY_RETRY_EVERY_S. On 11-19 Yahoo served 1 of 540 bars through
#: all twelve attempts (21:00-23:48 ET); the cut-off at 23:59 ended the retry, so 11-19's
#: metrics were not written until the NEXT night's pass and the whole of Friday 11-20 ran on
#: 11-18's. 09:00 is before the open, so a carried pass never runs into the session it would
#: be read in. Past it the session is left to the next night's re-request (R-IV.517(b)), as
#: before.
NIGHTLY_CARRY_UNTIL_HOUR_ET = 9


def carried_nightly_session(et) -> Optional[date]:
    """The previous session, while its nightly may still be retried in the small hours.

    None at or after NIGHTLY_CARRY_UNTIL_HOUR_ET, and None when yesterday was not a trading
    day -- or when the calendar cannot say: UNKNOWN is not YES. Monday morning carries nothing,
    because Sunday was not a session and Friday's had its night and Saturday's small hours.
    """
    if et.hour >= NIGHTLY_CARRY_UNTIL_HOUR_ET:
        return None
    prev = et.date() - timedelta(days=1)
    try:
        from stable_engine.market_calendar import is_trading_day_or_none
        return prev if is_trading_day_or_none(prev) is True else None
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[stable_jobs] carry: calendar unreadable for %s: %s", prev, exc)
        return None


async def _carry_tick(et) -> None:
    """One loop tick of the R-IV.1513(c)3 carry. Never raises.

    The rate-limit key is the CARRIED session's date, the same key the evening's attempts used,
    so the 15-minute spacing runs straight through midnight.
    """
    session = carried_nightly_session(et)
    if session is None:
        return
    await _maybe_run_nightly(et, session.isoformat(), session=session)

#: Regime v1 (R-IV.1195(b)). It runs AFTER the nightly, because it classifies from the bars the
#: nightly writes: on a session where the nightly has not yet advanced `stable_daily_bars`, the
#: newest bar is yesterday's and the label would be stamped with yesterday's `as_of`. The
#: offset is not a guess about how long the nightly takes -- `_maybe_run_regime` asks the
#: nightly's own durable ledger whether this session's pass completed, and declines if not.
from stable_engine.regime_schedule import EVENING_TIME as REGIME_TIME  # noqa: E402  (21, 30)
_regime_attempted_at: dict = {}
_preopen_attempted_at: dict = {}


async def _maybe_run_preopen(et) -> None:
    """R-IV.1604(c)1, build 16: the regime's pre-open pass (08:45 ET on a trading day) and its
    Saturday pass (10:00 ET), once per day each, with the same completion-backed retry as the
    evening pass: a pass that RAISED is retried every 15 minutes inside its window; one that ran
    (served or withheld) is done for the day, and the evening pass is the next attempt.

    Its own job_runs name (regime_preopen), so it never marks the evening pass as done. Never
    raises."""
    from jobs.job_runs import has_completed
    from stable_engine import regime_schedule as rs

    kind = rs.pass_due(et)
    if kind is None:
        return
    key = et.strftime("%Y-%m-%d")
    last = _preopen_attempted_at.get(key)
    if last is not None and (et - last).total_seconds() < NIGHTLY_RETRY_EVERY_S:
        return
    try:
        done = await has_completed(rs.JOB_PREOPEN, et.date())
    except Exception as exc:
        logger.warning("[stable_jobs] regime pre-open completion check failed: %s", exc)
        done = None
    if done is True:
        return
    _preopen_attempted_at[key] = et
    if last is not None:
        logger.warning("[stable_jobs] regime pre-open RETRY for %s (completed=%s)", key, done)
    await _record(rs.JOB_PREOPEN, lambda: _run_preopen_pass(kind, et), session_date=et.date())


async def _run_preopen_pass(kind: str, et) -> dict:
    from database.postgres_client import get_postgres_client
    from jobs import regime_job

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        return await regime_job.run_preopen(conn, kind, now=et)


# S8 (R-IV.361, R-IV.1536(h)). Normal capture at 15:45 ET; on early-close days at 12:45 ET.
# Source-of-truth for capture times moved to option_chain_snapshot.py constants; imported here.
S8_RETRY_UNTIL_HOUR_ET = 17              # quotes are worthless much past this
S8_RETRY_EVERY_S = 10 * 60
_s8_attempted_at: dict = {}


def _s8_capture_time(session_date) -> tuple:
    """(hour, minute) ET for the S8 capture on `session_date`.

    Returns 12:45 on early-close days (R-IV.1536(h)) and 15:45 on normal session days.
    Past CALENDAR_HORIZON falls back to 15:45.
    """
    from stable_engine.market_calendar import CALENDAR_HORIZON, early_close_time
    from jobs.option_chain_snapshot import CAPTURE_TIME_EARLY_CLOSE_ET, CAPTURE_TIME_ET
    if session_date <= CALENDAR_HORIZON and early_close_time(session_date) is not None:
        return CAPTURE_TIME_EARLY_CLOSE_ET
    return CAPTURE_TIME_ET


async def _maybe_run_s8(et, key_prefix: str) -> None:
    """Capture the chain if this session has not been captured. Never raises.

    Skips on full market closures; uses 12:45 ET on early-close days (R-IV.1536(h)).
    """
    from jobs.job_runs import has_completed
    from stable_engine.market_calendar import CALENDAR_HORIZON, is_market_holiday
    from jobs.option_chain_snapshot import JOB_NAME as S8_JOB

    today = et.date()
    # Skip on a full market closure.
    if today <= CALENDAR_HORIZON and is_market_holiday(today):
        return

    # Only attempt at or after the session-appropriate capture time.
    sh, sm = _s8_capture_time(today)
    if (et.hour, et.minute) < (sh, sm):
        return

    last = _s8_attempted_at.get(key_prefix)
    if last is not None and (et - last).total_seconds() < S8_RETRY_EVERY_S:
        return
    try:
        done = await has_completed(S8_JOB, today)
    except Exception as exc:
        logger.warning("[s8] completion check failed: %s", exc)
        done = None
    if done is True:
        return
    _s8_attempted_at[key_prefix] = et
    if last is not None:
        logger.warning("[s8] RETRY for %s (completed=%s)", key_prefix, done)
    await _record(S8_JOB, _run_s8, session_date=today)


async def _run_s8():
    from jobs.option_chain_snapshot import run_option_chain_snapshot
    res = await run_option_chain_snapshot()
    # A capture that wrote nothing is a FAILED capture, not a quiet success --
    # otherwise has_completed() marks the session done and the retry stops on a
    # day with no data at all.
    if not res or not res.get("rows"):
        raise RuntimeError("s8 capture wrote no rows: %s" % res)
    return res


# CIRCE'S STEW (R-IV.429(b)). After the close, once per trading session, with the same
# durable completion check as S8 and the nightly. Its own runner rather than _record():
# bars that are not published YET are a wait, not a failure, so they are recorded as a
# failed attempt (the retry must still see the session as not done) but do not count
# toward the flatline alarm until ALARM_FROM_HOUR_ET.
_circe_attempted_at: dict = {}


async def _maybe_run_circe(et, key_prefix: str) -> None:
    """Never raises."""
    from jobs import circes_stew_job as circe
    from jobs.job_runs import has_completed

    last = _circe_attempted_at.get(key_prefix)
    if last is not None and (et - last).total_seconds() < circe.RETRY_EVERY_S:
        return
    try:
        done = await has_completed(circe.JOB_NAME, et.date())
    except Exception as exc:
        logger.warning("[circes_stew] completion check failed: %s", exc)
        done = None
    if done is True:
        return
    _circe_attempted_at[key_prefix] = et
    if last is not None:
        logger.warning("[circes_stew] RETRY for %s (completed=%s)", key_prefix, done)
    await _run_circe_pass(et)


async def _run_circe_pass(et) -> None:
    from jobs import circes_stew_job as circe
    from jobs.job_runs import finish_run, start_run
    from stable_engine import job_status

    run_id = await start_run(circe.JOB_NAME, et.date())
    try:
        res = await circe.run_circes_stew(et.date())
    except circe.SessionBarsUnavailable as e:
        await _finish_run(run_id, "error", str(e))
        if et.hour < circe.ALARM_FROM_HOUR_ET:
            logger.warning("[circes_stew] session bars not published yet: %s", e)
            return
        should_alert = await job_status.mark_failure(circe.JOB_NAME, f"SessionBarsUnavailable: {e}")
        if should_alert:
            await _fire_flatline_alert(circe.JOB_NAME, e)
        return
    except Exception as e:
        logger.warning("[circes_stew] pass failed: %s", e)
        await _finish_run(run_id, "error", str(e))
        should_alert = await job_status.mark_failure(circe.JOB_NAME, f"{type(e).__name__}: {e}")
        if should_alert:
            await _fire_flatline_alert(circe.JOB_NAME, e)
        return
    await job_status.mark_success(circe.JOB_NAME)
    try:
        await finish_run(run_id, "ok", rows_touched=res.get("persisted"))
    except Exception as exc:
        logger.warning("[circes_stew] job_runs finish failed: %s", exc)


# THE SHADOW GRADER (R-IV.423(c), R-IV.429(b)): the backtest module's post-close pass. Same
# durable completion check as the nightly; a failed pass retries every RETRY_EVERY_S until
# RETRY_UNTIL_HOUR_ET (backtest/job.py), clear of the 21:00 nightly.
_grader_attempted_at: dict = {}

# ── The expiry sweep (R-IV.454(d)) ──────────────────────────────────────────────────────
# Moved here from the READ path, where GET /v2/positions ran it and a request to look at the
# book could end positions in it. Once per calendar day, before the open, recorded to job_runs
# like every other pass so a restart neither skips nor repeats it. It runs on WEEKDAYS,
# market holidays included (an expiry is a date, and a holiday does not stop it having
# passed); a Friday expiry is therefore ended Monday at 06:30 ET rather than on a weekend read.
EXPIRY_SWEEP_JOB = "expiry_sweep"
EXPIRY_SWEEP_TIME_ET = (6, 30)
_expiry_attempted_on: set = set()

# ── The post-close pass (R-IV.629(b)) ───────────────────────────────────────────────────
# THE 06:30 PASS IS NOT LATE BY ACCIDENT; IT IS EARLY BY DESIGN AND THEREFORE ALWAYS LATE.
# It can only use `expiry < CURRENT_DATE` — strictly before today — because at 06:30 an
# option expiring today is still live. So the earliest it can end a Friday expiry is the
# next weekday run, and MEASURED it trailed every expiry by 1 to 3 days. In between, an
# expired option read OPEN to the loss alert, the caps and the River.
#
# An option expires at its session's close, so after that close it IS expired and the
# inclusive cutoff is sound. This pass runs then, and the 06:30 pass stays as the backstop
# that catches anything a restart or an outage lost.
#
# The time derives from sessions.REGULAR_CLOSE so the close has one author, plus a few
# minutes' grace so nothing races the bell. Early closes are deliberately NOT modelled
# there, which is safe in this direction only: on a half day this runs three hours after
# the real close, never before it.
_POSTCLOSE_GRACE_MIN = 5
EXPIRY_SWEEP_POSTCLOSE_JOB = "expiry_sweep_postclose"
_postclose_attempted_on: set = set()


def _postclose_time_et():
    """(hour, minute) of the post-close pass, derived from the session calendar."""
    from datetime import datetime as _dt, timedelta as _td

    from stable_engine.sessions import REGULAR_CLOSE

    t = (_dt(2000, 1, 1, REGULAR_CLOSE.hour, REGULAR_CLOSE.minute)
         + _td(minutes=_POSTCLOSE_GRACE_MIN))
    return (t.hour, t.minute)


SPY_MINUTE_JOB = "spy_minute"
_spy_minute_attempted_on: set = set()


async def _maybe_capture_spy_minute(et) -> None:
    """Persist today's 1-minute SPY once the session has closed (R-IV.680(b)). Never raises.

    WHY POST-CLOSE AND ONCE. The bars are final after the close, so one capture a day is the whole
    session; capturing during RTH would store a partial session that a later run would have to
    know to replace. The vendor serves 1m for the trailing 30 days only, so a session missed here
    is recoverable for about a month and then gone -- which is exactly why this exists rather than
    relying on a read at analysis time.

    Runs under `_record(..., session_date=day)`, so it carries the §5.1 liveness sentinel AND the
    durable `job_runs` row that makes "did today's capture happen?" survive a restart. The
    in-process `_spy_minute_attempted_on` set cannot do that on its own -- it is only here to stop
    a second attempt inside one process life.
    """
    from jobs.job_runs import has_completed

    day = et.date()
    if day in _spy_minute_attempted_on:
        return
    try:
        done = await has_completed(SPY_MINUTE_JOB, day)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[spy_minute] completion check failed: %s", exc)
        done = None
    if done is True:
        _spy_minute_attempted_on.add(day)
        return
    _spy_minute_attempted_on.add(day)

    async def _run():
        from datetime import timedelta as _td

        from database.postgres_client import get_postgres_client
        from jobs.spy_minute_sink import PROV_YFINANCE, fetch_1m, persist_bars

        # `end` is EXCLUSIVE at the vendor, so today needs tomorrow as the bound.
        bars, skip = await fetch_1m("SPY", day, day + _td(days=1), auto_adjust=False)
        if skip:
            raise OutputCheckFailed("spy_minute: %s" % skip)
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            res = await persist_bars(conn, bars, provenance=PROV_YFINANCE)
        if res.get("skipped"):
            # A skip is a COMPLETED PASS THAT PRODUCED NOTHING, which R-IV.426(b) records as a
            # defective completion rather than as either a success or a crash.
            raise OutputCheckFailed("spy_minute: %s" % res["skip_reason"])
        logger.info("[spy_minute] %s: %d bars stored", day, res["written"])
        return res

    await _record(SPY_MINUTE_JOB, _run, session_date=day)


async def _maybe_run_expiry_sweep_postclose(et) -> None:
    """Never raises. Ends today's expiries, now that today's session has closed."""
    from jobs.job_runs import has_completed

    day = et.date()
    if day in _postclose_attempted_on:
        return
    try:
        done = await has_completed(EXPIRY_SWEEP_POSTCLOSE_JOB, day)
    except Exception as exc:
        logger.warning("[expiry_sweep_postclose] completion check failed: %s", exc)
        done = None
    if done is True:
        _postclose_attempted_on.add(day)
        return
    _postclose_attempted_on.add(day)

    async def _run():
        from api.unified_positions import _sweep_expired_positions

        # INCLUSIVE of today, which is the whole point, and sound only because the
        # caller below has established that today is a trading day and its close has
        # passed. _sweep_expired_positions refuses a future date on its own account.
        ended = await _sweep_expired_positions(through=day)
        return {"rows_touched": len(ended), "ended": len(ended),
                "position_ids": [e["position_id"] for e in ended]}

    await _record(EXPIRY_SWEEP_POSTCLOSE_JOB, _run, session_date=day)


async def _maybe_run_expiry_sweep(et) -> None:
    """Never raises."""
    from jobs.job_runs import has_completed

    day = et.date()
    if day in _expiry_attempted_on:
        return
    try:
        done = await has_completed(EXPIRY_SWEEP_JOB, day)
    except Exception as exc:
        logger.warning("[expiry_sweep] completion check failed: %s", exc)
        done = None
    if done is True:
        _expiry_attempted_on.add(day)
        return
    _expiry_attempted_on.add(day)

    async def _run():
        from api.unified_positions import _sweep_expired_positions
        ended = await _sweep_expired_positions()
        return {"rows_touched": len(ended), "ended": len(ended),
                "position_ids": [e["position_id"] for e in ended]}

    await _record(EXPIRY_SWEEP_JOB, _run, session_date=day)


async def _maybe_run_shadow_grader(et, key_prefix: str) -> None:
    """Never raises."""
    from backtest import job as grader
    from jobs.job_runs import has_completed

    last = _grader_attempted_at.get(key_prefix)
    if last is not None and (et - last).total_seconds() < grader.RETRY_EVERY_S:
        return
    try:
        done = await has_completed(grader.JOB_NAME, et.date())
    except Exception as exc:
        logger.warning("[shadow_grader] completion check failed: %s", exc)
        done = None
    if done is True:
        return
    _grader_attempted_at[key_prefix] = et
    if last is not None:
        logger.warning("[shadow_grader] RETRY for %s (completed=%s)", key_prefix, done)
    await _record(grader.JOB_NAME, lambda: grader.run_shadow_grader(et.date()),
                  session_date=et.date())


async def _maybe_run_nightly(et, key_prefix: str, session: Optional[date] = None) -> None:
    """Run the nightly if this session's pass has not completed. Never raises.

    `session` is the session the pass is for: et's own date in the evening, the previous
    session when carried past midnight (R-IV.1513(c)3).

    THE TRI-STATE IS LOAD-BEARING. `has_completed` returns True / False / None,
    and None means THE QUESTION COULD NOT BE ANSWERED -- which, on the night this
    fix exists for, is exactly what an unreachable Postgres returns.

        True  -> done. Stop.
        False -> not done. Run.
        None  -> UNKNOWN. Run anyway, rate-limited.

    Collapsing None into True would reproduce the defect precisely: a database too
    sick to answer would be read as a session already handled. Collapsing it into
    False is what we do, deliberately, and the rate limit is what makes that safe --
    without it an unreadable database would re-fire the nightly every 45 seconds.
    """
    from jobs.job_runs import JOB_NIGHTLY, has_completed

    session = session or et.date()
    last = _nightly_attempted_at.get(key_prefix)
    if last is not None and (et - last).total_seconds() < NIGHTLY_RETRY_EVERY_S:
        return
    try:
        done = await has_completed(JOB_NIGHTLY, session)
    except Exception as exc:
        logger.warning("[stable_jobs] nightly completion check failed: %s", exc)
        done = None
    if done is True:
        return
    _nightly_attempted_at[key_prefix] = et
    if last is not None:
        logger.warning("[stable_jobs] nightly RETRY for %s (completed=%s)", key_prefix, done)
    await _record("nightly", run_nightly_close_recompute, session_date=session)


async def _maybe_run_regime(et, key_prefix: str) -> None:
    """Run the v1 regime classifier for this session, once it can be done honestly.

    TWO GATES, and both are refusals rather than waits:

      1. THE NIGHTLY MUST HAVE COMPLETED. This job classifies from `stable_daily_bars`, which
         the nightly writes. Run first and the newest bar is yesterday's, so the label would be
         stamped with yesterday's `as_of` and look like a successful run. UNKNOWN is not YES
         here either -- if the ledger cannot answer, the regime pass declines and retries,
         because a wrong `as_of` is worse than a missing label and there is no hurry.
      2. THE SESSION MUST BE SETTLED, which `run_nightly` checks against the calendar and
         records as an audit row when it refuses.

    Never raises: `_record` swallows, and a regime failure must not touch the stable nightly.
    """
    from jobs.job_runs import JOB_NIGHTLY, JOB_REGIME, has_completed

    last = _regime_attempted_at.get(key_prefix)
    if last is not None and (et - last).total_seconds() < NIGHTLY_RETRY_EVERY_S:
        return

    try:
        regime_done = await has_completed(JOB_REGIME, et.date())
    except Exception as exc:
        logger.warning("[stable_jobs] regime completion check failed: %s", exc)
        regime_done = None
    if regime_done is True:
        return

    try:
        nightly_done = await has_completed(JOB_NIGHTLY, et.date())
    except Exception as exc:
        logger.warning("[stable_jobs] regime: nightly completion check failed: %s", exc)
        nightly_done = None
    if nightly_done is not True:
        # Declines without consuming the rate limit, so it re-asks on the next tick.
        logger.info("[stable_jobs] regime waits: nightly completed=%s for %s",
                    nightly_done, et.date())
        return

    _regime_attempted_at[key_prefix] = et
    if last is not None:
        logger.warning("[stable_jobs] regime RETRY for %s (completed=%s)",
                       key_prefix, regime_done)
    await _record(JOB_REGIME, _run_regime_pass, session_date=et.date())


async def _run_regime_pass() -> dict:
    """One regime pass: seed first if the history is empty, then classify the settled close.

    THE SEED IS PART OF THE PASS, not a separate deploy-time hook. R-IV.1193(d) asks for a
    seeded count, and a seed that only ran if someone remembered to trigger it would leave the
    hysteresis with no history and let a one-session blip become the label.
    """
    from database.postgres_client import get_postgres_client
    from jobs import regime_job

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        seeded = {"written": 0, "skipped": "history already present"}
        # Current seed only -- the superseded stable_daily_bars rows must not read as
        # "already seeded" (R-IV.1203(b)2).
        have = await conn.fetchval(
            "SELECT COUNT(*) FROM regime_snapshots WHERE superseded = FALSE")
        if not have:
            seeded = await regime_job.run_seed(conn)
        out = await regime_job.run_nightly(conn)
        return {"seed": seeded, "nightly": out}


async def stable_engine_loop():
    """One-minute ticker that fires the nightly recompute + provisional snapshots at
    their ET times (weekdays), each at most once per calendar day."""
    fired: set[str] = set()
    while True:
        try:
            et = now_et()
            key_prefix = et.strftime("%Y-%m-%d")
            # R-IV.1513(c)3: OUTSIDE the weekday gate, because Friday's session is carried
            # into Saturday's small hours.
            await _carry_tick(et)
            # R-IV.1604(c)1: also OUTSIDE the weekday gate -- the Saturday pass settles Friday.
            await _maybe_run_preopen(et)
            if is_weekday(et):
                # Provisional snapshots
                for (h, m) in PROVISIONAL_TIMES:
                    key = f"{key_prefix}-prov-{h:02d}{m:02d}"
                    if et.hour == h and et.minute in (m, m + 1) and key not in fired:
                        fired.add(key)
                        await _record("provisional", run_provisional_snapshot)
                # ── S8 option-chain snapshot (R-IV.361) ──────────────────────
                # FORWARD COLLECTION. A session not captured is gone: no vendor
                # call returns yesterday's bid/ask/IV as they stood. So this uses
                # the SAME completion-backed retry as the nightly rather than a
                # one-shot window -- for a collector, "we tried once" is the one
                # outcome that cannot be repaired.
                # _maybe_run_s8 handles its own time gate (12:45 or 15:45 depending on
                # whether today is an early-close day) and skips full market closures.
                if et.hour <= S8_RETRY_UNTIL_HOUR_ET:
                    await _maybe_run_s8(et, key_prefix)

                # ── Nightly recompute — R-IV.360(1), RETRY ───────────────────
                # THE OLD SHAPE HAD TWO INDEPENDENT WAYS TO LOSE A SESSION:
                #   1. `fired.add(nkey)` ran BEFORE the job, so a FAILED pass was
                #      recorded as fired and never retried;
                #   2. the trigger was a two-minute window (`minute in (nm, nm+1)`),
                #      so after 21:01 the condition could not be true again that day
                #      even with an empty `fired`.
                # On 2026-09-10 Postgres entered recovery mid-run: the pass was lost
                # and `stable_daily_bars` went a day without advancing.
                #
                # NOW: run at or after NIGHTLY_TIME whenever THIS SESSION'S PASS HAS
                # NOT COMPLETED, where "completed" is a DURABLE question answered by
                # job_runs -- not an in-process set that a restart clears.
                nh, nm = NIGHTLY_TIME
                if (et.hour, et.minute) >= (nh, nm) and et.hour <= NIGHTLY_RETRY_UNTIL_HOUR_ET:
                    await _maybe_run_nightly(et, key_prefix)

                # ── Regime v1 classifier (R-IV.1195(b)) ──────────────────────
                # Same completion-backed retry as the nightly, and gated on the
                # nightly's OWN completion: it classifies from the bars the
                # nightly writes, so running first would stamp the label with
                # yesterday's as_of and look like a success.
                rh, rm = REGIME_TIME
                if (et.hour, et.minute) >= (rh, rm) and et.hour <= NIGHTLY_RETRY_UNTIL_HOUR_ET:
                    await _maybe_run_regime(et, key_prefix)

                # ── CIRCE'S STEW daily pass (R-IV.429(b)) ────────────────────
                # A market holiday is not a session, and a date the calendar cannot
                # answer for is not one either: UNKNOWN is not YES.
                from jobs import circes_stew_job as _circe
                from stable_engine.market_calendar import is_trading_day_or_none

                ch, cm = _circe.RUN_TIME_ET
                if (et.hour, et.minute) >= (ch, cm) and et.hour <= _circe.RETRY_UNTIL_HOUR_ET:
                    _open = is_trading_day_or_none(et.date())
                    if _open is True:
                        await _maybe_run_circe(et, key_prefix)
                    elif _open is None and key_prefix not in _circe_attempted_at:
                        _circe_attempted_at[key_prefix] = et
                        logger.error("[circes_stew] market calendar cannot answer for %s -- "
                                     "pass NOT run. Extend MARKET_HOLIDAYS.", et.date())
                # ── The expiry sweep (R-IV.454(d)) — off the read path ────────
                # The BACKSTOP now (R-IV.629(b)): strictly-before-today, so it catches
                # whatever a restart or an outage lost, and nothing on its own expiry day.
                eh, em = EXPIRY_SWEEP_TIME_ET
                if (et.hour, et.minute) >= (eh, em):
                    await _maybe_run_expiry_sweep(et)

                # ── The expiry sweep, post-close (R-IV.629(b)) ───────────────
                # A date the calendar cannot answer for is not a session: UNKNOWN is not
                # YES, so no inclusive sweep runs on it. The backstop still covers it the
                # next weekday, which is the behaviour this pass improves on, not replaces.
                # Imported here rather than relying on the CIRCE block above having run:
                # a name bound by another section's import is a NameError waiting for the
                # day that section is reordered, and py_compile cannot see it.
                from stable_engine.market_calendar import (is_trading_day_or_none
                                                           as _traded_day)
                pch, pcm = _postclose_time_et()
                if (et.hour, et.minute) >= (pch, pcm):
                    _traded = _traded_day(et.date())
                    if _traded is True:
                        await _maybe_run_expiry_sweep_postclose(et)
                        # R-IV.680(b): the day's 1-minute SPY, on the same post-close gate and
                        # the same trading-day test. Ordered after the sweep deliberately -- the
                        # sweep moves the book, this only records a vendor series, so if one of
                        # the two has to be late it is this one.
                        await _maybe_capture_spy_minute(et)
                    elif _traded is None and et.date() not in _postclose_attempted_on:
                        _postclose_attempted_on.add(et.date())
                        logger.error("[expiry_sweep_postclose] market calendar cannot answer "
                                     "for %s -- inclusive pass NOT run; the 06:30 backstop "
                                     "will catch it. Extend MARKET_HOLIDAYS.", et.date())
                # ── The shadow grader (R-IV.429(b)) ──────────────────────────
                from backtest import job as _grader
                from stable_engine.market_calendar import is_trading_day_or_none as _open_day

                gh, gm = _grader.RUN_TIME_ET
                if ((et.hour, et.minute) >= (gh, gm) and et.hour <= _grader.RETRY_UNTIL_HOUR_ET
                        and _open_day(et.date()) is True):
                    await _maybe_run_shadow_grader(et, key_prefix)
            # Trim yesterday's keys at midnight ET
            if et.hour == 0 and et.minute < 2:
                fired = {k for k in fired if k.startswith(key_prefix)}
        except Exception as e:
            logger.warning("[stable_jobs] loop error: %s", e)
        await asyncio.sleep(45)
