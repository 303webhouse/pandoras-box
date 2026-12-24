"""R-IV.1638(i)7 -- the macro calendar must never run dry again, and both readers must read
every data/econ_calendar_*.json rather than one fixed year."""
import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "data"
MIN_RUNWAY_DAYS = 30


def _files():
    return sorted(DATA.glob("econ_calendar_*.json"))


def _rows():
    out = []
    for f in _files():
        out += json.loads(f.read_text(encoding="utf-8"))
    return out


def test_calendar_runway_is_at_least_30_days():
    """FAILS when the newest row in any calendar file is under 30 days away. The 2026 file ran
    out on 12-23 and the catalyst read had no macro dates from that day."""
    newest = max(dt.date.fromisoformat(r["date"]) for r in _rows())
    left = (newest - dt.date.today()).days
    assert left >= MIN_RUNWAY_DAYS, (
        "newest econ calendar row is %s, only %d days away (< %d): add data/econ_calendar_<year>.json"
        % (newest, left, MIN_RUNWAY_DAYS))


def test_2027_file_present_and_well_formed():
    f = DATA / "econ_calendar_2027.json"
    rows = json.loads(f.read_text(encoding="utf-8"))
    assert len(rows) >= 60
    for r in rows:
        dt.date.fromisoformat(r["date"])
        assert r["event"] and r["impact"] in ("HIGH", "MEDIUM", "LOW")


def _write(d, name, rows):
    (d / name).write_text(json.dumps(rows), encoding="utf-8")


def test_catalyst_reader_merges_all_years_and_dedupes(tmp_path, monkeypatch):
    from api import catalyst_calendar as cc
    _write(tmp_path, "econ_calendar_2026.json", [
        {"date": "2026-12-23", "event": "PCE", "impact": "HIGH"},
        {"date": "2026-12-31", "event": "Quarter End", "impact": "MEDIUM"}])
    _write(tmp_path, "econ_calendar_2027.json", [
        {"date": "2026-12-31", "event": "Quarter End", "impact": "MEDIUM"},
        {"date": "2027-01-08", "event": "NFP", "impact": "HIGH"}])
    (tmp_path / "econ_calendar_notes.txt").write_text("not json", encoding="utf-8")
    monkeypatch.setattr(cc, "_CALENDAR_DIR", str(tmp_path))
    got = cc._load_static_calendar()
    assert [(e["date"], e["event"]) for e in got] == [
        ("2026-12-23", "PCE"), ("2026-12-31", "Quarter End"), ("2027-01-08", "NFP")]
    assert got[2]["category"] == "NFP"


def test_catalyst_reader_reads_the_real_files_across_the_year_end():
    from api import catalyst_calendar as cc
    dates = {e["date"] for e in cc._load_static_calendar()}
    assert "2026-12-23" in dates and "2027-01-08" in dates


def _committee_context():
    spec = importlib.util.spec_from_file_location(
        "committee_context_r1638", REPO / "scripts" / "committee_context.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(REPO / "scripts"))
    return mod


def test_committee_reader_merges_all_years_and_dedupes(tmp_path, monkeypatch):
    cx = _committee_context()
    today = dt.date.today()
    d1 = (today + dt.timedelta(days=3)).isoformat()
    d2 = (today + dt.timedelta(days=9)).isoformat()
    _write(tmp_path, "econ_calendar_2026.json", [{"date": d1, "event": "A", "impact": "HIGH"}])
    _write(tmp_path, "econ_calendar_2027.json", [
        {"date": d1, "event": "A", "impact": "HIGH"}, {"date": d2, "event": "B"}])
    monkeypatch.setattr(cx, "ECON_CALENDAR_DIRS", (tmp_path,))
    got = cx.fetch_economic_calendar(dte_days=30)
    assert [(e["event"], e["days_until"], e["impact"]) for e in got] == [
        ("A", 3, "HIGH"), ("B", 9, "MEDIUM")]
    assert cx.fetch_economic_calendar(dte_days=5) == got[:1]


def test_committee_reader_no_files_is_empty(tmp_path, monkeypatch):
    cx = _committee_context()
    monkeypatch.setattr(cx, "ECON_CALENDAR_DIRS", (tmp_path / "nope",))
    assert cx.fetch_economic_calendar() == []


def test_committee_reader_finds_the_repo_data_by_default():
    cx = _committee_context()
    assert DATA.resolve() in [Path(d).resolve() for d in cx.ECON_CALENDAR_DIRS]
    assert {f.name for f in cx._econ_calendar_files()} >= {"econ_calendar_2026.json",
                                                           "econ_calendar_2027.json"}
