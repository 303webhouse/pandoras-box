"""R-IV.1683(b): PREMIUM asks again for an answer that lacks a symbol; the earnings list says when it is old and its
ingest stands on /health; Position Watch leaves its count of skipped names in job_runs. ALL FIGURES AND NAMES MADE UP; no network."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from api import fear_price as fpr
from jobs import chronos_ingest as ci
from jobs import earnings_evening_push as ep
from jobs import job_runs as jr
from jobs import position_watch_job as pwj
from models import feed_calendar_age as fca
from stable_engine import job_status as js
from stable_engine import phone_home as ph

ET, MT, UTC = ZoneInfo("America/New_York"), ZoneInfo("America/Denver"), timezone.utc
WHOLE = {s: [100.0, 101.0, 102.0] for s in fpr._symbols()}


def without(*syms):
    return {s: v for s, v in WHOLE.items() if s not in syms}


@pytest.fixture(autouse=True)
def _clean():
    fpr.reset_hold_for_tests()
    ph.reset_for_tests()
    yield
    fpr.reset_hold_for_tests()
    ph.reset_for_tests()


# ── 1. an answer that lacks a symbol ────────────────────────────────────────────────────────

def downloads(monkeypatch, answer, start, end, step=60):
    """The minutes after `start` at which a page that looks every `step` seconds makes the card download."""
    seen, now = [], [start]
    monkeypatch.setattr(fpr, "_series", lambda: seen.append(round((now[0] - start).total_seconds() / 60)) or answer(len(seen)))

    async def go():
        while now[0] < end:
            await fpr.held_series(now[0])
            now[0] += timedelta(seconds=step)
    asyncio.run(go())
    return seen


def test_it_is_asked_for_again_three_times_and_then_every_half_hour_until_the_open(monkeypatch):
    start, opened = datetime(2026, 12, 28, 22, 30, tzinfo=UTC), datetime(2026, 12, 29, 14, 30, tzinfo=UTC)
    got = downloads(monkeypatch, lambda n: without("^VIX9D"), start, opened)
    assert got[:6] == [0, 5, 10, 15, 45, 75] and {b - a for a, b in zip(got[3:], got[4:])} == {30}
    assert len(got) == 35                                                          # and not 192, one every five minutes


def test_a_whole_answer_ends_it_and_is_held_to_the_open(monkeypatch):
    start, opened = datetime(2026, 12, 28, 22, 30, tzinfo=UTC), datetime(2026, 12, 29, 14, 30, tzinfo=UTC)
    assert downloads(monkeypatch, lambda n: without("^VXN") if n < 3 else WHOLE, start, opened + timedelta(minutes=2)) == [0, 5, 10, 960]
    assert fpr._held["lacked"] == 0 and fpr._held["lacks"] == []


def test_in_the_session_it_never_waits_longer_than_a_whole_one(monkeypatch):
    start = datetime(2026, 12, 29, 15, 0, tzinfo=UTC)
    assert downloads(monkeypatch, lambda n: without("SPY"), start, start + timedelta(minutes=61)) == [0, 5, 10, 15, 30, 45, 60]
    fpr.reset_hold_for_tests()
    assert downloads(monkeypatch, lambda n: WHOLE, start, start + timedelta(minutes=61)) == [0, 15, 30, 45, 60]


def test_what_counts_as_lacking():
    assert fpr.lacking(WHOLE) == [] and fpr.lacking(without("^RVX")) == []         # ^RVX has been gone for weeks; IWM's row does without it
    assert fpr.lacking(without("^VIX", "IWM")) == ["^VIX", "IWM"]
    assert fpr.lacking(dict(WHOLE, **{"^VIX3M": [None, None, None]})) == ["^VIX3M"]        # as newer yfinance hands over a refused symbol
    assert fpr.lacking(dict(WHOLE, **{"^VIX3M": [18.7, None, None]})) == []        # its row of today is not there yet
    assert fpr.lacking({}) == [s for s in fpr._symbols() if s != "^RVX"]


def test_what_came_is_shown_meanwhile_and_the_answer_says_what_is_missing(monkeypatch):
    async def none(_):
        return {}
    monkeypatch.setattr(fpr, "_straddle", none)
    monkeypatch.setattr(fpr, "_series", lambda: without("^VXN"))
    got = asyncio.run(fpr.get_fear_price())
    assert got["gaps"][0]["implied"] == 102.0 and got["gaps"][1]["implied"] is None and got["curve"]["values"] == [102.0] * 4
    assert got["lacking"] == ["^VXN"] and 290 <= got["asks_again_s"] <= 300
    fpr.reset_hold_for_tests()
    monkeypatch.setattr(fpr, "_series", lambda: WHOLE)
    got = asyncio.run(fpr.get_fear_price())
    assert got["lacking"] is None and got["asks_again_s"] is None


def test_the_phone_looks_again_when_the_card_does():
    ph._cache["index_strip"] = (0.0, {"market_session": "after_hours"}, None)
    ph._cache["premium"] = (0.0, {"headline": "x"}, None)
    assert ph.ttl_for("premium") == ph.PREMIUM_TTL_OTHER_S
    for again, want in ((300, 300), (4, 60), (1800, 1800), (99999, ph.PREMIUM_TTL_OTHER_S)):
        ph._cache["premium"] = (0.0, {"headline": "x", "asks_again_s": again}, None)
        assert ph.ttl_for("premium") == want
    ph._cache["premium"] = (0.0, None, "premium: down")
    assert ph.ttl_for("premium") == ph.PREMIUM_TTL_OTHER_S


# ── 3. the earnings list says when it is old ────────────────────────────────────────────────

def et(m, d, h, mi=0):
    return datetime(2026, m, d, h, mi, tzinfo=ET)


@pytest.mark.parametrize("now,newest,before", [
    (et(12, 28, 17), et(12, 27, 20, 15), et(12, 24, 20, 15)),              # Monday's push: Sunday and Thursday, none on Friday or Saturday
    (et(12, 28, 20, 30), et(12, 27, 20, 15), et(12, 24, 20, 15)),          # tonight's own run is not over yet
    (et(12, 28, 21, 1), et(12, 28, 20, 15), et(12, 27, 20, 15)),
    (et(12, 27, 17), et(12, 24, 20, 15), et(12, 23, 20, 15))])             # a Sunday
def test_its_own_planned_evenings(now, newest, before):
    assert fca.planned_runs("earnings_ingest", now) == [newest, before] and fca.planned_runs("nightly", now) == []


def test_two_missed_evenings_are_overdue_one_is_not():
    now = et(12, 28, 17)
    assert fca.is_overdue("earnings_ingest", et(12, 27, 20, 17).astimezone(UTC), now_et=now)[0] is False
    assert fca.is_overdue("earnings_ingest", et(12, 24, 20, 17).astimezone(UTC), now_et=now)[0] is False      # Sunday's was missed
    late, why = fca.is_overdue("earnings_ingest", et(12, 24, 9).astimezone(UTC), now_et=now)
    assert late is True and "Thu 12-24 09:00" in why
    assert fca.is_overdue("earnings_ingest", None, now_et=now)[0] is None
    assert fca.is_overdue("iv_snapshot", None, now_et=now)[0] is None                                          # everyone else as before


def test_health_lists_it_and_says_when_it_stopped(monkeypatch):
    last = {"at": et(12, 27, 20, 17)}

    async def rows():
        return [{"job_name": "earnings_ingest", "last_success_at": last["at"], "consecutive_failures": 0, "last_error": None}]

    async def nothing(*a, **k):
        return {}
    monkeypatch.setattr(js, "get_all", rows)
    monkeypatch.setattr(js, "degraded_attempts", nothing)
    monkeypatch.setattr(js, "unrecorded_failures", nothing)
    monkeypatch.setattr(js, "orphan_runs", nothing)
    out = asyncio.run(js.health_summary(now=et(12, 28, 17).astimezone(UTC)))
    assert out["jobs"]["earnings_ingest"]["status"] == "ok" and out["worst_status"] == "ok"
    last["at"] = et(12, 23, 20, 17)
    out = asyncio.run(js.health_summary(now=et(12, 28, 17).astimezone(UTC)))
    assert out["jobs"]["earnings_ingest"]["status"] == "flatline" and out["any_flatline"] is True


@pytest.mark.parametrize("earnings,complete,written,want", [
    ([{"symbol": "AAAA"}], True, 1, "success"), ([{"symbol": "AAAA"}], False, 1, "success"),
    ([], True, 0, "0 rows came"), ([], False, 0, "0 rows came"), ([{"symbol": "AAAA"}], True, 0, "no row was written"), (None, None, 0, "fetch: RuntimeError")])
def test_a_run_counts_as_done_when_it_brought_rows(monkeypatch, earnings, complete, written, want):
    said = []

    async def fetch(dates, get_page):
        if earnings is None:
            raise RuntimeError("down")
        return earnings, [{"complete": complete}]

    async def upsert(rows, today):
        return written

    async def ok(job):
        said.append((job, "success"))

    async def bad(job, why):
        said.append((job, why))
        return False

    async def start(job, d):
        return 1

    async def finish(*a, **k):
        return None
    monkeypatch.setattr(ci, "_fetch_uw_earnings", fetch)
    monkeypatch.setattr(ci, "_upsert", upsert)
    monkeypatch.setattr(ci, "summarize", lambda report: "made up")
    monkeypatch.setattr(js, "mark_success", ok)
    monkeypatch.setattr(js, "mark_failure", bad)
    monkeypatch.setattr(jr, "start_run", start)
    monkeypatch.setattr(jr, "finish_run", finish)
    asyncio.run(ci.run_chronos_earnings_ingest(et(12, 28, 20, 15).astimezone(UTC)))
    assert said == [("earnings_ingest", want)]


def evening(monkeypatch, rows, filled, now=datetime(2026, 12, 28, 15, 0, tzinfo=MT)):
    sent, row = [], {}

    async def no(job, d):
        return False

    async def start(job, d):
        return 1

    async def finish(run_id, status, rows_touched=None, skip_reason=None, error=None):
        row.update(status=status, skip=skip_reason)

    async def send(ticker, kind, text, *, title=None, priority="default"):
        from integrations.ntfy_push import build_message
        build_message(ticker, kind, text)                                  # the real money guard
        sent.append(text)
        return {"sent": True}

    async def fetch(a, b, ticker=None):
        return [r for r in rows if a <= r["report_date"] <= b]

    async def tops():
        return ["AAAA"]

    async def ah(t, d):
        return None

    async def last():
        if isinstance(filled, Exception):
            raise filled
        return filled
    monkeypatch.setattr(jr, "has_completed", no)
    monkeypatch.setattr(jr, "start_run", start)
    monkeypatch.setattr(jr, "finish_run", finish)
    asyncio.run(ep.run_evening_push(now.astimezone(UTC), send=send, fetch=fetch, top=tops, ah=ah, filled=last))
    return sent, row


def report(t, d, timing="BMO"):
    return {"ticker": t, "report_date": d, "timing": timing, "market_cap": 1, "implied_move_pct": 5.0, "yours": False}


LATER, SOON = report("QQQQ", date(2027, 1, 5)), report("AAAA", date(2026, 12, 29))
FRESH, OLD = et(12, 24, 20, 17), et(12, 22, 20, 17)


def test_an_old_list_speaks_up_even_when_there_is_nothing_to_name(monkeypatch):
    said = "The earnings list was last updated Tue 12-22. A report may be missing."
    sent, row = evening(monkeypatch, [LATER], OLD)
    assert sent == [said] and row["skip"] == "sent: " + said and ep.lint(said) == []
    assert evening(monkeypatch, [report("BBBB", date(2026, 12, 29))], OLD)[0] == [said]        # one reports, and it does not matter
    sent, _ = evening(monkeypatch, [], OLD)
    assert sent == ["earnings feed empty: no rows for Tue 12-29 or tonight. Last updated Tue 12-22."]


def test_an_old_list_with_names_says_so_below_them(monkeypatch):
    sent, _ = evening(monkeypatch, [SOON], OLD)
    assert sent[0].splitlines()[-1] == "The earnings list was last updated Tue 12-22. A report may be missing." and "AAAA BMO" in sent[0]
    assert ep.lint(sent[0]) == []


@pytest.mark.parametrize("filled", [FRESH, None, RuntimeError("down")])
def test_a_list_in_order_or_an_unreadable_ledger_says_nothing_of_it(monkeypatch, filled):
    assert evening(monkeypatch, [LATER], filled)[0] == []
    sent, _ = evening(monkeypatch, [SOON], filled)
    assert "updated" not in sent[0]
    assert evening(monkeypatch, [], filled)[0] == ["earnings feed empty: no rows for Tue 12-29 or tonight."]


# ── 4. how many names Position Watch skipped ────────────────────────────────────────────────

REP = {"session_date": "2026-12-28", "set_b": ["AAAA", "BBBB", "CCCC"], "not_watched": {}, "events": 3, "pushed": 1, "calls": 1,
       "skipped": {"BBBB": "no 15m bars returned for it this cycle", "CCCC": "BBBB and CCCC share a level"}}


def loop_once(monkeypatch, rep, start=None):
    """One turn of the real loop, with a made-up cycle and a made-up ledger."""
    wrote = []

    class Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Pool:
        def acquire(self):
            return Conn()

    async def pool():
        return Pool()

    async def cycle(conn, now=None):
        return rep

    async def started(job, d):
        wrote.append((job, d))
        return 7

    async def finished(*a, **k):
        wrote.append((a, k))

    async def stop(_):
        raise asyncio.CancelledError
    monkeypatch.setattr("database.postgres_client.get_postgres_client", pool)
    monkeypatch.setattr(pwj, "run_cycle", cycle)
    monkeypatch.setattr(pwj._sessions, "is_rth", lambda now: True)
    monkeypatch.setattr(jr, "start_run", start or started)
    monkeypatch.setattr(jr, "finish_run", finished)
    monkeypatch.setattr(pwj.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(pwj.position_watch_loop())
    return wrote


def test_a_cycle_leaves_its_count_and_never_a_name(monkeypatch):
    wrote = loop_once(monkeypatch, REP)
    assert wrote[0] == ("position_watch", date(2026, 12, 28))
    assert wrote[1] == ((7, "ok"), {"rows_touched": 3, "detail": {"skipped": 2, "pushed": 1, "requests": 1}})
    assert not any(n in repr(wrote) for n in ("AAAA", "BBBB", "CCCC"))


def test_an_empty_list_skips_no_name_and_a_dead_ledger_stops_nothing(monkeypatch, caplog):
    assert loop_once(monkeypatch, dict(REP, events=0, pushed=0, calls=0, skipped={"*": "nothing to watch"}))[1][1]["detail"]["skipped"] == 0

    async def dead(job, d):
        raise ConnectionError("down")
    assert loop_once(monkeypatch, REP, start=dead) == [] and "cycle failed" not in caplog.text
