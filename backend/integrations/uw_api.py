"""
UW (Unusual Whales) API Client — The Great Consolidation

Replaces Polygon equities + Polygon options + UW Discord scraper + FMP
with a single UW API Basic ($150/mo) + yfinance fallback for bars.

Binding conditions from committee review:
1. Circuit breaker: 5 consecutive failures -> 5min cooldown + Discord alert
2. Token bucket rate limiter: 120 req/min
3. Response normalization: output matches polygon_equities.py / polygon_options.py schemas
4. Redis caching with configurable TTL per endpoint type
5. Daily request counter with budget alerts at 50% (INFO), 70% (ELEVATED),
   85% (WARNING), and 90% (CRITICAL) of DAILY_BUDGET (20K on Basic plan).
   Each tier fires at most once per day via Redis-backed de-dup. Alerts
   are observability only — calls continue past 90% until UW returns 429s.
6. Retry with exponential backoff (max 3 retries)
7. Bearer token auth from UW_API_KEY env var
8. Health check via GET /api/uw/health
"""

import asyncio
import functools
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx

from integrations.uw_governor import LIMIT_BODY_MARKER as _GOV_LIMIT_MARKER
from integrations.uw_governor import trip_breaker as _gov_trip_breaker
from integrations.uw_api_cache import (
    cache_get, cache_set, increment_daily_counter, increment_429_counter,
    get_daily_count, get_cache_stats,
)
from utils.vendor_substitution import record_primary, record_substitution
from integrations.uw_governor import (
    precheck as _governor_precheck,
    UWUnavailable,
    is_unavailable,
    describe_block,
    NO_API_KEY as _GOV_NO_API_KEY,
    CIRCUIT_OPEN as _GOV_CIRCUIT_OPEN,
    RATE_LIMITED as _GOV_RATE_LIMITED,
)

logger = logging.getLogger("uw_api")

UW_API_KEY = os.getenv("UW_API_KEY", "")
UW_BASE = "https://api.unusualwhales.com"

# ── Circuit Breaker ──────────────────────────────────────────────
_cb_failures = 0
_cb_open_until = 0.0  # timestamp when circuit re-closes
CB_FAILURE_THRESHOLD = 5
CB_COOLDOWN_SECONDS = 300  # 5 minutes

# ── Token Bucket Rate Limiter ────────────────────────────────────
# B1 (2026-06-16 UW budget rework): burst cap lowered 120 → 60. Refill is
# UNCHANGED at 2.0/sec (120/min sustained) — B1 smooths *bursts*, it does NOT
# change daily pace (that's B2's per-caller quota job). The 60 floor is sized
# so a foreground DAEDALUS options-chain pull (~3-4 UW calls) + a quote is
# never paced even if a background loop is mid-burst; paired with B3 (sector
# loop self-paces at source) so the bucket is a backstop, not the primary
# burst control. Reversible one-constant tighten to 30 if post-deploy
# telemetry still shows bursts breaching 60. See 2026-06-16-uw-budget-rework.
_bucket_tokens = 60.0
_bucket_max = 60.0
_bucket_refill_rate = 2.0  # tokens/sec = 120/min sustained (UNCHANGED — burst-only change)
_bucket_last_refill = time.time()
_bucket_lock = asyncio.Lock()

# ── 429 Counter (Phase A.3 audit instrumentation, 2026-05-22) ────
# Process-lifetime monotonic count of 429 responses observed by _uw_request.
# Snapshotted by callers (e.g. the sector refresh job) to compute per-tick 429
# counts without modifying the wrapper return contract.
_total_429s = 0


def get_total_429s() -> int:
    """Snapshot the lifetime 429 counter. Callers compute deltas across calls."""
    return _total_429s


def _circuit_breaker_open() -> bool:
    """Check if circuit breaker is open (should NOT make requests).

    P1.8 fix 2026-04-28: Reset breaker state once cooldown elapses. Previously
    `_cb_failures` was never zeroed when the cooldown window ended, so the stale
    count (often >>5) caused the very next failure to immediately re-trip the
    breaker. Effect: once tripped, breaker could only recover via process restart.
    """
    global _cb_failures, _cb_open_until
    if _cb_open_until > 0 and time.time() < _cb_open_until:
        return True
    # Cooldown expired (or never opened) -- ensure clean state for next attempt window
    if _cb_open_until > 0:
        _cb_failures = 0
        _cb_open_until = 0.0
    return False


def _record_success():
    global _cb_failures
    _cb_failures = 0


def _record_failure():
    global _cb_failures, _cb_open_until
    _cb_failures += 1
    if _cb_failures >= CB_FAILURE_THRESHOLD:
        _cb_open_until = time.time() + CB_COOLDOWN_SECONDS
        logger.error("UW API CIRCUIT BREAKER OPEN — %d consecutive failures, "
                      "cooling down for %ds", _cb_failures, CB_COOLDOWN_SECONDS)
        asyncio.ensure_future(_post_circuit_breaker_alert())


async def _post_circuit_breaker_alert():
    """Post circuit breaker event to Discord."""
    try:
        webhook = os.getenv("DISCORD_WEBHOOK_SIGNALS", "")
        if not webhook:
            return
        async with httpx.AsyncClient(timeout=5) as client:
            await client.post(webhook, json={
                "content": "**UW API CIRCUIT BREAKER TRIPPED** — 5 consecutive failures. "
                           "Falling back to cached data for 5 minutes."
            })
    except Exception:
        pass


async def _consume_token():
    """Token bucket rate limiter. Blocks until a token is available."""
    global _bucket_tokens, _bucket_last_refill
    async with _bucket_lock:
        now = time.time()
        elapsed = now - _bucket_last_refill
        _bucket_tokens = min(_bucket_max, _bucket_tokens + elapsed * _bucket_refill_rate)
        _bucket_last_refill = now

        if _bucket_tokens < 1:
            wait = (1 - _bucket_tokens) / _bucket_refill_rate
            await asyncio.sleep(wait)
            _bucket_tokens = 0
        else:
            _bucket_tokens -= 1


# ── R-IV.379(c): the ACCOUNT's own counter ───────────────────────────────
# Our per-caller counter measures what THIS PROCESS issued. On 2026-09-11 it read
# 16,583 while UW reported the 40,000 limit hit — so our number was never the
# account's number, and no amount of internal accounting would have shown that.
#
# UW publishes the account's own counter on a 200:
#     x-uw-daily-req-count   requests used today, per UW, ALL clients
#     x-uw-token-req-limit   the account's daily limit
#
# ── CORRECTION, MEASURED 2026-09-17 ─────────────────────────────────────
# This comment used to say "on every response, 200 or 429", and R-IV.441(c) was written
# against that sentence. It is FALSE. A live 429 from /stock-state carries exactly one
# header of interest — `x-request-id` — and no counter and no limit. So an exhausted
# account produces no reading at all: the gate opens because the last reading is old, the
# call goes out, UW refuses it, and nothing about that refusal updates what we know. The
# consequence is recorded rather than assumed away: a 429 IS evidence of exhaustion even
# without a number, so it is stored as its own timestamped fact below and the governor
# backs off on it for a bounded window. Time-bounded, because an evidence-free shed that
# suppresses its own evidence is the latch this whole line of work exists to remove.
REDIS_KEY_UW_429 = "uw:last_429"

#: R-IV.1417(a)3: the day's 429s, SPLIT BY KIND, per UW day (20:00 ET to 20:00 ET).
#:
#: The two mean opposite things. A per-minute/burst 429 is routine -- the rate limiter nearly
#: prevents them and one costs a single call. A `daily_request_limit_hit` means the ACCOUNT has
#: nothing left until 20:00 ET, every caller stops, and it is the single fact that would reopen
#: the question of whether anything besides this hub spends on the key. The existing
#: `uw:daily_429s_by_caller` hash tallies both under one number per caller, so one daily refusal
#: looks like one burst throttle on a busy poller.
#:
#: Keyed on the UW day and not the calendar day: the vendor's budget resets at 20:00 ET, and a
#: calendar count would split one budget across two rows.
REDIS_KEY_UW_429_DAILY_LIMIT = "uw:429_daily_limit"
REDIS_KEY_UW_429_PER_MINUTE = "uw:429_per_minute"
REDIS_429_TTL_S = 72 * 3600


def _uw_day_str() -> str:
    """The UW day this instant belongs to, as YYYY-MM-DD. Falls back to the UTC date."""
    try:
        from integrations.uw_spend_ledger import uw_day
        return uw_day().isoformat()
    except Exception:                                               # noqa: BLE001
        from datetime import datetime as _d, timezone as _tz
        return _d.now(_tz.utc).date().isoformat()


async def _count_429(kind_key: str) -> None:
    """Increment one of the two split 429 counters. Never raises."""
    try:
        from database.redis_client import get_redis_client
        client = await get_redis_client()
        if not client:
            return
        key = "%s:%s" % (kind_key, _uw_day_str())
        await client.incr(key)
        await client.expire(key, REDIS_429_TTL_S)
    except Exception:                                               # noqa: BLE001
        pass
RATE_LIMIT_EVIDENCE_TTL_S = 7200
#
# This is what lets the governor govern the ACCOUNT rather than one process —
# "the account has one budget, so it needs one accountant" (DEF-UW-CLIENT-BYPASS).
# Stored in Redis so it survives a deploy: a counter that resets on restart would
# under-report on exactly the days with the most restarts.
REDIS_KEY_UW_QUOTA = "uw:quota_headers"

#: R-IV.1412(d): what UW sent when it sent NEITHER counter header. Written beside the quota key
#: and surfaced on /health, because the WARNING line it accompanies is among the first a process
#: emits and `railway logs` only serves a tail -- measured tonight, the line was already gone
#: 397 seconds after the deploy. Same 36-hour TTL, so it outlives a deploy.
REDIS_KEY_UW_HEADER_PROBE = "uw:quota_header_probe"


#: R-IV.1412(d): has this process already said which headers UW sends? Once is enough -- the
#: answer does not change within a process, and at ~14,000 calls a day a per-call line would
#: bury the log it is meant to inform.
_QUOTA_HEADER_NAMES_LOGGED = False


