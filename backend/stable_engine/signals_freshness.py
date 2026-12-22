"""Signals-persistence freshness + issued-vs-persisted reconciliation.

DEF-SIGNAL-PERSISTENCE-COLLAPSE (2026-08-20). Between 2026-08-18 13:23:37Z and
2026-08-19 22:30:31Z the pipeline logged completions for 459 signals that never
reached the table. /health reported "healthy" throughout, because nothing in it
looked at the signals table at all.

Two terms, because either alone is blind to a real failure mode:

  * STALENESS -- sourced from the signals TABLE (MAX(created_at) per emitter
    class). Catches "the writer or the scanner died"; nothing is arriving.

  * REJECTION RATE -- persisted / rejected / deduped, counted per class.
    Catches the ghost case the table structurally cannot see: a rejected row
    leaves no trace to be stale about. `persisted` increments only on
    log_signal()'s boolean, which is the INSERT's own rowcount -- DB truth, not
    a self-assessment.

Age alone is disqualified on two-sided evidence: QS-03-A1 read CLEAN at 15m34s
*inside* the collapse, and a 2m36s age read green on 08-19 while throughput was
4 rows from one emitter against a ~140/day baseline. Rejections escalate
INDEPENDENTLY of the age predicate and at any hour (R-IV.44(c)) -- the overnight
webhook path is live; 04:12Z HAL was the last row before the collapse.

THREE OUTCOMES, NOT TWO (R-IV.47(b)). A dedupe is a correct no-op. Counting it as
a gap would make this alarm contradict completion_status() about the same event,
in the same commit. dedupe is counted and surfaced, never alarmed.

THE REGISTRY IS STATIC (R-IV.47(c)). Classes are never derived from the table: a
record-dependent instrument is void exactly when the record dies, which is this
module's founding lesson. A registered class with no rows in-window renders
"no_data", never absent and never ok.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from stable_engine.job_status import is_market_hours

logger = logging.getLogger(__name__)

# Mirrors postgres_client.py:1707 -- `signal_data.get("source") or "tradingview"`.
# One shared definition so the counter key and the column value cannot diverge
# (R-IV.47(d) F11: alignment by construction, not convention).
DEFAULT_SOURCE = "tradingview"


def class_key(source: str | None) -> str:
    """THE canonical emitter-class key. Used by both writer and reader."""
    return (source or DEFAULT_SOURCE).strip() or DEFAULT_SOURCE


# Static registry, authored 2026-08-20 from the observed source values on the
# live table. Deriving this list ONCE at authoring time is sound; deriving it at
# runtime is the failure (c) forbids.
REGISTERED_CLASSES: frozenset[str] = frozenset({
    "tradingview", "server_scanner", "cta_scanner",
    "crypto_scanner", "crypto_engine", "crypto_cvd_engine", "footprint",
    "STRIKE_IB_BREAK",
    # T3, R-IV.295(a). A CONSUMER job, not a producer -- see AGE_SOURCE below.
    "triton_grader",
    # R-IV.429(b). A once-a-session producer whose legitimate row count can be zero (a
    # quiet day, or a firehose stop that persists everything as unsurfaced) -- so both of
    # its source values are judged on whether the day's PASS completed.
    "circes_stew", "circes_stew_unsurfaced",
    # R-IV.429(b). The backtest module's grading pass -- a consumer, like the Triton grader.
    "shadow_grader",
    # R-IV.1059(b). THE TWO CLASSES THAT KEPT /health AT `degraded` WHILE NOTHING WAS WRONG.
    #
    # Both were UNREGISTERED and still moved the aggregate, because the loop below unions the
    # registry with everything observed. Measured 2026-10-15 02:10 MT: these were the ONLY two
    # classes in flatline and the ONLY two with `registered: false`; every registered class
    # was `ok`. So `degraded` was being set by classes nobody had declared supervision for.
    #
    # Both are once-a-session CONDITIONAL producers, judged against the 4-hour default SLO:
    #
    #   lab_registered   a LAB shadow strategy, one morning pass per session, THREE signals in
    #                    its entire history. Last persist was its own 10-14 11:00Z run.
    #   wrr_scanner      the WRR countertrend model, 16:20 ET weekdays only, post-close, ONE
    #                    signal in its entire history. Last persist was its own 10-14 20:21Z
    #                    run -- i.e. it worked.
    #
    # Neither was broken. A once-daily producer measured against a four-hour SLO is stale for
    # ~20 hours of every 24 by construction, which is the "guaranteed false red" this file
    # already warns about twice for other weekday-only jobs. They are registered here AND
    # placed in SESSION_JOB_CLASSES, so the question becomes "was a pass DUE and missing".
    "lab_registered", "wrr_scanner",
})

# ── PLUGGABLE AGE SOURCE (T3, R-IV.295(a)) ────────────────────────────────
# This module's premise was that every class is a signal PRODUCER, so every age
# came from MAX(created_at) ON signals. The Triton grader is a signal CONSUMER:
# it UPDATEs triton_flow_shadow and never writes a signals row.
#
# Registering it without this hook would have given it age=None forever, so
# _class_status could only ever return "no_data" and THE STALENESS BRANCH COULD
# NEVER FIRE -- a sentinel that cannot fail, inside the task built to add
# supervision. Same surface, same alarm path, different age source.
AGE_SOURCE_SIGNALS = "signals"
AGE_SOURCE_JOB_RUNS = "job_runs"
AGE_SOURCES: dict[str, str] = {
    # R-IV.617(b): the crypto scanner is judged on whether it RAN, not on whether it emitted.
    # Crypto trades round the clock, so there is no session to excuse a quiet hour -- but a
    # scanner correctly declining to signal in a saturated regime is not a dead job. Measured
    # over 60 days: median gap between signals 0.5h, yet ELEVEN gaps past the 12h SLO and nine
    # past 24h, the longest 131.9h. Judged on signal age it raised eleven false flatlines.
    "crypto_scanner": AGE_SOURCE_JOB_RUNS,
    # R-IV.800(b): the other two conditional crypto producers, for the same reason, after the
    # same measurement. `crypto_engine` (crypto_setups.py, via main.py's 5-minute loop) emits
    # only when a funding/session/liquidation setup fires; `crypto_cvd_engine` (inside the
    # tape-health job) only when a divergence/absorption condition does, which with
    # DEF-CVD-QUARANTINE's fail-closed gate may be never. Both were judged on signal age, so a
    # quiet regime read as a dead engine -- crypto_engine tripped flatline after 12.6 quiet
    # hours on 2026-10-08 with its loop demonstrably alive.
    #
    # THE ORDER MATTERED. Switching the source alone would have been WORSE than the bug: the
    # declared source is the only source, so the signal age is discarded, and with no job_runs
    # row these classes render `no_data` -- which does NOT degrade. /health would have gone
    # green while the sentinel became incapable of ever firing, and the approval's own control
    # ("/health clears for both") would have passed vacuously. So the producers were made to
    # record their runs FIRST (main.py's crypto_scan_loop, bias_scheduler's tape-health job),
    # which is also what R-IV.617(b) actually did for the scanner -- it added the start_run as
    # well as the mapping.
    "crypto_engine": AGE_SOURCE_JOB_RUNS,
    "crypto_cvd_engine": AGE_SOURCE_JOB_RUNS,
    "triton_grader": AGE_SOURCE_JOB_RUNS,
    "circes_stew": AGE_SOURCE_JOB_RUNS,
    "circes_stew_unsurfaced": AGE_SOURCE_JOB_RUNS,
    "shadow_grader": AGE_SOURCE_JOB_RUNS,
    # R-IV.1059(b). Judged on whether the PASS ran, never on whether it emitted: three signals
    # ever for one and one signal ever for the other, both by design. Same reasoning as the
    # crypto producers above, and the same ORDER -- `wrr_daily_scan` was given its job_runs
    # write in bias_scheduler FIRST, because re-pointing a class at job_runs it does not write
    # renders `no_data` and silently disarms the sentinel.
    "lab_registered": AGE_SOURCE_JOB_RUNS,
    "wrr_scanner": AGE_SOURCE_JOB_RUNS,
    # R-IV.1297(f)2, cleared by R-IV.1398(a). The CTA scanner emits only when an asset leaves
    # a no-signal zone, so signal age answered the wrong question: a session where nothing
    # qualified read exactly like a scanner that had stopped.
    #
    # THE ORDER, which this file has now insisted on three times: the producer was given its
    # `start_run("cta_scanner", ...)` write FIRST (c7261e90, deployed 2026-10-22 17:27:14Z),
    # and only then is the class re-pointed -- because a class pointed at job_runs it does not
    # write renders `no_data`, which does not degrade, and the sentinel is silently disarmed.
    # The evidence that the write works is measured, not assumed: 2026-10-23 carried 26 rows,
    # all `ok`, the first in-RTH row 1.2 minutes after the open.
    "cta_scanner": AGE_SOURCE_JOB_RUNS,
}
# job_runs name per class, where it differs from the class. Both CIRCE source values are
# written by ONE pass.
AGE_SOURCE_JOB_NAME: dict[str, str] = {
    "circes_stew_unsurfaced": "circes_stew",
    # R-IV.800(b): the CVD engine has no job of its own -- it emits from INSIDE the tape-health
    # job's compute_all_tape_health(). So "is the CVD engine alive" is answered by "did the
    # tape-health job run", which is the job that would carry it if it had anything to say.
    "crypto_cvd_engine": "crypto_tape_health",
    # R-IV.1059(b): the class names differ from the job names that write job_runs.
    "lab_registered": "lab_registered_shadow",
    "wrr_scanner": "wrr_daily_scan",
}

# R-IV.617(b): TWO SIGNALS, AND ONLY ONE OF THEM DEGRADES.
#
#   job alive        from the job's own run record: did the scan run, and did it finish ok?
#                    This is what escalates.
#   signals emitted  how many rows it produced. INFORMATIONAL. A zero never degrades, because
#                    "nothing qualified" and "nothing ran" are opposite facts and only the
#                    second is a fault.
#
# A class here is judged on its run row. Its emitted count is reported beside the status and
# cannot move it.
#
# R-IV.800(b): all THREE conditional crypto producers belong here, not just the scanner. The
# membership matters beyond bookkeeping: an alive-judged class reads `last_run`, which reports a
# FAILED run, while the default `last_completed` is deliberately blind to failure and would
# return None for an errored job -- rendering `no_data` instead of the flatline it is. For a
# class whose whole question is "is it alive", that is exactly backwards.
JOB_ALIVE_CLASSES: frozenset[str] = frozenset({"crypto_scanner", "crypto_engine",
                                               "crypto_cvd_engine",
                                               # R-IV.1297(f)2: "is the scanner firing" IS the
                                               # alive question, and `last_completed` is blind
                                               # to a failed run -- an errored scan would come
                                               # back None and render `no_data` instead of the
                                               # flatline it is. It is also the FIRST member of
                                               # this set that is RTH-only, which is why the
                                               # age bound below had to learn the gate.
                                               "cta_scanner"})

# Classes whose work is expected once per TRADING SESSION rather than continuously.
# Their SLO is only evaluated when a pass was actually due -- see _pass_overdue().
SESSION_JOB_CLASSES = frozenset({"triton_grader", "circes_stew", "circes_stew_unsurfaced",
                                 "shadow_grader",
                                 # R-IV.1059(b): both are once-a-session passes. wrr_scanner
                                 # fires at 16:20 ET, inside SESSION_JOB_DUE_HOUR_ET's 17:00
                                 # grace; lab_registered runs a morning pass per session.
                                 "lab_registered", "wrr_scanner"})

# The grader runs post-close; give it until 16:15 ET plus grace before a pass for
# that session is considered due.
SESSION_JOB_DUE_HOUR_ET = 17

# R-IV.1515(h)3: classes whose pass for a session runs THE NEXT MORNING. lab_registered runs
# tue-sat at 07:00 ET on the previous session's final bar (at most 33 s in its 30 runs), so
# holding it to 17:00 on the session's own day read every Monday evening as a missing pass until
# Tuesday's run. Its pass is due at 09:00 ET the calendar day after the session: two hours of
# grace, and still before the open.
NEXT_MORNING_CLASSES = frozenset({"lab_registered"})
NEXT_MORNING_DUE_HOUR_ET = 9

# R-IV.1620(b)3: a class whose pass starts AFTER 17:00 ET is due at its own start time plus 20
# minutes, read from the job's own constant so the two cannot drift apart. shadow_grader starts
# at backtest/job.py's RUN_TIME_ET (17:40), so on the first session after a closed day it read
# flatline from 17:00 to about 17:41 ET (12-14): the pass was "due" 40 minutes before it began,
# and the previous one was more than 26 hours old.
SESSION_JOB_DUE_FROM: dict[str, tuple[str, str, int]] = {
    "shadow_grader": ("backtest.job", "RUN_TIME_ET", 20),
}


def _session_due_minutes(cls: str) -> int | None:
    """Minutes after midnight ET when `cls`'s pass is due, or None for the 17:00 rule.

    Never raises: a constant that cannot be read falls back to the 17:00 rule, which is the
    old behaviour, not a silence."""
    spec = SESSION_JOB_DUE_FROM.get(cls)
    if spec is None:
        return None
    module, name, grace = spec
    try:
        import importlib
        hour, minute = getattr(importlib.import_module(module), name)
        return int(hour) * 60 + int(minute) + int(grace)
    except Exception as exc:  # noqa: BLE001 -- a health read must not raise
        logger.error("[signals_freshness] due time for %s unreadable (%s) -- 17:00 rule",
                     cls, type(exc).__name__)
        return None

# Per-class staleness SLO (seconds) -- the "nothing is arriving at all" detector.
DEFAULT_SLO_SECONDS = 4 * 3600
SLO_SECONDS: dict[str, int] = {
    "tradingview": 4 * 3600,
    "server_scanner": 4 * 3600,
    # R-IV.1297(f)2: 4h -> 60 MINUTES, which the move to job_runs is what makes safe. On
    # signal age a 60-minute bound would have been a false-flatline machine, because the
    # scanner is silent whenever nothing leaves a no-signal zone. On RUN age it is a 4x
    # envelope over measured behaviour: 26 runs across 2026-10-23's ~6.5-hour session is one
    # roughly every 15 minutes.
    #
    # Evaluated ONLY inside RTH and only once 60 minutes of session have elapsed -- see
    # `_job_alive_status`. Without both, this bound is two guaranteed false reds a day.
    "cta_scanner": 60 * 60,
    # R-IV.1089(c): 6h -> 96h. MEASURED over 60 days (211 signals): median gap 0.75h, but
    # p90 19.0h, p95 23.5h and a maximum of 91.0h -- and **40 of 210 gaps (19.0%) breached the
    # 6h bound**. It was a false-flatline generator, the identical shape this file already
    # records for crypto_scanner ("median gap 0.5h, yet ELEVEN gaps past the 12h SLO").
    #
    # 96h is chosen from that distribution, not picked: 96h yields ZERO breaches in the 60-day
    # sample, 72h leaves 1 (0.5%), 24h leaves 10. The 2026-10-15 flatline that prompted this
    # was a 25.3h gap -- its own p95, well inside its envelope.
    #
    # WHY NOT the crypto fix. Those producers moved to AGE_SOURCE_JOB_RUNS -- judge whether the
    # JOB RAN rather than whether it emitted. `footprint` is an INBOUND WEBHOOK with no job to
    # run, so there is nothing to record. A heartbeat from the sender is the only thing that
    # could separate "no condition fired" from "sender dead"; R-IV.1089(c) declined it because
    # TRITON-R does not use the footprint signal. So this bound detects TOTAL DEATH only, and
    # takes up to 4 days to do it. That limit is the ruling's, stated here so no later reader
    # mistakes 96h for a liveness guarantee.
    "footprint": 96 * 3600,
    "crypto_scanner": 12 * 3600,
    "crypto_engine": 12 * 3600,
    "crypto_cvd_engine": 12 * 3600,
    # ~1 emission/session; the per-ticker watermark in
    # jobs/strike_ib_converter.py is the REAL alarm. This is only a
    # total-death backstop, and it must not page across weekends or
    # holidays -- a 26h SLO on a weekday-only producer is a guaranteed
    # false red roughly 104 times a year.
    "STRIKE_IB_BREAK": 5 * 24 * 3600,
    # T3 (R-IV.295(a)): "pass completed within 26h".
    #
    # 26h ALONE WOULD BE A GUARANTEED WEEKEND FALSE RED -- this module already
    # says so six lines above, about a different weekday-only job. The grader runs
    # weekdays post-close, so Friday's pass is 48h+ old by Sunday and the hour
    # bound would fire every single weekend.
    #
    # So the hour bound is kept AND gated on whether a pass was DUE
    # (_pass_overdue). The declared unit is ~100% OF DUE PASSES (R-IV.298(a)
    # corrects R-IV.295(a)'s 'calendar days'); ungated, a bare 26h bound would
    # miss roughly two days in seven and the declaration could not hold.
    "triton_grader": 26 * 3600,
    "circes_stew": 26 * 3600,
    "circes_stew_unsurfaced": 26 * 3600,
    "shadow_grader": 26 * 3600,
    # R-IV.1059(b): once a session, same 26h bound as the other session passes. The 4-hour
    # DEFAULT was the entire defect -- a once-daily producer cannot satisfy it.
    "lab_registered": 26 * 3600,
    "wrr_scanner": 26 * 3600,
}

# Classes that only flow during regular trading hours. Crypto runs 24/7 and must
# not flatline overnight or at weekends (anti-fake-sick).
RTH_ONLY_CLASSES = frozenset({"tradingview", "server_scanner", "cta_scanner",
                             "footprint", "STRIKE_IB_BREAK"})

def _pass_overdue(last_session_date, now_et=None, next_morning: bool = False,
                  due_minutes: int | None = None) -> bool:
    """Is a session-job pass actually DUE and missing?

    Weekday approximation, deliberately and temporarily: T7 replaces this with the
    single market-calendar utility. Until then it is a HOLIDAY false red, which is
    a smaller and rarer wrong than a weekend one -- stated so the next reader does
    not mistake it for a considered permanent choice.
    """
    from datetime import timedelta
    if now_et is None:
        now_et = datetime.now(ZoneInfo("America/New_York"))
    # Most recent TRADING day whose post-close has passed. T7 (R-IV.319(b))
    # replaces the weekday approximation this function shipped with -- it was the
    # fifth member of that family and was labelled temporary when written.
    from stable_engine.market_calendar import CalendarHorizonError, is_trading_day

    d = now_et.date()
    if next_morning:
        # The newest session whose NEXT calendar morning has reached the due hour.
        d = d - timedelta(days=1 if now_et.hour >= NEXT_MORNING_DUE_HOUR_ET else 2)
    elif due_minutes is not None:
        # R-IV.1620(b)3: the class's own due time.
        if now_et.hour * 60 + now_et.minute < due_minutes:
            d = d - timedelta(days=1)
    elif now_et.hour < SESSION_JOB_DUE_HOUR_ET:
        d = d - timedelta(days=1)
    try:
        while not is_trading_day(d):
            d = d - timedelta(days=1)
    except CalendarHorizonError as exc:
        # A health read must not raise. Say so and use the old rule, which is
        # WRONG ONLY ON HOLIDAYS -- and say which, so the alarm is read correctly.
        logger.error("[signals_freshness] calendar exhausted at %s (%s) -- weekday "
                     "fallback; holiday reads may be false", d, exc)
        while d.weekday() >= 5:
            d = d - timedelta(days=1)
    if last_session_date is None:
        return True
    return last_session_date < d


_RANK = {"ok": 0, "no_data": 1, "stale": 1, "flatline": 2}

_COUNTERS: dict[str, dict[str, int]] = defaultdict(
    lambda: {"persisted": 0, "rejected": 0, "deduped": 0}
)
_LAST_ERROR: dict[str, str] = {}


def record_attempt(source: str | None, persisted: bool,
                   error: str | None = None) -> None:
    """Called once per signal at the persistence step. Never raises.

    Three outcomes: persisted (row landed) / rejected (exception) /
    deduped (ON CONFLICT DO NOTHING -- a correct no-op).
    """
    try:
        key = class_key(source)
        c = _COUNTERS[key]
        if persisted:
            c["persisted"] += 1
        elif error is not None:
            c["rejected"] += 1
            _LAST_ERROR[key] = error[:300]
        else:
            c["deduped"] += 1
    except Exception:  # metrics must never break the pipeline
        pass


def counters_snapshot() -> dict[str, dict[str, int]]:
    return {k: dict(v) for k, v in _COUNTERS.items()}


# R-IV.1620(b)2: the hook's own exits, counted BEFORE the persistence step. On 12-14 the
# Artemis alerts were absent until 20:14Z and the tables could not say whether they never
# arrived or arrived and were turned away: each of these exits leaves only a log line.
#
# KEPT APART FROM _COUNTERS ON PURPOSE. `rejected` there means a write that FAILED, and any
# rejected > 0 turns the class flatline (_class_status). The ADX filter turning away a choppy
# alert is correct behaviour, so counting it there would page /health on a working hook. These
# counts are reported beside the class and read by nothing that decides a status.
HOOK_EXITS = ("received", "model_rejected", "duplicate_60s", "dedup_2h", "adx_filtered")
_HOOK_EXITS: dict[str, dict[str, int]] = defaultdict(lambda: dict.fromkeys(HOOK_EXITS, 0))


def record_hook_exit(source: str | None, exit_name: str) -> None:
    """One count for one hook outcome. Never raises; an unknown name is ignored."""
    try:
        if exit_name in HOOK_EXITS:
            _HOOK_EXITS[class_key(source)][exit_name] += 1
    except Exception:  # metrics must never break the hook
        pass


def hook_exits_snapshot() -> dict[str, dict[str, int]]:
    return {k: dict(v) for k, v in _HOOK_EXITS.items()}


#: When this process began counting. Both counter sets live in memory and start at 0 here, so
#: a reader of the 16:05 ET snapshot (R-IV.1628(d)5) needs to know the window they cover.
COUNTING_SINCE = datetime.now(timezone.utc)


# R-IV.1577(d)2: the classes whose age is judged in MARKET-OPEN time. Both are judged on the
# age of their newest signals row against a 4-hour bound that is an IN-SESSION bound: "nothing
# for four hours of trading". On the wall clock, the 17.5 closed hours overnight made every
# open read as a flatline until the day's first alert landed (12-03: tradingview at 10:05 ET,
# last row 15:59 ET the day before). The 4-hour limit itself is unchanged.
#
# NOT footprint (96h) or STRIKE_IB_BREAK (5 days): those bounds were MEASURED on wall-clock gap
# distributions (R-IV.1089(c)), so re-reading them in market time would quietly loosen them.
MARKET_TIME_AGE_CLASSES = frozenset({"tradingview", "server_scanner"})


def market_age_seconds(cls: str, age: float | None, now: datetime | None = None) -> float | None:
    """`age` as the class is JUDGED: market-open seconds for MARKET_TIME_AGE_CLASSES, else as is."""
    if age is None or cls not in MARKET_TIME_AGE_CLASSES:
        return age
    from datetime import timedelta
    from stable_engine.market_calendar import market_open_seconds
    end = now or datetime.now(timezone.utc)
    return market_open_seconds(end - timedelta(seconds=age), end)


def _class_status(cls: str, age: float | None, rejected: int,
                  last_session_date=None, now: datetime | None = None) -> str:
    """Rejections escalate independently of age, at any hour."""
    if rejected > 0:
        return "flatline"
    if cls in SESSION_JOB_CLASSES:
        # A session job is judged on WHETHER A DUE PASS IS MISSING, then on the
        # hour bound. Age alone cannot distinguish "no pass was due" (a weekend)
        # from "a pass was due and never came" -- and those are opposite facts.
        # R-IV.1620(b)3: a class with its own due time is asked with it; every other class is
        # asked exactly as before.
        due = None if cls in NEXT_MORNING_CLASSES else _session_due_minutes(cls)
        if cls in NEXT_MORNING_CLASSES:
            overdue = _pass_overdue(last_session_date, next_morning=True)
        elif due is not None:
            overdue = _pass_overdue(last_session_date, due_minutes=due)
        else:
            overdue = _pass_overdue(last_session_date)
        if not overdue:
            return "ok"
        if age is None:
            return "no_data"
        return "flatline" if age > SLO_SECONDS.get(cls, DEFAULT_SLO_SECONDS) else "ok"
    rth_gated = cls in RTH_ONLY_CLASSES and not is_market_hours()
    if age is None:
        return "ok" if rth_gated else "no_data"
    judged = market_age_seconds(cls, age, now)
    if judged > SLO_SECONDS.get(cls, DEFAULT_SLO_SECONDS) and not rth_gated:
        return "flatline"
    return "ok"


def rth_elapsed_seconds(dt_et: datetime | None = None) -> float | None:
    """Seconds of regular trading session elapsed, or None outside it.

    Exists so an SLO cannot be breached by a session younger than the SLO itself. `dt_et` is a
    clock seam for tests: a case built from the wall clock means a different thing depending on
    the hour it runs at, which is how a scenario meant to sit inside market hours starts
    landing outside them.
    """
    dt = dt_et or datetime.now(ZoneInfo("America/New_York"))
    if not is_market_hours(dt):
        return None
    open_mins = 9 * 60 + 30
    mins = dt.hour * 60 + dt.minute
    return max(0.0, (mins - open_mins) * 60.0 + dt.second)


def _status_running() -> str:
    """`jobs.job_runs.STATUS_RUNNING`, asked for rather than retyped (R-IV.925(b): do not
    invent labels). Falls back to the literal only if the import fails, and a test asserts
    the two agree -- a fallback to a different string would make this branch dead code and
    every in-flight scan would read as an error again."""
    try:
        from jobs.job_runs import STATUS_RUNNING
        return STATUS_RUNNING
    except Exception:                                               # noqa: BLE001
        return "running"


def _seconds_since(ts) -> float | None:
    """Seconds from an aware-or-naive UTC timestamp to now, or None if it cannot be read.

    Naive values are treated as UTC, which is what the rest of this module does with
    `job_runs` timestamps -- the column is TIMESTAMPTZ but asyncpg has handed back naive
    values through other paths before.
    """
    if ts is None:
        return None
    try:
        if getattr(ts, "tzinfo", None) is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts).total_seconds()
    except Exception:                                               # noqa: BLE001
        return None


def _slo_gate(cls: str, dt_et: datetime | None = None) -> str | None:
    """None when this class's SLO may be applied right now, else the reason it may not.

    ONE AUTHOR for both time bounds below -- "it has not run" and "it started and never
    finished" -- because a gate written twice is a gate that will disagree with itself, and
    whichever copy is looser decides.

    A 24/7 producer is always judged. An RTH-only producer is judged only inside the session,
    and only once the session is older than the bound itself: a 60-minute SLO cannot honestly
    be breached by a twenty-minute-old session, and at 09:31 the newest run may still be
    yesterday's close.
    """
    if cls not in RTH_ONLY_CLASSES:
        return None
    rth = rth_elapsed_seconds(dt_et)
    if rth is None:
        return "outside RTH"
    slo = SLO_SECONDS.get(cls, DEFAULT_SLO_SECONDS)
    if rth < slo:
        return "only %d minutes into the session" % (rth // 60)
    return None


def _job_alive_status(cls: str, age: float | None, run: dict | None,
                      dt_et: datetime | None = None):
    """`(status, note)` for a class judged on whether its JOB ran. R-IV.617(b).

    The question is not "did rows arrive" but "did the scan run and finish cleanly". A scanner
    that ran and emitted nothing because every asset sits in a no-signal zone is QUIET, and
    quiet is not an alarm -- it is the answer to a different question, reported beside the
    status and unable to move it.

    Degrades on three things, and only these:
      * the run ERRORED                     -- it tried and failed
      * no run record at all                -- unknown, and unknown escalates
      * the last run is older than the SLO  -- the scheduler is not firing
    """
    if run is None:
        # No run row. The job may never have run, or the read failed; either way nothing here
        # can say the job is alive, and claiming health on an absent record is the fault this
        # whole split exists to remove.
        return ("no_data", "no run record: the scan has not reported since this check began")

    status = (run.get("status") or "").lower()

    # A SCAN IN FLIGHT IS NOT A FAILED SCAN, and this branch has to come first because
    # `last_run` returns the newest row WHATEVER its status -- including a `running` one. Every
    # /health read landing mid-pass used to report `flatline -- the scan errored: running`,
    # which is false and whose message sends a reader hunting an exception that never happened.
    #
    # It cannot simply be called healthy either: `age` is derived from `finished_at`, which
    # stays NULL while a run is in flight, so a scan that HANGS would leave the newest row
    # `running`, the age None, and no bound able to catch it -- a sentinel that cannot fire.
    # The discriminator is how long it has been running.
    if status == _status_running():
        held = _seconds_since(run.get("started_at"))
        gate = _slo_gate(cls, dt_et)
        if (held is not None and gate is None
                and held > SLO_SECONDS.get(cls, DEFAULT_SLO_SECONDS)):
            return ("flatline", "the scan started %d minutes ago and has not finished"
                    % (held // 60))
        return ("ok", "a scan is in flight")

    if status and status not in ("ok", "success", "completed", "skipped"):
        err = (run.get("error") or "").strip()
        return ("flatline", "the scan errored: %s" % (err[:160] or status))

    # THE AGE BOUND IS THE ONLY THING GATED ON SESSION TIME, and the two branches above are
    # deliberately NOT: an errored run is an error whenever it happened, and an absent record
    # is unknown at 03:00 just as much as at noon. What the clock changes is only whether "it
    # has not run recently" means anything.
    if age is not None and age > SLO_SECONDS.get(cls, DEFAULT_SLO_SECONDS):
        gate = _slo_gate(cls, dt_et)
        if gate is None:
            return ("flatline",
                    "the scan has not run for %d minutes; the scheduler is not firing"
                    % (age // 60))
        return ("ok", "last run %d minutes ago, not judged: %s" % (age // 60, gate))

    # It ran and it finished. Whether it emitted anything is the other signal.
    note = run.get("skip_reason") or None
    if note is None and not run.get("rows_touched"):
        note = "ran and emitted nothing"
    return ("ok", note)


async def signals_freshness_summary() -> dict:
    """The /health signals_freshness block. Mirrors health_summary()'s contract."""
    now = datetime.now(timezone.utc)
    ages: dict[str, float] = {}
    try:
        from database.postgres_client import get_postgres_client

        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT source, MAX(created_at) AS last_at FROM signals "
                "WHERE created_at >= (NOW() AT TIME ZONE 'UTC') - INTERVAL '7 days' "
                "GROUP BY source"
            )
        for r in rows:
            last_at = r["last_at"]
            if last_at is None:
                continue
            if last_at.tzinfo is None:
                last_at = last_at.replace(tzinfo=timezone.utc)
            ages[class_key(r["source"])] = (now - last_at).total_seconds()
    except Exception as e:
        # A read failure is NOT health -- it is unknown, and unknown escalates.
        logger.error("[signals_freshness] table read failed: %s", e)
        return {
            "worst_status": "flatline",
            "oldest_persist_age_s": None,
            "any_flatline": True,
            "error": str(e)[:300],
            "classes": {},
        }

    # ── pluggable age source (T3) ──────────────────────────────────────────
    # Consumer jobs do not appear in the signals query above; their age comes from
    # job_runs. Read per class so a failure on one never blanks the others.
    session_dates: dict[str, object] = {}
    run_rows: dict[str, dict] = {}
    for cls, src in AGE_SOURCES.items():
        if src != AGE_SOURCE_JOB_RUNS:
            continue
        # The declared source is the ONLY source: a class that also writes signals rows
        # must not keep the row age when the job_runs read fails -- that would judge a
        # once-a-session producer on row age over a weekend.
        ages.pop(cls, None)
        try:
            from jobs.job_runs import last_completed, last_run

            job = AGE_SOURCE_JOB_NAME.get(cls, cls)
            if cls in JOB_ALIVE_CLASSES:
                # `last_completed` is deliberately BLIND to failure -- it returns only `ok` or
                # `skipped`, because the T3 sentinel measures a pass that ran. For a class
                # judged on being ALIVE that is exactly backwards: an errored run would come
                # back as None and render `no_data` instead of the flatline it is. It also
                # selects neither `rows_touched` nor `skip_reason`, so the quiet reason and the
                # emitted count were both invisible -- the block read "ran and emitted nothing"
                # while the row said "quiet: all assets in no-signal zones (MAX_LONG)".
                row = await last_run(job)
            else:
                row = await last_completed(job)
            if row and row.get("finished_at") is not None:
                fin = row["finished_at"]
                if fin.tzinfo is None:
                    fin = fin.replace(tzinfo=timezone.utc)
                ages[cls] = (now - fin).total_seconds()
                session_dates[cls] = row.get("session_date")
                # R-IV.617(b): the run's OWN verdict, for a class judged on being alive.
                run_rows[cls] = {"status": row.get("status"),
                                 "skip_reason": row.get("skip_reason"),
                                 "rows_touched": row.get("rows_touched"),
                                 "error": row.get("error")}
        except Exception as e:
            # Unknown, NOT stale. Leaving the age absent renders "no_data";
            # inventing a large age would render "flatline" and fabricate an
            # outage out of a read failure.
            logger.error("[signals_freshness] job_runs age read failed for %s: %s", cls, e)

    counters = counters_snapshot()
    hook_exits = hook_exits_snapshot()
    classes: dict[str, dict] = {}
    worst = "ok"
    # R-IV.1059(b): tracked separately so an unsupervised class is reported without being
    # mistaken for a fault. See the aggregate note below.
    worst_unregistered = "ok"
    unregistered: list[str] = []
    oldest: float | None = None

    # Registry ∪ anything actually observed -- a class that appears but was never
    # registered must surface, not hide.
    for cls in sorted(REGISTERED_CLASSES | set(ages) | set(counters)):
        c = counters.get(cls, {"persisted": 0, "rejected": 0, "deduped": 0})
        age = ages.get(cls)
        if cls in JOB_ALIVE_CLASSES:
            status, alive_note = _job_alive_status(cls, age, run_rows.get(cls))
        else:
            alive_note = None
            status = _class_status(cls, age, c["rejected"],
                                   last_session_date=session_dates.get(cls), now=now)
        # R-IV.1059(b): ONLY A REGISTERED CLASS MOVES THE AGGREGATE.
        #
        # The union above is right -- an unregistered class must surface rather than hide --
        # but letting it set `worst` meant `any_flatline`, and therefore /health's `degraded`,
        # was driven by classes nobody had declared supervision for. Measured 2026-10-15: the
        # only two flatlines in the whole surface were the only two unregistered classes, and
        # both were working exactly as designed. "degraded" has to mean a real fault, and a
        # fault can only be judged against a declared expectation.
        #
        # Unregistered classes keep their own status, are listed by name below, and carry their
        # own worst, so this is a change of WHICH QUESTION the aggregate answers -- not a
        # suppression. Nothing becomes invisible; it stops being an alarm it was never armed
        # to be.
        if cls in REGISTERED_CLASSES:
            if _RANK[status] > _RANK[worst]:
                worst = status
        else:
            if _RANK[status] > _RANK[worst_unregistered]:
                worst_unregistered = status
            unregistered.append(cls)
        if age is not None and (cls not in RTH_ONLY_CLASSES or is_market_hours()):
            oldest = age if oldest is None else max(oldest, age)
        classes[cls] = {
            "status": status,
            "last_persist_age_s": round(age) if age is not None else None,
            "persisted": c["persisted"],
            "rejected": c["rejected"],
            "deduped": c["deduped"],
            "reconciliation_gap": c["rejected"],  # rejections only; dedupe is not a gap
            "registered": cls in REGISTERED_CLASSES,
            "last_error": _LAST_ERROR.get(cls),
        }
        if cls in hook_exits:
            # R-IV.1620(b)2: reported and inert -- nothing here moves `status`.
            classes[cls]["hook_exits"] = hook_exits[cls]
        if cls in MARKET_TIME_AGE_CLASSES:
            # R-IV.1577(d)2: the age the status was judged on, beside the wall-clock one.
            mkt = market_age_seconds(cls, age, now)
            classes[cls]["market_open_age_s"] = round(mkt) if mkt is not None else None
        if cls in JOB_ALIVE_CLASSES:
            # R-IV.617(b): the second signal, reported and inert. `signals_emitted` is what the
            # run produced; `judged_on` says plainly which of the two moved the status, so a
            # reader never has to work out why a zero did not degrade anything.
            run = run_rows.get(cls) or {}
            classes[cls]["judged_on"] = "job alive (its own run record)"
            classes[cls]["signals_emitted"] = run.get("rows_touched")
            classes[cls]["emitted_degrades"] = False
            if alive_note:
                classes[cls]["note"] = alive_note

    return {
        "worst_status": worst,
        "oldest_persist_age_s": round(oldest) if oldest is not None else None,
        "any_flatline": worst == "flatline",
        "classes": classes,
        # R-IV.1059(b): surfaced, named, and INERT. A non-empty list here is work owed --
        # either register the class or retire it -- but it is not a fault in the hub, so it
        # does not degrade. Empty is the expected state; if a new producer appears it shows up
        # here by name rather than silently setting off an alarm nobody armed.
        "unregistered_classes": sorted(unregistered),
        "worst_status_unregistered": worst_unregistered,
        "aggregate_basis": ("worst_status and any_flatline cover REGISTERED classes only "
                            "(R-IV.1059(b)); unregistered classes are listed in "
                            "unregistered_classes with their own worst_status_unregistered "
                            "and cannot degrade the hub"),
    }
