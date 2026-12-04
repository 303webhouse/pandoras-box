"""
UW API Redis Caching Layer

Configurable TTL per endpoint type, daily request counter with budget alerts,
cache hit/miss rate tracking.
"""

import json
import logging
import time
from typing import Any, Optional

logger = logging.getLogger("uw_api")

# TTLs by endpoint type (seconds)
CACHE_TTLS = {
    "flow": 300,          # 5 min (Phase A.4a fix 2026-05-27) — was 30s, but flow poller runs every 300s so every poller tick was a guaranteed miss → ~6,900 UW calls/day forced. Cache TTL now aligns with poller cadence.
    "flow_per_expiry": 300,  # L1.0 Path A: get_flow_per_expiry response cache, renamed off the "flow" namespace so it no longer collides with the committee uw:flow:* summary key. Same 300s as before (poller cadence).
    "gex": 3600,          # 1 hr — UW /greek-exposure is a DAILY snapshot (updates once/day,
                          # not intraday). 300s was burning 12 UW calls/hr for stale data.
                          # NOTE: B3/0DTE regime routing (C2) needs an intraday GEX source —
                          # this endpoint is too coarse for same-day scalp gating.
    "greeks": 300,        # 5 min
    "darkpool": 300,      # 5 min
    "market_tide": 60,    # 1 min
    "quote": 60,          # 60s (P1.7 fix 2026-04-28) — was 15s, hammered UW /state, tripped breaker. Heatmap+macro polls every 10s, served from cache 4x.
    "info": 86400,        # 24 hours (P1.6 fix 2026-04-28) — metadata changes quarterly, was 15s causing UW rate limit cascade
    "option_contracts": 300,  # 5 min
    "iv_rank": 300,       # 5 min
    "earnings": 3600,     # 1 hr (F.3)
    "calendar": 1800,     # 30 min — was 1 hr, economic data changes intraday (F.3)
    "news": 1800,         # 30 min (F.3 / B.7)
    "short_interest": 3600,  # 1 hr
    "ohlc": 300,          # 5 min (Phase A.3 fix 2026-05-22) — daily bars don't change minute-to-minute; the prior 60s TTL forced the refresh job to re-pull every tick, contributing to UW budget overdraw.
    "technical_indicator": 300,  # 5 min (Phase A.3 fix 2026-05-22) — RSI(14) moves slowly; 60s TTL was unnecessary minute-fresh.
    "option_chain_live": 25,     # hub_get_options_chain — short TTL for live-market chain display
}

# R-IV.369(e): the account's REAL limit is 40,000, read from UW's own 429 body
# and confirmed by x-uw-token-req-limit on every response. This constant said
# 20,000 from the start, so every budget-percentage alert ever fired used the
# wrong denominator — the 50/70/85/90% thresholds fired at 25/35/43/45% of the
# real limit. Early, not late, so nothing was missed; but no reading of "we are
# at 90% of budget" ever meant what it said.
UW_ACCOUNT_LIMIT = 40000

# WHAT THE HUB MAY SPEND is NOT the account limit. Spend on this key that this process did
# not make is real and measured — 23,417 requests on 2026-09-11, ~8,200 projected 2026-09-14 —
# so a reserve is held for consumers this process cannot see or govern.
#
# R-IV.438(a): WHOSE spend that was is no longer attributed to the VPS collector. That host has
# been inactive for months and those processes never ran; the attribution is withdrawn on
# DEF-UW-CLIENT-BYPASS's face. The remaining hypothesis is the key that sat in a tracked file of
# a public repo, rotated 2026-09-17. The reserve stands until a post-rotation session measures
# what is left; if the gap vanishes, this constant is the thing to revisit.
#
# SIZED TO THE TYPICAL, NOT THE WORST CASE — and that is a design decision, not
# an oversight. Observed: 23,417 on 09-11, ~8,200 projected 09-14. A static
# reserve at 23,417 would leave the hub 16,583, below its own measured demand of
# 21,275, and would starve it every day to insure against one.
#
# The worst case is covered by a DIFFERENT mechanism: uw_governor.account_shed()
# reads UW's own account counter and sheds tiers as the account fills, whoever
# filled it. The static reserve buys predictable headroom for a normal day; the
# dynamic gate catches the day the other client returns. Each does the thing it
# is good at, and neither has to be worst-case alone.
UW_FOREIGN_RESERVE = 12000

