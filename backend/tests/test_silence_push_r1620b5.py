"""Build 5: the silence push (R-IV.1620(b)5, R-IV.1622(c)2, R-IV.1624(f)).

Made-up health bodies, classes and times only; nothing here reads the database or sends a push.
"""
import ast
import asyncio
import os
from datetime import date, datetime, time, timezone

import pytest

from stable_engine import silence_push as sp

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRI = date(2026, 12, 18)                      # a trading day by the calendar


def utc(h, m, d=FRI):
    """An ET wall time on `d` as an aware UTC instant (December: ET = UTC-5)."""
    return datetime(d.year, d.month, d.day, h + 5, m, tzinfo=timezone.utc)


def degraded_health(by=("stable_jobs:nightly",), jobs=None):
    return {"status": "degraded", "degraded_by": list(by),
            "stable_jobs": {"jobs": jobs or {}}}


HEALTHY = {"status": "healthy", "degraded_by": [], "stable_jobs": {"jobs": {}}}


def run(coro):
    return asyncio.run(coro)


# ── the switch and the wiring ──────────────────────────────────────────────────────────

def test_built_on_with_one_switch():
    assert sp.ENABLED is True


def test_main_starts_it_with_the_health_route_itself():
    tree = ast.parse(open(os.path.join(BACKEND, "main.py"), encoding="utf-8").read())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", None) == "run_forever"
             and getattr(n.func.value, "id", None) == "_silence"]
    assert len(calls) == 1
    assert [a.id for a in calls[0].args if isinstance(a, ast.Name)] == ["health_check"]


# ── rule 2: which classes, and "normally" measured ─────────────────────────────────────

def test_rule_2_watches_the_signals_aged_registered_classes_only():
    w = sp.watched_classes()
    for c in ("tradingview", "server_scanner", "footprint", "STRIKE_IB_BREAK"):
        assert c in w
    for c in ("cta_scanner", "crypto_engine", "crypto_scanner", "shadow_grader", "lab_registered"):
        assert c not in w


SESSIONS = [date(2026, 12, d) for d in (17, 16, 15, 14, 11, 10, 9, 8, 7, 4)]


def times(n_early, late=time(10, 37), early=time(10, 5)):
    out = {}
    for i, d in enumerate(SESSIONS):
        out[d] = early if i < n_early else late
    return out


def test_nine_of_ten_qualifies_and_eight_does_not():
    assert sp.qualifies(times(9), SESSIONS)
    assert sp.qualifies(times(10), SESSIONS)
    assert not sp.qualifies(times(8), SESSIONS)


def test_a_session_with_no_row_counts_as_not_by_10_30():
    ft = times(10)
    del ft[SESSIONS[0]]
    del ft[SESSIONS[1]]
    assert not sp.qualifies(ft, SESSIONS)


def test_fewer_than_ten_sessions_never_qualifies():
    assert not sp.qualifies(times(9), SESSIONS[:9])


def test_exactly_10_30_counts_as_by_10_30():
    assert sp.qualifies(times(9, early=time(10, 30)), SESSIONS)


def test_usual_time_is_the_median_of_the_early_sessions():
    ft = {d: time(9, 40 + i) for i, d in enumerate(SESSIONS)}
    assert sp.usual_time(ft, SESSIONS) == time(9, 44)


def test_last_sessions_are_the_ten_trading_days_before():
    s = sp.last_sessions(FRI)
    assert len(s) == 10 and s[0] == date(2026, 12, 17) and FRI not in s
    assert all(d.weekday() < 5 for d in s)


def test_silent_fires_at_10_30_for_a_class_that_normally_writes():
    a = sp.decide_silent("server_scanner", times(10), SESSIONS, False, utc(10, 31), True)
    assert a and a["rule"] == sp.RULE_SILENT and a["subject"] == "server_scanner"
    assert a["session_date"] == FRI
    assert "server_scanner has written nothing today by 10:31 AM ET" in a["text"]
    assert "10 of its last 10 sessions" in a["text"]


@pytest.mark.parametrize("now,wrote,ft,trading", [
    (utc(10, 29), False, times(10), True),     # before 10:30
    (utc(10, 31), True, times(10), True),      # it wrote today
    (utc(10, 31), False, times(8), True),      # does not normally write by 10:30
    (utc(10, 31), False, times(10), False),    # not a trading day
    (utc(16, 30), False, times(10), True),     # after the close
])
def test_silent_stays_quiet(now, wrote, ft, trading):
    assert sp.decide_silent("server_scanner", ft, SESSIONS, wrote, now, trading) is None


# ── the 08:30 ET pre-open rule and the degraded-attempt quote ──────────────────────────

JOBS = {"nightly": {"status": "stale", "degraded_attempts_since_success": 36,
                    "last_degraded_reason": "bars reach 2026-12-15 but metrics stop at 2026-12-14; "
                                            "download degraded, coverage 0.30%"},
        "strip": {"status": "ok", "degraded_attempts_since_success": 0, "last_degraded_reason": None},
        "movers": {"status": "ok", "degraded_attempts_since_success": None}}


