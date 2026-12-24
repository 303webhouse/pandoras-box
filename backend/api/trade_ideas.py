"""
Trade Ideas API — Phase 4 Signal Lifecycle Endpoints

Provides the API surface for the Trade Ideas feed:
- GET /api/trade-ideas — active signal feed (replaces get_active_trade_ideas)
- GET /api/trade-ideas/{signal_id} — single signal detail
- PATCH /api/trade-ideas/{signal_id}/status — lifecycle transitions
- POST /api/trade-ideas/{signal_id}/dismiss — dismiss signal
- POST /api/trade-ideas/expire — cron endpoint for auto-expiry
"""

import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from utils.pivot_auth import require_api_key
from pydantic import BaseModel

from database.postgres_client import get_postgres_client, serialize_db_row
from signals.feed_service import (
    SCAN_BASED_STRATEGIES, _dedup_related_signals, get_active_trade_ideas,
    session_of, tag_row,          # RV5 + R-IV.577(b): one author, not a second copy
    attach_touches, open_positions_by_ticker,   # R-IV.599(e)1
)
from config.strategy_aliases import (  # L0.4 display alias (additive)
    attach_codename, attach_label_fields, codename,
)
from config.strategy_class import strategy_class                 # R-IV.577(b)
from config.asset_class import EXCLUDE_CRYPTO_SQL                # RV4, R-IV.566(e)2
from signals.session_policy import SERVE_RELEASED_SQL            # R-IV.587(b)1
from models.signal_score import CANONICAL_SCORE_SQL              # R-IV.590(c)

logger = logging.getLogger(__name__)
router = APIRouter()

# How long to suppress a ticker+direction after user acts on it (seconds).
# Matches the 24-hour signal window so rejected insights don't reappear
# when a different strategy fires on the same ticker.
INSIGHT_SUPPRESSION_SECONDS = 86400  # 24 hours


class StatusUpdate(BaseModel):
    status: str  # DISMISSED, ACCEPTED_STOCKS, ACCEPTED_OPTIONS, COMMITTEE_REVIEW
    decision_source: Optional[str] = "dashboard"  # dashboard or discord
    reason: Optional[str] = None


