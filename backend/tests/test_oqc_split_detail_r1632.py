"""R-IV.1632(c)2 -- each capture slot's split outcome rides on its job_runs detail. Display only.

The REAL `_finish`; only the job_runs writer is a fake. Made-up summaries only.
"""
from __future__ import annotations

import asyncio

from jobs import job_runs
from jobs import option_quote_capture as oqc


class _Pool:
    pass


def _finish(summary):
    got = []

    async def fake_finish(run_id, status, **kw):
        got.append((status, kw.get("detail")))

    saved = job_runs.finish_run
    job_runs.finish_run = fake_finish
    try:
        asyncio.run(oqc._finish(1, summary, _Pool()))
    finally:
        job_runs.finish_run = saved
    assert len(got) == 1
    return got[0]


def test_split_outcomes_and_truncated_chains_are_on_the_detail():
    status, detail = _finish({
        "rows": 40, "planned": 3, "slot": "10:00",
        "split": {"SPY:2026-12-18": oqc.SPLIT_OK, "QQQ:2026-12-18": oqc.SPLIT_CAPPED,
                  "IWM:2026-12-18": oqc.SPLIT_NO_BUDGET},
        "truncated": ["QQQ:2026-12-18", "IWM:2026-12-18"]})
    assert status == job_runs.STATUS_OK
    assert detail["split"] == {"SPY:2026-12-18": "split", "QQQ:2026-12-18": "split_capped",
                               "IWM:2026-12-18": "split_no_budget"}
    assert detail["truncated"] == ["QQQ:2026-12-18", "IWM:2026-12-18"]


def test_a_slot_with_no_capped_chain_records_empty_readings():
    _status, detail = _finish({"rows": 10, "planned": 1, "slot": "10:00"})
    assert detail["split"] == {} and detail["truncated"] == []


def test_the_split_reading_does_not_change_the_status():
    # a capped, unsplit chain is a reading on the row, not a fault of the slot
    status, detail = _finish({"rows": 10, "planned": 1, "slot": "10:00",
                              "split": {"SPY:2026-12-18": oqc.SPLIT_FAILED},
                              "truncated": ["SPY:2026-12-18"]})
    assert status == job_runs.STATUS_OK
    assert detail["split"] == {"SPY:2026-12-18": "split_failed"}


def test_the_detail_still_carries_the_build_28_fields():
    _status, detail = _finish({"rows": 10, "planned": 2, "unavailable": 1, "shed": 0,
                               "refusals": {"own_quota": 1}, "slot": "10:00"})
    assert detail["refusals"] == {"own_quota": 1}
    assert (detail["planned"], detail["unavailable"], detail["shed"]) == (2, 1, 0)
