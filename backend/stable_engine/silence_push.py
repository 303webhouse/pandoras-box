"""The silence push (build 5, R-IV.1620(b)5, R-IV.1622(c)2, R-IV.1624(f)).

/health is the record; nobody reads it until something is already wrong. This sends one phone
push through the existing relay (integrations/ntfy_push) when one of three things is true:

  PRE-OPEN (R-IV.1622(c)2)   /health reads degraded at 08:30 ET on a trading day. One push,
                             naming degraded_by and, for every stable_jobs entry that has them,
                             the degraded attempts since its last success and the last degraded
                             reason (R-IV.1624(f)). Once a day.
  SILENT CLASS (rule 2)      at 10:30 ET, a signal class that NORMALLY writes by then has
                             written nothing today. "Normally" is MEASURED, never listed: it
                             wrote by 10:30 ET on at least 9 of its last 10 sessions, read from
                             the signals table each morning. Once per class per day.
  DEGRADED 30 MIN (rule 3)   six consecutive 5-minute reads of /health degraded, all inside
                             the regular session (09:30 to the close, by the calendar). One push
                             naming degraded_by. Once a day.

WHICH CLASSES RULE 2 WATCHES. The registered classes whose age is read from the signals table
(signals_freshness.AGE_SOURCES). The classes judged on their job_runs are left out on purpose:
for them a quiet morning is "nothing qualified", not a fault (R-IV.617(b)), and a run that did
not happen already reaches /health and so rule 3.

ONE AUTHOR. Rules 1 and 3 read /health by calling the route's own function in-process
(main.health_check, handed in by main.py), so "degraded" has the one meaning /health gives it.

RECORDED FIRST. Every firing is a row in stable_silence_alerts, written BEFORE the push. The row's
unique key (session date, rule, subject) is what makes "once" hold across restarts: a row that
already exists means the alert fired, and nothing is sent. The push's result is noted on the row.

WORDS. A class name, the degraded_by items, job names, counts, times and the jobs' own degraded
reasons. Nothing from the book: ntfy_push's money guard refuses a figure to the cent, and if a
quoted reason trips it the push is re-sent without the reasons (noted on the row).

WHAT IT CANNOT SEE.
  * A hub that is down or deadlocked cannot push about itself: this runs inside the hub.
  * A restart clears rule 3's count of consecutive degraded reads, so a degradation that spans a
    restart needs six more reads (30 minutes) after it before it pushes.
  * A restart that cuts off a run: the old process's job_runs row stays `running` and nothing
    marks it failed (12-16 21:41Z, the tape-health run). /health judges the next run, not the lost
    one, so a run cut off and then redone in time never reaches degraded_by and never pushes.
  * A class that is not registered, and the job_runs-judged classes (above), are not watched by
    rule 2. A class that writes late every day (STRIKE_IB_BREAK, after 10:30 ET) never qualifies.

TWO MORE JOBS RIDE THIS LOOP (they need its 5-minute tick, nothing else):
  HOOK SNAPSHOT (R-IV.1628(d)5)  at the first tick in [16:05, 16:30) ET on a trading day, the
                                 hook_exits and persistence counters of every class are written
                                 to hook_exits_daily, once per session, with the instant this
                                 process began counting. A restart after the close then loses
                                 nothing; a restart BEFORE 16:05 still resets what is counted.
  DISK (R-IV.1666(d))            the DATA at each of storage_watch's three lines: one push each,
                                 with the room left in MB and in days. Data, log files and the 550
                                 outside them at 4,850 MB together: a push at once and once a day
                                 while it lasts. Log files alone: nothing. No status. One reading a
                                 day is kept in disk_daily, which is what the pace comes from.

THE SWITCH. ENABLED below is the one switch: False and main.py does not start the loop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import statistics
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

from stable_engine.storage_watch import FULL_MB

logger = logging.getLogger(__name__)

#: THE ONE SWITCH (R-IV.1620(b)5): built ON.
ENABLED = True

TICK_SECONDS = 300                 # one read of /health every 5 minutes
PREOPEN_FROM = time(8, 30)         # the 08:30 ET read: the first tick in [08:30, 08:40)
PREOPEN_UNTIL = time(8, 40)
SILENT_BY = time(10, 30)
SILENT_SESSIONS = 10               # rule 2: by 10:30 ET on at least 9 of the last 10 sessions
SILENT_MIN = 9
DEGRADED_READS = 6                 # rule 3: six consecutive 5-minute reads = 30 minutes
REASON_CHARS = 140                 # a quoted degraded reason, cut to this

HOOK_SNAPSHOT_FROM = time(16, 5)   # R-IV.1628(d)5
HOOK_SNAPSHOT_UNTIL = time(16, 30)
RULE_DISK = "disk_data"            # R-IV.1666(d)1: subject = the line the data reached, in MB
RULE_DISK_FULL = "disk_full"       # R-IV.1666(d)3
PACE_DAYS, PACE_MIN_DAYS = 14, 5   # the pace: the last 14 days, and none from fewer than five
REARM_MB = 50                      # a line speaks again once the data has been this far below it
RULE_PREOPEN = "preopen"
RULE_SILENT = "silent_class"
RULE_DEGRADED = "degraded_30m"
HUB = "HUB"                        # the ticker slot of a push about the hub itself

DDL = """CREATE TABLE IF NOT EXISTS stable_silence_alerts (
    id           BIGSERIAL PRIMARY KEY,
    session_date DATE NOT NULL,           -- the ET date of the session the alert is about
    rule         TEXT NOT NULL,           -- preopen | silent_class | degraded_30m | disk_data | disk_full
    subject      TEXT NOT NULL,           -- the class for silent_class; the line for disk_data; else ''
    fired_at     TIMESTAMPTZ NOT NULL,
    kind         TEXT NOT NULL,
    text         TEXT NOT NULL,           -- exactly what was pushed (the action line)
    detail       JSONB,
    push_sent    BOOLEAN,
    push_reason  TEXT,
    UNIQUE (session_date, rule, subject)
);
CREATE TABLE IF NOT EXISTS disk_daily (
    day         DATE PRIMARY KEY,         -- ET date; the first reading of the day
    read_at     TIMESTAMPTZ NOT NULL,
    data_mb     INTEGER NOT NULL,
    wal_mb      INTEGER NOT NULL,
    max_wal_mb  INTEGER
);
"""


# ------------------------------------------------------------------ clocks
def _et():
    from zoneinfo import ZoneInfo
    return ZoneInfo("America/New_York")


def to_et(now: datetime) -> datetime:
    return now.astimezone(_et())


def clock(t: datetime) -> str:
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'} ET"


def _is_trading_day(d: date) -> bool:
    from stable_engine.market_calendar import is_trading_day_or_none
    return is_trading_day_or_none(d) is True


def _in_session(now: datetime) -> bool:
    from stable_engine.sessions import in_regular_minutes
    return bool(in_regular_minutes(to_et(now)))


# ------------------------------------------------------------------ rule 2's measurement
def watched_classes() -> List[str]:
    """Registered classes whose age is read from the signals table (see the module notes)."""
    from stable_engine.signals_freshness import AGE_SOURCE_SIGNALS, AGE_SOURCES, REGISTERED_CLASSES
    return sorted(c for c in REGISTERED_CLASSES
                  if AGE_SOURCES.get(c, AGE_SOURCE_SIGNALS) == AGE_SOURCE_SIGNALS)


def last_sessions(today: date, n: int = SILENT_SESSIONS) -> List[date]:
    """The n trading days before `today`, newest first."""
    from stable_engine.market_calendar import previous_trading_day
    out, d = [], today
    for _ in range(n):
        d = previous_trading_day(d)
        out.append(d)
    return out


def qualifies(first_times: Dict[date, time], sessions: List[date]) -> bool:
    """Wrote by 10:30 ET on at least SILENT_MIN of the SILENT_SESSIONS sessions. A session with no
    row counts as not by 10:30. Fewer sessions than asked for never qualifies."""
    if len(sessions) < SILENT_SESSIONS:
        return False
    hits = sum(1 for d in sessions if first_times.get(d) is not None and first_times[d] <= SILENT_BY)
    return hits >= SILENT_MIN


def usual_time(first_times: Dict[date, time], sessions: List[date]) -> Optional[time]:
    """The median first-write time over the sessions that wrote by 10:30."""
    secs = sorted(t.hour * 3600 + t.minute * 60 + t.second
                  for d in sessions for t in [first_times.get(d)] if t is not None and t <= SILENT_BY)
    if not secs:
        return None
    m = int(statistics.median(secs))
    return time(m // 3600, (m % 3600) // 60)


def _utc_naive(d: date, t: time = time(0, 0)) -> datetime:
    """An ET wall time as the naive-UTC value signals.created_at stores."""
    return datetime.combine(d, t, tzinfo=_et()).astimezone(timezone.utc).replace(tzinfo=None)


def first_writes(classes: Iterable[str], start: date, end_utc: datetime) -> Dict[str, Dict[date, time]]:
    """{class: {ET date: first ET write time}} from signals, ET dates from `start` up to now.
    signals.created_at is timestamp WITHOUT time zone holding UTC, so it is read AT TIME ZONE
    'UTC' first, then turned to Eastern -- inside the database, never by the reader's clock."""
    from stable_engine import db

    wanted = list(classes)
    out: Dict[str, Dict[date, time]] = {c: {} for c in wanted}
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT COALESCE(NULLIF(TRIM(source), ''), 'tradingview') AS cls,
                          ((created_at AT TIME ZONE 'UTC') AT TIME ZONE 'America/New_York')::date AS d,
                          MIN(((created_at AT TIME ZONE 'UTC') AT TIME ZONE 'America/New_York')::time) AS t
                   FROM signals
                   WHERE created_at >= %s AND created_at < %s
                     AND COALESCE(NULLIF(TRIM(source), ''), 'tradingview') = ANY(%s)
                   GROUP BY 1, 2""",
                (_utc_naive(start), end_utc.astimezone(timezone.utc).replace(tzinfo=None), wanted))
            for cls, d, t in cur.fetchall():
                out.setdefault(cls, {})[d] = t
    return out


# ------------------------------------------------------------------ deciding (pure)
def _degraded(health: Optional[dict]) -> bool:
    return bool(health) and health.get("status") == "degraded"


def _degraded_by(health: dict) -> List[str]:
    return [str(x) for x in (health.get("degraded_by") or [])]


def degraded_jobs(health: dict) -> List[Dict[str, Any]]:
    """stable_jobs entries with degraded attempts since their last success (R-IV.1624(f))."""
    jobs = ((health.get("stable_jobs") or {}).get("jobs") or {})
    out = []
    for name in sorted(jobs):
        j = jobs[name] or {}
        n = j.get("degraded_attempts_since_success")
        if isinstance(n, int) and n > 0:
            out.append({"job": name, "attempts": n,
                        "reason": (j.get("last_degraded_reason") or "")[:REASON_CHARS] or None})
    return out


ORPHANS_NAMED = 5


def orphan_line(health: dict) -> Optional[str]:
    """R-IV.1628(d)4: the runs /health lists as left `running` past their hard stop, named in the
    08:30 push (job and ET start, newest first, at most ORPHANS_NAMED and a count of the rest)."""
    block = ((health.get("stable_jobs") or {}).get("orphan_runs") or {})
    runs = block.get("runs") or []
    total = block.get("count") or len(runs)
    if not runs:
        return None
    named = []
    for r in runs[:ORPHANS_NAMED]:
        try:
            st = to_et(datetime.fromisoformat(r["started_at"]))
            named.append("%s (started %s %s)" % (r["job"], st.strftime("%m-%d"), clock(st)))
        except Exception:  # noqa: BLE001
            named.append(str(r.get("job")))
    more = total - len(named)
    return "left running past their hard stop: " + ", ".join(named) + (
        " and %d more" % more if more > 0 else "")


def decide_preopen(health: Optional[dict], now: datetime, trading_day: bool) -> Optional[Dict[str, Any]]:
    """The 08:30 ET read. Pure."""
    t = to_et(now)
    if not trading_day or not (PREOPEN_FROM <= t.time() < PREOPEN_UNTIL) or not _degraded(health):
        return None
    by = _degraded_by(health)
    jobs = degraded_jobs(health)
    parts = ["degraded_by: " + (", ".join(by) or "(none named)")]
    for j in jobs:
        s = f"{j['job']}: {j['attempts']} degraded attempts since its last success"
        if j["reason"]:
            s += f", last reason: {j['reason']}"
        parts.append(s)
    short = [parts[0]] + [f"{j['job']}: {j['attempts']} degraded attempts since its last success"
                          for j in jobs]
    orphans = orphan_line(health)
    if orphans:
        parts.append(orphans)
        short.append(orphans)
    return {"rule": RULE_PREOPEN, "subject": "", "session_date": t.date(), "fired_at": now,
            "kind": f"health degraded at {clock(t)}, before the open",
            "text": " · ".join(parts), "short": " · ".join(short),
            "detail": {"degraded_by": by, "jobs": jobs, "orphans": orphans}}


class DegradedStreak:
    """Rule 3's count of consecutive degraded reads inside the session. In memory: a restart
    clears it (stated in the module notes)."""

    def __init__(self) -> None:
        self.n = 0
        self.since: Optional[datetime] = None

    def observe(self, degraded: bool, in_session: bool, now: datetime) -> int:
        if degraded and in_session:
            if self.n == 0:
                self.since = now
            self.n += 1
        else:
            self.n, self.since = 0, None
        return self.n


def decide_degraded(streak: DegradedStreak, health: Optional[dict], now: datetime,
                    in_session: bool, trading_day: bool) -> Optional[Dict[str, Any]]:
    n = streak.observe(_degraded(health) and trading_day, in_session, now)
    if n < DEGRADED_READS:
        return None
    t = to_et(now)
    by = _degraded_by(health or {})
    since = to_et(streak.since) if streak.since else t
    return {"rule": RULE_DEGRADED, "subject": "", "session_date": t.date(), "fired_at": now,
            "kind": "health degraded for 30 minutes in the session",
            "text": f"degraded_by: {', '.join(by) or '(none named)'} · degraded at every read since {clock(since)}",
            "detail": {"degraded_by": by, "reads": n, "since": since.isoformat()}}


def decide_silent(cls: str, first_times: Dict[date, time], sessions: List[date], wrote_today: bool,
                  now: datetime, trading_day: bool) -> Optional[Dict[str, Any]]:
    t = to_et(now)
    if not trading_day or t.time() < SILENT_BY or not _in_session(now) or wrote_today:
        return None
    if not qualifies(first_times, sessions):
        return None
    usual = usual_time(first_times, sessions)
    hits = sum(1 for d in sessions if first_times.get(d) is not None and first_times[d] <= SILENT_BY)
    usual_s = clock(datetime.combine(t.date(), usual)) if usual else "10:30 AM ET"
    return {"rule": RULE_SILENT, "subject": cls, "session_date": t.date(), "fired_at": now,
            "kind": f"nothing written by {clock(t)}",
            "text": (f"{cls} has written nothing today by {clock(t)}; it usually writes by {usual_s} "
                     f"(by 10:30 AM ET on {hits} of its last {len(sessions)} sessions)"),
            "detail": {"hits": hits, "sessions": [d.isoformat() for d in sessions],
                       "usual": usual.isoformat() if usual else None}}


def disk_pace(history: Iterable[tuple], today: date) -> Optional[tuple]:
    """(MB of data a day, over how many days) for the last PACE_DAYS, from [(day, data_mb)]. None from
    fewer than PACE_MIN_DAYS, or when the data did not grow."""
    rows = sorted((d, mb) for d, mb in history if today - timedelta(days=PACE_DAYS) <= d <= today)
    days = (rows[-1][0] - rows[0][0]).days if rows else 0
    if days < PACE_MIN_DAYS or rows[-1][1] <= rows[0][1]:
        return None
    return (rows[-1][1] - rows[0][1]) / days, days


def line_spoke(line: int, fired: Dict[str, date], history: Iterable[tuple]) -> bool:
    """Has this line, or a higher one, had its push, with the data not clearly below it since? A purge
    that takes the data well under a line must not leave the line silent for the next time."""
    on = max((d for x, d in fired.items() if int(x) >= line), default=None)
    return on is not None and not any(d > on and mb <= line - REARM_MB for d, mb in history)


def decide_disk(storage: Optional[dict], now: datetime, history: Iterable[tuple],
                fired: Optional[Dict[str, date]]) -> List[Dict[str, Any]]:
    """R-IV.1666(d). Pure. `history` is [(day, data_mb)], `fired` {line: the day of its last push}, None
    when that record could not be read: then no line is judged, because it might be said twice.

    One push for the highest line the data has reached, if that line has not spoken; the lines below it
    say nothing more. One a day while the volume is nearly full. Log files alone are never a reason."""
    if not storage or storage.get("database_mb") is None:
        return []
    t, data, wal = to_et(now), int(storage["database_mb"]), int(storage["wal_mb"])
    detail = {k: storage.get(k) for k in ("database_mb", "wal_mb", "used_mb", "max_wal_mb", "room_mb", "volume_mb")}
    base = {"session_date": t.date(), "fired_at": now, "detail": detail, "title": "Pandora: database disk"}
    out: List[Dict[str, Any]] = []
    reached = [x for x in storage["data_lines_mb"] if data >= x]
    if reached and fired is not None and not line_spoke(reached[-1], fired, history):
        room, pace = int(storage["room_mb"]), disk_pace(history, t.date())
        left = "There is no room left."
        if room > 0:
            left = "Room left: %s MB%s." % (f"{room:,}", ", about %d days at the pace of the last %d days"
                                            % (room // pace[0], pace[1]) if pace else "")
        out.append(dict(base, rule=RULE_DISK, subject=str(reached[-1]), kind="database disk, the %s MB line" % f"{reached[-1]:,}",
                        text="The data has reached %s MB. Its log files need up to %s more, so space has to be freed. %s"
                             % (f"{data:,}", f"{int(storage['max_wal_mb']):,}", left)))
    if int(storage["used_mb"]) >= FULL_MB:
        out.append(dict(base, rule=RULE_DISK_FULL, subject="", kind="the database disk is nearly full", priority="high",
                        text="%s of %s MB are used: data %s, log files %s, and about %d outside both. When it is full the hub "
                             "stops writing. It has to be looked at now."
                             % (f"{int(storage['used_mb']):,}", f"{int(storage['volume_mb']):,}", f"{data:,}", f"{wal:,}", storage["outside_mb"])))
    return out


def keep_disk_day(storage: dict, now: datetime) -> None:
    """The day's first reading, once."""
    from stable_engine import db
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(DDL)
            cur.execute("""INSERT INTO disk_daily (day, read_at, data_mb, wal_mb, max_wal_mb) VALUES (%s, %s, %s, %s, %s)
                           ON CONFLICT (day) DO NOTHING""",
                        (to_et(now).date(), now, storage["database_mb"], storage["wal_mb"], storage.get("max_wal_mb")))