async def _capture_quota_headers(resp) -> None:
    """Record UW's own count/limit, and a refusal as its own fact.

    Never raises; never touches the body.
    """
    global _QUOTA_HEADER_NAMES_LOGGED
    try:
        used = resp.headers.get("x-uw-daily-req-count")
        limit = resp.headers.get("x-uw-token-req-limit")
        if used is None and limit is None:
            if resp.status_code == 429:
                await _record_429()
            # R-IV.1412(d): SAY WHAT ARRIVED INSTEAD. Measured 2026-10-24: neither header had
            # appeared for 36+ hours across thousands of calls, so the account shed was failing
            # open continuously and `open:no_header` was the only trace -- a state nobody was
            # reading. Whether UW renamed the counter or stopped sending it is the one question
            # that decides the fix, and the header NAMES answer it.
            #
            # NAMES ONLY, NEVER VALUES. A response's headers can carry things that have no
            # business in a log, and the names alone are sufficient here.
            if not _QUOTA_HEADER_NAMES_LOGGED:
                _QUOTA_HEADER_NAMES_LOGGED = True
                try:
                    names = sorted(set(resp.headers.keys()))
                except Exception:                                   # noqa: BLE001
                    names = []
                logger.warning(
                    "UW sent NEITHER x-uw-daily-req-count NOR x-uw-token-req-limit "
                    "(status %s). The account shed cannot arm without one of them and is "
                    "failing OPEN. Headers present on this response (NAMES ONLY, %d): %s",
                    resp.status_code, len(names), ",".join(names))
                # AND ON THE SURFACE, not only in the log. Best-effort and last: a telemetry
                # write must never fail the call it observes, and must never delay the early
                # return that keeps an unmeasured account failing OPEN.
                try:
                    from database.redis_client import get_redis_client as _grc
                    import json as _pj
                    from datetime import datetime as _pdt, timezone as _ptz
                    _c = await _grc()
                    if _c:
                        await _c.setex(REDIS_KEY_UW_HEADER_PROBE, 36 * 3600, _pj.dumps({
                            "header_names": names,
                            "status": resp.status_code,
                            "at": _pdt.now(_ptz.utc).isoformat(),
                            "note": ("UW sent neither x-uw-daily-req-count nor "
                                     "x-uw-token-req-limit; the account shed cannot arm"),
                        }))
                except Exception:                                   # noqa: BLE001
                    pass
            return
        from database.redis_client import get_redis_client
        client = await get_redis_client()
        if not client:
            return
        import json as _json
        from datetime import datetime as _dt, timezone as _tz
        await client.setex(REDIS_KEY_UW_QUOTA, 36 * 3600, _json.dumps({
            "used": int(used) if used and str(used).isdigit() else None,
            "limit": int(limit) if limit and str(limit).isdigit() else None,
            "at": _dt.now(_tz.utc).isoformat(),
            "status": resp.status_code,
        }))
    except Exception:
        # Telemetry must never fail the call it observes.
        pass


async def _record_429() -> None:
    """Store the refusal itself, with its time. Never raises.

    A 429 carries no counter, so it cannot update `used`. What it does carry is the fact
    that UW turned a request away at a known instant, which is a measurement of the account
    in the only form the vendor offers when it is at its limit.
    """
    try:
        from database.redis_client import get_redis_client
        client = await get_redis_client()
        if not client:
            return
        from datetime import datetime as _dt, timezone as _tz
        await client.setex(REDIS_KEY_UW_429, RATE_LIMIT_EVIDENCE_TTL_S,
                           _dt.now(_tz.utc).isoformat())
    except Exception:
        pass


async def account_quota() -> dict:
    """UW's own numbers plus ours, so the GAP is visible. Never raises.

    The gap is the finding: ours counts what this process issued, UW's counts the
    ACCOUNT. A large difference means another client shares the key — which is not
    otherwise detectable from inside this process.
    """
    out: dict = {"source": "uw_response_headers"}
    try:
        from database.redis_client import get_redis_client
        from integrations.uw_api_cache import get_daily_count
        client = await get_redis_client()
        if client:
            import json as _json
            raw = await client.get(REDIS_KEY_UW_QUOTA)
            if raw:
                out.update(_json.loads(raw))
            last_429 = await client.get(REDIS_KEY_UW_429)
            if last_429:
                out["last_429_at"] = (last_429.decode() if isinstance(last_429, bytes)
                                      else str(last_429))
        try:
            ours = await get_daily_count()
            out["ours_attributed"] = ours
            if isinstance(out.get("used"), int):
                out["unattributed"] = out["used"] - ours
        except Exception:
            pass
        u, l = out.get("used"), out.get("limit")
        if isinstance(u, int) and isinstance(l, int) and l:
            out["remaining"] = l - u
            out["pct_used"] = round(100.0 * u / l, 1)
        if "used" not in out:
            # R-IV.1417(a)1: a SETTLED statement, not a pending one. The old wording was "no
            # UW quota header seen yet this process", which reads as a transient about to
            # clear -- and that is what it meant when a header was still expected. It is not
            # what is true now.
            out["account_shed"] = "INACTIVE"
            out["note"] = (
                "The account-wide shed is INACTIVE and will stay inactive: UW no longer "
                "publishes a daily request counter. Measured 2026-10-24 -- a 200 carries only "
                "x-uw-req-per-minute-remaining and x-uw-req-per-minute-reset, from which a "
                "daily used/limit cannot be formed at any sampling rate. This is not a fault "
                "awaiting a fix. The protection in force is the PER-TAG quota table plus the "
                "12,000 foreign reserve; see `429_today` for the count that would reopen it.")
            #: The last reading the record actually carries, so nobody has to guess how long
            #: this has been true. 2026-09-11 is the account figure uw_api_cache.py:48 cites
            #: (23,417 of 40,000); the probe's first dated observation of the headers' ABSENCE
            #: is the second date.
            out["last_real_account_reading"] = "2026-09-11"
            out["headers_absent_since_observed"] = "2026-10-24T05:52:14Z"
            # WHY there is no reading, where the question is asked. Without this the surface
            # says only that it cannot see the account, and the one fact that would fix it --
            # what UW sends instead -- lives in a log line that has already scrolled away.
            try:
                if client:
                    import json as _pj
                    _probe = await client.get(REDIS_KEY_UW_HEADER_PROBE)
                    if _probe:
                        out["header_probe"] = _pj.loads(_probe)
            except Exception:                                       # noqa: BLE001
                pass
        # R-IV.1417(a)3: the day's 429s, split by kind. This is the count that would reopen
        # the account question, so it sits beside the statement that the shed is inactive
        # rather than in a log.
        try:
            if client:
                day = _uw_day_str()
                dl = await client.get("%s:%s" % (REDIS_KEY_UW_429_DAILY_LIMIT, day))
                pm = await client.get("%s:%s" % (REDIS_KEY_UW_429_PER_MINUTE, day))
                out["429_today"] = {
                    "uw_day": day,
                    "uw_day_basis": "20:00 ET to 20:00 ET, the vendor's own reset",
                    "daily_limit_hit": int(dl) if dl else 0,
                    "per_minute": int(pm) if pm else 0,
                    "note": ("daily_limit_hit > 0 means the ACCOUNT was spent before 20:00 ET "
                             "and is the trigger to reopen R-IV.1412(c); per_minute is routine "
                             "burst throttling and costs one call each"),
                }
        except Exception:                                           # noqa: BLE001
            out["429_today"] = {"error": "unreadable"}
        # R-IV.380(a): the gate's OWN condition. "not shedding" and "cannot see
        # the account" must not read the same from outside.
        try:
            from integrations.uw_governor import gate_state
            out["gate_state"] = gate_state()
        except Exception:
            out["gate_state"] = {"state": "unknown", "detail": "governor unreadable"}
    except Exception as exc:
        out["error"] = type(exc).__name__
    return out


async def _uw_request(path: str, params: dict = None, caller: str = "untagged",
                      status_out: Optional[dict] = None) -> Optional[dict]:
    """
    Core UW API request with circuit breaker, rate limiter, retry, and counting.
    Returns parsed JSON or None on failure.

    `caller` (Phase A.4a 2026-05-27) is an endpoint-grain attribution tag
    propagated to the per-caller Redis hash counter so daily UW load can be
    broken down by code path. Default "untagged" → counter bucket of that
    name; should trend toward zero as tag coverage fills in.

    `status_out` (R-IV.1638(j)): a probe that must record the HTTP status code passes a dict and
    gets `status_out["status"]` = the code UW answered with. Passing one ALSO means ONE attempt,
    no retry, so a probe's call count is exactly its call count. Never holds a body or a key.
    Callers that do not pass it run exactly the code they always ran.
    """
    if not UW_API_KEY:
        logger.debug("UW_API_KEY not set — skipping request")
        return UWUnavailable(_GOV_NO_API_KEY, caller=caller)

    if _circuit_breaker_open():
        logger.warning("UW API circuit breaker open — skipping %s", path)
        return UWUnavailable(_GOV_CIRCUIT_OPEN, caller=caller)

    # B2 governor: per-caller daily quota gate. In observe mode this only logs
    # would-block; in enforce mode it returns a typed sentinel BEFORE consuming
    # a token or hitting UW, protecting foreground headroom (Part D). Falsy
    # sentinel → existing `if not resp:` consumers degrade to cache/fallback.
    _blocked = await _governor_precheck(caller)
    if _blocked is not None:
        return _blocked

    await _consume_token()
    await increment_daily_counter(caller)

    url = f"{UW_BASE}{path}"
    headers = {"Authorization": f"Bearer {UW_API_KEY}", "Accept": "application/json"}

    last_error = None
    for attempt in range(1 if status_out is not None else 3):
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=headers, params=params or {})
                if status_out is not None:
                    status_out["status"] = resp.status_code
                await _capture_quota_headers(resp)
                if resp.status_code == 200:
                    _record_success()
                    return resp.json()
                elif resp.status_code == 429:
                    # Do not retry 429 — our rate limiter should prevent these, and when UW
                    # fires one anyway it means we've hit a tighter per-endpoint or burst limit.
                    # Retrying with backoff would block the caller for 14+ seconds per ticker,
                    # stalling the heatmap and other polling endpoints. Return None immediately
                    # so cached data or fallbacks fire without delay. Do NOT trip the circuit
                    # breaker — a rate limit is not a broken API.
                    global _total_429s
                    _total_429s += 1
                    await increment_429_counter(caller)
                    # B2 / AEGIS: return a typed sentinel, NOT a silent None. A
                    # silent None on throttle is indistinguishable from "no data"
                    # — the fake-healthy pattern that made the 2026-06-16 outage
                    # invisible. Falsy, so existing fallback paths still fire.
                    # R-IV.901(c)3: a BURST limit and the ACCOUNT'S DAILY limit are both 429,
                    # and only the body tells them apart. A burst 429 is routine and must not
                    # stop the hub; `daily_request_limit_hit` means the account has nothing left
                    # until 20:00 ET, so every caller stops. Reading the body is the only way to
                    # know, because the counter header that would have said so is absent.
                    try:
                        _body = (resp.text or "")[:500]
                    except Exception:                               # noqa: BLE001
                        _body = ""
                    # R-IV.1417(a)3: counted where the kind is already known. Splitting it
                    # anywhere else would mean re-reading the body, and the body is the only
                    # thing that distinguishes them.
                    if _GOV_LIMIT_MARKER in _body:
                        await _count_429(REDIS_KEY_UW_429_DAILY_LIMIT)
                    else:
                        await _count_429(REDIS_KEY_UW_429_PER_MINUTE)
                    if _GOV_LIMIT_MARKER in _body:
                        _gov_trip_breaker(_body)
                        logger.error("UW API %s: 429 with %s — the ACCOUNT is at its daily "
                                     "limit; breaker tripped", path, _GOV_LIMIT_MARKER)
                    else:
                        logger.warning("UW API %s: rate limited (429) — returning "
                                       "UWUnavailable(RATE_LIMITED)", path)
                    return UWUnavailable(_GOV_RATE_LIMITED, caller=caller)
                else:
                    logger.error("UW API %s: HTTP %d — %s", path, resp.status_code, resp.text[:200])
                    _record_failure()
                    return None
        except Exception as e:
            last_error = e
            wait = 2 ** attempt
            logger.warning("UW API %s attempt %d failed: %s (retry in %ds)",
                           path, attempt + 1, e, wait)
            if status_out is None:
                await asyncio.sleep(wait)

    logger.error("UW API %s failed after 3 retries: %s", path, last_error)
    _record_failure()
    return None