def test_preopen_names_degraded_by_and_quotes_attempts_and_reason():
    a = sp.decide_preopen(degraded_health(jobs=JOBS), utc(8, 31), True)
    assert a and a["rule"] == sp.RULE_PREOPEN and a["subject"] == "" and a["session_date"] == FRI
    assert "degraded_by: stable_jobs:nightly" in a["text"]
    assert "nightly: 36 degraded attempts since its last success" in a["text"]
    assert "last reason: bars reach 2026-12-15" in a["text"]
    assert "strip" not in a["text"] and "movers" not in a["text"]
    assert "last reason" not in a["short"] and "36 degraded attempts" in a["short"]


@pytest.mark.parametrize("health,now,trading", [
    (HEALTHY, utc(8, 31), True),
    (degraded_health(), utc(8, 45), True),
    (degraded_health(), utc(8, 25), True),
    (degraded_health(), utc(8, 31), False),
    (None, utc(8, 31), True),
])
def test_preopen_stays_quiet(health, now, trading):
    assert sp.decide_preopen(health, now, trading) is None


def test_quoted_reason_is_cut():
    long = dict(JOBS["nightly"], last_degraded_reason="x" * 500)
    a = sp.decide_preopen(degraded_health(jobs={"nightly": long}), utc(8, 31), True)
    assert "x" * sp.REASON_CHARS in a["text"] and "x" * (sp.REASON_CHARS + 1) not in a["text"]


# ── rule 3: six consecutive degraded reads inside the session ──────────────────────────

def test_sixth_consecutive_degraded_read_fires():
    s = sp.DegradedStreak()
    out = [sp.decide_degraded(s, degraded_health(), utc(11, 5 * i), True, True) for i in range(6)]
    assert out[:5] == [None] * 5
    a = out[5]
    assert a["rule"] == sp.RULE_DEGRADED and "degraded at every read since 11:00 AM ET" in a["text"]


def test_a_healthy_read_or_leaving_the_session_resets_the_count():
    s = sp.DegradedStreak()
    for i in range(5):
        sp.decide_degraded(s, degraded_health(), utc(11, 5 * i), True, True)
    assert sp.decide_degraded(s, HEALTHY, utc(11, 25), True, True) is None
    assert s.n == 0
    for i in range(5):
        sp.decide_degraded(s, degraded_health(), utc(12, 5 * i), True, True)
    assert sp.decide_degraded(s, degraded_health(), utc(16, 5), False, True) is None
    assert s.n == 0


def test_an_unreadable_health_does_not_count():
    s = sp.DegradedStreak()
    for i in range(6):
        assert sp.decide_degraded(s, None, utc(11, 5 * i), True, True) is None


# ── recorded first, once means once ─────────────────────────────────────────────────────

def _alert():
    return sp.decide_preopen(degraded_health(jobs=JOBS), utc(8, 31), True)


def test_row_first_then_push_then_note():
    order = []
    ok = run(sp.fire(_alert(), write=lambda a: order.append("write") or True,
                     push=lambda a: _async(order.append("push") or {"sent": True}),
                     note=lambda a, r: order.append(("note", r["sent"]))))
    assert ok and order == ["write", "push", ("note", True)]


def test_an_existing_row_sends_nothing():
    pushed = []
    ok = run(sp.fire(_alert(), write=lambda a: False,
                     push=lambda a: _async(pushed.append(1) or {"sent": True}),
                     note=lambda a, r: None))
    assert ok is False and pushed == []


def test_a_push_failure_is_noted_and_the_row_stands():
    noted = []

    async def boom(a):
        raise RuntimeError("relay down")
    ok = run(sp.fire(_alert(), write=lambda a: True, push=boom, note=lambda a, r: noted.append(r)))
    assert ok and noted == [{"sent": False, "reason": "RuntimeError"}]


async def _async(v):
    return v


def test_money_guard_resends_without_the_reasons(monkeypatch):
    from integrations import ntfy_push
    sent = []

    async def send(ticker, kind, action, title=None, priority="default"):
        ntfy_push.build_message(ticker, kind, action)       # raises on a figure to the cent
        sent.append(action)
        return {"sent": True, "status": 200}
    monkeypatch.setattr(ntfy_push, "send", send)
    jobs = {"nightly": dict(JOBS["nightly"], last_degraded_reason="refused at 1,234.56")}
    a = sp.decide_preopen(degraded_health(jobs=jobs), utc(8, 31), True)
    res = run(sp._push(a))
    assert res["sent"] and "without the quoted reasons" in res["reason"]
    assert sent == [a["short"]]


@pytest.mark.parametrize("alert", [
    sp.decide_preopen(degraded_health(jobs=JOBS), utc(8, 31), True),
    sp.decide_silent("tradingview", times(10), SESSIONS, False, utc(10, 31), True),
])
def test_the_words_pass_the_relays_money_guard(alert):
    from integrations import ntfy_push
    ntfy_push.build_message(alert["subject"] or sp.HUB, alert["kind"], alert["text"])