def disk_record() -> tuple:
    """([(day, data_mb)], {line: the day of its last push}). Only a push that went out counts: these are said
    once, so one that failed is tried again the next day."""
    from stable_engine import db
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT day, data_mb FROM disk_daily ORDER BY day")
            history = [(r[0], int(r[1])) for r in cur.fetchall()]
            cur.execute("SELECT subject, MAX(session_date) FROM stable_silence_alerts WHERE rule = %s AND push_sent GROUP BY subject",
                        (RULE_DISK,))
            return history, {r[0]: r[1] for r in cur.fetchall()}


def hook_snapshot_due(now: datetime, trading_day: bool) -> bool:
    """R-IV.1628(d)5: the 16:05 ET window on a trading day. Pure."""
    return trading_day and HOOK_SNAPSHOT_FROM <= to_et(now).time() < HOOK_SNAPSHOT_UNTIL


HOOK_DDL = """CREATE TABLE IF NOT EXISTS hook_exits_daily (
    session_date    DATE PRIMARY KEY,         -- ET date of the session
    taken_at        TIMESTAMPTZ NOT NULL,
    counting_since  TIMESTAMPTZ NOT NULL,     -- this process's start: the counts' window
    hook_exits      JSONB NOT NULL,           -- per class: received, model_rejected, ...
    persistence     JSONB NOT NULL            -- per class: persisted, rejected, deduped
)"""