# ═════════════════════════════════════════════════════════════════
# NORMALIZED API FUNCTIONS
# Output schemas match polygon_equities.py and polygon_options.py
# ═════════════════════════════════════════════════════════════════


def _bar_date(bar: Dict[str, Any]) -> str:
    """The session date of a UW bar, as a sortable string.

    `date` is the real field; `start_time` is accepted only so a future schema
    change cannot silently reorder every bar. A bar with neither sorts first,
    which keeps it away from the [-1] "most recent" slot that callers read.
    """
    v = bar.get("date") or bar.get("start_time") or ""
    return str(v)


async def get_ohlc(
    ticker: str,
    candle_size: str = "1d",
    lookback_days: int = 30,
    *,
    caller: str,
    name_failures: bool = False,
) -> Optional[List[Dict[str, Any]]]:
    """Fetch OHLC bars from UW `/api/stock/{ticker}/ohlc/{candle_size}`.

    name_failures (R-IV.1595(c), build 12): when True, a FAILED call returns the governor's
    falsy UWUnavailable sentinel with a reason -- UPSTREAM_ERROR (an HTTP error or a timeout;
    `_uw_request` returns None for both and logs which) or NO_DATA_KEY (UW answered without a
    data list) -- instead of None, so a caller can tell a failure from a real empty list (which
    comes back as the empty list it is). OFF by default: the sector refresh reads any
    sentinel as "quota blocked" and keeps its last-good cells, and `get_daily_bars_uw` passes a
    sentinel upward, so turning it on for them would change what they do. Only the chart
    indicators ask for it.

    Returns the UW bars list SORTED ASCENDING BY SESSION DATE, so bars[-1] is
    the most recent bar. UW itself serves them newest-first; do not rely on the
    vendor's order anywhere.

    Each bar carries keys: open, high, low, close, total_volume, volume,
    `date`, market_time ('pr'/'r'/'po' for pre/regular/post sessions).
    There is NO `start_time` key — an earlier version of this docstring said
    there was, and three call sites believed it: one sorted by
    `b.get("start_time") or ""` (every key equal, so a no-op that left the bars
    descending) and one skipped every bar that lacked it, which is the "UW
    returned no regular-session bar" symptom, misdiagnosed as a vendor outage.
    Verified against the live cache 2026-09-23: keys are exactly
    ['close','date','high','low','market_time','open','total_volume','volume'].

    Schema is not normalized to the Polygon-shaped get_bars() response — callers
    that already work with the UW shape should use this.

    candle_size: any UW-supported candle ('1m', '5m', '15m', '30m', '1h', '1d',
        '1w', '1mo'). Defaults to daily.
    lookback_days: passed to UW as a `date_from` query (today − lookback_days).
        UW caps result size by candle; for daily candles 30 sessions is well
        within budget.

    Caching: 60s TTL via the 'ohlc' category; the sector constituent refresh
    job rewrites the cache faster than the TTL so popup reads always hit warm
    data.
    """
    symbol = ticker.upper()
    cache_key = f"{symbol}|{candle_size}|{lookback_days}"
    cached = await cache_get("ohlc", cache_key)
    if cached is not None:
        # Also sorted on the way out: entries written before this ordering
        # existed are still in Redis for the rest of their TTL, and returning
        # them in vendor order would keep serving the defect after the deploy.
        return sorted(cached, key=_bar_date) if isinstance(cached, list) else cached

    params: Dict[str, Any] = {}
    if lookback_days and lookback_days > 0:
        date_from = (date.today() - timedelta(days=int(lookback_days))).isoformat()
        params["date_from"] = date_from

    resp = await _uw_request(
        f"/api/stock/{symbol}/ohlc/{candle_size}",
        params=params or None,
        caller=caller,
    )
    # B3: propagate the governor sentinel so quota-aware consumers (sector
    # refresh) can distinguish "quota-blocked" from "genuine no-data" and skip
    # the cache write — preserving last-good + its timestamp so the heatmap
    # renders visible staleness instead of faking fresh.
    if isinstance(resp, UWUnavailable):
        return resp
    if not resp or "data" not in resp:
        if name_failures:
            return UWUnavailable(
                "UPSTREAM_ERROR" if resp is None else "NO_DATA_KEY", caller=caller,
                detail=("the call failed: an HTTP error or a timeout" if resp is None
                        else "UW answered without a data list"))
        return None

    bars = resp["data"]
    if not isinstance(bars, list):
        if name_failures:
            return UWUnavailable("NO_DATA_KEY", caller=caller,
                                 detail="UW's data field is not a list")
        return None

    # Sort at source, ascending by session date. UW serves bars NEWEST-FIRST, and
    # every positional consumer in this repo was written for the ascending
    # yfinance/Polygon convention, so each one silently read the wrong end:
    # _get_regular_session_change took reg[-1]/reg[-2] and got 2025-09-23/24,
    # publishing SPY 663.21 +0.32% while SPY was 768.93 -0.55% (2026-09-23).
    # Ordering the bars once, here, is what makes [-1] mean "most recent"
    # everywhere downstream instead of each caller re-deriving it (and getting
    # it wrong). See also the crypto twin of this landmine in fetch_crypto_ohlc.
    bars = sorted(bars, key=_bar_date)

    # R-IV.1595(c): AN EMPTY LIST IS NOT CACHED. A one-off empty answer from UW used to be
    # served from the cache for the whole TTL, so two pulls minutes apart both said "no bars".
    if bars:
        await cache_set("ohlc", cache_key, bars)
    return bars


async def get_technical_indicator(
    ticker: str,
    function: str = "RSI",
    lookback: int = 14,
) -> Optional[Dict[str, Any]]:
    """Fetch a technical indicator from UW `/api/stock/{ticker}/technical-indicator/{function}`.

    function: indicator name — currently supported: 'RSI'. UW exposes additional
        functions (MACD, EMA, SMA, etc.) but only RSI is consumed by callers
        today; expand the supported set as new consumers come online.
    lookback: indicator period (e.g. RSI(14) → lookback=14). Passed to UW as the
        `length` query parameter.

    Returns the UW response's `data` payload as-is. For RSI this is typically a
    dict with at minimum an `rsi` field (0-100); callers should be resilient to
    missing keys. Dropped fields (relative to a hypothetical full UW response):
    none enforced here — passthrough preserves whatever UW returns under `data`.

    Caching: 60s TTL via the 'technical_indicator' category.
    """
    symbol = ticker.upper()
    fn = function.upper()
    cache_key = f"{symbol}|{fn}|{lookback}"
    cached = await cache_get("technical_indicator", cache_key)
    if cached is not None:
        return cached

    params: Dict[str, Any] = {}
    if lookback:
        params["length"] = int(lookback)

    resp = await _uw_request(
        f"/api/stock/{symbol}/technical-indicator/{fn}",
        params=params or None,
        caller="technical_indicator",
    )
    # B3: propagate the governor sentinel (see get_ohlc) so the sector refresh
    # skips the cache write on quota-block rather than blanking RSI cells.
    if isinstance(resp, UWUnavailable):
        return resp
    if not resp or "data" not in resp:
        return None

    payload = resp["data"]
    await cache_set("technical_indicator", cache_key, payload)
    return payload


async def _get_regular_session_change(ticker: str) -> Optional[Dict[str, Any]]:
    """Compute today's regular-session daily change from UW OHLC bars.

    P1.10 fix 2026-04-28: UW's /stock-state endpoint returns prev_close/close
    fields whose meaning shifts based on the current market session — during
    post-market, prev_close rolls forward to today's regular close and close
    becomes the post-market last trade, producing a bogus "+0.46%" reading
    when XLK was actually -1.69% on the day.

    /api/stock/{ticker}/ohlc/1d returns one bar per session per day tagged with
    market_time ('pr', 'r', 'po'). Taking the last two bars where market_time
    == 'r' gives a session-invariant daily change calculation that's correct
    pre-market, regular hours, post-market, and overnight.

    2026-05-22: refactored to route through the public get_ohlc() wrapper so
    the OHLC endpoint has a single canonical entry point shared with the
    sector constituent refresh job.

    Returns dict with today_close, prev_close, change, change_pct, today_open,
    today_high, today_low, today_volume — or None if data unavailable.
    """
    cache_key = f"{ticker.upper()}:reg_change"
    cached = await cache_get("quote", cache_key)
    if cached is not None:
        return cached

    bars = await get_ohlc(ticker, "1d", lookback_days=10, caller="ohlc_quote")
    if not bars:
        return None

    # Filter to regular-session bars only ('r'), preserve order
    regular_bars = [b for b in bars if b.get("market_time") == "r"]
    if len(regular_bars) < 2:
        logger.warning("UW ohlc/1d returned <2 regular-session bars for %s", ticker)
        return None

    def _f(v):
        try:
            return float(v) if v is not None else None
        except (ValueError, TypeError):
            return None

    # get_ohlc() sorts ascending, so [-1] is the newest session. The dates are
    # checked anyway and carried into the result: this is the surface that
    # published a year-old bar as today's index level, and the thing that made
    # it invisible was that no date was ever looked at, let alone reported.
    today = regular_bars[-1]
    prev = regular_bars[-2]
    today_date, prev_date = _bar_date(today), _bar_date(prev)
    if today_date <= prev_date:
        logger.warning("UW ohlc/1d bars for %s are not ascending (%s <= %s) — refusing "
                       "to compute a change from them", ticker, today_date, prev_date)
        return None

    today_close = _f(today.get("close"))
    prev_close = _f(prev.get("close"))
    if today_close is None or prev_close is None or prev_close == 0:
        return None

    change = today_close - prev_close
    change_pct = (change / prev_close) * 100

    result = {
        "today_close": today_close,
        "today_open": _f(today.get("open")),
        "today_high": _f(today.get("high")),
        "today_low": _f(today.get("low")),
        "today_volume": today.get("total_volume") or today.get("volume"),
        "prev_close": prev_close,
        "change": change,
        "change_pct": change_pct,
        "today_date": today_date,
        "prev_date": prev_date,
    }
    await cache_set("quote", cache_key, result)
    return result


async def _get_info_cached_long(ticker: str) -> Dict[str, Any]:
    """
    Get UW /info data with 24h cache. Returns empty dict on failure (non-critical).

    P1.6 fix 2026-04-28: Info data is static metadata (beta, sector, marketcap_size,
    has_options) that changes quarterly at most. Calling it every 15s as part of
    every quote fetch wasted UW rate limit capacity, tripped circuit breaker, and
    cascaded into the heatmap fallback path serving stale yfinance bars.
    """
    cached = await cache_get("info", ticker.upper())
    if cached is not None:
        return cached

    resp = await _uw_request(f"/api/stock/{ticker.upper()}/info", caller="stock_info")
    if resp and "data" in resp:
        info = resp["data"]
        await cache_set("info", ticker.upper(), info)
        return info
    # Don't cache empty results — let next call retry
    return {}