async def _query_tier_groups(pool, tier: str, limit: int = 50) -> list:
    """
    Fetch and group active signals for a specific feed_tier.
    Used by /main-feed 3-tier fallback logic.
    """
    # L0.1a ENFORCE (2026-07-02): exclude gate-suppressed rows from the main-feed
    # when L0_ENFORCE=true. Static predicate on the l0_shadow tag; no-op in shadow.
    from config.l0_routing import l0_enforce_where_clause
    _l0 = l0_enforce_where_clause()
    _l0_and = f" AND {_l0}" if _l0 else ""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"""
            SELECT * FROM signals
            WHERE status = 'ACTIVE'
              AND {EXCLUDE_CRYPTO_SQL}   -- RV4
              AND {SERVE_RELEASED_SQL}   -- R-IV.587(b)1
              AND (expires_at IS NULL OR expires_at > NOW())
              AND created_at > NOW() - INTERVAL '24 hours'
              AND user_action IS NULL
              AND COALESCE(signal_category, 'TRADE_SETUP') NOT IN ('INTRADAY_SETUP', 'FOOTPRINT')
              AND feed_tier = $1{_l0_and}
            ORDER BY {CANONICAL_SCORE_SQL} DESC, created_at DESC
            LIMIT $2
            """,
            tier,
            limit * 3,  # over-fetch to account for grouping
        )

    if not rows:
        return []

    from collections import OrderedDict
    groups_map: OrderedDict = OrderedDict()
    for row in rows:
        r = serialize_db_row(dict(row))
        ticker = (r.get("ticker") or "").upper()
        direction = (r.get("direction") or "").upper()
        key = f"{ticker}:{direction}"

        if key not in groups_map:
            groups_map[key] = {
                "group_key": key,
                "ticker": ticker,
                "direction": direction,
                "primary_signal": r,
                "feed_tier": tier,
                "confluence_tier": r.get("confluence_tier") or "STANDALONE",
                "signal_count": 1,
                "related_signals": [],
                "strategies": [r.get("strategy") or r.get("signal_type") or "UNKNOWN"],
                "signal_categories": [r.get("signal_category") or "TRADE_SETUP"],
                "highest_score": float(r.get("score_v2") or r.get("score") or 0),
                "newest_at": r.get("timestamp") or r.get("created_at"),
                "oldest_at": r.get("timestamp") or r.get("created_at"),
            }
        else:
            g = groups_map[key]
            g["signal_count"] += 1
            g["related_signals"].append({
                "signal_id": r.get("signal_id"),
                "strategy": r.get("strategy") or r.get("signal_type"),
                "codename": codename(r.get("signal_type"), r.get("strategy")),  # L0.4 additive
                "strategy_class": strategy_class(r.get("signal_type"),
                                                 r.get("strategy")),  # R-IV.577(b)
                "session": session_of(r),                            # RV5
                "signal_category": r.get("signal_category"),
                "score": float(r.get("score_v2") or r.get("score") or 0),
                "timestamp": r.get("timestamp") or r.get("created_at"),
                "confluence_tier": r.get("confluence_tier"),
            })
            tier_rank = {"CONVICTION": 3, "CONFIRMED": 2, "STANDALONE": 1}
            current_tier = r.get("confluence_tier") or "STANDALONE"
            if tier_rank.get(current_tier, 0) > tier_rank.get(g["confluence_tier"], 0):
                g["confluence_tier"] = current_tier
            strat = r.get("strategy") or r.get("signal_type") or "UNKNOWN"
            if strat not in g["strategies"]:
                g["strategies"].append(strat)
            ts = r.get("timestamp") or r.get("created_at")
            if ts and (not g["newest_at"] or str(ts) > str(g["newest_at"])):
                g["newest_at"] = ts
            if ts and (not g["oldest_at"] or str(ts) < str(g["oldest_at"])):
                g["oldest_at"] = ts

    # Dedup, finalize, sort
    for g in groups_map.values():
        # R-IV.935(e)1: display_label / upgrade_tag served here too. attach_label_fields had
        # ZERO callers outside tests, so the fields R-IV.833 ruled were built and never served.
        attach_label_fields(tag_row(attach_codename(g["primary_signal"])))
        g["related_signals"] = _dedup_related_signals(g["related_signals"])
        g["signal_count"] = 1 + len(g["related_signals"])
        strats = [g["primary_signal"].get("strategy") or g["primary_signal"].get("signal_type") or "UNKNOWN"]
        for rs in g["related_signals"]:
            s = rs.get("strategy") or "UNKNOWN"
            if s not in strats:
                strats.append(s)
        g["strategies"] = strats
        g["distinct_strategy_count"] = len(set(s.lower() for s in strats))
        g["last_signal_at"] = g["newest_at"]
        # R-IV.901(e): ONE AUTHOR, and it counts distinct TYPES. The expression here used to be
        # min(5, max(0, (g["signal_count"] - 1) * 2)) -- a count of ROWS, so one signal
        # re-firing inside the grouping window earned +2 for confirming itself. It lived
        # identically in api/trade_ideas.py and signals/feed_service.py, so fixing one would
        # have left the other paying the old bonus and the two surfaces disagreeing about the
        # same idea.
        from scoring.confirmation_bonus import compute as _conf_compute
        from scoring.confirmation_bonus import legacy_v1 as _conf_legacy
        confirmation_bonus, _conf_prov = _conf_compute(
            g.get("primary_signal"), g.get("related_signals"))
        g.update(_conf_prov)
        g["confirmation_bonus_v1_was"] = _conf_legacy(g.get("signal_count"))
        base_score = g["primary_signal"].get("score_v2") or g["primary_signal"].get("score") or 0
        g["display_score"] = min(100, base_score + confirmation_bonus)
        g["confirmation_bonus"] = confirmation_bonus
        g["composite_rank"] = g["display_score"]

    return sorted(groups_map.values(), key=lambda g: g["composite_rank"], reverse=True)[:limit]