# ── one tick ────────────────────────────────────────────────────────────────────────────

def test_a_preopen_tick_reads_health_through_the_route_and_fires_once(monkeypatch):
    fired = []

    async def fake_fire(a, **k):
        fired.append(a)
        return True
    monkeypatch.setattr(sp, "fire", fake_fire)

    async def health():
        return degraded_health(jobs=JOBS)
    w = sp.Watcher(health)
    out = run(w.tick(utc(8, 31)))
    assert [a["rule"] for a in out] == [sp.RULE_PREOPEN]


def test_a_quiet_hour_does_not_read_health(monkeypatch):
    asked = []

    async def health():
        asked.append(1)
        return degraded_health()
    w = sp.Watcher(health)
    assert run(w.tick(utc(7, 0))) == [] and asked == []


def test_a_health_response_object_is_read_from_its_body():
    class Resp:
        body = b'{"status": "degraded", "degraded_by": ["x"]}'

    async def health():
        return Resp()
    assert run(sp.read_health(health)) == {"status": "degraded", "degraded_by": ["x"]}


def test_an_unreadable_health_reads_none():
    async def health():
        raise RuntimeError("down")
    assert run(sp.read_health(health)) is None


# ── R-IV.1624(f): the display item ──────────────────────────────────────────────────────

class _Conn:
    def __init__(self, rows, seen):
        self.rows, self.seen = rows, seen

    async def fetch(self, sql, *args):
        self.seen.append(args)
        return self.rows


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False
        return _Ctx()


def test_degraded_attempts_reads_the_nightly_under_its_ledger_name(monkeypatch):
    from database import postgres_client as pc
    from stable_engine import job_status
    seen = []
    at = datetime(2026, 12, 16, 11, 0, tzinfo=timezone.utc)
    rows = [{"name": "stable_nightly", "n": 36, "reason": "coverage 0.30%", "last_at": at},
            {"name": "strip", "n": 0, "reason": None, "last_at": None}]

    async def pool():
        return _Pool(_Conn(rows, seen))
    monkeypatch.setattr(pc, "get_postgres_client", pool)
    jobs = [{"job_name": "nightly", "last_success_at": None},
            {"job_name": "strip", "last_success_at": at}]
    out = run(job_status.degraded_attempts(jobs))
    assert seen[0][0] == ["stable_nightly", "strip"] and seen[0][2] == "degraded"
    assert out["nightly"] == {"degraded_attempts_since_success": 36,
                              "last_degraded_reason": "coverage 0.30%",
                              "last_degraded_at": at.isoformat()}
    assert out["strip"]["degraded_attempts_since_success"] == 0
    assert out["strip"]["last_degraded_reason"] is None


def test_degraded_attempts_unreadable_is_none_not_zero(monkeypatch):
    from database import postgres_client as pc
    from stable_engine import job_status

    async def pool():
        raise RuntimeError("no db")
    monkeypatch.setattr(pc, "get_postgres_client", pool)
    assert run(job_status.degraded_attempts([{"job_name": "nightly", "last_success_at": None}])) is None


def test_health_summary_carries_the_display_item_and_it_moves_no_status(monkeypatch):
    from stable_engine import job_status
    now = datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc)

    async def get_all():
        return [{"job_name": "strip", "last_success_at": now, "consecutive_failures": 0,
                 "last_error": None}]

    async def degraded(jobs):
        return {"strip": {"degraded_attempts_since_success": 7, "last_degraded_reason": "short",
                          "last_degraded_at": None}}

    async def unrec():
        return {}
    monkeypatch.setattr(job_status, "get_all", get_all)
    monkeypatch.setattr(job_status, "degraded_attempts", degraded)
    monkeypatch.setattr(job_status, "unrecorded_failures", unrec)
    out = run(job_status.health_summary(now=now))
    j = out["jobs"]["strip"]
    assert j["degraded_attempts_since_success"] == 7 and j["last_degraded_reason"] == "short"
    assert j["status"] == "ok" and out["worst_status"] == "ok"


def test_health_summary_shows_none_when_the_ledger_is_unreadable(monkeypatch):
    from stable_engine import job_status
    now = datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc)

    async def get_all():
        return [{"job_name": "strip", "last_success_at": now, "consecutive_failures": 0,
                 "last_error": None}]

    async def degraded(jobs):
        return None

    async def unrec():
        return {}
    monkeypatch.setattr(job_status, "get_all", get_all)
    monkeypatch.setattr(job_status, "degraded_attempts", degraded)
    monkeypatch.setattr(job_status, "unrecorded_failures", unrec)
    j = run(job_status.health_summary(now=now))["jobs"]["strip"]
    assert j["degraded_attempts_since_success"] is None and j["last_degraded_reason"] is None