async def get_snapshot(ticker: str, *, caller: str = "snapshot") -> Optional[Dict[str, Any]]:
    """
    Get latest snapshot for a ticker. Matches polygon_equities.get_snapshot() schema:
    {ticker, day: {o, h, l, c, v}, prevDay: {o, h, l, c, v}, lastTrade: {p, s, t}, ...}

    P1.5 HOTFIX 2026-04-28: Replaced yfinance with UW /state endpoint for live OHLCV.
    P1.6 HOTFIX 2026-04-28: /info call now uses 24h cache + tolerates failure.
    Previously the dual-call pattern was tripping the UW rate limiter (120/min),
    opening the circuit breaker, and degrading sector heatmap to stale yfinance bars.
    """
    cached = await cache_get("quote", ticker.upper())
    if cached:
        return cached

    # State is the critical path — direct call, no fallback acceptable
    # P1.9 fix 2026-04-28: endpoint is /stock-state not /state. Prior commit 6262f54
    # introduced the wrong path (UW MCP tool is named stock_state, but the REST URL
    # uses kebab-case). UW returned 404 on every call, tripping the circuit breaker
    # and degrading the heatmap to stale fallback data. Validated against api_spec.yaml.
    # R-IV.1058(b): the caller tag is a PARAMETER now, defaulting to "snapshot" so every
    # existing consumer is unchanged. It exists because `hermes_session_poll` shared this tag
    # and spent it out mid-session, blocking MTM, quote and the macro strip along with itself.
    # The Redis cache key is deliberately NOT tagged -- all consumers still share one cached
    # quote, which is what keeps the total call count down; only the ATTRIBUTION splits.
    state_resp = await _uw_request(f"/api/stock/{ticker.upper()}/stock-state", caller=caller)
    # The governor's sentinel is PROPAGATED, not collapsed (same contract as get_ohlc and
    # technical_indicator): it is falsy, so every `if snap:` consumer behaves as before, and a
    # consumer that wants to say WHY it is falling back can now read the cause instead of
    # reporting "unavailable" for a call that was never issued.
    if isinstance(state_resp, UWUnavailable):
        logger.warning("UW state BLOCKED for %s (%s) — returning the governor's sentinel",
                       ticker, state_resp.reason)
        return state_resp
    if not state_resp or "data" not in state_resp:
        logger.warning("UW state unavailable for %s — returning None", ticker)
        return None

    state = state_resp["data"]

    # Info is metadata — separately cached with long TTL (24h)
    # If unavailable for any reason, snapshot still works with empty info
    info = await _get_info_cached_long(ticker)

    # UW /stock-state returns numeric values as strings — parse safely
    def _f(v):
        try:
            return float(v) if v is not None else None
        except (ValueError, TypeError):
            return None

    # P1.10 fix 2026-04-28: /stock-state's prev_close and close fields shift
    # meaning across market sessions (pre/regular/post). Computing daily change
    # from those produces wrong numbers outside regular hours. Pull regular-
    # session bars from /ohlc/1d for daily-change math; keep state.close as the
    # live last-trade price. See _get_regular_session_change() for details.
    state_close = _f(state.get("close"))  # live last trade, all sessions
    reg = await _get_regular_session_change(ticker)

    if reg is not None:
        # Regular-session bars available — use them for daily change math
        day_close = reg["today_close"]
        prev_close = reg["prev_close"]
        change = reg["change"]
        change_pct = reg["change_pct"]
        day_open = reg["today_open"]
        day_high = reg["today_high"]
        day_low = reg["today_low"]
        day_volume = reg["today_volume"]
    else:
        # Fallback: OHLC bars unavailable, use state fields (only correct
        # during regular hours, but better than nothing)
        logger.warning("UW ohlc/1d unavailable for %s — falling back to /stock-state fields", ticker)
        day_close = state_close
        prev_close = _f(state.get("prev_close"))
        change = (day_close - prev_close) if (day_close is not None and prev_close is not None) else None
        change_pct = (change / prev_close * 100) if (change is not None and prev_close) else None
        day_open = _f(state.get("open"))
        day_high = _f(state.get("high"))
        day_low = _f(state.get("low"))
        day_volume = state.get("total_volume") or state.get("volume")

    result = {
        "ticker": ticker.upper(),
        "day": {
            "o": day_open,
            "h": day_high,
            "l": day_low,
            "c": day_close,        # today's regular-session close
            "v": day_volume,
        },
        "prevDay": {
            "c": prev_close,       # yesterday's regular-session close
        },
        "lastTrade": {
            "p": state_close,      # live last trade (post-market aware)
        },
        "todaysChange": change,           # regular-session daily change
        "todaysChangePerc": change_pct,   # regular-session daily change %
        # Extra UW fields from /info (may be empty if /info unavailable)
        "beta": _safe_float(info.get("beta")),
        "sector": info.get("sector"),
        "full_name": info.get("full_name"),
        "marketcap_size": info.get("marketcap_size"),
        "has_options": info.get("has_options"),
    }

    await cache_set("quote", ticker.upper(), result)
    return result


async def _get_bars_via_uw(
    ticker: str,
    from_date: Optional[str],
    to_date: Optional[str],
) -> Optional[List[Dict[str, Any]]]:
    """Fetch daily bars from UW /ohlc/1d, translate to Polygon shape.

    Phase B 2026-05-24: routes the `get_bars()` daily path through the
    existing `get_ohlc()` wrapper (Phase A). Filters to regular-session
    bars (`market_time == "r"`) to match yfinance's `interval="1d"`
    semantic — one bar per regular trading session, no pre/post-market.
    """
    today = date.today()
    if from_date:
        try:
            from_dt = date.fromisoformat(str(from_date)[:10])
            lookback = max(7, (today - from_dt).days + 5)  # +5 day buffer
        except (ValueError, TypeError):
            lookback = 60
    else:
        lookback = 60  # matches _fetch_yfinance_bars() default window
    lookback = min(lookback, 730)  # 2-year cap; revisit if a consumer needs more

    raw = await get_ohlc(ticker, "1d", lookback_days=lookback, caller="ohlc_bars")
    if is_unavailable(raw):
        return raw          # the governor's block, with its reason — not "UW had no data"
    if not raw:
        return None

    bars_out: List[Dict[str, Any]] = []
    for b in raw:
        if b.get("market_time") != "r":
            continue
        try:
            o = float(b["open"])
            h = float(b["high"])
            l = float(b["low"])
            c = float(b["close"])
        except (TypeError, ValueError, KeyError):
            continue
        v_raw = b.get("total_volume") or b.get("volume") or 0
        try:
            v = int(v_raw)
        except (TypeError, ValueError):
            v = 0
        # The session stamp is `date` ('2026-09-23'); `start_time` does not exist
        # on a UW bar. Reading only `start_time` meant ts_ms was always None and
        # EVERY bar hit the `continue` below — the function returned [] for every
        # ticker, every time, and that empty list was read as "UW has no
        # regular-session bar" rather than as the key-name bug it is.
        ts_ms: Optional[int] = None
        stamp = b.get("date") or b.get("start_time")
        if stamp:
            s = str(stamp)
            try:
                if len(s) == 10:  # a bare session date -> midnight UTC
                    dt = datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
                else:
                    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                ts_ms = int(dt.timestamp() * 1000)
            except (ValueError, TypeError):
                pass
        if ts_ms is None:
            continue  # downstream consumers require `t`; skip unparseable
        bars_out.append({
            "o": o,
            "h": h,
            "l": l,
            "c": c,
            "v": v,
            "vw": None,  # UW daily bars don't expose vwap (matches yfinance)
            "t": ts_ms,
            "n": None,   # UW daily bars don't expose trade count
        })

    # Apply requested date range post-translation. UW returns bars from
    # today - lookback_days onward; we slice to the explicit window when given.
    if from_date or to_date:
        try:
            from_ms = (
                int(datetime.fromisoformat(str(from_date)[:10]).timestamp() * 1000)
                if from_date else None
            )
            to_ms = (
                int(datetime.fromisoformat(str(to_date)[:10]).timestamp() * 1000)
                if to_date else None
            )
            bars_out = [
                b for b in bars_out
                if (from_ms is None or b["t"] >= from_ms)
                and (to_ms is None or b["t"] <= to_ms + 86_400_000)  # inclusive end
            ]
        except (ValueError, TypeError):
            pass  # if date parsing fails, return the unfiltered set

    return bars_out


# ── DEF-BARS-NO-PROVENANCE (R-IV.108(a)) ─────────────────────────────
# get_bars determines its provider at each of three return points and was
# discarding it, so a consumer could not tell a UW series from a yfinance one.
# The two disagree by adjustment convention, which makes an unlabelled series
# unusable for a benchmark arm (P10: never mix providers inside one test).
# Stamped per bar, not per call: the list shape is unchanged, existing
# `if not bars:` consumers are untouched, the value survives JSON serialisation
# through /api/market/bars/ for free, and a stitched series would show its seam.
PROVIDER_UW = "uw"
PROVIDER_YFINANCE = "yfinance"


def _tag_provider(bars, provider):
    """Stamp provenance on each bar dict. Returns `bars` unchanged otherwise."""
    if not bars:
        return bars
    for b in bars:
        if isinstance(b, dict):
            b["provider"] = provider
    return bars


async def get_splits_yfinance(ticker: str, from_date: str, to_date: str) -> Dict[str, float]:
    """The vendor's split calendar for a window — Amendment 5(a), R-IV.647(c).

    `{ex_date_iso: ratio}`, ratio being new-per-old. yfinance only, no UW endpoint and so
    no governor spend, same as the bars leg this sits beside.

    SEPARATE FROM THE BARS CALL ON PURPOSE. The bars path returns a flat list with a fixed
    key set that several consumers read positionally; widening it to carry actions would
    change a shape those consumers rely on. An empty dict means "no split in the window",
    which is the common case; a vendor failure also returns empty and LOGS, because a split
    nobody could read must not quietly become "no split" -- the caller records the ratio it
    used so a grade carries its own provenance.
    """
    loop = asyncio.get_event_loop()

    def _fetch() -> Dict[str, float]:
        import pandas as pd  # noqa: F401
        import yfinance as yf

        out: Dict[str, float] = {}
        t = yf.Ticker(ticker)
        sp = t.splits
        if sp is None or len(sp) == 0:
            return out
        for idx, val in sp.items():
            try:
                d = idx.date().isoformat()
                v = float(val)
            except Exception:
                continue
            if from_date <= d <= to_date and v > 0:
                out[d] = v
        return out

    try:
        return await loop.run_in_executor(None, _fetch)
    except Exception as e:  # noqa: BLE001
        logger.error("yfinance splits failed for %s (%s..%s): %s — a grade must not read "
                     "this as 'no split'", ticker, from_date, to_date, e)
        return {}


