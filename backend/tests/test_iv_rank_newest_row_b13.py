"""R-IV.1599(c), build 13: every reader of the iv-rank payload takes the NEWEST row.

The 12-05 hub note: hub_get_options_chain served IBIT iv rank 35 with no date, beside a chain
whose implied volatility was at a four-year high. Two faults were found in that one number:
the hub read `resp[0]`, which was the OLDEST row in UW's window (the vendor sends oldest-first,
measured 2026-09-30), and it multiplied any value at or below 1 by 100 although `iv_rank_1y` is
a percent. It also never said what the rank ranks: UW's daily volatility series, not the chain.

  1. get_iv_rank sorts ascending by date at the source (fresh and cached), and records the
     order UW sent;
  2. the hub tool takes the newest row, through iv_rank_1y_to_100, and serves iv_rank_as_of,
     iv_rank_lookback, iv_rank_series_iv (labelled) and the rows' span and vendor order;
  3. every reader in the code takes `[-1]` -- none takes `[0]`;
  4. no stored row is touched: get_iv_rank writes only its own cache.
"""
from __future__ import annotations

import ast
import pathlib

import pytest

_BACKEND = pathlib.Path(__file__).resolve().parents[1]

ROWS_OLDEST_FIRST = [
    {"date": "2026-11-27", "iv_rank_1y": 22.0, "volatility": 0.44, "close": 1, "updated_at": "x"},
    {"date": "2026-12-01", "iv_rank_1y": 31.0, "volatility": 0.50, "close": 1, "updated_at": "x"},
    {"date": "2026-12-04", "iv_rank_1y": 0.8, "volatility": 0.55, "close": 1, "updated_at": "x"},
]


def _wire_uw(monkeypatch, rows, cached=None):
    from integrations import uw_api

    writes = []

    async def cache_get(cat, key):
        return cached

    async def cache_set(cat, key, value):
        writes.append((cat, key, value))

    async def req(path, params=None, caller="untagged"):
        return {"data": list(rows)}

    monkeypatch.setattr(uw_api, "cache_get", cache_get)
    monkeypatch.setattr(uw_api, "cache_set", cache_set)
    monkeypatch.setattr(uw_api, "_uw_request", req)
    uw_api.IV_RANK_VENDOR_ORDER.clear()
    return writes


# --------------------------------------------------------------------------------------------
# 1. the source
# --------------------------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("sent,order", [(ROWS_OLDEST_FIRST, "oldest-first"),
                                        (list(reversed(ROWS_OLDEST_FIRST)), "newest-first"),
                                        ([ROWS_OLDEST_FIRST[1], ROWS_OLDEST_FIRST[0], ROWS_OLDEST_FIRST[2]], "unordered")])
async def test_get_iv_rank_sorts_ascending_and_records_what_uw_sent(monkeypatch, sent, order):
    from integrations import uw_api

    writes = _wire_uw(monkeypatch, sent)
    out = await uw_api.get_iv_rank("ibit")
    assert [r["date"] for r in out] == ["2026-11-27", "2026-12-01", "2026-12-04"]
    assert writes and [r["date"] for r in writes[0][2]] == ["2026-11-27", "2026-12-01", "2026-12-04"]
    rec = uw_api.IV_RANK_VENDOR_ORDER["IBIT"]
    assert rec["order"] == order and rec["rows"] == 3
    assert rec["first_date"] == sent[0]["date"] and rec["last_date"] == sent[-1]["date"]


@pytest.mark.asyncio
async def test_a_cached_payload_in_vendor_order_is_sorted_on_the_way_out(monkeypatch):
    from integrations import uw_api

    _wire_uw(monkeypatch, [], cached=list(reversed(ROWS_OLDEST_FIRST)))
    out = await uw_api.get_iv_rank("IBIT")
    assert out[-1]["date"] == "2026-12-04"


@pytest.mark.asyncio
async def test_a_row_without_a_date_never_takes_the_newest_slot(monkeypatch):
    from integrations import uw_api

    _wire_uw(monkeypatch, ROWS_OLDEST_FIRST + [{"iv_rank_1y": 99.0}])
    out = await uw_api.get_iv_rank("IBIT")
    assert out[-1]["date"] == "2026-12-04" and "date" not in out[0]


# --------------------------------------------------------------------------------------------
# 2. the hub tool
# --------------------------------------------------------------------------------------------
async def _hub_rank(monkeypatch, rows):
    from services.read_only import options_chain as oc

    _wire_uw(monkeypatch, rows)
    errs = []
    val, meta = await oc._fetch_iv_rank("IBIT", errs)
    return val, meta, errs


@pytest.mark.asyncio
async def test_the_hub_takes_the_newest_row_and_does_not_scale_a_percent(monkeypatch):
    val, meta, errs = await _hub_rank(monkeypatch, ROWS_OLDEST_FIRST)
    # The newest row's iv_rank_1y is 0.8: a sub-one-percent rank, NOT 80 and NOT the oldest row's 22.
    assert val == 0.8, val
    assert meta["iv_rank_as_of"] == "2026-12-04"
    assert meta["iv_rank_series_iv"] == 0.55
    assert meta["iv_rank_lookback"] == "1y"
    assert "NOT the per-contract implied volatility" in meta["iv_rank_series_iv_label"]
    rows = meta["iv_rank_rows"]
    assert rows["count"] == 3 and rows["oldest_date"] == "2026-11-27" and rows["newest_date"] == "2026-12-04"
    assert rows["vendor_order"] == "oldest-first"
    assert rows["vendor_first_date"] == "2026-11-27" and rows["vendor_last_date"] == "2026-12-04"
    assert not errs


