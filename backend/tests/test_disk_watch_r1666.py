"""R-IV.1666(d): the disk watch judges the data, and a push is for something he has to do.

Made-up figures. The real block, the real rules and the real loop; the database and the phone stubbed.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest

from integrations import ntfy_push
from stable_engine import db
from stable_engine import silence_push as sp
from stable_engine import storage_watch as sw

UTC = timezone.utc
MB = 1048576
NOON = datetime(2027, 1, 4, 17, 0, tzinfo=UTC)


def block(data, wal=750, max_wal=1024, now=NOON):
    return sw.block_from(data * MB, wal * MB, now, max_wal)


# ------------------------------------------------------------------ the reading

def test_the_block_judges_the_data_and_shows_both_parts():
    b = block(2927, 752)
    assert (b["database_mb"], b["wal_mb"], b["total_mb"], b["used_mb"]) == (2927, 752, 3679, 4229)
    assert b["data_lines_mb"] == [3200, 3300, 3400] and b["line_mb"] == 3200 and b["over_line"] is False
    assert b["room_mb"] == 499 and b["max_wal_mb"] == 1024 and b["volume_mb"] == 5000
    assert "log files (WAL) shrink by themselves" in b["note"]
    assert [block(x)["line_mb"] for x in (3199, 3200, 3300, 3400, 3500)] == [3200, 3300, 3400, 3400, 3400]
    assert [block(x)["over_line"] for x in (3199, 3200)] == [False, True]


@pytest.mark.parametrize("max_wal, lines, room", [(1024, [3200, 3300, 3400], 426), (512, [3712, 3812, 3912], 938),
                                                  (2048, [2176, 2276, 2376], -598), (None, [3200, 3300, 3400], 426)])
def test_the_lines_hang_on_the_log_files_limit(max_wal, lines, room):
    b = block(3000, max_wal=max_wal)
    assert b["data_lines_mb"] == lines and b["room_mb"] == room


def test_the_limit_is_read_from_the_server(monkeypatch):
    import database.postgres_client as pg

    class Conn:
        async def fetchrow(self, sql):
            assert "pg_settings" in sql and "'max_wal_size'" in sql and "pg_ls_waldir()" in sql
            return {"db_bytes": 3000 * MB, "wal_bytes": 300 * MB, "max_wal_mb": 512}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *e):
            return False

    class Pool:
        def acquire(self):
            return Conn()

    async def pool():
        return Pool()

    monkeypatch.setattr(pg, "get_postgres_client", pool)
    b = asyncio.run(sw.storage_summary(NOON))
    assert b["max_wal_mb"] == 512 and b["data_lines_mb"][0] == 3712 and b["database_mb"] == 3000


def test_an_unreadable_size_is_none_never_zero(monkeypatch):
    import database.postgres_client as pg

    async def boom():
        raise RuntimeError("down")

    monkeypatch.setattr(pg, "get_postgres_client", boom)
    b = asyncio.run(sw.storage_summary())
    assert all(b[k] is None for k in ("database_mb", "wal_mb", "total_mb", "used_mb", "room_mb", "over_line"))
    assert b["error"] == "RuntimeError" and sp.decide_disk(b, NOON, [], {}) == []


# ------------------------------------------------------------------ the loop, with a stubbed table

class Store:
    """disk_daily and stable_silence_alerts, as far as the watch uses them."""

    def __init__(self):
        self.days, self.alerts, self.arrived, self.refuse, self.unreadable = {}, {}, set(), False, False

    def __enter__(self):
        return self

    def __exit__(self, *e):
        return False

    connect = cursor = lambda self: self

    def execute(self, sql, args=None):
        s = " ".join(sql.split())
        if s.startswith("INSERT INTO") and self.refuse:
            raise RuntimeError("No space left on device")
        if s.startswith("SELECT") and self.unreadable:
            raise RuntimeError("unreadable")
        if s.startswith("INSERT INTO disk_daily"):
            assert "ON CONFLICT (day) DO NOTHING" in s
            self.days.setdefault(args[0], args[2])
        elif s.startswith("INSERT INTO stable_silence_alerts"):
            self.rows = [] if tuple(args[:3]) in self.alerts else [(1,)]
            self.alerts.setdefault(tuple(args[:3]), args)
        elif s.startswith("SELECT day, data_mb FROM disk_daily"):
            self.rows = sorted(self.days.items())
        elif s.startswith("UPDATE stable_silence_alerts SET push_sent = %s"):
            if args[0]:
                self.arrived.add(tuple(args[2:]))
        elif s.startswith("SELECT subject, MAX(session_date)"):
            last = {}
            for d, rule, subject in self.arrived if "AND push_sent" in s else self.alerts:
                if rule == args[0]:
                    last[subject] = max(d, last.get(subject, d))
            self.rows = list(last.items())

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class Hub:
    def __init__(self, monkeypatch):
        self.store, self.sent, self.now, self.b, self.phone_works = Store(), [], None, None, True
        monkeypatch.setattr(db, "connect", self.store.connect)
        monkeypatch.setattr(sp, "_is_trading_day", lambda d: False)

        async def summary(now=None):
            return self.b

        async def send(ticker, kind, action, *, title=None, priority="default"):
            self.sent.append({"title": title, "priority": priority, "on": self.now.date(),
                              "text": ntfy_push.build_message(ticker, kind, action)})      # the money guard is in there
            return {"sent": self.phone_works}

        monkeypatch.setattr(sw, "storage_summary", summary)
        monkeypatch.setattr(ntfy_push, "send", send)
        self.restart()

    def restart(self):
        async def health():
            return {"status": "healthy"}
        self.w = sp.Watcher(health)

    def day(self, d, data, wal=750, ticks=3, max_wal=1024):
        """That day's ticks. The pushes of that day."""
        before = len(self.sent)
        for i in range(ticks):
            self.now = datetime(d.year, d.month, d.day, 17, 5 * i, tzinfo=UTC)
            self.b = block(data, wal, max_wal, self.now)
            asyncio.run(self.w.tick(self.now))
        return self.sent[before:]


