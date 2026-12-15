"""R-IV.1620(b)4: the three lane-state roots copied by hand on 12-14 (R-IV.1618(e)) are in the
mirror's standing list, each to its own folder under frozen\\lane-state\\, beside the roots that
were there before. Copy-and-verify only, like every frozen route.
"""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import pandora_mirror as pm  # noqa: E402

NEW = {
    r"C:\lane-state\triton-r-durable": r"frozen\lane-state\triton-r-durable",
    r"C:\lane-state\query-grades": r"frozen\lane-state\query-grades",
    r"C:\lane-state\lab-durable": r"frozen\lane-state\lab-durable",
}
BEFORE = {
    r"C:\pandora-archive": r"frozen\pandora-archive",
    r"C:\temp\cc-query-handoff": r"frozen\cc-query-handoff",
    r"C:\lane-state\query-instruments": r"frozen\query-instruments",
}


def test_the_standing_list_is_the_old_three_plus_the_new_three():
    assert dict(pm.FROZEN) == {**BEFORE, **NEW}
    assert len(pm.FROZEN) == 6


def test_no_path_holds_a_control_character():
    for src, dest in pm.FROZEN:
        assert all(ord(ch) >= 32 for ch in src + dest), (src, dest)


def test_every_run_routes_them(tmp_path):
    rs = pm.routes(f_data=str(tmp_path / "no-f"), db_archive=None)
    got = {r.src: r.dest for r in rs}
    for src, dest in NEW.items():
        assert got[src] == dest
