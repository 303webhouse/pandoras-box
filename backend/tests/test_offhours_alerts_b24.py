"""Build 24 (R-IV.1613(d)/(f)): off-hours SPY alerts, proved by replaying a MADE-UP night with the
push stubbed. No real price, topic or account figure appears here."""
from __future__ import annotations

import asyncio
import inspect
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from stable_engine import offhours_alerts as oa

ET = ZoneInfo("America/New_York")
WED = date(2026, 12, 9)


def et(d, h, mi=0):
    return datetime(2026, 12, d, h, mi, tzinfo=ET).astimezone(timezone.utc)


def read(now, pct, *, stale_min=1, session=None, base=WED):
    from stable_engine.sessions import session_at
    return {"symbol": "SPY", "read_at": now, "last_trade_at": now - timedelta(minutes=stale_min),
            "pct": pct, "base_date": base, "session": session or session_at(now) or "unknown"}


# The made-up night: Wednesday's close to Thursday's open, then into the session.
NIGHT = [
    (et(9, 16, 30), -0.6, {}),               # after hours, under 1%
    (et(9, 17, 0), -1.05, {}),               # -> DOWN 1
    (et(9, 17, 5), -1.4, {}),                # still level 1: nothing
    (et(9, 18, 0), -0.3, {}),
    (et(9, 19, 55), 1.1, {}),                # -> UP 1 (the other direction has its own first alert)
    (et(9, 20, 30), -2.6, {"session": "after_hours"}),   # 20:30 is CLOSED: nothing
    (et(9, 21, 10), -2.3, {}),               # overnight -> DOWN 2
    (et(9, 23, 0), -2.9, {}),
    (et(10, 2, 14), -3.0, {}),               # -> DOWN 3
    (et(10, 2, 20), -4.2, {"stale_min": 20}),  # a price 20 min old: nothing
    (et(10, 8, 0), -1.2, {}),                # pre-market, below the fired level
    (et(10, 10, 0), -5.0, {"session": "overnight"}),   # REGULAR session: quiet, whatever the row says
]


class Store:
    """Stands in for stable_offhours_alerts, unique key included."""

    def __init__(self):
        self.rows = {}
        self.pushes = []
        self.notes = []

    def fired(self, base):
        out = {}
        for (s, b, d, l) in self.rows:
            if b == base:
                out[d] = max(out.get(d, 0), l)
        return out

    def write(self, a):
        k = (a["symbol"], a["base_date"], a["direction"], a["level"])
        if k in self.rows:
            return False
        self.rows[k] = a
        return True

    async def push(self, a):
        self.pushes.append(a["text"])
        return {"sent": True, "status": 200}

    def note(self, a, r):
        self.notes.append((a["direction"], a["level"], r["sent"]))


def replay(store):
    fired = []
    for now, pct, kw in NIGHT:
        fired += asyncio.run(oa.check([read(now, pct, **kw)], now, fired=store.fired, write=store.write,
                                      push=store.push, note=store.note))
    return fired


def test_the_made_up_night_fires_exactly_four_alerts():
    s = Store()
    fired = replay(s)
    assert [(a["direction"], a["level"]) for a in fired] == [("down", 1), ("up", 1), ("down", 2), ("down", 3)]
    assert s.pushes == [
        "SPY −1.1% vs Wed 12/9 regular close · after hours · 4:59 PM ET · options closed until 9:30 ET",
        "SPY +1.1% vs Wed 12/9 regular close · after hours · 7:54 PM ET · options closed until 9:30 ET",
        "SPY −2.3% vs Wed 12/9 regular close · overnight session · 9:09 PM ET · options closed until 9:30 ET",
        "SPY −3.0% vs Wed 12/9 regular close · overnight session · 2:13 AM ET · options closed until 9:30 ET",
    ]
    # (d)5: every fired alert is a row, with the push outcome noted after it.
    assert len(s.rows) == 4 and s.notes == [("down", 1, True), ("up", 1, True), ("down", 2, True), ("down", 3, True)]


def test_a_restart_replaying_the_same_night_sends_nothing_twice():
    s = Store()
    replay(s)
    again = replay(s)
    assert again == [] and len(s.pushes) == 4


def test_a_jump_past_several_levels_is_one_alert_at_the_highest():
    s = Store()
    now = et(10, 2, 0)
    out = asyncio.run(oa.check([read(now, -2.7)], now, fired=s.fired, write=s.write, push=s.push, note=s.note))
    assert [(a["direction"], a["level"]) for a in out] == [("down", 2)]