def write_hook_snapshot(now: datetime) -> bool:
    """One row per session; False when the session already has one. Read-only on the counters."""
    from stable_engine import db
    from stable_engine import signals_freshness as sf
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(HOOK_DDL)
            cur.execute(
                """INSERT INTO hook_exits_daily
                       (session_date, taken_at, counting_since, hook_exits, persistence)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (session_date) DO NOTHING RETURNING session_date""",
                (to_et(now).date(), now, sf.COUNTING_SINCE,
                 json.dumps(sf.hook_exits_snapshot()), json.dumps(sf.counters_snapshot())))
            return cur.fetchone() is not None


# ------------------------------------------------------------------ storage
def ensure_table() -> None:
    from stable_engine import db
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(DDL)


def record(alert: Dict[str, Any]) -> bool:
    """Insert the alert. False when that (session, rule, subject) already fired."""
    from stable_engine import db
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(DDL)
            cur.execute(
                """INSERT INTO stable_silence_alerts
                       (session_date, rule, subject, fired_at, kind, text, detail)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (session_date, rule, subject) DO NOTHING
                   RETURNING id""",
                (alert["session_date"], alert["rule"], alert["subject"], alert["fired_at"],
                 alert["kind"], alert["text"], json.dumps(alert.get("detail"), default=str)))
            return cur.fetchone() is not None


