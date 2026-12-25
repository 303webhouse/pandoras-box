"""PLAN (R-IV.1674): the levels of SPY he buys at and the dated buys, for BOOK's own screen.

HIS PLAN IS DATA, NOT CODE. The levels, the dates and the shares live in one private row (table
phone_plan), are written only through the signed-in route, and are served only inside /api/phone/book.
Nothing of it stands in this repository, which is public: every figure in the tests is made up.

PURE. check() refuses what the screen could not draw; served() adds where SPY is now and which dated
buy is near. It decides nothing: no level is ever marked as reached, and nothing is bought, here.
"""
from __future__ import annotations

import math
from datetime import date
from typing import Any, Dict, Optional

SYMBOL = "SPY"
MAX_LEVELS, MAX_BUYS = 6, 6
SHARE_LEN = 10
SOON_DAYS = 7
#: A dated buy that was not marked done stays on the card this long after its day, then goes.
KEEP_DAYS = 10

DDL = """CREATE TABLE IF NOT EXISTS phone_plan (
    account     TEXT PRIMARY KEY,
    plan        JSONB NOT NULL,             -- {"levels": [{price, done}], "buys": [{date, share, done}]}
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
)"""
UPSERT = """
    INSERT INTO phone_plan (account, plan, updated_at) VALUES ($1, $2::jsonb, NOW())
    ON CONFLICT (account) DO UPDATE SET plan = EXCLUDED.plan, updated_at = NOW()
"""
READ = "SELECT account, plan, updated_at FROM phone_plan"


def _price(v: Any) -> float:
    if isinstance(v, bool):
        raise ValueError("a level is a price")
    f = float(v)
    if not math.isfinite(f) or not 0 < f < 1e6:
        raise ValueError("a level is a price above zero")
    return round(f, 2)


def _done(v: Any) -> bool:
    if v is None or isinstance(v, bool):
        return bool(v)
    raise ValueError("done is true or false")


def check(plan: Any) -> Dict[str, Any]:
    """The plan as it will be stored, levels from the nearest to the lowest, buys by date. ValueError with
    the reason when it cannot be drawn. An empty plan ({"levels": [], "buys": []}) takes the card away."""
    if not isinstance(plan, dict) or set(plan) - {"levels", "buys"}:
        raise ValueError("a plan has levels and buys, and nothing else")
    levels, buys = plan.get("levels") or [], plan.get("buys") or []
    if not isinstance(levels, list) or not isinstance(buys, list):
        raise ValueError("levels and buys are lists")
    if len(levels) > MAX_LEVELS or len(buys) > MAX_BUYS:
        raise ValueError("at most %d levels and %d buys" % (MAX_LEVELS, MAX_BUYS))
    out: Dict[str, Any] = {"levels": [], "buys": []}
    for x in levels:
        if not isinstance(x, dict) or set(x) - {"price", "done"}:
            raise ValueError("a level is a price and done")
        out["levels"].append({"price": _price(x.get("price")), "done": _done(x.get("done"))})
    for x in buys:
        if not isinstance(x, dict) or set(x) - {"date", "share", "done"}:
            raise ValueError("a buy is a date, a share and done")
        share = str(x.get("share") or "").strip()
        if not share or len(share) > SHARE_LEN:
            raise ValueError("a share is 1 to %d characters, like 1/4" % SHARE_LEN)
        out["buys"].append({"date": date.fromisoformat(str(x.get("date"))).isoformat(), "share": share, "done": _done(x.get("done"))})
    if len({x["price"] for x in out["levels"]}) != len(out["levels"]) or len({x["date"] for x in out["buys"]}) != len(out["buys"]):
        raise ValueError("a level or a day is there twice")
    out["levels"].sort(key=lambda x: -x["price"])
    out["buys"].sort(key=lambda x: x["date"])
    return out


def served(plan: Optional[Dict[str, Any]], now_price: Optional[float], today: date) -> Optional[Dict[str, Any]]:
    """The card, or None when there is nothing to draw. Without a price of SPY the levels stay, without
    their distance: the state says so."""
    if not plan:
        return None
    buys = []
    for b in plan.get("buys") or []:
        left = (date.fromisoformat(b["date"]) - today).days
        if left < -KEEP_DAYS:
            continue
        buys.append(dict(b, soon=not b["done"] and left <= SOON_DAYS))
    levels = [dict(x) for x in plan.get("levels") or []]
    if not levels and not buys:
        return None
    return {"state": "ok" if now_price else "no_reading", "symbol": SYMBOL, "now": now_price, "levels": levels, "buys": buys}
