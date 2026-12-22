"""R-IV.1626(b)2 -- P-A part 2, the close reserve (PREPARED, NOT PUSHED; SPINE rules it after
QUERY's R-IV.1627(b)).

Every slot before 15:59 budgets on `ceiling - CLOSE_RESERVE_CALLS`, and the close is not counted
among the slots sharing the rest. The close itself may spend everything left. Pure arithmetic on
the REAL `slot_allowance`, plus one locator on the call site.
"""
from __future__ import annotations

import inspect

from jobs import option_quote_capture as oqc

R = oqc.CLOSE_RESERVE_CALLS


def test_the_reserve_is_measured_not_guessed():
    assert R == 26          # the close's largest planned slot since build 28 (22) + 4 split re-asks


def test_no_reserve_is_the_old_rule():
    c = oqc.session_ceiling()
    for used in (0, 50, c - 24, c, c + 10):
        for n in (1, 2, 7, 13):
            assert oqc.slot_allowance(used, n, c) == oqc.slot_allowance(used, n, c, reserve=0)


def test_an_early_slot_leaves_the_reserve_and_does_not_share_with_the_close():
    c = 307
    # 13 slots remaining, nothing spent: (307 - 26) // 12
    assert oqc.slot_allowance(0, 13, c, reserve=R) == (c - R) // 12
    # the 15:30 slot (2 remaining: 15:30 and the close): everything but the reserve
    assert oqc.slot_allowance(200, 2, c, reserve=R) == c - R - 200


def test_the_close_gets_the_reserve_even_when_every_earlier_slot_ran_full():
    c = 307
    used, n = 0, len(oqc.SLOT_TIMES_ET)
    for slot in oqc.SLOT_TIMES_ET:
        reserve = 0 if slot == oqc.CLOSE_SLOT else R
        a = oqc.slot_allowance(used, n, c, reserve=reserve)
        if slot == oqc.CLOSE_SLOT:
            assert a >= R
        used += a                     # every slot spends its whole allowance
        n -= 1
    assert used <= c


def test_an_overspent_session_never_goes_negative():
    assert oqc.slot_allowance(400, 5, 307, reserve=R) == 0
    assert oqc.slot_allowance(290, 3, 307, reserve=R) == 0       # 307 - 26 - 290 < 0
    assert oqc.slot_allowance(290, 1, 307, reserve=0) == 17      # the close spends what is left


def test_the_call_site_passes_no_reserve_for_the_close_only():
    src = inspect.getsource(oqc.capture_slot)
    assert "reserve = 0 if slot == CLOSE_SLOT else CLOSE_RESERVE_CALLS" in src
    assert "slot_allowance(_calls_used, remaining_slots, ceiling, reserve=reserve)" in src


# R-IV.1628(d)1 -- within the 15:59 slot, every ticker's nearest expiry is asked first.
from datetime import date as _date


def test_the_close_asks_every_tickers_nearest_expiry_before_any_second_expiry():
    mon, tue, wed, fri = _date(2026, 12, 21), _date(2026, 12, 22), _date(2026, 12, 23), _date(2026, 12, 25)
    # SPY/QQQ daily; SMH's nearest is 3 days out (Friday-only)
    pairs = [("QQQ", mon, 0), ("SPY", mon, 0), ("QQQ", tue, 1), ("SPY", tue, 1),
             ("QQQ", wed, 2), ("SPY", wed, 2), ("SMH", fri, 4)]
    out = oqc.close_order(pairs)
    assert out[:3] == [("QQQ", mon, 0), ("SPY", mon, 0), ("SMH", fri, 4)]
    assert sorted(out) == sorted(pairs)                 # nothing added, nothing dropped


def test_a_shed_close_keeps_the_nearest_expiry_of_every_ticker():
    d0, d1, d2 = _date(2026, 12, 21), _date(2026, 12, 22), _date(2026, 12, 23)
    pairs = [(t, d, i) for i, d in enumerate((d0, d1, d2)) for t in ("AAPL", "IWM", "SPY")]
    pairs.append(("NVDA", d2, 2))                       # NVDA's nearest is 2 DTE
    kept = oqc.close_order(pairs)[:4]                   # an allowance of 4
    assert {t for t, _e, _d in kept} == {"AAPL", "IWM", "SPY", "NVDA"}
    assert ("NVDA", d2, 2) in kept


def test_only_the_close_is_reordered():
    src = inspect.getsource(oqc.capture_slot)
    i_close = src.index("if slot == CLOSE_SLOT:\n        union, union_err")
    i_order = src.index("pairs = close_order(pairs)")
    i_loop = src.index("for i, (ticker, expiry, dte) in enumerate(pairs):")
    assert i_close < i_order < i_loop
    # the reorder line sits inside the close-only block (8-space indent), not at slot level
    line = [l for l in src.splitlines() if "pairs = close_order(pairs)" in l][0]
    assert line.startswith("        pairs") and not line.startswith("            ")
