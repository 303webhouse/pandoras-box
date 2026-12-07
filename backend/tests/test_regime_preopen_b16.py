"""R-IV.1604(c)1, build 16: the regime settle before the open.

A second pass of the SAME labeller at 08:45 ET on trading days and at 10:00 ET on Saturday, aimed
at the last settled session; the evening pass is unchanged. Each rule has a check:

  1. THE EVENING PASS IS A CLEAN NO-OP WHEN THE MORNING PASS LABELLED ITS TARGET (the ruling's
     "check first, and show"): the morning writes the one label, the evening that night writes
     nothing, records `noop`, and raises no `conflict`;
  2. every pass writes ONE `preopen_pass` audit row, served or withheld, with the hours since the
     target's close (16.75 h for an 08:45 pass after a 16:00 close);
  3. a withheld target labels nothing and says WITHHELD;
  4. the windows: 08:45 to 09:30 ET on a trading day, 10:00 to 12:00 ET Saturday, never Sunday or
     a holiday;
  5. settles_on: the first pass after now that targets the session, from the server's calendar
     (weekend, a Monday holiday, Christmas), and bar_freshness serves it only when a session is
     unsettled;
  6. the loop runs the pass once per day under its own job name (regime_preopen), not regime_v1.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import sys

import pytest

_BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND))

from jobs import regime_job                                          # noqa: E402
from stable_engine import bars_polygon as bp                         # noqa: E402
from stable_engine import market_calendar as cal                     # noqa: E402
from stable_engine import regime_schedule as rs                      # noqa: E402

ET = cal.MARKET_TZ
TRADING = {dt.date(2026, 12, 1), dt.date(2026, 12, 2), dt.date(2026, 12, 3), dt.date(2026, 12, 4),
           dt.date(2026, 12, 7), dt.date(2026, 12, 8)}


def _async(fn):
    async def inner(*a, **k):
        return fn(*a, **k)
    return inner


def at(y, m, d, h, mi):
    return dt.datetime(y, m, d, h, mi, tzinfo=ET)


class FakeConn:
    """The methods the labeller uses. newest_labelled MOVES when a label is written, as the real
    MAX(as_of) does, so a second pass sees what the first one wrote."""

    def __init__(self, *, newest_labelled, bar_dates):
        self.newest_labelled = newest_labelled
        self.bar_dates = sorted(bar_dates)

    async def fetchval(self, sql, *a):
        return self.newest_labelled if "MAX(as_of)" in sql else None

    async def fetch(self, sql, *a):
        if "FROM regime_daily_bars" in sql and "DISTINCT b.date" in sql:
            after, through = a[0], a[1]
            strict = "b.date > $1::date" in sql
            assert strict or "b.date >= $1::date" in sql, "unrecognised predicate"
            return [{"date": d} for d in self.bar_dates
                    if (after is None or (d > after if strict else d >= after)) and d <= through]
        if "COUNT(DISTINCT ticker)" in sql:
            return [{"date": d, "n": 3} for d in self.bar_dates]
        return []

    async def fetchrow(self, sql, *a):
        return None

    async def execute(self, sql, *a):
        return None


@pytest.fixture
def harness(monkeypatch):
    written, audits, captures = [], [], []
    from models.regime_inputs import Bar
    _bars = [Bar(d) for d in sorted(TRADING)]
    monkeypatch.setattr(regime_job, "load_designated_series",
                        _async(lambda conn: {"SPY": list(_bars), "QQQ": list(_bars), "IWM": list(_bars)}))
    monkeypatch.setattr(regime_job, "load_vix_pair", lambda rules: ({}, {"paired_dates": 0}))
    monkeypatch.setattr(regime_job, "cutover_state",
                        _async(lambda conn, v, rules=None: {"ok": True, "inherited": False}))
    monkeypatch.setattr(regime_job, "build_sessions",
                        _async(lambda conn, series, rules=None, settled_through=None, vix=None:
                               ([object()] * len(TRADING), {"v2_inputs": True, "vix": {"paired_dates": 300}})))
    monkeypatch.setattr(regime_job, "replay", lambda sessions, rules: {"shown": [
        {"as_of": d.isoformat(), "shown_regime": "correction", "regime": "correction",
         "label": "CORRECTION", "tags": [], "basis": "x", "change": None, "blocked": None,
         "rules_version": "v2.1"} for d in sorted(TRADING)]})

    async def _write(conn, row, *, seeded, close_source):
        d = dt.date.fromisoformat(row["as_of"])
        if conn.newest_labelled is not None and d <= conn.newest_labelled:
            return None                       # append-only: the real writer's ON CONFLICT DO NOTHING
        written.append(row["as_of"])
        conn.newest_labelled = d
        return {"as_of": row["as_of"]}

    async def _audit(conn, *, action, detail, as_of=None, rows_written=0, rules_version=None):
        audits.append((action, detail))

    import jobs.regime_seed as _seed
    monkeypatch.setattr(_seed, "_write_snapshot", _write)
    monkeypatch.setattr(regime_job, "_audit", _audit)
    monkeypatch.setattr(regime_job, "load_rules", lambda *a, **k: {"version": "v2.1"})
    monkeypatch.setattr(cal, "is_session_settled", lambda d, now=None: d in TRADING)
    monkeypatch.setattr(cal, "settlement_reason", lambda d: "fixture")

    state = {"serve": True}

    async def capture(conn, session, tickers):
        captures.append(session)
        if state["serve"]:
            return {"degraded": False, "written": 3}
        return {"degraded": True, "written": 0, "reason": "SPY: polygon has no bar for %s yet" % session}
    monkeypatch.setattr(bp, "capture_session", capture)
    return written, audits, captures, state


# ── 1. the evening pass is a clean no-op after a morning pass ─────────────────────────────────

@pytest.mark.asyncio
async def test_the_evening_pass_is_a_clean_noop_when_the_morning_pass_labelled_its_target(harness, monkeypatch):
    written, audits, captures, _ = harness
    conn = FakeConn(newest_labelled=dt.date(2026, 12, 4),
                    bar_dates=sorted(TRADING - {dt.date(2026, 12, 8)}))

    # Tue 12-08 08:45 ET: the last settled session is Mon 12-07.
    monkeypatch.setattr(cal, "last_settled_session", lambda now=None: dt.date(2026, 12, 7))
    am = await regime_job.run_preopen(conn, "preopen", now=at(2026, 12, 8, 8, 45))
    assert written == ["2026-12-07"], written
    assert am["served"] is True and am["target"] == "2026-12-07"

    # Tue 12-08 21:30 ET: the evening pass targets the session before Tue -- the same Mon 12-07.
    n_audits = len(audits)
    monkeypatch.setattr(cal, "last_settled_session", lambda now=None: dt.date(2026, 12, 8))
    pm = await regime_job.run_nightly(conn)
    assert captures == [dt.date(2026, 12, 7), dt.date(2026, 12, 7)], captures
    assert written == ["2026-12-07"], "the evening pass wrote a second label: %r" % written
    assert pm["written"] == 0 and pm.get("noop"), pm
    evening = [a for a, _d in audits[n_audits:]]
    assert evening == ["noop"], evening
    assert "conflict" not in [a for a, _d in audits]


# ── 2/3. one audit row per pass, served or withheld ───────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_served_pass_writes_one_preopen_audit_row_with_its_hours(harness, monkeypatch):
    written, audits, _, _ = harness
    conn = FakeConn(newest_labelled=dt.date(2026, 12, 4), bar_dates=sorted(TRADING - {dt.date(2026, 12, 8)}))
    monkeypatch.setattr(cal, "last_settled_session", lambda now=None: dt.date(2026, 12, 7))
    out = await regime_job.run_preopen(conn, "preopen", now=at(2026, 12, 8, 8, 45))
    rows = [d for a, d in audits if a == "preopen_pass"]
    assert len(rows) == 1, audits
    assert "preopen pass at 2026-12-08 08:45 ET for 2026-12-07, 16.75 h after its close: SERVED" in rows[0], rows
    assert "labelled 2026-12-07" in rows[0], rows
    assert out["hours_after_close"] == 16.75


@pytest.mark.asyncio
async def test_a_withheld_pass_labels_nothing_and_says_withheld(harness, monkeypatch):
    written, audits, _, state = harness
    state["serve"] = False
    conn = FakeConn(newest_labelled=dt.date(2026, 12, 4), bar_dates=sorted(TRADING - {dt.date(2026, 12, 7), dt.date(2026, 12, 8)}))
    monkeypatch.setattr(cal, "last_settled_session", lambda now=None: dt.date(2026, 12, 7))
    out = await regime_job.run_preopen(conn, "preopen", now=at(2026, 12, 8, 8, 45))
    assert written == [] and out["served"] is False and out["written"] == 0
    rows = [d for a, d in audits if a == "preopen_pass"]
    assert len(rows) == 1 and "WITHHELD (SPY: polygon has no bar for 2026-12-07 yet)" in rows[0], rows
    assert "pending_source" in [a for a, _d in audits]


@pytest.mark.asyncio
async def test_the_saturday_pass_targets_friday_18_hours_on(harness, monkeypatch):
    written, audits, captures, _ = harness
    conn = FakeConn(newest_labelled=dt.date(2026, 12, 3), bar_dates=sorted(TRADING))
    monkeypatch.setattr(cal, "last_settled_session", lambda now=None: dt.date(2026, 12, 4))
    out = await regime_job.run_preopen(conn, "saturday", now=at(2026, 12, 5, 10, 0))
    assert captures == [dt.date(2026, 12, 4)] and written == ["2026-12-04"], (captures, written)
    assert out["hours_after_close"] == 18.0, out  # Fri 16:00 -> Sat 10:00
    assert [d for a, d in audits if a == "preopen_pass"][0].startswith("saturday pass at 2026-12-05 10:00 ET")


# ── 4. the windows ────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("now,want", [
    (at(2026, 12, 7, 8, 44), None), (at(2026, 12, 7, 8, 45), "preopen"), (at(2026, 12, 7, 9, 29), "preopen"),
    (at(2026, 12, 7, 9, 30), None), (at(2026, 12, 5, 9, 59), None), (at(2026, 12, 5, 10, 0), "saturday"),
    (at(2026, 12, 5, 11, 59), "saturday"), (at(2026, 12, 5, 12, 0), None), (at(2026, 12, 6, 10, 0), None),
    (at(2026, 12, 6, 8, 50), None), (at(2026, 12, 25, 8, 50), None), (at(2027, 1, 18, 8, 50), None),
])
def test_the_pass_windows(now, want):
    assert rs.pass_due(now) == want, (now, rs.pass_due(now))


# ── 5. settles_on ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("session,now,words,at_iso", [
    (dt.date(2026, 12, 4), at(2026, 12, 5, 9, 0), "Sat morning", "2026-12-05T10:00:00-05:00"),
    (dt.date(2026, 12, 4), at(2026, 12, 6, 15, 0), "Mon morning", "2026-12-07T08:45:00-05:00"),
    (dt.date(2026, 12, 4), at(2026, 12, 7, 9, 0), "Mon night", "2026-12-07T21:30:00-05:00"),
    (dt.date(2026, 12, 7), at(2026, 12, 7, 17, 0), "Tue morning", "2026-12-08T08:45:00-05:00"),
    (dt.date(2026, 12, 7), at(2026, 12, 8, 9, 0), "Tue night", "2026-12-08T21:30:00-05:00"),
    (dt.date(2027, 1, 15), at(2027, 1, 16, 12, 30), "Tue morning", "2027-01-19T08:45:00-05:00"),
    (dt.date(2026, 12, 24), at(2026, 12, 24, 17, 0), "Sat morning", "2026-12-26T10:00:00-05:00"),
])
def test_settles_on_is_the_next_pass_that_targets_the_session(session, now, words, at_iso):
    got = rs.next_settle_pass(session, now)
    assert got and got["words"] == words and got["at"] == at_iso, got


class _FreshConn:
    def __init__(self, newest):
        self.newest = newest

    async def fetchrow(self, sql, *a):
        return {"newest": self.newest}

    async def fetchval(self, sql, *a):
        return None

    async def fetch(self, sql, *a):
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("newest,words", [(dt.date(2026, 12, 3), "Mon morning"), (dt.date(2026, 12, 4), None)])
async def test_bar_freshness_serves_settles_on_only_when_a_session_is_unsettled(monkeypatch, newest, words):
    monkeypatch.setattr(cal, "last_settled_session", lambda now=None: dt.date(2026, 12, 4))
    monkeypatch.setattr(regime_job, "_now_market", lambda: at(2026, 12, 6, 15, 0))
    fr = await regime_job.bar_freshness(_FreshConn(newest))
    if words is None:
        assert fr["lag_sessions"] == 0 and fr.get("settles_on") is None, fr
    else:
        assert fr["lag_sessions"] == 1 and fr["settles_on"]["words"] == words, fr


# ── 6. the loop ───────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_loop_runs_the_pass_once_a_day_under_its_own_name(monkeypatch):
    from jobs import stable_jobs
    import jobs.job_runs as jr
    calls, kinds, done = [], [], {"v": False}
    monkeypatch.setattr(stable_jobs, "_preopen_attempted_at", {})
    monkeypatch.setattr(jr, "has_completed", _async(lambda name, d: done["v"]))

    async def rec(name, fn, session_date=None):
        calls.append((name, session_date))
        await fn()
    monkeypatch.setattr(stable_jobs, "_record", rec)
    monkeypatch.setattr(stable_jobs, "_run_preopen_pass", _async(lambda kind, et: kinds.append(kind) or {}))

    await stable_jobs._maybe_run_preopen(at(2026, 12, 8, 8, 40))           # before the window
    await stable_jobs._maybe_run_preopen(at(2026, 12, 8, 8, 45))           # runs
    await stable_jobs._maybe_run_preopen(at(2026, 12, 8, 8, 46))           # rate-limited
    assert calls == [("regime_preopen", dt.date(2026, 12, 8))] and kinds == ["preopen"], (calls, kinds)
    assert rs.JOB_PREOPEN != jr.JOB_REGIME

    done["v"] = True
    monkeypatch.setattr(stable_jobs, "_preopen_attempted_at", {})
    await stable_jobs._maybe_run_preopen(at(2026, 12, 8, 9, 5))            # already completed today
    assert len(calls) == 1

    done["v"] = False
    await stable_jobs._maybe_run_preopen(at(2026, 12, 12, 10, 5))          # Saturday
    await stable_jobs._maybe_run_preopen(at(2026, 12, 13, 10, 5))          # Sunday: nothing
    assert kinds == ["preopen", "saturday"], kinds


def test_the_evening_time_is_the_schedule_table():
    from jobs import stable_jobs
    assert stable_jobs.REGIME_TIME == rs.EVENING_TIME == (21, 30)