# RV4 (R-IV.566(e)2): crypto does not appear in the River's feeds. The predicate and
# the measurements behind it live in `config.asset_class`, imported above -- one
# author, because it has to hold on every feed SELECT and a fifth feed added without
# it would not error, it would just fill with crypto again.
#
# It is a FEED filter and nothing else. It is deliberately NOT on the expiry cron or
# the group-action UPDATE below: a crypto signal excluded from expiry would never
# expire, and a dismiss that skipped crypto would report success having changed
# nothing.


@router.get("/trade-ideas")
async def get_trade_ideas_feed(
    # R-IV.599(e)1: GATED, because the `touches` block discloses which tickers the principal
    # holds and `test_no_ungated_get_touches_a_book_table` is right to refuse that on an open
    # route. Its other remedy is an exemption, and exemptions are what hid six routes before it
    # was written. The page is built for this: `apiFetch` shows a login overlay on a 401, and a
    # same-origin fetch carries the session cookie, which `require_api_key` accepts.
    _=Depends(require_api_key),
    limit: int = Query(default=20, le=50),
    offset: int = Query(default=0, ge=0),
    status: Optional[str] = Query(default="ACTIVE"),
    source: Optional[str] = Query(default=None),
    min_score: Optional[float] = Query(default=None),
):
    """
    Get the Trade Ideas feed — active signals ranked by score.

    This replaces the old get_active_trade_ideas() function with proper
    lifecycle filtering and pagination.
    """
    pool = await get_postgres_client()

    conditions = []
    params = []
    idx = 1

    if status:
        conditions.append(f"status = ${idx}")
        params.append(status.upper())
        idx += 1

    if source:
        conditions.append(f"source = ${idx}")
        params.append(source.lower())
        idx += 1

    if min_score is not None:
        conditions.append(f"COALESCE(score_v2, score, 0) >= ${idx}")
        params.append(min_score)
        idx += 1

    conditions.append(EXCLUDE_CRYPTO_SQL)      # RV4
    conditions.append(SERVE_RELEASED_SQL)      # R-IV.587(b)1

    # Exclude expired signals from ACTIVE feed
    if status and status.upper() == "ACTIVE":
        conditions.append("(expires_at IS NULL OR expires_at > NOW())")

    # L0.1a ENFORCE: exclude gate-suppressed rows from this actionable feed. The flat
    # feed (v2 Kairos's source) was never wired to the gate, unlike /grouped and
    # /main-feed — so Holy Grail / PULLBACK / non-liquid RESISTANCE were leaking through
    # (item 6a). Static predicate, no params; no-op string in shadow mode.
    #
    # Except for an explicit status=SHADOW read. Shadow emitters (STRIKE, CIRCE'S STEW) tag
    # every row would_suppress so the legacy surfaces that filter only on user_action cannot
    # show them -- which means the L0 exclusion would hide exactly the rows a SHADOW read asks
    # for. SHADOW rows never match status=ACTIVE, so no actionable read is widened.
    from config.l0_routing import l0_enforce_where_clause
    _l0 = l0_enforce_where_clause()
    if _l0 and not (status and status.upper() == "SHADOW"):
        conditions.append(_l0)

    where_clause = " AND ".join(conditions) if conditions else "TRUE"

    async with pool.acquire() as conn:
        total = await conn.fetchval(
            f"SELECT COUNT(*) FROM signals WHERE {where_clause}", *params
        )

        params.extend([limit, offset])
        rows = await conn.fetch(
            f"""
            SELECT * FROM signals
            WHERE {where_clause}
            ORDER BY {CANONICAL_SCORE_SQL} DESC, created_at DESC
            LIMIT ${idx} OFFSET ${idx + 1}
            """,
            *params,
        )

    # Additive `is_liquid` per row so the v2 grader can evaluate the validated-A cell
    # (today: liquid SHORT in URSA). Read-time only; raw columns untouched.
    from config.liquid_universe import is_liquid

    # R-IV.599(e)1: one read of the book for the whole page, not one per row. The route is
    # gated above, so every caller that reaches here has authenticated.
    book = await open_positions_by_ticker(pool)

    def _enrich(row) -> dict:
        d = attach_label_fields(tag_row(attach_codename(serialize_db_row(dict(row)))))  # R-IV.935(e)1
        d["is_liquid"] = is_liquid(d.get("ticker"))
        attach_touches(d, book)
        return d

    return {
        # L0.4: additive `codename` per row (raw signal_type/strategy untouched)
        "signals": [_enrich(row) for row in rows],
        "total": total or 0,
        "limit": limit,
        "offset": offset,
    }


