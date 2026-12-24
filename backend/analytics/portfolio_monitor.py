"""What one bet could cost an account (R-IV.1658(e), R-IV.1665(e)1). RECORDED, NOT SENT.

Once a session, after the close, for each account: the largest group of lines that are the same bet
(one theme on one side), what it can lose, and that as a share of the account's OWN value, the one
the balances screen shows. Nothing is worked out here. The figure is models.phone_book.bets, the one
behind BOOK's TOP BET, read from BOOK's own answer (services.read_only.phone_book), so the screen and
this record cannot disagree.

IT SENDS NOTHING, and there is no switch for it: `over_line` marks the evenings on which it would have
spoken, at 12% of the account or more. After two weeks of rows SPINE decides whether it may.
message() is what it would say: the theme, the lines and the percent, never dollars.

NO SHARE WITHOUT A WHOLE VALUE. An account that is short a price, or has no value yet, gets a row that
says so and is never over the line.

WHAT WAS HERE BEFORE. Entry price less stop, times size, over a fixed 25,000. No open line has a stop,
so the risk was zero in all 89 readings of 90 days and the alert could not fire whatever it divided by.
Those rows stay in portfolio_snapshots as they are; nothing writes there any more.

The table names what he holds. It is read only behind the sign-in (analytics.api, /portfolio-risk and
/risk-history).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
MEASURE = "the account's largest bet (one theme, one side): what it can lose, as a share of the account's own value"

#: The columns, in the order UPSERT writes them. The table is made in postgres_client.init_database.
COLS = ("session_date", "account", "taken_at", "state", "reason", "name", "themed", "side", "lines", "usd",
        "account_value", "pct", "unknown_lines", "over_line")
UPSERT = "INSERT INTO correlated_risk_daily (%s) VALUES (%s) ON CONFLICT (session_date, account) DO UPDATE SET %s" % (
    ", ".join(COLS), ", ".join("$%d" % i for i in range(1, len(COLS) + 1)),
    ", ".join("%s = EXCLUDED.%s" % (c, c) for c in COLS[2:]))
LATEST_SQL = """SELECT DISTINCT ON (account) * FROM correlated_risk_daily
                 WHERE $1::text IS NULL OR account = $1 ORDER BY account, session_date DESC"""
HISTORY_SQL = """SELECT * FROM correlated_risk_daily WHERE session_date BETWEEN $1 AND $2
                   AND ($3::text IS NULL OR account = $3) ORDER BY session_date, account LIMIT $4"""

SIDE_WORDS = {"up": "needing a rise", "down": "needing a fall"}


def rows_from(book: Dict[str, Any], session: date, now: datetime) -> List[Dict[str, Any]]:
    """One row an account, out of BOOK's answer."""
    out = []
    for a in book.get("accounts") or []:
        g = ((book.get("scopes") or {}).get(a["key"]) or {}).get("group") or {}
        out.append({"session_date": session, "account": a["key"], "taken_at": now, "state": g.get("state") or "no_reading",
                    "reason": g.get("reason"), "name": g.get("name"), "themed": g.get("themed"), "side": g.get("side"),
                    "lines": g.get("lines"), "usd": g.get("usd"), "account_value": g.get("value"), "pct": g.get("pct"),
                    "unknown_lines": g.get("unknown") or 0, "over_line": bool(g.get("over"))})
    return out


def message(row: Dict[str, Any], label: str) -> Optional[str]:
    """What it would say, if it may one day. None when it has nothing to say. Never dollars."""
    if not row.get("over_line"):
        return None
    n, side = row["lines"], SIDE_WORDS.get(row.get("side"))
    return "%s: one bet could cost %d%% of the account. %s, %d line%s%s." % (
        label, round(row["pct"]), row["name"], n, "" if n == 1 else "s", ", " + side if side else "")


def served(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row as JSON."""
    f = lambda v: None if v is None else float(v)                                    # noqa: E731
    return {"session": row["session_date"].isoformat(), "account": row["account"], "state": row["state"], "reason": row["reason"],
            "name": row["name"], "themed": row["themed"], "side": row["side"], "lines": row["lines"], "usd": f(row["usd"]),
            "account_value": f(row["account_value"]), "pct": f(row["pct"]), "unknown_lines": row["unknown_lines"],
            "over_line": row["over_line"], "taken_at": row["taken_at"].isoformat()}


async def record_correlated_risk(now: Optional[datetime] = None) -> Dict[str, Any]:
    """The day's rows, one an account. A second run the same day writes over them. Raises when the
    book cannot be read: a day without a row is then what it looks like."""
    from database.postgres_client import get_postgres_client
    from services.read_only import phone_book
    from stable_engine.market_calendar import is_trading_day

    now = now or datetime.now(timezone.utc)
    session = now.astimezone(ET).date()
    if not is_trading_day(session):
        return {"status": "no session today", "accounts": 0}
    rows = rows_from(await phone_book.build(now), session, now)
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        for r in rows:
            await conn.execute(UPSERT, *(r[c] for c in COLS))
    return {"status": "ok", "accounts": len(rows), "with_a_share": sum(1 for r in rows if r["state"] == "ok"),
            "over_line": sum(1 for r in rows if r["over_line"])}
