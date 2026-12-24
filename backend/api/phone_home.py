"""Build 30 (R-IV.1635(d)): GET /api/phone/home -- the phone's ONE Home read.

Returns the copy stable_engine.phone_home's background task holds in memory. The request makes
no vendor call and no database query; before the first build it answers "warming". It answers
without sign-in, like the other market reads, and carries no book figure; the read guard counts
it as it counts them.
"""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/phone", tags=["phone"])


@router.get("/home")
async def get_phone_home():
    from stable_engine import phone_home
    return phone_home.current()


@router.get("/screen/{name}")
async def get_phone_screen(name: str):
    """Build 34 (R-IV.1638(h)): one swipe screen's held copy (futures, flow, sectors, rates, vol,
    levels, next). Like /home: no vendor call, no query; "warming" before the first build."""
    from stable_engine import phone_home
    return phone_home.screen(name)
