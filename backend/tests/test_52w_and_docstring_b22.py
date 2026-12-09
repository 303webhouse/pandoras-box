"""Build 22 (R-IV.1611(g)): the 52-week high/low reads regular-session rows only, with the 365-day
cutoff always applied; and b2_cut_alert_job's mark-schedule docstring says what main.py does.
Made-up bars only."""
from __future__ import annotations

import asyncio
import inspect
from datetime import date, datetime, timedelta, timezone

import services.read_only.quote as q

TODAY = datetime.now(timezone.utc).date()


def bar(days_ago, hi, lo, tag="r", key="date"):
    b = {"high": hi, "low": lo, "market_time": tag}
    if key:
        b[key] = (TODAY - timedelta(days=days_ago)).isoformat()
    return b


def run(bars, monkeypatch):
    async def req(path, params=None, caller="untagged"):
        return {"data": bars}
    monkeypatch.setattr(q, "_uw_request", req)
    return asyncio.run(q._compute_52w("SPY"))


def test_pre_and_post_market_prints_are_not_52_week_extremes(monkeypatch):
    out = run([bar(10, 110, 100), bar(9, 130, 90, tag="po"), bar(8, 125, 80, tag="pr"), bar(5, 112, 101)], monkeypatch)
    assert out == {"high": 112, "low": 100}


def test_the_365_day_cutoff_applies_to_tagged_rows(monkeypatch):
    out = run([bar(370, 200, 50), bar(30, 120, 95)], monkeypatch)
    assert out == {"high": 120, "low": 95}


def test_start_time_dates_count_and_rows_with_no_date_or_tag_do_not(monkeypatch):
    out = run([bar(20, 118, 97, key="start_time"), bar(3, 300, 1, key=None), bar(2, 290, 2, tag=None)], monkeypatch)
    assert out == {"high": 118, "low": 97}


def test_the_docstring_states_the_real_schedule():
    from jobs import b2_cut_alert_job as b2
    doc = inspect.getdoc(b2.read_mark_now)
    assert "at :02, :17, :32 and :47 past the" in doc and "from 09:02 to 16:47 ET" in doc
    assert "the 16:02 one" in doc
    assert "always the MORNING one, which is never" not in doc
    import pathlib  # the schedule the docstring cites, read as text (importing main is heavy)
    src = (pathlib.Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert "MTM_MINUTES = [2, 17, 32, 47]" in src