# R-IV.432(f): a behaviour change the River's reader would otherwise see as data going missing
# is ANNOUNCED on the River when it lands. A code constant, so the notice ships in the same
# deploy as the change it describes; `since`/`until` are ET dates, inclusive.
RIVER_NOTICES = [
    {
        "id": "expiry-honoured-2026-09-17",
        "since": "2026-09-17",
        "until": "2026-10-01",
        "title": "Ideas now expire on time",
        "body": ("Intraday ideas now leave the River 4 hours after they fire; until today they "
                 "stayed 24. Swing ideas (4-hour and daily charts) keep 24 hours and weekly ideas "
                 "7 days. Every signal always computed its expiry; it was not being stored."),
    },
]


@router.get("/trade-ideas/notices")
async def get_river_notices():
    """Active River notices. Declared before /trade-ideas/{signal_id}."""
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    return {"notices": [n for n in RIVER_NOTICES if n["since"] <= today <= n["until"]]}


@router.get("/trade-ideas/grouped")
async def get_trade_ideas_grouped(
    _=Depends(require_api_key),           # R-IV.599(e)1 — as the flat feed above
    limit: int = Query(default=20, le=50),
    min_score: Optional[float] = Query(default=65.0),
    show_all: bool = Query(default=False),
    feed_tier: Optional[str] = Query(default=None),
):
    """
    Get Trade Ideas grouped by ticker+direction.
    Each group shows the highest-scoring signal as primary,
    with related signals and confluence tier.

    feed_tier: filter to a specific tier (top_feed, watchlist, ta_feed, research_log).
    When ZEUS routing is enabled and feed_tier is not specified, research_log signals
    are excluded by default.
    """
    pool = await get_postgres_client()
    effective_min_score = None if show_all else min_score
    groups_all, _ = await get_active_trade_ideas(
        pool, min_score=effective_min_score, feed_tier=feed_tier,
        with_book=True)                            # R-IV.599(e)1 — the route is gated
    return {
        "groups": groups_all[:limit],
        "total_groups": len(groups_all),
        "total_signals": sum(g["signal_count"] for g in groups_all),
    }


class GroupAction(BaseModel):
    action: str  # ACCEPTED or REJECTED
    ticker: str
    direction: str
    reason: Optional[str] = None


