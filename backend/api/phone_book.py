"""GET /api/phone/book (R-IV.1662): the phone's BOOK in one read. SIGNED IN ONLY.

It names what he holds, so it does not sit beside /api/phone/home, which is open: a test fails if an
open read reaches the book (R-IV.1656). It writes nothing and asks no vendor. When the book cannot be
read it answers 503 and the page keeps what it last drew.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Response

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
