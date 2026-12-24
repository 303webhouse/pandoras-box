"""
UW Flow Events Poller — ZEUS Phase 1A.0

Polls Unusual Whales per-ticker flow data every 5 min during market hours,
aggregates into the flow_events schema, writes to Postgres.

Response schema (verified from api_spec.yaml):
  /api/stock/{ticker}/flow-recent returns a list of "Flow per expiry" objects,
  each containing call_premium, put_premium, call_volume, put_volume (pre-split,
  already aggregated by expiry). We sum across all expiry rows per ticker.

Downstream consumers:
  - pipeline.py P2C block (flow enrichment scoring)
  - wh_accumulation.py scanner
  - Committee flow briefings
"""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional

from database.postgres_client import get_postgres_client
from config.liquid_universe import LIQUID_UNIVERSE

logger = logging.getLogger("uw_flow_poller")

POLLER_CONFIG = {
    "max_errors_before_skip": 3,
}

# L1.0 Chunk 4: trimmed 40->20 to the L0.2 liquid allowlist (UW budget).
# Single source of truth = config/liquid_universe.py.
FLOW_POLLER_TICKERS = sorted(LIQUID_UNIVERSE)


# R-IV.1638(i)5 -- the vendor's flow-per-expiry row carries the premium that traded at the ask
# (the buyer paid) and at the bid (the seller received): api_spec.yaml "Flow per expiry",
# call_premium_ask_side / call_premium_bid_side / put_premium_ask_side / put_premium_bid_side.
SIDE_FIELDS = ("call_premium_ask_side", "call_premium_bid_side",
               "put_premium_ask_side", "put_premium_bid_side")
NO_SIDES = {"call_bought": None, "call_sold": None, "put_bought": None, "put_sold": None,
            "net_bought": None}


def sum_side_premiums(flow_rows) -> Dict[str, Optional[int]]:
    """Sum the four buyer/seller premiums across a ticker's expiry rows, in dollars.

    net_bought = (calls bought - calls sold) - (puts bought - puts sold): positive when the
    money paid up for calls or sold puts. Display only -- sentiment, flow_sentiment and every
    figure another part reads are computed elsewhere and are untouched.

    When no row carries any of the four fields the answer is None for all five (unavailable),
    NOT 0 -- a zero would read as "balanced".
    """
    tot = {k: 0.0 for k in SIDE_FIELDS}
    seen = False
    for row in flow_rows or ():
        for k in SIDE_FIELDS:
            try:
                v = row.get(k)
                if v is None or v == "":
                    continue
                tot[k] += float(v)
                seen = True
            except (ValueError, TypeError, AttributeError):
                continue
    if not seen:
        return dict(NO_SIDES)
    cb = int(tot["call_premium_ask_side"])
    cs = int(tot["call_premium_bid_side"])
    pb = int(tot["put_premium_ask_side"])
    ps = int(tot["put_premium_bid_side"])
    return {"call_bought": cb, "call_sold": cs, "put_bought": pb, "put_sold": ps,
            "net_bought": (cb - cs) - (pb - ps)}


def tide_leaders(rows, n: int = 5, universe=None) -> Dict:
    """WHO MOVES THE TIDE (R-IV.1638(i)5): the n most bullish and n most bearish names by
    net_bought, in $M, marked with how many names it covers.

    RULE (h): this never shows which names Nick holds. Rows are kept ONLY if the ticker is in
    the poller's fixed public universe (default FLOW_POLLER_TICKERS = the liquid allowlist);
    positions are never read here. A row without a net (vendor sent no sides) is not counted.

    Bullish = largest positive nets, bearish = most negative nets; a name never appears on the
    wrong side, so a thin day can return fewer than n on a side.
    Returns {"covers": int, "label": "20 names", "bullish": [...], "bearish": [...]}, each entry
    {"ticker", "net_m"} with net_m in $M (2 dp).
    """
    uni = {t.upper() for t in (universe if universe is not None else FLOW_POLLER_TICKERS)}
    latest: Dict[str, float] = {}
    for r in rows or ():
        try:
            t = str(r.get("ticker") or "").upper()
            v = r.get("net_bought")
            if t not in uni or v is None:
                continue
            latest[t] = float(v)
        except (ValueError, TypeError, AttributeError):
            continue
    ranked = sorted(latest.items(), key=lambda kv: (-kv[1], kv[0]))
    bull = [{"ticker": t, "net_m": round(v / 1e6, 2)} for t, v in ranked if v > 0][:n]
    bear = [{"ticker": t, "net_m": round(v / 1e6, 2)}
            for t, v in sorted(latest.items(), key=lambda kv: (kv[1], kv[0])) if v < 0][:n]
    return {"covers": len(latest), "label": "%d names" % len(latest),
            "bullish": bull, "bearish": bear}


