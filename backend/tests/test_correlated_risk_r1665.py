"""R-IV.1665(e)1: each account's largest bet as a share of its own value. Recorded, never sent.

Every name and figure is made up.
"""
import asyncio
import os
import re
from datetime import date, datetime, timezone

import pytest

from analytics import portfolio_monitor as pm
from models import phone_book as pb
from models.accounts import CANONICAL_ACCOUNTS, ROBINHOOD
from tests._srcscan import code_of_file
from tests.test_phone_book_r1662 import JAN15, answer, row

RH, OTHER = ROBINHOOD, next(a for a in CANONICAL_ACCOUNTS if a != ROBINHOOD)
AI = {t: {"theme": "AI"} for t in ("AAA", "BBB", "CCC")}
KEY = {"X-API-Key": os.getenv("PIVOT_API_KEY") or ""}


def _accounts(**values):
    """Three accounts of 10,000; a tuple is (value, short a price)."""
    out = []
    for k in CANONICAL_ACCOUNTS:
        v = values.get(k, 10000.0)
        v, partial = v if isinstance(v, tuple) else (v, False)
        out.append({"key": k, "label": k[:4], "value": v, "partial": partial, "cash": 0.0})
    return out


def _book(account=RH, **values):
    # shares: 1,000 dollars at a beta of 2 lose 200 in a 10% fall; the calls can lose their 600
    rows = [row("AAA", "stock", 10, 90, 100, account=account), row("BBB", "long_call", 2, 3.0, 4.0, account=account, long=110, expiry=JAN15),
            row("CCC", "long_put", 1, 1.0, 1.0, account=account, long=90, expiry=JAN15)]
    return answer(rows, themes=AI, betas={"AAA": 2.0, "BBB": 1.0, "CCC": 1.0}, accounts=_accounts(**values))


def _group(book, account=RH):
    return book["scopes"][account]["group"]


# ── the measure ─────────────────────────────────────────────────────────────────────────────

def test_the_largest_bet_is_a_share_of_its_own_account():
    g = _group(_book())
    assert g == {"name": "AI", "themed": True, "side": "up", "lines": 2, "usd": 800.0, "unknown": 0, "over": False,
                 "state": "ok", "value": 10000.0, "pct": 8.0}                       # the put is the other side: another bet
    assert _group(_book(**{RH: 5000.0}))["pct"] == 16.0                             # the same bet, a smaller account
    assert _group(_book(OTHER, **{RH: 100.0}), OTHER)["pct"] == 8.0                 # never against another account's value


@pytest.mark.parametrize("value, over", [(6667.0, False), (6666.0, True), (5000.0, True)])
def test_the_line_is_twelve_percent(value, over):
    assert pb.GROUP_LINE_PCT == 12.0 and _group(_book(**{RH: value}))["over"] is over


@pytest.mark.parametrize("value, why", [((10000.0, True), "no price"), ((None, False), "no value"), ((0.0, False), "no value"), ((None, True), "no price")])
def test_without_a_whole_value_there_is_no_share_and_it_is_never_over(value, why):
    g = _group(_book(**{RH: value}))
    assert g["state"] == "no_reading" and why in g["reason"] and g["over"] is False and "pct" not in g
    assert g["name"] == "AI" and g["usd"] == 800.0                                  # the bet itself is still known


def test_an_account_with_nothing_at_stake_says_so_and_a_loss_that_is_not_known_is_counted():
    assert _group(_book(), OTHER) == {"state": "none", "reason": "nothing here can lose a known amount", "unknown": 0, "over": False}
    lines = [{"ticker": "AAA", "kind": "option", "risk": 900.0, "side": "up"}, {"ticker": "BBB", "kind": "option", "risk": None, "side": "up"}]
    g = pb.group_of_account(lines, AI, 5000.0, False)
    assert g["unknown"] == 1 and g["pct"] == 18.0 and g["over"] is True             # the least it can be, and over already


def test_it_is_the_bet_that_top_bet_names():
    b = _book()
    assert b["scopes"][RH]["top"]["theme"] == _group(b)["name"] and b["scopes"][RH]["top"]["lines"] == _group(b)["lines"]


# ── the record ──────────────────────────────────────────────────────────────────────────────

class _Pool:
    def __init__(self):
        self.wrote = []

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, sql, *a):
        self.wrote.append((sql, dict(zip(pm.COLS, a))))


def _record(monkeypatch, book, now):
    from database import postgres_client
    from services.read_only import phone_book
    pool = _Pool()

    async def get():
        return pool

    async def build(now=None):
        if isinstance(book, Exception):
            raise book
        return book
    monkeypatch.setattr(postgres_client, "get_postgres_client", get)
    monkeypatch.setattr(phone_book, "build", build)
    return asyncio.run(pm.record_correlated_risk(now)), pool.wrote


CLOSE = datetime(2026, 12, 23, 21, 15, tzinfo=timezone.utc)                         # 4:15 PM ET