# Hub-spendable: the account limit less the reserve. The number is deliberately NOT restated
# here -- this line used to say "= 20,000" while the arithmetic gave 28,000 (R-IV.434(d), the
# third comment in this area to outlive its numbers). The arithmetic is the record, and
# test_uw_governor_account asserts it.
DAILY_BUDGET = UW_ACCOUNT_LIMIT - UW_FOREIGN_RESERVE
BUDGET_ALERT_THRESHOLDS = [0.50, 0.70, 0.85, 0.90]  # Alert at each crossing — 90% is CRITICAL ceiling (drops 95% in favor of earlier-firing CRITICAL)

# In-memory stats (reset on deploy)
_stats = {"hits": 0, "misses": 0}


async def _get_redis():
    try:
        from database.redis_client import get_redis_client
        return await get_redis_client()
    except Exception:
        return None


async def cache_get(endpoint_type: str, key: str) -> Optional[Any]:
    """Get cached data. Returns None on miss."""
    redis = await _get_redis()
    if not redis:
        return None
    try:
        cache_key = f"uw:{endpoint_type}:{key}"
        raw = await redis.get(cache_key)
        if raw:
            _stats["hits"] += 1
            return json.loads(raw)
    except Exception as e:
        logger.debug("Cache get failed for %s: %s", key, e)
    _stats["misses"] += 1
    return None


async def cache_set(endpoint_type: str, key: str, data: Any) -> None:
    """Store data in cache with endpoint-specific TTL."""
    redis = await _get_redis()
    if not redis:
        return
    try:
        cache_key = f"uw:{endpoint_type}:{key}"
        ttl = CACHE_TTLS.get(endpoint_type, 300)
        await redis.set(cache_key, json.dumps(data, default=str), ex=ttl)
    except Exception as e:
        logger.debug("Cache set failed for %s: %s", key, e)


def _vendor_day_str() -> str:
    """The VENDOR's day for the counter keys — R-IV.950(b). Resets 20:00 America/New_York,
    DST-aware, whatever timezone the calling machine runs in.

    NOT `date.today()`, which is what every counter key used to use. That is the LOCAL calendar
    date of the calling process, so one budget had three boundaries: UTC on Railway, Mountain on
    a local run, and 20:00 ET in the spend ledger. A local batch at 18:30 MT read the 10-12
    bucket -- already full -- while the app had rolled to 10-13 two and a half hours earlier.

    `uw_spend_ledger.uw_day` is the ONE author of this boundary; this asks it rather than
    restating the rule. Deferred import, as `record` already is below, so no cycle.

    Fails back to the UTC date rather than raising: a counter key that cannot be built would
    take the governor's whole instrument down, and an unmeasured budget must not become an
    outage of its own.
    """
    try:
        from integrations.uw_spend_ledger import uw_day
        return uw_day().isoformat()
    except Exception:                                               # noqa: BLE001
        from datetime import datetime as _dt, timezone as _tz
        return _dt.now(_tz.utc).date().isoformat()