async def load_tide_rows(pool, lookback_hours: int = 72) -> List[Dict]:
    """Newest flow_events row per universe ticker with its net (read only, no vendor call).
    Rows are the flow-per-expiry day total, so the newest row is the day so far."""
    if not pool:
        return []
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT DISTINCT ON (ticker) ticker, net_bought::float8 AS net_bought, captured_at
            FROM flow_events
            WHERE captured_at >= NOW() - ($1 * INTERVAL '1 hour')
              AND ticker = ANY($2::text[])
            ORDER BY ticker, captured_at DESC
            """,
            lookback_hours, list(FLOW_POLLER_TICKERS),
        )
    return [dict(r) for r in rows]


async def aggregate_ticker_flow(ticker: str) -> Optional[Dict]:
    """
    Fetch per-ticker flow from UW and aggregate across all expiry rows.
    Flow-per-expiry schema: call_premium (str), put_premium (str),
    call_volume (int), put_volume (int) — already split by UW.
    """
    from integrations.uw_api import get_flow_per_expiry, _get_regular_session_change

    try:
        flow_data = await get_flow_per_expiry(ticker)
    except Exception as e:
        logger.debug("Flow fetch failed for %s: %s", ticker, e)
        return None

    if not flow_data:
        return None

    # Sum call/put premiums and volumes across all expiry rows
    call_premium = 0.0
    put_premium = 0.0
    call_volume = 0
    put_volume = 0

    for row in flow_data:
        try:
            call_premium += float(row.get("call_premium", 0) or 0)
            put_premium += float(row.get("put_premium", 0) or 0)
            call_volume += int(row.get("call_volume", 0) or 0)
            put_volume += int(row.get("put_volume", 0) or 0)
        except (ValueError, TypeError):
            continue

    # R-IV.1638(i)5: which side paid. NEW figures only -- nothing below reads them.
    sides = sum_side_premiums(flow_data)

    total_premium = call_premium + put_premium
    if total_premium == 0 and call_volume == 0 and put_volume == 0:
        return None

    # P/C ratio: put_volume / call_volume
    pc_ratio = None
    if call_volume > 0:
        pc_ratio = round(put_volume / call_volume, 4)
    elif put_volume > 0:
        pc_ratio = 999.0  # all-put sentinel

    # Flow sentiment from P/C ratio and premium dominance
    sentiment = "NEUTRAL"
    if pc_ratio is not None:
        if pc_ratio < 0.7:
            sentiment = "BULLISH"
        elif pc_ratio > 1.3:
            sentiment = "BEARISH"
    # Premium-weighted override
    if put_premium > 0 and call_premium > put_premium * 2:
        sentiment = "BULLISH"
    elif call_premium > 0 and put_premium > call_premium * 2:
        sentiment = "BEARISH"

    # Cached-quote restore (2026-06-22): repopulate price/change_pct/volume from the
    # proven P1.10 regular-session helper — one /ohlc/1d call, session-invariant,
    # NOT the flaky /stock-state Chunk 4 removed. Feeds wh_reversal's price gate
    # (flow_events.price) AND flow_radar divergence (uw:flow change_pct). Defensive:
    # a UW miss leaves the fields None (degrade, never crash) — matches prior nulls.
    price = None
    change_pct = None
    volume = None
    try:
        reg = await _get_regular_session_change(ticker)
        if reg:
            price = reg.get("today_close")
            change_pct = reg.get("change_pct")
            volume = reg.get("today_volume")
    except Exception as _qe:
        logger.debug("reg-session quote enrich failed for %s: %s", ticker, type(_qe).__name__)

    return {
        "ticker": ticker,
        "pc_ratio": pc_ratio,
        "call_volume": call_volume,
        "put_volume": put_volume,
        "total_premium": int(total_premium),
        "call_premium": int(call_premium),
        "put_premium": int(put_premium),
        "flow_sentiment": sentiment,
        "price": float(price) if price is not None else None,
        "change_pct": float(change_pct) if change_pct is not None else None,
        "volume": int(volume) if volume is not None else None,
        "source": "railway_poller",
        **sides,
    }


def build_flow_summary(row: Dict) -> Dict:
    """Canonical uw:flow:{ticker} committee-flow summary — the contract read by
    flow_radar / cta_scanner / contrarian_qualifier / unified_positions.

    sentiment is PREMIUM-based (BULLISH if call_premium > put_premium*1.3, etc.)
    to MATCH the legacy canonical writer — NOT row['flow_sentiment'], which is the
    poller's volume-based definition (kept for flow_events/Postgres only). Single
    source of the committee flow contract; exercised directly by the unit test so
    a writer/reader shape or sentiment-semantics drift is caught (the Chunk-2 trap).
    """
    cp = row.get("call_premium") or 0
    pp = row.get("put_premium") or 0
    if cp > pp * 1.3:
        sentiment = "BULLISH"
    elif pp > cp * 1.3:
        sentiment = "BEARISH"
    else:
        sentiment = "NEUTRAL"
    pc = row.get("pc_ratio")
    if pc == 999.0:  # all-put sentinel — don't leak the magic number to readers/UI
        pc = None    # (bearishness is already carried by sentiment)
    return {
        "ticker": row["ticker"],
        "sentiment": sentiment,
        "pc_ratio": pc,
        "call_premium": cp,
        "put_premium": pp,
        "total_premium": row.get("total_premium"),
        "net_premium": cp - pp,
        "call_volume": row.get("call_volume"),
        "put_volume": row.get("put_volume"),
        "change_pct": row.get("change_pct"),   # None — snapshot dropped in Chunk 4
        # NOTE: unusual_count intentionally omitted — neither this poller nor the
        # legacy writer ever produced it; cta_scanner's read was always None
        # (pre-existing, zero regression).
        "source": "railway_poller",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


async def run_flow_poller():
    """
    Main poller entry point. Called every 5 min by main.py uw_flow_poller_loop.
    Iterates FLOW_POLLER_TICKERS, aggregates flow, writes to flow_events.
    """
    pool = await get_postgres_client()
    if not pool:
        logger.error("Flow poller: no Postgres pool")
        return

    # L1.0 Path A: this poller is now the SINGLE writer of the committee uw:flow:*
    # summary keys (canonical shape). Redis publish is best-effort; the Postgres
    # flow_events write is the source of truth.
    from database.redis_client import get_redis_client
    redis = await get_redis_client()

    written = 0
    errors = 0
    redis_writes = 0  # F2: successful uw:flow:* publishes this run (health visibility)
    logger.info("UW flow poller run starting — %d tickers", len(FLOW_POLLER_TICKERS))

    for ticker in FLOW_POLLER_TICKERS:
        try:
            row = await aggregate_ticker_flow(ticker)
            if not row:
                continue

            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO flow_events
                        (ticker, pc_ratio, call_volume, put_volume, total_premium,
                         call_premium, put_premium, flow_sentiment, price, change_pct,
                         volume, source, captured_at,
                         call_bought, call_sold, put_bought, put_sold, net_bought)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, NOW(),
                            $13, $14, $15, $16, $17)
                """,
                    row["ticker"],
                    row["pc_ratio"],
                    row["call_volume"],
                    row["put_volume"],
                    row["total_premium"],
                    row["call_premium"],
                    row["put_premium"],
                    row["flow_sentiment"],
                    row["price"],
                    row["change_pct"],
                    row["volume"],
                    row["source"],
                    row.get("call_bought"),
                    row.get("call_sold"),
                    row.get("put_bought"),
                    row.get("put_sold"),
                    row.get("net_bought"),
                )
            written += 1

            # L1.0 Path A: publish the canonical committee summary (sole writer of
            # uw:flow:*). TTL gives honest staleness / dead-feed detection.
            if redis:
                payload = json.dumps(build_flow_summary(row))
                for _attempt in (1, 2):  # F3: retry-once — 7/1 RCA was a TRANSIENT Upstash blip
                    try:
                        await redis.set(f"uw:flow:{row['ticker']}", payload, ex=900)
                        redis_writes += 1
                        break
                    except Exception as _re:
                        if _attempt == 2:
                            # AEGIS log hygiene: type only, never the exception body (no DSN leak).
                            # F2: distinct greppable tag "uw:flow publish failed" for outage triage.
                            logger.warning("uw:flow publish failed for %s: %s", ticker, type(_re).__name__)
                        else:
                            await asyncio.sleep(0.15)

        except Exception as e:
            errors += 1
            logger.warning("Flow poller failed for %s: %s", ticker, e)
            if errors >= POLLER_CONFIG["max_errors_before_skip"]:
                logger.error("Flow poller: error threshold %d hit, ending run early", errors)
                break

    # F2: stamp last-successful-write so /api/uw/health surfaces a Redis-write
    # outage same-day (7/1 stayed invisible for a full RTH). Best-effort; if this
    # meta write also fails during an outage, the key goes stale -> health shows a
    # growing age -> the outage is visible (reads survive even when writes fail).
    if redis and redis_writes > 0:
        try:
            await redis.set("uw:flow:_meta:last_write", datetime.now(timezone.utc).isoformat())
        except Exception:
            pass

    logger.info("UW flow poller complete — %d written, %d errors, %d redis", written, errors, redis_writes)
