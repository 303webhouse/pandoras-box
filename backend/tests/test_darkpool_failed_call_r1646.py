"""R-IV.1646(e)4: a vendor call that failed leaves the dark-pool session OPEN, with the reason. Only a
real, empty answer means there are no more rows. Going forward only: no stored row is changed, no
finished session is reopened, and the 04:00 ET floor rule is as it was. Made-up prints; no vendor, no
database."""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import date
from unittest.mock import patch

import pytest

sys.path.insert(0, __file__.rsplit("tests", 1)[0])

from jobs import darkpool_backfill as dp  # noqa: E402

DAY = date(2026, 12, 16)


def page(first, n=500, day="2026-12-16"):
    """n prints, newest first, one second apart, starting `first` seconds after 15:00Z."""
    return {"data": [{"tracking_id": first + i, "price": "1.0", "size": 1,
                      "executed_at": "%sT%02d:%02d:%02dZ" % (day, 15 + (3600 - first - i) // 3600 % 9, (first + i) // 60 % 60, (first + i) % 60)}
                     for i in range(n)]}


class Store:
    """The two tables the walk writes, in memory."""

    def __init__(self):
        self.pages, self.session = [], None

    def acquire(self):
        store = self

        class Conn:
            async def fetchrow(self, sql, *a):
                if "count(*)" in sql:
                    return {"pages": len(store.pages), "prints": sum(p["rows"] for p in store.pages)}
                if not store.pages:
                    return None
                last = max(store.pages, key=lambda p: p["page_no"])
                return {"page_no": last["page_no"], "payload": last["payload"]}

            async def execute(self, sql, *a):
                if sql == dp.INSERT_PAGE:
                    store.pages.append({"page_no": a[2], "rows": a[4], "payload": a[5]})
                elif sql == dp.UPSERT_SESSION:
                    store.session = {"pages": a[2], "prints": a[3], "exhausted": a[4], "stop": a[5], "reached_floor": a[8]}

        class Ctx:
            async def __aenter__(self):
                return Conn()

            async def __aexit__(self, *a):
                return False
        return Ctx()


def walk(store, answers):
    """collect_one against a vendor that gives `answers` in turn. Returns (row, cursors asked)."""
    asked = []

    async def request(path, params=None, caller=None):
        asked.append(params.get("older_than"))
        return answers.pop(0)
    with patch("integrations.uw_api._uw_request", new=request):
        return asyncio.run(dp.collect_one(store, "SPY", DAY, dp.Budget(20), "darkpool_forward")), asked


def done(store):
    """What DONE_SQL reads: is this ticker-session never to be walked again?"""
    return bool(store.session and store.session["exhausted"])


def test_a_failed_first_call_leaves_the_session_open_with_the_reason():
    st = Store()
    row, _ = walk(st, [None])
    assert row["exhausted"] is False and not done(st) and st.pages == []
    assert st.session["stop"].startswith("error: the vendor call failed")


def test_a_failure_part_way_keeps_the_pages_and_the_next_walk_resumes():
    st = Store()
    row, _ = walk(st, [page(0), page(500), None])
    assert (row["pages"], row["exhausted"], done(st)) == (2, False, False)
    cursor = dp._oldest_cursor(json.loads(st.pages[-1]["payload"])["data"])
    row, asked = walk(st, [page(1000, n=120)])
    assert cursor and asked == [cursor]                                  # from where it stopped, not page 1
    assert [p["page_no"] for p in st.pages] == [1, 2, 3] and done(st)
    assert st.session["stop"] == "short page - session complete"


@pytest.mark.parametrize("answer", [{}, {"error": "try later"}, {"data": None}])
def test_an_answer_without_a_list_is_a_failure_too(answer):
    st = Store()
    walk(st, [answer])
    assert not done(st) and "no data list" in st.session["stop"]


def test_a_real_empty_answer_still_means_no_more_rows():
    st = Store()
    walk(st, [{"data": []}])
    assert done(st) and st.session["stop"] == "vendor returned no rows"
    st = Store()
    walk(st, [page(0), {"data": []}])
    assert done(st) and st.session["stop"] == "no further rows"


def test_the_floor_rule_is_unchanged():
    st = Store()
    row, _ = walk(st, [page(0), page(0, day="2026-12-15")])
    assert done(st) and row["reached_floor"] is True and "04:00 ET start" in st.session["stop"]


def test_a_night_with_a_failed_name_reads_partial_and_says_why():
    from jobs import darkpool_forward as fwd
    st = Store()
    row, _ = walk(st, [None])
    status, why = fwd.session_verdict(["SPY"], DAY, set(), [row], None)
    assert status == "partial" and "the vendor call failed" in why
    assert fwd.refused_every_name([row], status) is False                # a failure spends calls: no minute-by-minute retry