@pytest.fixture
def hub(monkeypatch):
    return Hub(monkeypatch)


D0 = date(2027, 1, 4)


def test_log_files_alone_send_nothing(hub):
    assert hub.day(D0, 2930, wal=982) == []              # 3,912 together: the old line would have spoken
    assert hub.day(D0 + timedelta(days=1), 3190, wal=1100) == []
    assert sorted(hub.store.days.values()) == [2930, 3190]


def test_each_line_speaks_once_whatever_restarts(hub):
    said = {}
    for i in range(13):                                  # 25 MB a day from 3,130 to 3,430
        hub.restart()
        d = D0 + timedelta(days=i)
        for m in hub.day(d, 3130 + 25 * i):
            said[3130 + 25 * i] = m["text"].split("\n")[0]
    assert said == {3205: "HUB \u2014 database disk, the 3,200 MB line", 3305: "HUB \u2014 database disk, the 3,300 MB line",
                    3405: "HUB \u2014 database disk, the 3,400 MB line"}


def test_a_push_that_did_not_arrive_is_sent_again_the_next_day(hub):
    hub.phone_works = False
    assert len(hub.day(D0, 3210)) == 1 and len(hub.day(D0 + timedelta(days=1), 3215)) == 1
    hub.phone_works = True
    assert len(hub.day(D0 + timedelta(days=2), 3220)) == 1
    assert hub.day(D0 + timedelta(days=3), 3225) == []


def test_the_words(hub):
    for i in range(14):
        hub.day(D0 + timedelta(days=i), 3150 + i)        # the pace is one of 14 days, 3,150 to 3,204
    m, = hub.day(D0 + timedelta(days=14), 3204)
    assert m["text"] == ("HUB \u2014 database disk, the 3,200 MB line\n"
                         "The data has reached 3,204 MB. Its log files need up to 1,024 more, so space has to be freed. "
                         "Room left: 222 MB, about 57 days at the pace of the last 14 days.\n[pandora]")
    assert m["title"] == "Pandora: database disk" and m["priority"] == "default"