def test_the_next_night_starts_over():
    s = Store()
    replay(s)
    now = et(10, 17, 0)
    out = asyncio.run(oa.check([read(now, -1.3, base=date(2026, 12, 10))], now, fired=s.fired, write=s.write,
                               push=s.push, note=s.note))
    assert [(a["base_date"], a["level"]) for a in out] == [(date(2026, 12, 10), 1)]


@pytest.mark.parametrize("hour", [9, 10, 12, 15])
def test_quiet_in_rth(hour):
    now = et(10, hour, 45 if hour == 9 else 0)
    assert oa.decide(read(now, -6.0, session="overnight"), {}, now) is None


def test_a_push_failure_keeps_the_row_and_notes_why():
    s = Store()

    async def broken(a):
        raise RuntimeError("relay down")
    now = et(10, 2, 0)
    out = asyncio.run(oa.check([read(now, -1.5)], now, fired=s.fired, write=s.write, push=broken, note=s.note))
    assert len(s.rows) == 1 and s.notes == [("down", 1, False)] and out[0]["push"]["reason"] == "RuntimeError"


# ------------------------------------------------------------------ (d)6: the push text
def test_the_pushed_text_carries_no_topic_no_secret_no_figure(monkeypatch):
    from integrations import ntfy_push
    fake_topic = "made-up-topic-for-a-test-q7x"
    monkeypatch.setenv("NTFY_TOPIC", fake_topic)
    sent = {}

    class Resp:
        status_code = 200

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, content, headers):
            sent.update(url=url, body=content.decode("utf-8"), headers=headers)
            return Resp()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    now = et(10, 2, 14)
    alert = oa.decide(read(now, -1.234), {}, now)
    r = asyncio.run(oa._push(alert))
    assert r["sent"] is True
    body, title = sent["body"], sent["headers"]["Title"]
    assert fake_topic not in body and fake_topic not in title
    assert "$" not in body and "advice" not in body.lower()
    assert body.startswith("SPY — −1.2% vs Wed 12/9 regular close" + chr(10))
    assert "overnight session · 2:13 AM ET · options closed until 9:30 ET" in body
    ntfy_push._assert_no_money(body)            # the relay's own guard passes it
    for banned in ("buy", "sell", "hedge", "close the", "stop", "level", "position", "account"):
        assert banned not in body.lower()


def test_the_kill_switch_is_untouched():
    src = inspect.getsource(oa)
    assert "circuit_breaker" not in src.replace("webhooks/circuit_breaker.py) is not read", "")


def test_it_reads_the_lines_reads_and_makes_no_vendor_call():
    src = inspect.getsource(oa)
    assert "_uw_request" not in src and "yfinance" not in src
    from jobs import stable_jobs
    tick = inspect.getsource(stable_jobs._overnight_tick)
    assert tick.index("overnight_line.store") < tick.index("offhours_alerts.check")


def test_the_table_holds_the_rule():
    from stable_engine import db
    assert "UNIQUE (symbol, base_date, direction, level)" in db.SCHEMA_SQL
    assert "ON CONFLICT (symbol, base_date, direction, level) DO NOTHING" in inspect.getsource(oa.record)


def test_after_a_jump_a_drift_back_to_a_lower_level_is_not_an_alert():
    """-2.7% fires at 2%; drifting back to -1.5% must not fire the 1% it skipped."""
    s = Store()
    for now, pct in ((et(10, 2, 0), -2.7), (et(10, 2, 5), -1.5)):
        asyncio.run(oa.check([read(now, pct)], now, fired=s.fired, write=s.write, push=s.push, note=s.note))
    assert [k[2:] for k in s.rows] == [("down", 2)] and len(s.pushes) == 1


def test_a_second_process_with_a_stale_view_cannot_send_twice():
    """Two instances both decide before either writes: the table's unique key is the last guard."""
    s = Store()
    replay(s)
    blind = lambda base: {}   # this process has not seen the other's rows
    again = []
    for now, pct, kw in NIGHT:
        again += asyncio.run(oa.check([read(now, pct, **kw)], now, fired=blind, write=s.write,
                                      push=s.push, note=s.note))
    assert again == [] and len(s.pushes) == 4