async def get_bars_yfinance(
    ticker: str,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    *,
    auto_adjust: bool,
) -> Optional[List[Dict[str, Any]]]:
    """The yfinance leg of get_bars(), on its own — NO UW round-trip.

    Exists for callers that have ALREADY established UW has nothing for this
    ticker and must not pay for asking twice. The Triton grader is the first:
    `triton_shadow_common.fetch_r_close_index()` tries UW under its own governor
    caller, and when that yields no regular-session bar it needs the net WITHOUT
    re-entering UW.

    WHY NOT JUST CALL get_bars(): its UW leg runs under `caller="ohlc_bars"`
    (`_get_bars_via_uw`, :537). Triton is deliberately isolated from that budget
    — see triton_shadow_common's module docstring — so routing Triton's fallback
    through get_bars() would make Triton ride the exact caller it was built to
    avoid, and would re-issue the query that just came back empty.

    Same return shape and the same `provider` stamp as get_bars().
    """
    # THE BASIS IS PART OF THE KEY (R-IV.647(c)). Without it, an adjusted series cached by
    # one caller is served to a caller that asked for an unadjusted one -- the same mismatch
    # this change exists to remove, arriving through the cache instead of the default.
    cache_key = f"yf|{ticker}|{from_date}|{to_date}|aa={int(bool(auto_adjust))}"
    cached = await cache_get("quote", cache_key)
    if cached:
        return cached
    try:
        loop = asyncio.get_event_loop()
        # R-IV.647(c): the grading leg reads the PRICE-RETURN basis, dividend-unadjusted,
        # because its entry is a raw fire-time price.
        bars = await loop.run_in_executor(
            None, functools.partial(_fetch_yfinance_bars, ticker, from_date, to_date,
                                    auto_adjust=auto_adjust))
    except Exception as e:
        logger.error("yfinance-only bars failed for %s: %s", ticker, e)
        return None
    if bars:
        bars = _tag_provider(bars, PROVIDER_YFINANCE)
        await cache_set("quote", cache_key, bars)
    return bars