@pytest.mark.asyncio
async def test_the_hub_answer_is_the_same_whichever_order_uw_sends(monkeypatch):
    a = await _hub_rank(monkeypatch, ROWS_OLDEST_FIRST)
    b = await _hub_rank(monkeypatch, list(reversed(ROWS_OLDEST_FIRST)))
    assert a[0] == b[0] and a[1]["iv_rank_as_of"] == b[1]["iv_rank_as_of"]
    assert b[1]["iv_rank_rows"]["vendor_order"] == "newest-first"


@pytest.mark.asyncio
async def test_a_rank_outside_0_100_is_refused_and_said(monkeypatch):
    val, meta, errs = await _hub_rank(monkeypatch, [{"date": "2026-12-04", "iv_rank_1y": 140.0}])
    assert val is None and meta["iv_rank_as_of"] == "2026-12-04"
    assert errs == [{"field": "iv_rank", "reason": "value outside 0-100, refused"}]


def test_the_hub_summary_names_the_rank_date():
    from hub_mcp.tools.options_chain import _summary

    s = _summary({"ticker": "IBIT", "expiry": "2026-12-18", "contract_count": 40, "spot": 27.5,
                  "iv_rank": 31.0, "iv_rank_as_of": "2026-12-04", "max_pain": 28.0})
    assert "IV rank 31 (as of 2026-12-04, of UW's daily IV series)" in s
    assert "IV rank —" in _summary({"ticker": "IBIT", "iv_rank": None})


def test_the_chain_envelope_carries_the_rank_block():
    """A LOCATOR on code: the envelope spreads `iv_rank_meta` beside `iv_rank`."""
    from services.read_only import options_chain as oc
    import inspect, textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(oc)))
    spread = [n for n in ast.walk(tree) if isinstance(n, ast.Dict)
              and any(k is None and isinstance(v, ast.Name) and v.id == "iv_rank_meta"
                      for k, v in zip(n.keys, n.values))]
    assert len(spread) == 1


# --------------------------------------------------------------------------------------------
# 3. every reader takes the newest row
# --------------------------------------------------------------------------------------------
READERS = {
    "api/committee_bridge.py": "iv_raw",
    "api/sectors.py": "data",
    "enrichment/signal_enricher.py": "data",
    "jobs/b2_options_resolver.py": "iv_data",
    "jobs/triton_shadow_common.py": "data",
    "services/read_only/options_chain.py": "resp",
}


@pytest.mark.parametrize("rel,name", sorted(READERS.items()))
def test_every_reader_of_the_payload_takes_the_last_row_never_the_first(rel, name):
    """A LOCATOR on code (AST, so prose cannot satisfy it): in each reader, the payload
    variable is subscripted [-1] and never [0]."""
    tree = ast.parse((_BACKEND / rel).read_text(encoding="utf-8"))
    subs = [n for n in ast.walk(tree) if isinstance(n, ast.Subscript)
            and isinstance(n.value, ast.Name) and n.value.id == name]

    def idx(n):
        s = n.slice
        if isinstance(s, ast.UnaryOp) and isinstance(s.op, ast.USub) and isinstance(s.operand, ast.Constant):
            return -s.operand.value
        return s.value if isinstance(s, ast.Constant) else None
    got = [idx(n) for n in subs]
    assert -1 in got, (rel, got)
    if rel != "jobs/triton_shadow_common.py":
        assert 0 not in got, (rel, got)
    else:
        # triton's shape log names the payload's FIRST row's date on purpose, and reads no
        # value from it: every [0] there must sit inside that one log call.
        firsts = [n for n in subs if idx(n) == 0]
        assert firsts and all(n in _inside_the_shape_log(tree) for n in firsts), rel


def _inside_the_shape_log(tree):
    """Every node inside triton's `log.info("triton iv payload keys ...")` call."""
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "info"
                and n.args and isinstance(n.args[0], ast.Constant)
                and str(n.args[0].value).startswith("triton iv payload keys")):
            return set(ast.walk(n))
    return set()


def test_no_reader_outside_the_list_reads_the_payload():
    """The list above is the whole set: every non-test module calling get_iv_rank is in it."""
    found = set()
    for py in _BACKEND.rglob("*.py"):
        if "tests" in py.parts:
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                f = n.func
                name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)
                if name == "get_iv_rank":
                    found.add(py.relative_to(_BACKEND).as_posix())
    assert found == set(READERS), found


# --------------------------------------------------------------------------------------------
# 4. nothing stored is rewritten
# --------------------------------------------------------------------------------------------
def test_get_iv_rank_writes_only_its_cache():
    import inspect
    from integrations import uw_api

    src = inspect.getsource(uw_api.get_iv_rank)
    for verb in ("INSERT", "UPDATE ", "DELETE", "execute(", "get_postgres_client"):
        assert verb not in src, verb
