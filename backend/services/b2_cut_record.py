"""The B2 cut's verdict, decided once (R-IV.1479(b), R-IV.1658(d), R-IV.1665(e)2, R-IV.1666(c)).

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

THE ONE REPLACEMENT (R-IV.1666(c)). The book is imported weeks late, so a row that he sold on day two is
still open to the job on day three and is judged. When the import then brings the broker's own sale, from a
day before the cut, CLOSED_BEFORE_CUT takes the verdict's place: a broker's fact, not a second judgement.
Once a row. The first verdict, its mark and its time are never written over: the replacement stands in
columns of its own beside them (`replaced_by`, `replaced_at`), and `standing` serves it. No alert is sent
for it and none is recalled.

TO CORRECT A VERDICT in any other way (a wrong entry date, say) its row is deleted by hand, on a ruling, and
the next pass decides again. Nothing in the code does that.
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
    decided_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    replaced_by            TEXT,                   -- CLOSED_BEFORE_CUT, or nothing (R-IV.1666(c))
    replaced_at            TIMESTAMPTZ,
    replaced_reason        TEXT,
    CHECK (replaced_by IS NULL OR (replaced_by = 'CLOSED_BEFORE_CUT' AND verdict <> 'CLOSED_BEFORE_CUT' AND replaced_at IS NOT NULL))
)"""
COLS = ("position_id", "verdict", "cut_session", "cut_pnl", "total_pnl", "mark", "mark_as_of", "mark_integrity",
        "mark_integrity_reason", "reason")
INSERT = "INSERT INTO b2_cut_verdicts (%s) VALUES (%s) ON CONFLICT (position_id) DO NOTHING RETURNING *" % (
    ", ".join(COLS), ", ".join("$%d" % i for i in range(1, len(COLS) + 1)))
SELECT = "SELECT * FROM b2_cut_verdicts WHERE position_id = ANY($1::text[])"
REPLACE = ("UPDATE b2_cut_verdicts SET replaced_by = 'CLOSED_BEFORE_CUT', replaced_at = NOW(), replaced_reason = $2 "
           "WHERE position_id = $1 AND replaced_by IS NULL AND verdict <> 'CLOSED_BEFORE_CUT' RETURNING *")


def standing(record: Dict[str, Any]) -> Dict[str, Any]:
    """The verdict that is served. Where one was replaced that is the replacement, with its own time and
    reason and no mark, and the first one whole under `first`."""
    if not record.get("replaced_by"):
        return dict(record)
    return {"position_id": record["position_id"], "verdict": record["replaced_by"], "cut_session": record.get("cut_session"),
            "reason": record.get("replaced_reason"), "decided_at": record.get("replaced_at"),
            "first": {k: record.get(k) for k in COLS[1:] + ("decided_at",)}}


async def stored(conn, position_ids) -> Dict[str, Dict[str, Any]]:
    """{position_id: its standing verdict} for the ids that have one."""
    ids = [str(p) for p in position_ids or [] if p]
    if not ids:
        return {}
    return {r["position_id"]: standing(dict(r)) for r in await conn.fetch(SELECT, ids)}


async def replace_closed_before_cut(conn, position_id: str, reason: str) -> bool:
    """Put CLOSED_BEFORE_CUT in the place of the first verdict, once. False when there is nothing to replace."""
    return await conn.fetchrow(REPLACE, position_id, reason) is not None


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