def mark_push(alert: Dict[str, Any], result: Dict[str, Any]) -> None:
    from stable_engine import db
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""UPDATE stable_silence_alerts SET push_sent = %s, push_reason = %s
                           WHERE session_date = %s AND rule = %s AND subject = %s""",
                        (bool(result.get("sent")), (result.get("reason") or None),
                         alert["session_date"], alert["rule"], alert["subject"]))


async def _push(alert: Dict[str, Any]) -> Dict[str, Any]:
    from integrations import ntfy_push

    ticker = alert["subject"] or HUB
    if alert["rule"] == RULE_DISK:
        ticker = HUB                                    # its subject is a line, not a class
    title = alert.get("title") or "Pandora: %s" % ("silent class" if alert["rule"] == RULE_SILENT else "hub health")
    try:
        return await ntfy_push.send(ticker, alert["kind"], alert["text"], title=title, priority=alert.get("priority") or "default")
    except ntfy_push.MoneyInPayload:
        # A quoted reason tripped the guard. Refusing is the guard's job; losing the alert is not
        # this rule's. Re-send without the reasons, and say so on the row.
        if not alert.get("short"):
            return {"sent": False, "reason": "MoneyInPayload"}
        res = await ntfy_push.send(ticker, alert["kind"], alert["short"], title=title)
        res = dict(res)
        res["reason"] = "sent without the quoted reasons (money guard)" if res.get("sent") else \
            "MoneyInPayload; short form not sent: %s" % res.get("reason")
        return res


async def fire(alert: Dict[str, Any], *,
               write: Callable[[Dict[str, Any]], bool] = record,
               push: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]] = _push,
               note: Callable[[Dict[str, Any], Dict[str, Any]], None] = mark_push) -> bool:
    """Row first, then the push. False when the row already existed (nothing sent)."""
    if not await asyncio.to_thread(write, alert):
        return False
    try:
        result = await push(alert)
    except Exception as exc:  # noqa: BLE001 -- the row stands; the failure is noted on it
        result = {"sent": False, "reason": type(exc).__name__}
    await asyncio.to_thread(note, alert, result)
    alert["push"] = result
    logger.info("[silence_push] %s %s fired; push sent=%s", alert["rule"], alert["subject"] or HUB,
                result.get("sent"))
    return True


# ------------------------------------------------------------------ the loop
async def read_health(health_fn: Callable[[], Awaitable[Any]]) -> Optional[dict]:
    """/health's body, from the route's own function. None when it cannot be read."""
    try:
        resp = await asyncio.wait_for(health_fn(), timeout=60)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[silence_push] /health unreadable: %s", type(exc).__name__)
        return None
    if isinstance(resp, dict):
        return resp
    body = getattr(resp, "body", None)
    try:
        return json.loads(body) if body is not None else None
    except Exception:  # noqa: BLE001
        return None


class Watcher:
    """One tick's worth of rules. State: rule 3's streak and the morning's rule-2 measurement."""

    def __init__(self, health_fn: Callable[[], Awaitable[Any]]) -> None:
        self.health_fn = health_fn
        self.streak = DegradedStreak()
        self._measured_for: Optional[date] = None
        self._history: Dict[str, Dict[date, time]] = {}
        self._sessions: List[date] = []
        self._hook_done: Optional[date] = None      # R-IV.1628(d)5
        self._disk_day: Optional[date] = None       # R-IV.1666(d): the day whose reading is kept
        self._full_said: Optional[date] = None      # the day a full disk was pushed without its row

    def _measure(self, today: date, now: datetime) -> None:
        if self._measured_for == today:
            return
        sessions = last_sessions(today)
        self._history = first_writes(watched_classes(), sessions[-1], _utc_naive(today))
        self._sessions = sessions
        self._measured_for = today

    def _wrote_today(self, now: datetime) -> Dict[str, bool]:
        today = to_et(now).date()
        fw = first_writes(watched_classes(), today, now)
        return {c: bool(fw.get(c, {}).get(today)) for c in watched_classes()}

    async def _disk(self, storage: dict, now: datetime) -> List[Dict[str, Any]]:
        """R-IV.1666(d). A disk that takes no more rows must not also silence the push about it, so the
        day's reading and the record may each fail on their own."""
        if storage.get("database_mb") is None:
            return []
        if self._disk_day != to_et(now).date():
            try:
                await asyncio.to_thread(keep_disk_day, storage, now)
                self._disk_day = to_et(now).date()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[silence_push] the day's disk reading not kept: %s", type(exc).__name__)
        if not storage["over_line"] and storage["used_mb"] < FULL_MB:
            return []
        try:
            history, said = await asyncio.to_thread(disk_record)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[silence_push] the disk lines' record is unreadable: %s", type(exc).__name__)
            history, said = [], None
        return decide_disk(storage, now, history, said)

    async def tick(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        now = now or datetime.now(timezone.utc)
        t = to_et(now)
        trading = _is_trading_day(t.date())
        in_session = trading and _in_session(now)
        need_health = trading and (PREOPEN_FROM <= t.time() < PREOPEN_UNTIL or in_session)
        health = await read_health(self.health_fn) if need_health else None
        alerts: List[Dict[str, Any]] = []

        a = decide_preopen(health, now, trading)
        if a:
            alerts.append(a)
        a = decide_degraded(self.streak, health, now, in_session, trading)
        if a:
            alerts.append(a)
        if in_session and t.time() >= SILENT_BY:
            try:
                await asyncio.to_thread(self._measure, t.date(), now)
                wrote = await asyncio.to_thread(self._wrote_today, now)
                for cls in watched_classes():
                    a = decide_silent(cls, self._history.get(cls, {}), self._sessions,
                                      wrote.get(cls, True), now, trading)
                    if a:
                        alerts.append(a)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[silence_push] rule 2 unreadable: %s", type(exc).__name__)

        try:                                         # R-IV.1666(d): any day, every tick
            from stable_engine.storage_watch import storage_summary
            alerts.extend(await self._disk(await storage_summary(now), now))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[silence_push] disk watch unreadable: %s", type(exc).__name__)

        fired = []
        for a in alerts:
            try:
                if await fire(a):
                    fired.append(a)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[silence_push] %s not recorded: %s", a["rule"], type(exc).__name__)
                if a["rule"] == RULE_DISK_FULL and self._full_said != t.date():
                    # A full disk refuses the row. The push about it must not wait for the row.
                    self._full_said = t.date()
                    a["push"] = await _push(a)
                    fired.append(a)

        # R-IV.1628(d)5: the 16:05 ET counter snapshot, once per session.
        if self._hook_done != t.date() and hook_snapshot_due(now, trading):
            try:
                await asyncio.to_thread(write_hook_snapshot, now)
                self._hook_done = t.date()
                logger.info("[silence_push] hook_exits snapshot written for %s", t.date())
            except Exception as exc:  # noqa: BLE001
                logger.warning("[silence_push] hook_exits snapshot not written: %s",
                               type(exc).__name__)
        return fired


async def run_forever(health_fn: Callable[[], Awaitable[Any]]) -> None:
    """Started by main.py with main.health_check. Never raises."""
    if not ENABLED:
        logger.info("[silence_push] disabled in code; not running")
        return
    try:
        await asyncio.to_thread(ensure_table)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[silence_push] table not ensured at start: %s", type(exc).__name__)
    w = Watcher(health_fn)
    while True:
        try:
            await w.tick()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[silence_push] tick failed: %s", type(exc).__name__)
        await asyncio.sleep(TICK_SECONDS)