async def get_bars(
    ticker: str,
    multiplier: int = 1,
    timespan: str = "day",
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """
    Fetch OHLCV bars. Phase B 2026-05-24: UW `/api/stock/{ticker}/ohlc/1d`
    is the primary source for daily bars; yfinance remains as fallback and
    as the primary path for indices/breadth UW does not cover (`^VIX`,
    `^GSPC`, `^ADVN`, `^DECLN`).

    Matches polygon_equities.get_bars() schema:
        List of dicts with keys: o, h, l, c, v, vw, t, n
    plus `provider` ("uw" | "yfinance") per DEF-BARS-NO-PROVENANCE. Cached
    series carry the provider they were fetched under.
    """
    cache_key = f"{ticker}|{multiplier}|{timespan}|{from_date}|{to_date}"
    cached = await cache_get("quote", cache_key)
    if cached:
        return cached

    # UW path: daily only, and only for tickers UW carries. Yahoo-style
    # indices/breadth (`^VIX`, `^GSPC`, `^ADVN`, `^DECLN`, ...) are not in
    # UW's universe — skip the doomed round-trip and let yfinance handle
    # them. Sub-daily timespans (intraday) also fall through to yfinance;
    # no current consumer asks for sub-daily, but this preserves the
    # existing public contract for any future caller.
    if timespan == "day" and not ticker.startswith("^"):
        try:
            bars = await _get_bars_via_uw(ticker, from_date, to_date)
        except Exception as e:
            logger.warning("UW get_bars path raised for %s: %s — falling back to yfinance", ticker, e)
            bars = None
        if bars:
            bars = _tag_provider(bars, PROVIDER_UW)
            await cache_set("quote", cache_key, bars)
            record_primary("uw_api.get_bars", PROVIDER_UW)
            return bars
        # R-IV.433(c): announced — and the announcement names WHICH of two different things
        # happened (conventions #18). "We never asked" and "they had nothing" have different
        # causes and different remedies: a governor block is our own control flow and clears
        # when quota does, while an empty 200 is a vendor answer about this ticker. Reporting
        # both as "unavailable or empty" is how a substituting process looks identical to a
        # blocked one on /health, which was the live reading on 2026-09-17.
        if is_unavailable(bars):
            reason = f"uw /ohlc/1d {describe_block(bars)}"
        else:
            reason = "uw /ohlc/1d returned no regular-session bar"
        logger.info("%s for %s — falling back to yfinance", reason, ticker)
        record_substitution("uw_api.get_bars", PROVIDER_UW, PROVIDER_YFINANCE, reason, ticker)

    try:
        loop = asyncio.get_event_loop()
        # auto_adjust=True preserves this path's existing behaviour exactly -- it was the
        # library default -- but STATES it, so the next default change cannot move it.
        bars = await loop.run_in_executor(
            None, functools.partial(_fetch_yfinance_bars, ticker, from_date, to_date,
                                    auto_adjust=True))
        if bars:
            bars = _tag_provider(bars, PROVIDER_YFINANCE)
            await cache_set("quote", cache_key, bars)
        return bars
    except Exception as e:
        logger.error("yfinance bars fallback failed for %s: %s", ticker, e)
        return None


async def get_bars_as_dataframe(ticker: str, days: int = 30):
    """Matches polygon_equities.get_bars_as_dataframe() — returns pandas DataFrame."""
    import pandas as pd
    today = date.today()
    from_date = (today - timedelta(days=int(days * 1.6) + 5)).isoformat()
    to_date = today.isoformat()

    bars = await get_bars(ticker, 1, "day", from_date, to_date)
    if not bars:
        return None

    rows = []
    timestamps = []
    for bar in bars:
        ts = bar.get("t")
        if ts is None:
            continue
        timestamps.append(pd.Timestamp(ts, unit="ms"))
        rows.append({
            "open": bar.get("o"),
            "high": bar.get("h"),
            "low": bar.get("l"),
            "close": bar.get("c"),
            "volume": bar.get("v"),
        })

    if not rows:
        return None

    df = pd.DataFrame(rows, index=timestamps[:len(rows)])
    df.index.name = "Date"
    if len(df) > days:
        df = df.iloc[-days:]
    # The per-bar `provider` stamp does not survive into numeric columns, and dropping it here
    # is what let a caller conclude "uw" from the mere existence of a frame. It travels in
    # attrs instead: no column added, no consumer's shape changed, and the one question that
    # matters -- who actually served these bars -- is answerable at the other end.
    df.attrs["provider"] = frame_provider_of(bars)
    return df


def frame_provider_of(bars) -> Optional[str]:
    """The provider stamped on a bar list, or None when it is mixed or absent."""
    seen = {b.get("provider") for b in bars if isinstance(b, dict)}
    seen.discard(None)
    return seen.pop() if len(seen) == 1 else None


def frame_provider(df) -> Optional[str]:
    """Who served this frame, per its own stamp. None when it does not say."""
    try:
        return df.attrs.get("provider")
    except Exception:
        return None


async def get_previous_close(ticker: str) -> Optional[Dict[str, Any]]:
    """Matches polygon_equities.get_previous_close() schema."""
    bars = await get_bars(ticker, 1, "day")
    if not bars or len(bars) < 2:
        return None
    prev = bars[-2]
    return {
        "results": [{
            "T": ticker.upper(),
            "o": prev["o"], "h": prev["h"], "l": prev["l"],
            "c": prev["c"], "v": prev["v"], "t": prev["t"],
        }]
    }


async def get_options_snapshot(
    underlying: str,
    expiration_date: Optional[str] = None,
    strike_gte: Optional[float] = None,
    strike_lte: Optional[float] = None,
    contract_type: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """
    Fetch options chain. Matches polygon_options.get_options_snapshot() schema:
    List of contract dicts with: details, greeks, day, last_quote, implied_volatility, etc.
    """
    cache_key = f"{underlying}|{expiration_date}|{strike_gte}|{strike_lte}|{contract_type}"
    cached = await cache_get("option_contracts", cache_key)
    if cached:
        return cached

    # P2.0 fix 2026-04-28: UW limits this endpoint to 500 results per call.
    # For tickers with many expirations (SMH, SPY, IWM, TSLA, etc.) the 500-cap
    # cuts off the specific expiry/strike combos the position pricer needs,
    # producing null current_price for every option position. Push native
    # expiry/option_type filters down to UW so the response stays under cap and
    # always contains the strikes we need. Strike range filters (strike_gte/lte)
    # are not native UW params and remain client-side post-filters below.
    params: Dict[str, Any] = {}
    if expiration_date:
        params["expiry"] = str(expiration_date)[:10]
    if contract_type:
        params["option_type"] = contract_type

    data = await _uw_request(
        f"/api/stock/{underlying.upper()}/option-contracts",
        params=params or None,
        caller="option_contracts",
    )
    if not data or "data" not in data:
        return None

    uw_contracts = data["data"]
    normalized = []

    for c in uw_contracts:
        sym = c.get("option_symbol", "")
        # Parse option symbol: SPY260413P00679000
        parsed = _parse_option_symbol(sym)
        if not parsed:
            continue

        c_type = parsed["type"]
        c_strike = parsed["strike"]
        c_expiry = parsed["expiry"]

        # Apply filters
        if expiration_date and c_expiry != str(expiration_date)[:10]:
            continue
        if contract_type and c_type != contract_type:
            continue
        if strike_gte is not None and c_strike < strike_gte:
            continue
        if strike_lte is not None and c_strike > strike_lte:
            continue

        # Normalize to Polygon schema
        nbbo_bid = _safe_float(c.get("nbbo_bid"))
        nbbo_ask = _safe_float(c.get("nbbo_ask"))
        last_price = _safe_float(c.get("last_price"))
        iv = _safe_float(c.get("implied_volatility"))

        normalized.append({
            "details": {
                "contract_type": c_type,
                "strike_price": c_strike,
                "expiration_date": c_expiry,
                "ticker": sym,
            },
            "day": {
                "close": last_price,
                "volume": c.get("volume", 0),
                "open_interest": c.get("open_interest", 0),
                "vwap": _safe_float(c.get("avg_price")),
            },
            "last_quote": {
                "bid": nbbo_bid,
                "ask": nbbo_ask,
            },
            "last_trade": {
                "price": last_price,
            },
            "greeks": {
                "delta": _safe_float(c.get("delta")),
                "gamma": _safe_float(c.get("gamma")),
                "theta": _safe_float(c.get("theta")),
                "vega": _safe_float(c.get("vega")),
            },
            "implied_volatility": iv,
            "open_interest": c.get("open_interest", 0),
        })

    await cache_set("option_contracts", cache_key, normalized)
    return normalized


async def get_flow_recent(ticker: str) -> Optional[List[Dict[str, Any]]]:
    """Fetch recent individual options flow orders for a ticker (order-level records)."""
    cached = await cache_get("flow_recent", ticker.upper())
    if cached:
        return cached

    data = await _uw_request(f"/api/stock/{ticker.upper()}/flow-recent", caller="flow_recent")
    if not data:
        return None

    # UW returns list directly (not wrapped in "data")
    flow = data if isinstance(data, list) else data.get("data", data)
    await cache_set("flow_recent", ticker.upper(), flow)
    return flow


async def get_flow_alerts(
    min_premium: int = 250000,
    is_ask_side: bool = True,
    is_sweep: bool = True,
    newer_than: Optional[str] = None,
    caller: str = "triton_flow_shadow",
) -> Optional[List[Dict[str, Any]]]:
    """Market-wide whale flow alerts — UW /api/option-trades/flow-alerts.

    ONE call regardless of universe size (server-side filters). NOT cached — the
    Triton shadow poller streams fresh each tick with a `newer_than` cursor.
    Governor `caller` defaults to the Triton BACKGROUND tag so it never competes
    with the committee's FOREGROUND path. Returns the alert list, or None
    (falsy UWUnavailable sentinel on quota/circuit block also returns None).
    """
    params: Dict[str, Any] = {"min_premium": int(min_premium)}
    if is_ask_side:
        params["is_ask_side"] = "true"
    if is_sweep:
        params["is_sweep"] = "true"
    if newer_than:
        params["newer_than"] = newer_than

    data = await _uw_request("/api/option-trades/flow-alerts", params=params, caller=caller)
    if not data:  # None or falsy UWUnavailable sentinel
        return None
    return data if isinstance(data, list) else data.get("data", data)


async def get_flow_per_expiry(ticker: str) -> Optional[List[Dict[str, Any]]]:
    """
    Fetch aggregated option flow per expiry for the last trading day.

    Returns rows with call_premium, put_premium, call_volume, put_volume
    aggregated by expiry date — the correct schema for flow scoring.
    Use this (NOT get_flow_recent) when you need aggregate call/put metrics.
    """
    cached = await cache_get("flow_per_expiry", ticker.upper())
    if cached:
        return cached

    data = await _uw_request(f"/api/stock/{ticker.upper()}/flow-per-expiry", caller="flow_per_expiry")
    if not data:
        return None

    flow = data if isinstance(data, list) else data.get("data", [])
    if flow:
        await cache_set("flow_per_expiry", ticker.upper(), flow)
    return flow or None


async def get_greek_exposure(ticker: str) -> Optional[List[Dict[str, Any]]]:
    """Fetch GEX data for a ticker."""
    cached = await cache_get("gex", ticker.upper())
    if cached:
        return cached

    data = await _uw_request(f"/api/stock/{ticker.upper()}/greek-exposure", caller="greek_exposure")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("gex", ticker.upper(), result)
    return result


async def get_market_tide() -> Optional[Dict[str, Any]]:
    """Fetch market-wide options tide."""
    cached = await cache_get("market_tide", "market")
    if cached:
        return cached

    data = await _uw_request("/api/market/market-tide", caller="market_tide")
    if not data:
        return None

    await cache_set("market_tide", "market", data)
    return data


async def get_market_tide_for_date(session: str) -> Optional[Dict[str, Any]]:
    """The whole market-tide series for ONE past session (R-IV.675(c)).

    Measured 2026-10-06: `?date=YYYY-MM-DD` serves past sessions, 81 rows at a 300 s interval,
    so a backfill costs ONE CALL PER SESSION. Deliberately NOT cached: the live reader's cache is
    keyed on "market" alone, and writing a dated series into it would serve yesterday's tide as
    today's -- the wrong-asset fault in a different costume.
    """
    # R-IV.901(c)1: tagged to the EXISTING `market_tide` row rather than its own. `market_tide_backfill`
    # had no row, so it fell to DEFAULT 500 -- outside the 26,000 sum and therefore a hole in the
    # ceiling. Sharing the row funds it at zero cost to the total.
    #
    # TIER CONSEQUENCE, FLAGGED: `market_tide` is FOREGROUND, which is never shed and carries a
    # 1.0 off-hours factor. A BACKFILL is exactly the kind of bulk work that should be shed
    # FIRST under pressure -- the same argument that kept darkpool_collector out of FOREGROUND
    # (R-IV.839(c)). Applied as ruled; the tier mismatch is reported rather than worked around.
    return await _uw_request("/api/market/market-tide", params={"date": session},
                             caller="market_tide")


async def get_iv_term_structure(ticker: str, session: str, *,
                                caller: str = "iv_snapshot") -> Optional[Dict[str, Any]]:
    """ATM IV per expiry for one ticker on one market date (R-IV.866(b), the IV snapshot).

    `/api/stock/{ticker}/volatility/term-structure?date=` -- the average of the at-the-money call
    and put IV for every expiry. Returns the WHOLE body as received (the snapshot stores it), or
    the falsy result of `_uw_request`. Deliberately NOT cached: it is dated, and read once a day.
    """
    # R-IV.1073(c): the caller tag is a PARAMETER, defaulting to the nightly job's own tag so
    # that path is unchanged. The calibration BACKFILL passes `iv_term_backfill`, which is
    # funded from the 12,000 FOREIGN RESERVE -- `iv_snapshot` is a 250/day DAILY_BUDGET tag with
    # a measured peak of 208, so a 136-call backfill through it would have exhausted the
    # nightly snapshot instead. The Hermes outage was exactly that mistake one tag over.
    return await _uw_request(f"/api/stock/{ticker.upper()}/volatility/term-structure",
                             params={"date": session}, caller=caller)


async def get_darkpool_recent() -> Optional[List[Dict[str, Any]]]:
    """Fetch recent dark pool prints."""
    cached = await cache_get("darkpool", "recent")
    if cached:
        return cached

    data = await _uw_request("/api/darkpool/recent", caller="darkpool_recent")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("darkpool", "recent", result)
    return result


async def get_darkpool_ticker(ticker: str) -> Optional[List[Dict[str, Any]]]:
    """Fetch dark pool prints for a specific ticker."""
    cached = await cache_get("darkpool", ticker.upper())
    if cached:
        return cached

    data = await _uw_request(f"/api/darkpool/{ticker.upper()}", caller="darkpool_ticker")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("darkpool", ticker.upper(), result)
    return result


async def get_darkpool_ticker_page(ticker: str, session: str, older_than_ms: int,
                                   limit: int = 500,
                                   caller: str = "darkpool_collector") -> Optional[Dict[str, Any]]:
    """ONE page of a ticker's dark-pool prints for ONE market date, newest first, none newer
    than `older_than_ms` (R-IV.823(e), the Triton dark-pool collection).

    Returns the WHOLE response body as received -- the collector stores it raw -- or the
    falsy result of `_uw_request` (None / UWUnavailable). Deliberately NOT cached: the live
    reader's cache is keyed on the ticker alone, so a dated page written into it would serve
    an old session's prints as today's.
    """
    return await _uw_request(
        f"/api/darkpool/{ticker.upper()}",
        params={"date": session, "older_than": int(older_than_ms), "limit": int(limit)},
        # The nightly collector's tag unless a pass names its own (R-IV.1626(c): the one-night
        # 12-03 pass is charged to `darkpool_targeted_1203`, never to the collector's 250).
        caller=caller,
    )


async def get_max_pain(ticker: str) -> Optional[Dict[str, Any]]:
    """Fetch max pain data for a ticker."""
    cached = await cache_get("max_pain", ticker.upper())
    if cached:
        return cached

    data = await _uw_request(f"/api/stock/{ticker.upper()}/max-pain", caller="max_pain")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("max_pain", ticker.upper(), result)
    return result


async def get_sector_etfs() -> Optional[List[Dict[str, Any]]]:
    """Fetch sector ETF flow data."""
    cached = await cache_get("sector_etfs", "market")
    if cached:
        return cached

    data = await _uw_request("/api/market/sector-etfs", caller="sector_etfs")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("sector_etfs", "market", result)
    return result


async def get_iv_rank(ticker: str, caller: str = "iv_rank") -> Optional[List[Dict[str, Any]]]:
    """Fetch IV rank data for a ticker.

    `caller` names the GOVERNOR LANE, not the endpoint. It exists so a shadow study can spend
    from its own BACKGROUND budget instead of the FOREGROUND `iv_rank` quota that live trading
    depends on (R-IV.597(c)). The governor sheds BACKGROUND first, which is the right way round:
    shadow research yields to committee and radar priority, never the reverse.

    The CACHE key is deliberately unchanged, so a live caller and a shadow caller share one
    cached answer. Two caches would double the real spend to keep the accounting tidy.

    SORTED ASCENDING BY `date` AT THE SOURCE (build 13, R-IV.1599(c)), so `[-1]` is the newest
    row for every reader -- the get_ohlc rule. The readers had split: four took `[-1]`, the hub's
    chain tool and sectors took `[0]`. The vendor's order was measured ascending on 2026-09-30,
    so today the sort is identity and the `[0]` readers were reading the OLDEST row; sorting here
    means a vendor flip cannot split them again. A row with no date sorts first, away from the
    `[-1]` slot. The order UW actually sent is recorded per ticker (`IV_RANK_VENDOR_ORDER`) on
    every fresh fetch, so the question answers itself in the open.
    """
    cached = await cache_get("iv_rank", ticker.upper())
    if cached:
        # Sorted on the way out too: entries written before this ordering are still in Redis
        # for the rest of their TTL.
        return sorted(cached, key=_iv_row_date) if isinstance(cached, list) else cached

    data = await _uw_request(f"/api/stock/{ticker.upper()}/iv-rank", caller=caller)
    if not data or "data" not in data:
        return None

    result = data["data"]
    if isinstance(result, list):
        _record_iv_rank_vendor_order(ticker.upper(), result)
        result = sorted(result, key=_iv_row_date)
    await cache_set("iv_rank", ticker.upper(), result)
    return result


#: ticker -> {"order", "first_date", "last_date", "rows", "seen_at"}: the order UW SENT the
#: iv-rank rows in, at the last fresh fetch, before the sort. In-process, newest fetch wins.
IV_RANK_VENDOR_ORDER: Dict[str, Dict[str, Any]] = {}


def _iv_row_date(row: Any) -> str:
    return str(row.get("date") or "") if isinstance(row, dict) else ""


def _record_iv_rank_vendor_order(ticker: str, rows: List[Any]) -> None:
    dates = [_iv_row_date(r) for r in rows]
    if len(dates) < 2:
        order = "single" if dates else "empty"
    elif dates == sorted(dates):
        order = "oldest-first"
    elif dates == sorted(dates, reverse=True):
        order = "newest-first"
    else:
        order = "unordered"
    IV_RANK_VENDOR_ORDER[ticker] = {
        "order": order, "first_date": dates[0] if dates else None,
        "last_date": dates[-1] if dates else None, "rows": len(dates),
        "seen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


async def get_earnings_premarket() -> Optional[List[Dict[str, Any]]]:
    """Fetch premarket earnings data. TTL: 3600s (F.3)."""
    cached = await cache_get("earnings", "premarket")
    if cached:
        return cached

    data = await _uw_request("/api/earnings/premarket", caller="earnings_premarket")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("earnings", "premarket", result)
    return result


async def get_earnings_afterhours() -> Optional[List[Dict[str, Any]]]:
    """Fetch afterhours earnings data. TTL: 3600s (F.3)."""
    cached = await cache_get("earnings", "afterhours")
    if cached:
        return cached

    data = await _uw_request("/api/earnings/afterhours", caller="earnings_afterhours")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("earnings", "afterhours", result)
    return result


#: UW's largest page for the earnings lists. The default is 50, which is why the old
#: today-only fetch stored exactly 100 rows (50 + 50) on busy dates (R-IV.1464(c)).
EARNINGS_PAGE_LIMIT = 100


async def get_earnings_page(side: str, on: date, page: int,
                            limit: int = EARNINGS_PAGE_LIMIT) -> Optional[dict]:
    """ONE page of UW's premarket or afterhours earnings list for a given date
    (R-IV.1461(f)1). Uncached: the caller walks every page and must see each one.

    Returns the whole response (so any total UW reports is visible), or a falsy
    UWUnavailable / None when the page could not be read."""
    if side not in ("premarket", "afterhours"):
        raise ValueError("side must be premarket or afterhours")
    return await _uw_request(
        "/api/earnings/%s" % side,
        params={"date": on.isoformat(), "limit": int(limit), "page": int(page)},
        caller="earnings_%s" % side,
    )


async def get_earnings_dates(ticker: str) -> Optional[List[Dict[str, Any]]]:
    """Fetch historical + upcoming earnings dates for a ticker. TTL: 3600s (F.3)."""
    symbol = ticker.upper()
    cached = await cache_get("earnings", f"dates_{symbol}")
    if cached:
        return cached

    data = await _uw_request(f"/api/earnings/{symbol}", caller="earnings_dates")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("earnings", f"dates_{symbol}", result)
    return result


async def get_next_earnings_date(ticker: str) -> Optional[str]:
    """
    Return the next upcoming earnings date string for a ticker, or None.
    Tries get_earnings_dates first; falls back to None cleanly (F.3).
    """
    dates = await get_earnings_dates(ticker)
    if not dates:
        return None

    today = date.today().isoformat()
    future = []
    for row in dates:
        # Row may have 'report_date', 'date', or 'earnings_date' depending on UW schema
        d = row.get("report_date") or row.get("date") or row.get("earnings_date") or ""
        if d and d >= today:
            future.append(d)

    return min(future) if future else None


async def get_economic_calendar() -> Optional[List[Dict[str, Any]]]:
    """Fetch economic calendar events. TTL: 1800s (F.3)."""
    cached = await cache_get("calendar", "events")
    if cached:
        return cached

    data = await _uw_request("/api/market/economic-calendar", caller="economic_calendar")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("calendar", "events", result)
    return result


async def get_short_interest(ticker: str) -> Optional[List[Dict[str, Any]]]:
    """Fetch short interest / float data."""
    cached = await cache_get("short_interest", ticker.upper())
    if cached:
        return cached

    data = await _uw_request(f"/api/shorts/{ticker.upper()}/interest-float/v2", caller="short_interest")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("short_interest", ticker.upper(), result)
    return result


# ── News Headlines ───────────────────────────────────────────────

async def get_news_headlines(limit: int = 20, ticker: Optional[str] = None) -> Optional[List[Dict[str, Any]]]:
    """Fetch market news headlines, optionally filtered to a specific ticker (B.7 / F.3)."""
    cache_key = f"headlines_{ticker.upper() if ticker else 'all'}_{limit}"
    cached = await cache_get("news", cache_key)
    if cached:
        return cached

    params: Dict[str, Any] = {"limit": limit}
    if ticker:
        params["ticker"] = ticker.upper()
    data = await _uw_request("/api/news/headlines", params=params, caller="news_headlines")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("news", cache_key, result)
    return result


# ── Insider Transactions ─────────────────────────────────────────

async def get_insider_transactions(ticker: Optional[str] = None, limit: int = 20) -> Optional[List[Dict[str, Any]]]:
    """Fetch insider transactions (all or per-ticker)."""
    cache_key = f"insider_{ticker or 'all'}_{limit}"
    cached = await cache_get("insider", cache_key)
    if cached:
        return cached

    if ticker:
        data = await _uw_request(f"/api/insider/{ticker.upper()}", caller="insider_ticker")
    else:
        data = await _uw_request("/api/insider/transactions", params={"limit": limit}, caller="insider_all")

    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("insider", cache_key, result)
    return result


# ── Congressional Trading ────────────────────────────────────────

async def get_congressional_trades(limit: int = 20) -> Optional[List[Dict[str, Any]]]:
    """Fetch recent congressional trades."""
    cached = await cache_get("congress", f"trades_{limit}")
    if cached:
        return cached

    data = await _uw_request("/api/congress/recent-trades", params={"limit": limit}, caller="congressional")
    if not data or "data" not in data:
        return None

    result = data["data"]
    await cache_set("congress", f"trades_{limit}", result)
    return result


# ── MTM Valuation Functions (Polygon-compatible) ─────────────────
# These mirror polygon_options.py's spread/multi-leg/single/greeks functions.
# They operate on the chain data from get_options_snapshot() which is already
# normalized to Polygon schema.

def _find_contract(chain: list, strike: float, expiry: str, option_type: str) -> Optional[dict]:
    """Find a specific contract in the chain by strike/expiry/type."""
    norm_expiry = str(expiry)[:10]
    for c in chain:
        details = c.get("details", {})
        if not details:
            continue
        if (details.get("contract_type", "").lower() == option_type
            and str(details.get("expiration_date", ""))[:10] == norm_expiry
            and abs(float(details.get("strike_price", 0)) - strike) < 0.01):
            return c
    return None


def _get_contract_mid(contract: dict) -> Optional[float]:
    """Get mid-price from bid/ask, falling back to last trade, day close, vwap."""
    # 1. Bid/ask mid
    quote = contract.get("last_quote", {})
    bid = quote.get("bid")
    ask = quote.get("ask")
    if bid and ask and float(bid) > 0 and float(ask) > 0:
        return round((float(bid) + float(ask)) / 2, 4)
    # 2. Last trade
    trade = contract.get("last_trade", {})
    price = trade.get("price")
    if price and float(price) > 0:
        return float(price)
    # 3. Day close
    day = contract.get("day", {})
    close = day.get("close")
    if close and float(close) > 0:
        return float(close)
    # 4. VWAP
    vwap = day.get("vwap")
    if vwap and float(vwap) > 0:
        return float(vwap)
    return None


_GREEKS = ("delta", "gamma", "theta", "vega")


def _accumulate(sums: dict, priced: dict, g: dict, sign: int, qty: int) -> None:
    """Add one leg's greeks into the running totals, counting only KNOWN values.

    DEF-GREEKS-ZERO: the previous form was `(g.get("delta") or 0) * qty * 100`,
    and Python's `or` treats None and 0 identically — so an unknown leg became a
    zero-contribution leg and the portfolio delta came out understated with no
    indication. Understated risk is the dangerous direction. A missing value must
    reduce COVERAGE, never silently reduce the SUM.
    """
    for name in _GREEKS:
        v = g.get(name)
        if v is None:
            continue
        sums[name] += sign * float(v) * qty * 100
        priced[name] += 1


def _get_contract_greeks(contract: dict) -> dict:
    """Extract greeks from a contract dict."""
    greeks = contract.get("greeks", {})
    return {
        "delta": greeks.get("delta"),
        "gamma": greeks.get("gamma"),
        "theta": greeks.get("theta"),
        "vega": greeks.get("vega"),
        "iv": contract.get("implied_volatility"),
    }


def _mark_or_mid(contract: dict, for_mark: bool):
    """(value, why). A MARK takes a two-sided quote or a trade this session (R-IV.463(a));
    anything else -- a chain, a research resolver -- keeps the wider mid fallback."""
    if for_mark:
        from utils.options_math import compute_mark
        return compute_mark(contract)
    return _get_contract_mid(contract), "mid"


async def get_spread_value(
    underlying: str,
    long_strike: float,
    short_strike: float,
    expiry: str,
    structure: str,
    for_mark: bool = False,
) -> Optional[Dict[str, Any]]:
    """Get current spread value from UW options chain. Matches polygon_options schema.

    for_mark=True (the mark job, R-IV.463(a)): a leg with no two-sided quote and no trade this
    session is not priced, and the answer says which and why: {"spread_value": None,
    "unpriced": [...]}. None still means the chain itself did not answer."""
    struct_lower = structure.lower()
    if "put" in struct_lower:
        opt_type = "put"
    elif "call" in struct_lower:
        opt_type = "call"
    else:
        return None

    chain = await get_options_snapshot(
        underlying,
        expiration_date=str(expiry)[:10],
        strike_gte=min(long_strike, short_strike) - 0.5,
        strike_lte=max(long_strike, short_strike) + 0.5,
        contract_type=opt_type,
    )
    if not chain:
        return None

    long_c = _find_contract(chain, long_strike, expiry, opt_type)
    short_c = _find_contract(chain, short_strike, expiry, opt_type)
    if not long_c or not short_c:
        logger.warning("spread_value: missing contract for %s %s/%s %s", underlying, long_strike, short_strike, expiry)
        if for_mark:
            return {"spread_value": None, "unpriced": [
                f"{k:g}{opt_type[0].upper()}: not in the vendor's chain"
                for k, c in ((long_strike, long_c), (short_strike, short_c)) if not c]}
        return None

    long_mid, long_why = _mark_or_mid(long_c, for_mark)
    short_mid, short_why = _mark_or_mid(short_c, for_mark)
    if long_mid is None or short_mid is None:
        if for_mark:
            return {"spread_value": None, "unpriced": [
                f"{k:g}{opt_type[0].upper()}: {w}"
                for k, m, w in ((long_strike, long_mid, long_why), (short_strike, short_mid, short_why))
                if m is None]}
        return None

    if "credit" in struct_lower:
        spread_value = round(short_mid - long_mid, 4)
    else:
        spread_value = round(long_mid - short_mid, 4)

    underlying_price = None
    for c in [long_c, short_c]:
        ua = c.get("underlying_asset", {})
        if ua and ua.get("price"):
            underlying_price = float(ua["price"])
            break

    return {
        "spread_value": spread_value,
        "long_mid": long_mid,
        "short_mid": short_mid,
        "long_greeks": _get_contract_greeks(long_c),
        "short_greeks": _get_contract_greeks(short_c),
        "underlying_price": underlying_price,
    }


async def get_single_option_value(
    underlying: str,
    strike: float,
    expiry: str,
    option_type: str,
    for_mark: bool = False,
) -> Optional[Dict[str, Any]]:
    """Get current value of a single option contract. Matches polygon_options schema.
    for_mark=True: as get_spread_value (R-IV.463(a))."""
    chain = await get_options_snapshot(
        underlying,
        expiration_date=str(expiry)[:10],
        strike_gte=strike - 0.5,
        strike_lte=strike + 0.5,
        contract_type=option_type,
    )
    if not chain:
        return None

    contract = _find_contract(chain, strike, expiry, option_type)
    if not contract:
        if for_mark:
            return {"option_value": None, "unpriced": [
                f"{strike:g}{option_type[0].upper()}: not in the vendor's chain"]}
        return None

    mid, why = _mark_or_mid(contract, for_mark)
    if mid is None:
        if for_mark:
            return {"option_value": None, "unpriced": [f"{strike:g}{option_type[0].upper()}: {why}"]}
        return None

    underlying_price = None
    ua = contract.get("underlying_asset", {})
    if ua and ua.get("price"):
        underlying_price = float(ua["price"])

    return {
        "option_value": mid,
        "greeks": _get_contract_greeks(contract),
        "underlying_price": underlying_price,
    }


async def get_multi_leg_value(
    underlying: str,
    legs: List[Dict[str, Any]],
    expiry: str,
    for_mark: bool = False,
) -> Optional[Dict[str, Any]]:
    """Get net mark for a multi-leg position. Matches polygon_options schema.

    The net is SIGNED: BUY legs add, SELL legs subtract. for_mark=True (R-IV.463(a)): every leg
    that cannot be marked is named with its reason, {"net_mark": None, "unpriced": [...]};
    None still means the chain itself did not answer."""
    if not legs:
        return None

    strikes = [float(l.get("strike", 0)) for l in legs]
    strike_lo = min(strikes) - 0.5
    strike_hi = max(strikes) + 0.5

    opt_types = set(l.get("option_type", "").lower() for l in legs)
    ct_filter = None
    if opt_types == {"put"}:
        ct_filter = "put"
    elif opt_types == {"call"}:
        ct_filter = "call"

    chain = await get_options_snapshot(
        underlying,
        expiration_date=str(expiry)[:10],
        strike_gte=strike_lo,
        strike_lte=strike_hi,
        contract_type=ct_filter,
    )
    if not chain:
        return None

    net_mark = 0.0
    leg_details = []
    underlying_price = None
    unpriced: List[str] = []

    for leg in legs:
        action = leg.get("action", "BUY").upper()
        opt_type = leg.get("option_type", "call").lower()
        strike = float(leg.get("strike", 0))
        qty = int(leg.get("quantity", 1))

        contract = _find_contract(chain, strike, expiry, opt_type)
        if not contract:
            logger.warning("multi_leg: missing %s %s %s %s", underlying, strike, expiry, opt_type)
            if for_mark:
                unpriced.append(f"{strike:g}{opt_type[:1].upper()}: not in the vendor's chain")
                continue
            return None

        mid, why = _mark_or_mid(contract, for_mark)
        if mid is None:
            if for_mark:
                unpriced.append(f"{strike:g}{opt_type[:1].upper()}: {why}")
                continue
            return None

        sign = 1 if action == "BUY" else -1
        net_mark += mid * sign * qty

        if underlying_price is None:
            ua = contract.get("underlying_asset", {})
            if ua and ua.get("price"):
                underlying_price = float(ua["price"])

        leg_details.append({
            "action": action,
            "option_type": opt_type,
            "strike": strike,
            "quantity": qty,
            "mid": mid,
            "greeks": _get_contract_greeks(contract),
        })

    if unpriced:
        return {"net_mark": None, "unpriced": unpriced, "leg_details": leg_details,
                "underlying_price": underlying_price}
    return {
        "net_mark": round(net_mark, 4),
        "leg_details": leg_details,
        "underlying_price": underlying_price,
    }


async def get_ticker_greeks_summary(
    underlying: str,
    positions: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Aggregate greeks for all positions in a ticker. Matches polygon_options schema."""
    # An empty chain is ZERO COVERAGE, not "no answer". Returning None here made
    # the caller unable to distinguish "this ticker has no greeks" from "this
    # ticker has no positions", so the legs vanished from the portfolio ratio
    # entirely. Fall through instead: every leg counts as expected, none as
    # priced, and the portfolio reports honestly incomplete.
    chain = await get_options_snapshot(underlying) or []

    # Sum only what is KNOWN, and count what contributed. Coverage is tracked
    # per greek because a contract can carry delta while omitting vega.
    sums = {g: 0.0 for g in _GREEKS}
    priced = {g: 0 for g in _GREEKS}
    legs_expected = 0
    legs_priced = 0
    underlying_price = None

    for pos in positions:
        structure = (pos.get("structure") or "").lower()
        qty = int(pos.get("quantity") or pos.get("qty") or 1)
        expiry = pos.get("expiry") or pos.get("expiration")
        long_strike = pos.get("long_strike")
        short_strike = pos.get("short_strike")

        # R-IV.1381(d)2: WHEN THE POSITION CARRIES ITS REAL LEGS, USE THEM.
        #
        # The branch below can express at most two legs (`long_strike`, `short_strike`) with
        # ONE option type inferred from the structure name. NVDA 415 is a put_debit_spread plus
        # a long_put -- three legs, two counted, and the portfolio reported better coverage
        # than it had. A leg row carries its OWN type, strike, expiry, side and size, so a
        # three-leg position counts three and a mixed call/put structure is no longer forced
        # into a single type.
        #
        # NO EXTRA VENDOR CALL: `chain` is already fetched once per ticker above, and this only
        # changes which contracts are looked up inside it.
        _legs = pos.get("legs") or []
        if _legs:
            for _leg in _legs:
                _lt = (_leg.get("option_type") or "").lower()
                _lt = "put" if _lt.startswith("p") else ("call" if _lt.startswith("c") else "")
                _ls = _leg.get("strike")
                _le = _leg.get("expiry") or expiry
                if not _lt or _ls is None or not _le:
                    legs_expected += 1          # a leg we cannot price is a GAP, not a non-event
                    continue
                legs_expected += 1
                _side = (_leg.get("side") or "").lower()
                _sign = -1 if _side.startswith("s") else +1
                _lq = abs(int(_leg.get("qty") or qty or 1))
                _c = _find_contract(chain, float(_ls), str(_le), _lt)
                if _c:
                    legs_priced += 1
                    _accumulate(sums, priced, _get_contract_greeks(_c), _sign, _lq)
            continue

        # Identify options FIRST, so a non-option (equity, no greeks concept) is
        # excluded from coverage entirely rather than counted as a gap.
        if "put" in structure:
            opt_type = "put"
        elif "call" in structure:
            opt_type = "call"
        else:
            continue

        # An OPTION we cannot price is a coverage gap, not an invisible non-event.
        # Previously this `continue` dropped the position silently and coverage
        # looked complete while real legs were missing from the sum.
        if not expiry or not long_strike:
            legs_expected += 1 + (1 if short_strike else 0)
            continue

        # Long leg
        legs_expected += 1
        long_c = _find_contract(chain, float(long_strike), str(expiry), opt_type)
        if long_c:
            legs_priced += 1
            _accumulate(sums, priced, _get_contract_greeks(long_c), +1, qty)
            if underlying_price is None:
                ua = long_c.get("underlying_asset", {})
                if ua and ua.get("price"):
                    underlying_price = float(ua["price"])

        # Short leg
        if short_strike:
            legs_expected += 1
            short_c = _find_contract(chain, float(short_strike), str(expiry), opt_type)
            if short_c:
                legs_priced += 1
                _accumulate(sums, priced, _get_contract_greeks(short_c), -1, qty)

    # A greek with zero priced legs is UNKNOWN, not zero. None survives to the
    # renderer, which is the whole point: `or 0` here is what turned an unknown
    # leg into a zero-contribution leg and understated the operator's risk.
    def _net(name: str, places: int):
        return round(sums[name], places) if priced[name] else None

    return {
        "underlying_price": underlying_price,
        "net_delta": _net("delta", 2),
        "net_gamma": _net("gamma", 4),
        "net_theta": _net("theta", 2),
        "net_vega": _net("vega", 2),
        # Coverage (R1). A partial sum is a FLOOR, not an estimate — the renderer
        # needs the ratio to say so, and per-greek counts because a contract can
        # carry delta but not vega.
        "legs_expected": legs_expected,
        "legs_priced": legs_priced,
        "complete": legs_expected > 0 and all(priced[g] == legs_expected for g in _GREEKS),
        "coverage": {g: {"priced": priced[g], "expected": legs_expected} for g in _GREEKS},
    }


# ── Health check data ────────────────────────────────────────────

async def get_health() -> Dict[str, Any]:
    """Return health status for the /api/uw/health endpoint."""
    return {
        "status": "degraded" if _circuit_breaker_open() else "healthy",
        "circuit_breaker": {
            "open": _circuit_breaker_open(),
            "consecutive_failures": _cb_failures,
            "cooldown_remaining_s": max(0, round(_cb_open_until - time.time(), 1)),
        },
        "daily_requests": await get_daily_count(),
        "daily_budget": 20000,
        "cache": get_cache_stats(),
        "rate_limiter": {
            "tokens_available": round(_bucket_tokens, 1),
            "max_tokens": _bucket_max,
        },
    }


# ── Helpers ──────────────────────────────────────────────────────

def _safe_float(val) -> Optional[float]:
    """Safely convert a value to float. Returns None on failure."""
    if val is None:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _parse_option_symbol(sym: str) -> Optional[Dict[str, Any]]:
    """Parse UW option symbol like SPY260413P00679000 into components."""
    if not sym or len(sym) < 15:
        return None
    try:
        # Find where the date starts — scan for 6-digit date after ticker
        # Format: TICKER + YYMMDD + P/C + strike*1000 (8 digits)
        suffix = sym[-15:]  # YYMMDDX00000000
        yy = int(suffix[0:2])
        mm = int(suffix[2:4])
        dd = int(suffix[4:6])
        opt_type = "put" if suffix[6] == "P" else "call"
        strike = int(suffix[7:15]) / 1000.0
        expiry = f"20{yy:02d}-{mm:02d}-{dd:02d}"
        return {"type": opt_type, "strike": strike, "expiry": expiry}
    except (ValueError, IndexError):
        return None


async def _get_yfinance_quote(ticker: str) -> dict:
    """Get current price data from yfinance (fast_info)."""
    try:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _yf_quote_sync, ticker)
    except Exception as e:
        logger.debug("yfinance quote failed for %s: %s", ticker, e)
        return {}


def _yf_quote_sync(ticker: str) -> dict:
    """Synchronous yfinance quote fetch."""
    import yfinance as yf
    tk = yf.Ticker(ticker)
    info = tk.fast_info
    hist = tk.history(period="2d")
    result = {}
    if info:
        result["close"] = info.get("lastPrice")
        result["prev_close"] = info.get("previousClose")
        result["open"] = info.get("open")
        result["high"] = info.get("dayHigh")
        result["low"] = info.get("dayLow")
        result["volume"] = info.get("lastVolume")
        if result.get("close") and result.get("prev_close"):
            result["change"] = round(result["close"] - result["prev_close"], 2)
            result["change_pct"] = round(result["change"] / result["prev_close"] * 100, 2)
    return result


def _fetch_yfinance_bars(ticker: str, from_date: str = None, to_date: str = None,
                         *, auto_adjust: bool) -> List[Dict]:
    """Fetch daily bars from yfinance, return in Polygon-compatible format.

    `auto_adjust` IS REQUIRED AND HAS NO DEFAULT — R-IV.647(c). This call omitted the
    argument entirely and so took the LIBRARY default, which yfinance 0.2.59 changed to
    True and announces at runtime: "YF.download() has changed argument auto_adjust default
    to True". backtest/bars.py already carried the warning — "stated, never a library
    default (the default changed once)" — for a different module.

    WHAT IT COST. The Triton grader reads its horizon closes through here while taking its
    entry from the raw `spot_at_fire`. With auto_adjust=True every close before an ex-date
    is rescaled, so BTI's 10-02 dividend moved an already-graded row: id 499789, entry
    55.8350, horizon close 2026-09-28 went 56.0500 -> 55.1701 and the grade went
    **+0.3851 -> -1.1908**. Both figures reconcile to the cent against the two bases, so
    this was a series mismatch and not a market move.

    True keeps the dividend-adjusted basis for the general `get_bars` path, unchanged and
    now stated. False is the price-return basis a grade needs: the entry is a raw price, so
    the close it is compared against must be one too.
    """
    import yfinance as yf
    import pandas as pd

    today = date.today()
    if not from_date:
        from_date = (today - timedelta(days=60)).isoformat()
    if not to_date:
        to_date = today.isoformat()

    data = yf.download(ticker, start=from_date, end=to_date, interval="1d", progress=False,
                       auto_adjust=auto_adjust)
    if data is None or data.empty:
        return []

    # Handle MultiIndex columns
    if hasattr(data.columns, 'nlevels') and data.columns.nlevels > 1:
        data.columns = data.columns.get_level_values(0)

    bars = []
    for idx in data.index:
        ts_ms = int(idx.timestamp() * 1000) if hasattr(idx, 'timestamp') else 0
        bars.append({
            "o": float(data.loc[idx, "Open"]),
            "h": float(data.loc[idx, "High"]),
            "l": float(data.loc[idx, "Low"]),
            "c": float(data.loc[idx, "Close"]),
            "v": int(data.loc[idx, "Volume"]),
            "vw": None,  # yfinance doesn't provide VWAP
            "t": ts_ms,
            "n": None,  # yfinance doesn't provide trade count
        })

    return bars