@router.post("/trade-ideas/group-action")
async def act_on_trade_idea_group(body: GroupAction, _=Depends(require_api_key)):
    """
    Accept or reject all signals for a ticker+direction group.

    When ACCEPTED: all active signals for this ticker+direction get user_action='SELECTED'.
    When REJECTED: all active signals for this ticker+direction get user_action='DISMISSED'.

    A Redis key is set to suppress new Insights for this ticker+direction for 24 hours
    (matches the signal query window so rejected tickers don't reappear from new strategy fires).
    """
    pool = await get_postgres_client()
    action = body.action.upper()
    ticker = body.ticker.upper()
    direction = body.direction.upper()

    if action not in ("ACCEPTED", "REJECTED"):
        raise HTTPException(status_code=400, detail="action must be ACCEPTED or REJECTED")

    # R-IV.584(e): through the one author, so both columns move together.
    #
    # An ACCEPTED group stays ACTIVE and is only marked SELECTED. Acceptance here is the
    # principal saying "I want this", not that a position exists -- the position routes are what
    # write ACCEPTED_STOCKS / ACCEPTED_OPTIONS, and claiming one of those here would report a
    # trade that had not been placed.
    from models.signal_lifecycle import (ACTIVE as _ACTIVE, DISMISSED as _DISMISSED,
                                         SELECTED as _SELECTED)
    from services.signal_lifecycle import ACTOR_PRINCIPAL, set_state_many

    note_text = f"Group {action.lower()} via dashboard"
    target = _DISMISSED if action == "REJECTED" else _SELECTED

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT signal_id FROM signals
                WHERE UPPER(ticker) = $1 AND UPPER(direction) = $2
                  AND status = $3 AND user_action IS NULL""",
            ticker, direction, _ACTIVE)
        ids = [r["signal_id"] for r in rows]
        outcome = await set_state_many(
            conn, ids, target, reason=note_text, actor=ACTOR_PRINCIPAL,
            ruling="R-IV.584(e)", only_if=[_ACTIVE], note=note_text)
        count = outcome["changed"]
        if action == "ACCEPTED" and ids:
            await conn.execute(
                "UPDATE signals SET selected_at = NOW() WHERE signal_id = ANY($1::text[])", ids)

    # Set Redis suppression key — prevents this ticker+direction from reappearing
    # for 24 hours (matches signal query window)
    try:
        from database.redis_client import get_redis_client
        redis = await get_redis_client()
        if redis:
            suppress_key = f"insight_acted:{ticker}:{direction}"
            await redis.set(suppress_key, action, ex=INSIGHT_SUPPRESSION_SECONDS)
    except Exception as e:
        logger.warning(f"Failed to set suppression key: {e}")

    logger.info(f"Group {action}: {ticker} {direction} — {count} signals updated")
    return {
        "action": action,
        "ticker": ticker,
        "direction": direction,
        "signals_updated": count,
    }


@router.get("/trade-ideas/main-feed")
async def get_main_feed():
    """
    ZEUS Phase 3 — Tiered main feed with 3-tier fallback.

    Priority order:
      1. top_feed  — whale + Pythia-backed conviction plays (≥3 groups)
      2. watchlist — high-quality monitored-name setups (≥3 groups)
      3. ta_feed   — top 10 TA scanner results by score (no minimum)

    Returns {feed_source, banner, groups, total_groups}.
    When ZEUS routing is disabled returns {feed_source: "pre_zeus", ...} with no groups
    (no banner, no tab switching in UI).
    """
    from config import ZEUS_TIERED_ROUTING_ENABLED

    pool = await get_postgres_client()

    if not ZEUS_TIERED_ROUTING_ENABLED:
        # R-IV.1656(b)3: this went through /trade-ideas/grouped, which is for a signed-in caller and adds
        # the position each name touches, and this route asks for no sign-in. It also never worked: called
        # as a function, that route's defaults are Query objects, so it raised. With tiered routing off
        # there is no feed to serve in the open; a signed-in page reads /trade-ideas/grouped itself.
        return {"feed_source": "pre_zeus", "banner": None, "groups": [], "total_groups": 0}

    TIER_CONFIG = [
        ("top_feed",  3,    "TOP FEED \u2014 Conviction plays with whale + Pythia backing"),
        ("watchlist", 3,    "WATCHLIST \u2014 High-quality setups on monitored names"),
        ("ta_feed",   None, "TA FEED \u2014 Top technical setups by score"),
    ]

    for tier, min_groups, banner in TIER_CONFIG:
        try:
            groups = await _query_tier_groups(pool, tier)
        except Exception as e:
            logger.warning("main-feed tier query failed for %s: %s", tier, e)
            groups = []

        if min_groups is None or len(groups) >= min_groups:
            return {
                "feed_source": tier,
                "banner": banner,
                "groups": groups[:10] if tier == "ta_feed" else groups,
                "total_groups": len(groups),
            }

    # All tiers empty — return empty ta_feed
    return {
        "feed_source": "ta_feed",
        "banner": "TA FEED \u2014 Top technical setups by score",
        "groups": [],
        "total_groups": 0,
    }


@router.get("/trade-ideas/{signal_id}")
async def get_trade_idea_detail(signal_id: str, _=Depends(require_api_key)):
    """Get full detail for a single signal including enrichment and committee data."""
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM signals WHERE signal_id = $1", signal_id)

    if not row:
        raise HTTPException(status_code=404, detail="Signal not found")

    return serialize_db_row(dict(row))


@router.patch("/trade-ideas/{signal_id}/status")
async def update_trade_idea_status(signal_id: str, body: StatusUpdate, _=Depends(require_api_key)):
    """
    Update signal lifecycle status with optimistic locking.

    Valid transitions:
    - ACTIVE -> DISMISSED, ACCEPTED_STOCKS, ACCEPTED_OPTIONS, COMMITTEE_REVIEW
    - COMMITTEE_REVIEW -> ACTIVE (re-evaluate), ACCEPTED_STOCKS, ACCEPTED_OPTIONS, DISMISSED

    Rejects transitions from terminal states (already DISMISSED/ACCEPTED/EXPIRED).
    """
    pool = await get_postgres_client()
    new_status = body.status.upper()

    terminal_states = {"DISMISSED", "ACCEPTED_STOCKS", "ACCEPTED_OPTIONS", "EXPIRED"}

    async with pool.acquire() as conn:
        # Optimistic lock: check current status
        current = await conn.fetchrow(
            "SELECT status, user_action FROM signals WHERE signal_id = $1", signal_id
        )
        if not current:
            raise HTTPException(status_code=404, detail="Signal not found")

        current_status = current["status"] or "ACTIVE"
        if current_status in terminal_states:
            raise HTTPException(
                status_code=409,
                detail=f"Signal already in terminal state: {current_status}",
            )

        # Map new status to legacy user_action for backward compatibility
        user_action_map = {
            "DISMISSED": "DISMISSED",
            "ACCEPTED_STOCKS": "SELECTED",
            "ACCEPTED_OPTIONS": "SELECTED",
        }
        user_action = user_action_map.get(new_status)

        # Build update — only use columns guaranteed to exist
        update_fields = [
            "status = $2",
        ]
        update_params = [signal_id, new_status]
        param_idx = 3

        if user_action:
            update_fields.append(f"user_action = ${param_idx}")
            update_params.append(user_action)
            param_idx += 1

            if user_action == "DISMISSED":
                update_fields.append(f"dismissed_at = ${param_idx}")
                update_params.append(datetime.utcnow())
                param_idx += 1

        if body.reason:
            update_fields.append(f"notes = ${param_idx}")
            update_params.append(body.reason)
            param_idx += 1

        # Set committee_requested_at when transitioning to COMMITTEE_REVIEW
        if new_status == "COMMITTEE_REVIEW":
            update_fields.append(f"committee_requested_at = COALESCE(committee_requested_at, ${param_idx})")
            update_params.append(datetime.utcnow())
            param_idx += 1

        await conn.execute(
            f"UPDATE signals SET {', '.join(update_fields)} WHERE signal_id = $1",
            *update_params,
        )

    logger.info(f"📋 Signal {signal_id}: {current_status} → {new_status} (via {body.decision_source})")
    return {"signal_id": signal_id, "previous_status": current_status, "new_status": new_status}


@router.post("/trade-ideas/expire")
async def expire_stale_signals(_=Depends(require_api_key)):
    """
    Auto-expire signals past their expires_at timestamp.
    Called by cron or scheduler. Safe to call frequently (idempotent).

    A system expiry is NOT a user dismissal (R-IV.434(b)): it records user_action
    'EXPIRED', so the legacy feeds' 24-hour hide -- which keys on 'DISMISSED', a human's
    decision about a ticker -- does not fire when an idea simply runs out of time.
    Rows expired before this change keep the 'DISMISSED' they were written with.
    """
    from models.signal_lifecycle import ACTIVE as _ACTIVE, EXPIRED as _EXPIRED
    from services.signal_lifecycle import ACTOR_AGE_SWEEP, set_state_many

    pool = await get_postgres_client()

    async with pool.acquire() as conn:
        # R-IV.584(e): THE `status = 'ACTIVE'` SCOPE STAYS, and now it is honest. This was the
        # ONLY writer that kept both columns in step, and that predicate meant a row which had
        # drifted out of ACTIVE could never be brought back -- precisely how 750 rows came to
        # sit in a state nobody had put them in and nothing could take them out of. The drift is
        # fixed at its four sources; this stays scoped to live rows because expiring a row that
        # is already over is not this job's business. `only_if` makes that scope a REFUSAL that
        # gets counted, rather than a WHERE clause that silently matches nothing.
        stale = await conn.fetch("""
            SELECT signal_id FROM signals
             WHERE status = $1
               AND (
                   (expires_at IS NOT NULL AND expires_at < NOW())
                   OR (expires_at IS NULL AND created_at < NOW() - INTERVAL '24 hours')
               )
        """, _ACTIVE)
        ids = [r["signal_id"] for r in stale]
        outcome = await set_state_many(
            conn, ids, _EXPIRED, reason="past its expiry", actor=ACTOR_AGE_SWEEP,
            ruling="R-IV.584(e)", only_if=[_ACTIVE])
        count = outcome["changed"]
        if outcome["unchanged"]:
            logger.warning("expiry: %d row(s) refused", outcome["unchanged"])
        await conn.execute("""
            UPDATE signals SET dismissed_at = NOW()
             WHERE signal_id = ANY($1::text[]) AND dismissed_at IS NULL
        """, ids)

    if count > 0:
        logger.info(f"🕐 Expired {count} stale signals")

    return {"expired_count": count}


@router.get("/enrichment/status")
async def get_enrichment_status():
    """
    Check universe enrichment cache health.
    Returns cache coverage and staleness for monitoring.
    """
    import json as _json
    from database.redis_client import get_redis_client
    from enrichment.universe_cache import UNIVERSE_CACHE_PREFIX, get_watchlist_tickers

    client = await get_redis_client()
    tickers = await get_watchlist_tickers()

    cached = 0
    stale = 0
    samples = {}

    for ticker in tickers[:20]:  # Sample first 20
        try:
            raw = await client.get(f"{UNIVERSE_CACHE_PREFIX}{ticker}")
            if raw:
                data = _json.loads(raw)
                cached += 1
                refreshed = data.get("refreshed_at", "")
                has_atr = data.get("atr_14") is not None
                has_vol = data.get("avg_volume_20d") is not None
                has_iv = data.get("iv_rank") is not None
                samples[ticker] = {
                    "refreshed_at": refreshed,
                    "atr": has_atr,
                    "volume": has_vol,
                    "iv_rank": has_iv,
                }

                # Check staleness (> 3 hours old)
                if refreshed:
                    try:
                        age = datetime.utcnow() - datetime.fromisoformat(refreshed)
                        if age.total_seconds() > 10800:
                            stale += 1
                    except (ValueError, TypeError):
                        pass
            else:
                samples[ticker] = {"status": "not_cached"}
        except Exception:
            samples[ticker] = {"status": "error"}

    return {
        "total_watchlist": len(tickers),
        "cached": cached,
        "stale": stale,
        "coverage_pct": round((cached / max(len(tickers[:20]), 1)) * 100, 1),
        "samples": samples,
    }