def test_too_few_days_give_no_number_of_days(hub):
    for i in range(4):
        hub.day(D0 + timedelta(days=i), 3180)
    m, = hub.day(D0 + timedelta(days=4), 3200)
    assert "Room left: 226 MB.\n" in m["text"]


@pytest.mark.parametrize("history, pace", [([], None), ([(D0, 3000)], None), ([(D0 - timedelta(days=4), 2900), (D0, 3000)], None),
                                           ([(D0 - timedelta(days=5), 2900), (D0, 3000)], (20.0, 5)),
                                           ([(D0 - timedelta(days=40), 1000), (D0 - timedelta(days=10), 2900), (D0, 3000)], (10.0, 10)),
                                           ([(D0 - timedelta(days=10), 3000), (D0, 3000)], None), ([(D0 - timedelta(days=10), 3100), (D0, 3000)], None)])
def test_the_pace(history, pace):
    assert sp.disk_pace(history, D0) == pace


def test_no_room_is_said_as_no_room(hub):
    m, = hub.day(D0, 3426, wal=300)
    assert "There is no room left." in m["text"] and "days" not in m["text"]


def test_a_jump_over_two_lines_says_the_higher_one_only(hub):
    m, = hub.day(D0, 3310)
    assert "the 3,300 MB line" in m["text"]
    assert hub.day(D0 + timedelta(days=1), 3280) == []   # a small fall is not "first reaches 3,200"
    assert hub.day(D0 + timedelta(days=2), 3320) == []


def test_after_a_purge_the_line_speaks_again(hub):
    assert len(hub.day(D0, 3210)) == 1
    assert hub.day(D0 + timedelta(days=1), 3160) == []
    assert hub.day(D0 + timedelta(days=2), 3205) == []   # only 40 MB below in between: still the same time
    assert hub.day(D0 + timedelta(days=3), 2900) == []
    assert len(hub.day(D0 + timedelta(days=20), 3200)) == 1


def test_a_lower_limit_moves_the_lines_and_they_speak_there(hub):
    assert len(hub.day(D0, 3210)) == 1
    assert hub.day(D0 + timedelta(days=1), 3420, wal=400, max_wal=512) == []
    m, = hub.day(D0 + timedelta(days=9), 3715, wal=400, max_wal=512)
    assert "the 3,712 MB line" in m["text"] and "need up to 512 more" in m["text"]


# ------------------------------------------------------------------ nearly full, whichever part it is

@pytest.mark.parametrize("data, wal", [(3000, 1300), (3190, 1110)])
def test_nearly_full_speaks_at_once_and_once_a_day(hub, data, wal):
    assert hub.day(D0, data, wal=wal - 1) == []          # 4,849
    a, = hub.day(D0 + timedelta(days=1), data, wal=wal)
    hub.restart()
    b, = hub.day(D0 + timedelta(days=2), data, wal=wal + 50)
    assert hub.day(D0 + timedelta(days=3), data, wal=300) == []
    assert a["priority"] == "high" and a["title"] == "Pandora: database disk"
    assert a["text"].startswith("HUB \u2014 the database disk is nearly full\n4,850 of 5,000 MB are used: data %s, log files %s, "
                                "and about 550 outside both." % (f"{data:,}", f"{wal:,}"))
    assert "4,900 of 5,000 MB" in b["text"]


def test_nearly_full_and_a_line_are_two_pushes(hub):
    assert [m["priority"] for m in hub.day(D0, 3410, wal=950)] == ["default", "high"]


def test_a_disk_that_takes_no_more_rows_still_speaks(hub):
    hub.store.refuse = True
    m, = hub.day(D0, 3190, wal=1200)
    n, = hub.day(D0 + timedelta(days=1), 3190, wal=1200)
    assert "nearly full" in m["text"] and "nearly full" in n["text"] and hub.store.alerts == {}


def test_an_unreadable_record_holds_back_the_lines_and_not_the_full_disk(hub):
    hub.store.unreadable = True
    m, = hub.day(D0, 3410, wal=950)
    assert "nearly full" in m["text"]
    hub.store.unreadable = False
    n, = hub.day(D0, 3410, wal=950)
    assert "the 3,400 MB line" in n["text"]
