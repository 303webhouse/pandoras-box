"""GET /api/phone/book (R-IV.1662): the phone's BOOK in one read. SIGNED IN ONLY.
PUT /api/phone/plan/{account} (R-IV.1674): the buying levels and dates BOOK draws. SIGNED IN ONLY.

It names what he holds, so it does not sit beside /api/phone/home, which is open: a test fails if an
open read reaches the book (R-IV.1656). It writes nothing and asks no vendor. When the book cannot be
read it answers 503 and the page keeps what it last drew.

The plan is one private row an account, whole each time: what is sent replaces what was there, and an
empty plan takes the card away. No other route reads it, and it is never logged.
"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response

from utils.pivot_auth import require_api_key

logger = logging.getLogger("api_phone_book")

router = APIRouter(prefix="/phone", tags=["phone"])


@router.get("/book", dependencies=[Depends(require_api_key)])
async def get_phone_book(response: Response,
                         fresh: int = Query(0, description="1: wait for a new answer, after a close was recorded")):
    from services.read_only import phone_book
    response.headers["Cache-Control"] = "no-store"
    try:
        return await phone_book.current(fresh=bool(fresh))
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[phone_book] failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="the book could not be read this time")


@router.put("/plan/{account}", dependencies=[Depends(require_api_key)])
async def put_phone_plan(account: str, plan: dict = Body(...)):
    from database.postgres_client import get_postgres_client
    from models import phone_plan as pp
    from models.accounts import CANONICAL_ACCOUNTS
    from services.read_only import phone_book
    if account not in CANONICAL_ACCOUNTS:
        raise HTTPException(status_code=422, detail="no such account")
    try:
        kept = pp.check(plan)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)[:120])
    try:
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            await conn.execute(pp.UPSERT, account, json.dumps(kept))
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[phone_plan] not saved: %s", type(exc).__name__)      # never the plan itself
        raise HTTPException(status_code=503, detail="the plan was not saved")
    phone_book.forget()
    return {"state": "ok", "account": account, "plan": kept}