def test_one_row_an_account_and_nothing_else(monkeypatch):
    res, wrote = _record(monkeypatch, _book(**{RH: 5000.0, OTHER: (9000.0, True)}), CLOSE)
    assert res == {"status": "ok", "accounts": 3, "with_a_share": 1, "over_line": 1}
    assert [w["account"] for _, w in wrote] == list(CANONICAL_ACCOUNTS) and {s for s, _ in wrote} == {pm.UPSERT}
    mine = next(w for _, w in wrote if w["account"] == RH)
    assert mine == {"session_date": date(2026, 12, 23), "account": RH, "taken_at": CLOSE, "state": "ok", "reason": None, "name": "AI",
                    "themed": True, "side": "up", "lines": 2, "usd": 800.0, "account_value": 5000.0, "pct": 16.0,
                    "unknown_lines": 0, "over_line": True}


def test_a_holiday_has_no_row_and_an_unreadable_book_is_an_error(monkeypatch):
    res, wrote = _record(monkeypatch, _book(), datetime(2026, 12, 25, 21, 15, tzinfo=timezone.utc))
    assert res["status"] == "no session today" and wrote == []
    with pytest.raises(RuntimeError):
        _record(monkeypatch, RuntimeError("the positions or the balances could not be read"), CLOSE)


def test_the_table_has_every_column_that_is_written():
    from database import postgres_client
    src = open(postgres_client.__file__, encoding="utf-8").read()
    ddl = src[src.index("CREATE TABLE IF NOT EXISTS correlated_risk_daily"):]
    ddl = ddl[:ddl.index('"""')]
    assert all(re.search(r"^\s+%s\s" % c, ddl, re.M) for c in pm.COLS) and "PRIMARY KEY (session_date, account)" in ddl
    assert pm.UPSERT.count("$") == len(pm.COLS)


# ── what it would say, and that it says nothing ─────────────────────────────────────────────

def test_the_words_name_the_theme_the_lines_and_the_percent_and_no_dollars():
    r = {"over_line": True, "name": "AI", "lines": 2, "side": "up", "pct": 16.0, "usd": 800.0, "account_value": 5000.0}
    assert pm.message(r, "RH") == "RH: one bet could cost 16% of the account. AI, 2 lines, needing a rise."
    assert pm.message(dict(r, lines=1, side=None), "RH") == "RH: one bet could cost 16% of the account. AI, 1 line."
    assert "$" not in pm.message(r, "RH") and "800" not in pm.message(r, "RH")
    assert pm.message(dict(r, over_line=False), "RH") is None


def test_it_sends_nothing_and_the_old_arithmetic_is_gone():
    code = code_of_file(pm.__file__)
    for word in ("httpx", "ntfy", "webhook", "discord", "requests", ".post(", "25000", "stop_loss", "getenv", "portfolio_snapshots"):
        assert word not in code.lower(), word
    here = os.path.dirname(os.path.dirname(os.path.abspath(pm.__file__)))
    for folder in ("analytics", "scheduler", "jobs", "api"):
        for name in os.listdir(os.path.join(here, folder)):
            if name.endswith(".py"):
                src = code_of_file(os.path.join(here, folder, name))
                assert "INSERT INTO portfolio_snapshots" not in src and "FROM portfolio_snapshots" not in src, name


def test_the_scheduler_runs_it_and_keeps_the_text_of_an_error_to_itself(monkeypatch):
    from scheduler import bias_scheduler as bs

    async def boom(now=None):
        raise ValueError("AAA 50/45 P x2")
    monkeypatch.setattr(pm, "record_correlated_risk", boom)
    asyncio.run(bs.run_portfolio_monitor_job())
    assert bs._scheduler_status["portfolio_monitor"]["status"] == "error: ValueError"


# ── the two routes ──────────────────────────────────────────────────────────────────────────

STORED = {"session_date": date(2026, 12, 29), "account": RH, "taken_at": CLOSE, "state": "ok", "reason": None, "name": "AI", "themed": True,
          "side": "up", "lines": 2, "usd": 800, "account_value": 5000, "pct": 16, "unknown_lines": 0, "over_line": True}


@pytest.mark.parametrize("path", ["/api/analytics/portfolio-risk", "/api/analytics/risk-history"])
def test_the_routes_ask_for_a_sign_in(client, path):
    assert client.get(path).status_code == 401


def test_the_routes_serve_the_record(client, monkeypatch):
    from analytics import api
    asked = []

    async def rows(sql, params=()):
        asked.append((sql, list(params)))
        return [dict(STORED)]
    monkeypatch.setattr(api, "fetch_rows", rows)
    got = client.get("/api/analytics/portfolio-risk?account=%s" % RH, headers=KEY).json()
    assert got["accounts"][RH]["pct"] == 16.0 and got["accounts"][RH]["session"] == "2026-12-29" and got["sends"] is False and got["line_pct"] == 12.0
    assert asked[-1] == (pm.LATEST_SQL, [RH])
    got = client.get("/api/analytics/risk-history?days=20", headers=KEY).json()
    assert got["count"] == 1 and got["rows"][0]["name"] == "AI" and asked[-1][0] == pm.HISTORY_SQL and asked[-1][1][2] is None