async def increment_daily_counter(caller: str = "untagged") -> int:
    """Increment daily request counter. Returns current count.

    Phase A.4a 2026-05-27: also writes a per-caller hash counter
    `uw:daily_requests_by_caller:{date}` via HINCRBY so the daily total
    can be attributed to specific UW-calling code paths. `caller` is an
    endpoint-grain tag (e.g. "snapshot", "flow_per_expiry", "ohlc")
    passed from each _uw_request call site. Untagged callers bucket as
    "untagged" — that bucket should trend toward zero as tag coverage
    fills in. The legacy global counter (`uw:daily_requests:{date}`) is
    preserved unchanged so /api/uw/health and budget-alert logic keep
    working identically.
    """
    redis = await _get_redis()
    if not redis:
        return 0
    try:
        from datetime import date
        today_str = _vendor_day_str()
        day_key = f"uw:daily_requests:{today_str}"
        caller_key = f"uw:daily_requests_by_caller:{today_str}"
        count = await redis.incr(day_key)
        # Per-caller attribution (Phase A.4a). Failure here must NOT break
        # the global counter / budget alerts — wrap defensively.
        try:
            await redis.hincrby(caller_key, caller, 1)
        except Exception as e:
            logger.debug("HINCRBY for caller %s failed: %s", caller, e)
        # Set expiry on first increment (48h to survive timezone edge)
        if count == 1:
            await redis.expire(day_key, 172800)
            try:
                await redis.expire(caller_key, 172800)
            except Exception:
                pass

        # R-IV.886(e): the DURABLE record, beside the Redis counters and not instead of them.
        # The counters above are the governor's live input -- hot path, cheap, deliberately
        # allowed to vanish so an infra blip never blocks a UW call. Ten days of history wants
        # the opposite properties, so it goes to its own table keyed on the UW DAY (20:00 ET
        # rollover), not on the UTC date these keys use. Failure is swallowed at the callee;
        # the measurement must never be why a request does not go out.
        # R-IV.1582(e): `record_soon`, not `record` -- inside the app this only counts the call
        # and returns; the ledger's drainer writes it on its own connection, so a caller that
        # holds a connection never waits here for a second one.
        try:
            from integrations.uw_spend_ledger import record_soon as _ledger_record
            await _ledger_record(caller)
        except Exception as exc:
            logger.debug("spend ledger not recorded for %s: %s", caller, type(exc).__name__)

        # Budget alerts at multiple thresholds (50/70/85/95%)
        # Use Redis flag per threshold per day to ensure each fires only once.
        for threshold_pct in BUDGET_ALERT_THRESHOLDS:
            threshold_count = int(DAILY_BUDGET * threshold_pct)
            if count >= threshold_count:
                flag_key = f"uw:budget_alert_fired:{today_str}:{int(threshold_pct * 100)}"
                already_fired = await redis.get(flag_key)
                if not already_fired:
                    await redis.setex(flag_key, 172800, "1")  # 48h TTL
                    logger.warning("UW API daily budget at %d%% (%d/%d requests)",
                                   int(threshold_pct * 100), count, DAILY_BUDGET)
                    await _post_budget_alert(count, int(threshold_pct * 100))

        return count
    except Exception:
        return 0


async def increment_429_counter(caller: str = "untagged") -> None:
    """Increment per-caller 429 counter (Phase A.4a instrumentation).

    Best-effort write to `uw:daily_429s_by_caller:{date}` via HINCRBY.
    Failure is silent — 429 attribution is observability, not control flow.
    """
    redis = await _get_redis()
    if not redis:
        return
    try:
        from datetime import date
        today_str = _vendor_day_str()
        key = f"uw:daily_429s_by_caller:{today_str}"
        await redis.hincrby(key, caller, 1)
        # Expire is idempotent in Redis — setting it on every increment is
        # cheap and avoids the "first-increment" coordination from
        # increment_daily_counter (where global INCR returns 1 on cold key).
        await redis.expire(key, 172800)
    except Exception:
        pass


async def get_caller_count_or_none(caller: str) -> Optional[int]:
    """Today's count for one caller, or **None when the counter could not be READ**.

    R-IV.901(c)2. `get_caller_count()` below returns 0 on failure, which makes "this caller has
    made no calls yet" and "Redis is unreachable" the SAME ANSWER. The governor then compares 0
    against a quota, concludes there is room, and fails open to unlimited — so a Redis blip
    removes the ceiling entirely rather than reducing it.

    That is the "instrument that cannot distinguish" fault: the reading is not wrong, it is
    unable to be wrong, because both states produce the same number. This variant separates
    them so the governor can enter a degraded mode instead of an unbounded one. It is a NEW
    function rather than a changed signature, so the existing callers keep their behaviour.
    """
    redis = await _get_redis()
    if not redis:
        return None
    try:
        from datetime import date
        key = f"uw:daily_requests_by_caller:{_vendor_day_str()}"
        v = await redis.hget(key, caller)
        return int(v) if v else 0
    except Exception:
        return None


