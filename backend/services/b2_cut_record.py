"""The B2 cut's verdict, decided once (R-IV.1479(b), R-IV.1658(d), R-IV.1665(e)2).

The job used to judge every B2 row again each day: a new mark, written over the gated one, and a new
verdict. A row in profit at its cut could be called a loser two days later. Now the first final verdict is
written here with the mark it was taken on, and stays: one row a position, INSERT ... DO NOTHING, so
neither a restart nor a second pass can decide again.

FINAL: PROFITABLE, NOT_PROFITABLE, EXPIRY_STOPPED, and CLOSED_BEFORE_CUT for a row that was gone
before its cut came. A row that waits (NOT_YET, UNDETERMINED, NOT_EVALUABLE) has nothing here and is
judged again tomorrow.

TWO SETS OF WORDS. POSITIONS typed 93 values into unified_positions.cut_status before this existed, and
Trade Analysis reads those words. So `cut_status` is served in them, and the job's own word goes beside
it as `cut_verdict`. The typed column is never written here; it shows where the job has decided nothing.

TO CORRECT A VERDICT (a wrong entry date, say) its row is deleted by hand, on a ruling, and the next pass
decides again. Nothing in the code does that.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from models.b2_cut_alert import CLOSED_BEFORE_CUT, EXPIRY_STOPPED, NOT_PROFITABLE, PROFITABLE

logger = logging.getLogger("b2.cut_record")

FINAL = (PROFITABLE, NOT_PROFITABLE, EXPIRY_STOPPED, CLOSED_BEFORE_CUT)
#: The words the readers of cut_status know, for each of the job's own (R-IV.1658(d)).
TYPED_WORD = {PROFITABLE: "PASSED", NOT_PROFITABLE: "TRIGGERED", EXPIRY_STOPPED: "STRUCTURAL_EXPIRY_STOPPED",
              CLOSED_BEFORE_CUT: "CLOSED_BEFORE_CUT"}

DDL = """CREATE TABLE IF NOT EXISTS b2_cut_verdicts (
    position_id            TEXT PRIMARY KEY,
    verdict                TEXT NOT NULL,          -- the job's own word, one of FINAL
    cut_session            DATE,
    cut_pnl                NUMERIC,
    total_pnl              NUMERIC,
    mark                   NUMERIC,                -- the gated mark: the one the verdict was taken on
    mark_as_of             TIMESTAMPTZ,
    mark_integrity         TEXT,
    mark_integrity_reason  TEXT,
    reason                 TEXT,
    decided_at             TIMESTAMPTZ NOT NULL DEFAULT NOW()
)"""
COLS = ("position_id", "verdict", "cut_session", "cut_pnl", "total_pnl", "mark", "mark_as_of", "mark_integrity",
        "mark_integrity_reason", "reason")
INSERT = "INSERT INTO b2_cut_verdicts (%s) VALUES (%s) ON CONFLICT (position_id) DO NOTHING RETURNING *" % (
    ", ".join(COLS), ", ".join("$%d" % i for i in range(1, len(COLS) + 1)))
SELECT = "SELECT * FROM b2_cut_verdicts WHERE position_id = ANY($1::text[])"


async def stored(conn, position_ids) -> Dict[str, Dict[str, Any]]:
    """{position_id: its verdict} for the ids that have one."""
    ids = [str(p) for p in position_ids or [] if p]
    if not ids:
        return {}
    return {r["position_id"]: dict(r) for r in await conn.fetch(SELECT, ids)}


async def store(conn, verdict: Dict[str, Any]) -> Dict[str, Any]:
    """Write a final verdict and give back the one that stands: this one, or the one already there."""
    from datetime import date
    from decimal import Decimal
    if verdict.get("verdict") not in FINAL:
        raise ValueError("%s is not a final verdict" % verdict.get("verdict"))
    number = lambda v: None if v is None else Decimal(str(v))                        # noqa: E731
    cut = verdict.get("cut_session")
    row = await conn.fetchrow(
        INSERT, verdict["position_id"], verdict["verdict"], date.fromisoformat(cut) if isinstance(cut, str) else cut,
        number(verdict.get("cut_pnl")), number(verdict.get("total_pnl")), number(verdict.get("mark")), verdict.get("mark_as_of"),
        verdict.get("mark_integrity"), verdict.get("mark_integrity_reason"), verdict.get("reason"))
    if row is None:
        row = (await stored(conn, [verdict["position_id"]]))[verdict["position_id"]]
    return dict(row)


def words(record: Optional[Dict[str, Any]], typed: Optional[str]) -> Dict[str, Any]:
    """What is served: the readers' word, the job's own beside it, and when it was decided."""
    if not record:
        return {"cut_status": typed, "cut_verdict": None, "cut_decided_at": None}
    at = record.get("decided_at")
    return {"cut_status": TYPED_WORD.get(record["verdict"], typed), "cut_verdict": record["verdict"],
            "cut_decided_at": at.isoformat() if hasattr(at, "isoformat") else at}


async def stamp(conn, rows: List[Dict[str, Any]]) -> None:
    """Put `words` on each position row, in place. A read that fails leaves the typed value and says no
    verdict: the positions themselves must not fail for it."""
    try:
        records = await stored(conn, [r.get("position_id") for r in rows if (r.get("bucket") or "").strip().upper() == "B2"])
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[b2.cut_record] the verdicts could not be read: %s", type(exc).__name__)
        records = {}
    for r in rows:
        r.update(words(records.get(str(r.get("position_id"))), r.get("cut_status")))