async def get_caller_count(caller: str) -> int:
    """Today's request count for a single caller tag (B2 governor quota check).

    Single HGET on the per-caller hash maintained by increment_daily_counter.
    Fail-open: returns 0 when Redis is unavailable so the governor never blocks
    a UW call because of an infra blip.
    """
    redis = await _get_redis()
    if not redis:
        return 0
    try:
        from datetime import date
        key = f"uw:daily_requests_by_caller:{_vendor_day_str()}"
        v = await redis.hget(key, caller)
        return int(v) if v else 0
    except Exception:
        return 0


async def get_counts_by_caller() -> dict:
    """Return today's per-caller request + 429 counts.

    Used by `GET /api/uw/health/by_caller` (Phase A.4a). Returns empty
    dicts when Redis is unavailable so the route never errors.
    """
    empty = {"requests_by_caller": {}, "rate_limited_by_caller": {}}
    redis = await _get_redis()
    if not redis:
        return empty
    try:
        from datetime import date
        today_str = _vendor_day_str()
        req_key = f"uw:daily_requests_by_caller:{today_str}"
        err_key = f"uw:daily_429s_by_caller:{today_str}"
        req = await redis.hgetall(req_key) or {}
        err = await redis.hgetall(err_key) or {}

        def _coerce(d: dict) -> dict:
            out = {}
            for k, v in d.items():
                ks = k.decode() if isinstance(k, (bytes, bytearray)) else k
                try:
                    vs = int(v.decode() if isinstance(v, (bytes, bytearray)) else v)
                except (ValueError, TypeError):
                    continue
                out[ks] = vs
            return out

        return {
            "requests_by_caller": _coerce(req),
            "rate_limited_by_caller": _coerce(err),
        }
    except Exception:
        return empty


async def get_daily_count() -> int:
    """Get current daily request count."""
    redis = await _get_redis()
    if not redis:
        return 0
    try:
        # R-IV.950(b): the VENDOR's day, like every other counter key. This one was missed on
        # the first pass because its assignment form differs from the rest -- which is exactly
        # how a budget ends up with two boundaries again.
        day_key = f"uw:daily_requests:{_vendor_day_str()}"
        val = await redis.get(day_key)
        return int(val) if val else 0
    except Exception:
        return 0


def get_cache_stats() -> dict:
    """Return cache hit/miss stats."""
    total = _stats["hits"] + _stats["misses"]
    hit_rate = round(_stats["hits"] / total * 100, 1) if total > 0 else 0
    return {
        "hits": _stats["hits"],
        "misses": _stats["misses"],
        "total": total,
        "hit_rate_pct": hit_rate,
    }


async def _post_budget_alert(count: int, threshold_pct: int) -> None:
    """Post budget alert to Discord webhook with explicit threshold tier."""
    try:
        import os
        import httpx
        webhook = os.getenv("DISCORD_WEBHOOK_SIGNALS", "")
        if not webhook:
            return
        # Severity dispatch — CRITICAL now fires at 90% (was 95%) so Nick has
        # ~2K requests / ~10 min headroom instead of 1K / ~5 min.
        if threshold_pct >= 90:
            emoji = "\U0001F6A8"  # rotating light
            severity = "CRITICAL"
            body = "only ~2K requests remaining — throttle now or expect 429s within ~10 min of normal usage."
        elif threshold_pct >= 85:
            emoji = "\U000026A0\uFE0F"  # warning
            severity = "WARNING"
            body = "only ~3K requests remaining — reduce non-critical calls."
        elif threshold_pct >= 70:
            emoji = "\U0001F4CA"  # bar chart
            severity = "ELEVATED"
            body = "usage is heavier than typical — monitor."
        else:
            emoji = "\U0001F4CB"  # clipboard
            severity = "INFO"
            body = "informational, on track for normal day."
        async with httpx.AsyncClient(timeout=5) as client:
            await client.post(webhook, json={
                "content": f"{emoji} **UW API Budget [{severity}]** — {count}/{DAILY_BUDGET} requests "
                           f"({threshold_pct}% crossed) — {body}"
            })
    except Exception:
        pass
