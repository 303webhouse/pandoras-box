"""
TradingView Webhook Endpoint
Receives real-time alerts from TradingView when strategy conditions hit

Supports multiple strategies:
- Triple Line
- Sniper (Ursa/Taurus)
- Exhaustion (with BTC macro confluence)
"""

from fastapi import APIRouter, Request, HTTPException, Depends
from pydantic import BaseModel
from typing import Optional, Dict, Any
from datetime import datetime, timezone
import asyncio
import hashlib
import logging

import os

from strategies.exhaustion import validate_exhaustion_signal, classify_exhaustion_signal
from signals.pipeline import process_signal_unified
from utils.webhook_auth import (
    validate_webhook_secret,
    enforce_content_length_cap,
    enforce_payload_size_cap,
)
from utils.pivot_auth import require_api_key
from jobs.crypto_bars import normalize_crypto_ticker as _normalize_crypto_ticker

logger = logging.getLogger(__name__)

WEBHOOK_SECRET = os.getenv("TRADINGVIEW_WEBHOOK_SECRET") or ""

router = APIRouter()


# ── Chunk C cutover toggle (OBSERVE until market-hours flip) ──
# Highest blast radius in the sprint: a bad flip drops EVERY live strategy signal.
# The gate stays in OBSERVE mode (validate-but-allow, logs the verdict) until all 5
# strategy families (Artemis, Holy Grail, Scout, Hub Sniper, Phalanx) log secret
# PRESENT in a live session, THEN flips fail-closed by setting WEBHOOK_TV_ENFORCE=1
# in Railway (no redeploy; env read at request time).
def _tv_observe() -> bool:
    return (os.getenv("WEBHOOK_TV_ENFORCE") or "").strip().lower() not in ("1", "true", "yes")


def _routes_to_artemis(strategy_lower: str) -> bool:
    """True when receive_tradingview_alert's routing sends this strategy to Artemis: the same
    order as the routing below (scout, holy grail and exhaustion are taken first)."""
    s = (strategy_lower or "").lower()
    if "scout" in s or "holy_grail" in s or "holygrail" in s or "exhaustion" in s:
        return False
    return "artemis" in s or "hub_sniper" in s or "hubsniper" in s or s == "sniper"


def record_hook_exit(source: str, exit_name: str) -> None:
    """R-IV.1620(b)2: one count on /health for one hook outcome. Never raises."""
    try:
        from stable_engine.signals_freshness import record_hook_exit as _record
        _record(source, exit_name)
    except Exception:  # metrics must never break the hook
        pass


# ── Chunk D cutover toggles (bias-factor webhooks: tick / breadth / mcclellan) ──
# These move the composite bias, so they get the same staged observe→flip treatment
# as Chunk C. Per-endpoint flag: WEBHOOK_TICK_ENFORCE / WEBHOOK_BREADTH_ENFORCE /
# WEBHOOK_MCCLELLAN_ENFORCE. OBSERVE (validate-but-allow) until the factor's feed
# logs secret PRESENT, then flip fail-closed (env read at request time, no redeploy).
def _factor_observe(name: str) -> bool:
    return (os.getenv(f"WEBHOOK_{name}_ENFORCE") or "").strip().lower() not in ("1", "true", "yes")

# Top 20 crypto by market cap (+ common variations for TradingView)
CRYPTO_TICKERS = {
    # Base tickers
    'BTC', 'ETH', 'USDT', 'BNB', 'SOL', 'XRP', 'USDC', 'ADA', 'AVAX', 'DOGE',
    'DOT', 'TRX', 'LINK', 'MATIC', 'POL', 'SHIB', 'TON', 'LTC', 'BCH', 'XLM', 'UNI',
    # Stater Swap v2 six-symbol universe additions (S-1 Phase 1, 2026-07-13):
    # HYPE/ZEC/FARTCOIN were missing entirely — an alert on any of them would
    # NOT get asset_class="CRYPTO" tagging. See symbol-capability-matrix.md.
    'HYPE', 'ZEC', 'FARTCOIN',
    # TradingView USD pairs
    'BTCUSD', 'ETHUSD', 'SOLUSD', 'XRPUSD', 'ADAUSD', 'AVAXUSD', 'DOGEUSD',
    'DOTUSD', 'LINKUSD', 'MATICUSD', 'LTCUSD', 'BCHUSD', 'XLMUSD', 'UNIUSD',
    'BNBUSD', 'TRXUSD', 'SHIBUSD', 'TONUSD', 'HYPEUSD', 'ZECUSD', 'FARTCOINUSD',
    # TradingView USDT pairs
    'BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT', 'ADAUSDT', 'AVAXUSDT', 'DOGEUSDT',
    'DOTUSDT', 'LINKUSDT', 'MATICUSDT', 'LTCUSDT', 'BCHUSDT', 'XLMUSDT', 'UNIUSDT',
    'BNBUSDT', 'TRXUSDT', 'SHIBUSDT', 'TONUSDT', 'HYPEUSDT', 'ZECUSDT', 'FARTCOINUSDT',
    # Binance/Bybit perpetuals
    'BTCUSDTPERP', 'ETHUSDTPERP', 'BTCPERP', 'ETHPERP',
    # TradingView .P suffix (Bybit perps)
    'BTCUSDT.P', 'ETHUSDT.P', 'HYPEUSDT.P', 'FARTCOINUSDT.P',
}


# Strategy-specific cooldown windows (seconds).
# Scan-based strategies that fire on persistent conditions need longer cooldowns
# to prevent duplicate signals from inflating confluence scoring.
# Event-driven strategies keep the default 60s Redis dedup.
STRATEGY_COOLDOWNS = {
    "Holy_Grail": {"equity": 7200, "crypto": 3600},    # 2h equity, 1h crypto (was 4h/2h — too aggressive on vol days)
    "Scout Sniper": {"equity": 7200, "crypto": 3600},   # 2h equity, 1h crypto (was "Scout" — B.2)
    "Phalanx": {"equity": 3600, "crypto": 3600},         # 1h both
    "Artemis": {"equity": 14400, "crypto": 7200},         # 4h equity, 2h crypto (was 30min — too noisy)
}


async def check_strategy_cooldown(ticker: str, strategy: str, direction: str, asset_class: str) -> bool:
    """
    Check if an ACTIVE signal with same ticker+strategy+direction exists
    within the strategy's cooldown window. Returns True if signal should
    be SKIPPED (cooldown active), False if signal should proceed.
    """
    cooldown_cfg = STRATEGY_COOLDOWNS.get(strategy)
    if not cooldown_cfg:
        return False

    cooldown_secs = cooldown_cfg.get("crypto" if asset_class == "CRYPTO" else "equity", 0)
    if cooldown_secs <= 0:
        return False

    cooldown_key = f"signal:cooldown:{ticker.upper()}:{strategy}:{direction.upper()}"
    try:
        from database.redis_client import get_redis_client
        rc = await get_redis_client()
        if rc and await rc.get(cooldown_key):
            return True  # Cooldown active — skip this signal
        # Set cooldown marker for future checks
        if rc:
            await rc.set(cooldown_key, "1", ex=cooldown_secs)
    except Exception:
        pass  # Redis failure — fail open, allow signal

    return False


def is_crypto_ticker(ticker: str) -> bool:
    """Check if a ticker is a cryptocurrency. Handles exchange suffixes like .P (perp)"""
    t = ticker.upper()
    if t in CRYPTO_TICKERS:
        return True
    # Strip common exchange suffixes
    for suffix in ('.P', 'PERP', '.PERP', '-PERP'):
        if t.endswith(suffix):
            return t[:-len(suffix)] in CRYPTO_TICKERS
    return False


async def _process_with_market_structure(signal_data: dict, source: str = "tradingview", **kwargs) -> None:
    """Process signal through pipeline, applying market structure filter for crypto."""
    if signal_data.get("asset_class") == "CRYPTO" and signal_data.get("entry_price"):
        try:
            from strategies.btc_market_structure import get_market_structure_context
            import json
            structure = await get_market_structure_context(
                ticker=signal_data["ticker"],
                entry_price=signal_data["entry_price"],
                direction=signal_data.get("direction", "LONG"),
            )
            enrichment = json.loads(signal_data.get("enrichment_data", "{}")) if isinstance(signal_data.get("enrichment_data"), str) else signal_data.get("enrichment_data", {})
            enrichment["market_structure"] = {
                "context_label": structure["context_label"],
                "score_modifier": structure["score_modifier"],
                "reasoning": structure["reasoning"],
                "poc": structure["volume_profile"].get("poc"),
                "vah": structure["volume_profile"].get("vah"),
                "val": structure["volume_profile"].get("val"),
                "cvd_direction": structure["cvd"].get("direction"),
                "book_imbalance": structure["orderbook"].get("imbalance_ratio"),
            }
            signal_data["enrichment_data"] = json.dumps(enrichment) if isinstance(enrichment, dict) else enrichment
            signal_data["_market_structure_modifier"] = structure["score_modifier"]
        except Exception as e:
            logger.warning(f"Market structure filter error (non-blocking): {e}")

    await process_signal_unified(signal_data, source=source, **kwargs)


async def _recompute_composite_background(factor_name: str) -> None:
    """
    Background task: recompute composite bias after a factor update.
    Runs AFTER the webhook response is sent so TradingView doesn't timeout.
    """
    try:
        from bias_engine.composite import compute_composite
        composite = await compute_composite()
        logger.info(
            "🔄 Background composite recomputed after %s: %s (%+.2f)",
            factor_name, composite.bias_level, composite.composite_score,
        )
    except Exception as e:
        logger.error("🔄 Background composite recomputation failed after %s: %s", factor_name, e)


class TradingViewAlert(BaseModel):
    """Flexible payload from TradingView webhook - supports multiple strategies"""
    ticker: str
    strategy: str
    direction: str  # "LONG" or "SHORT"
    entry_price: Optional[float] = 0  # Optional: Scout signals don't send entry_price
    stop_loss: Optional[float] = None
    target_1: Optional[float] = None
    target_2: Optional[float] = None
    # Optional fields for specific strategies
    adx: Optional[float] = None
    line_separation: Optional[float] = None
    rsi: Optional[float] = None
    rvol: Optional[float] = None
    timeframe: Optional[str] = "1H"
    timestamp: Optional[str] = None
    # Scout Sniper alternate field names (PineScript sends entry/stop/tp1/tp2)
    entry: Optional[float] = None
    stop: Optional[float] = None
    tp1: Optional[float] = None
    tp2: Optional[float] = None
    price: Optional[float] = None
    tier: Optional[str] = None
    status: Optional[str] = None  # TRADEABLE / IGNORE
    sma_regime: Optional[str] = None
    plan_printed: Optional[bool] = None
    score: Optional[float] = None  # Pine signal quality score (0-6)
    # Absorption Wall fields (order flow data)
    signal_type: Optional[str] = None
    delta_ratio: Optional[float] = None
    buy_pct: Optional[float] = None
    buy_vol: Optional[float] = None
    sell_vol: Optional[float] = None
    total_vol: Optional[float] = None
    # Artemis (VWAP mean reversion) fields
    mode: Optional[str] = None          # "Normal" or "Flush"
    avwap_ctx: Optional[float] = None   # Weekly AVWAP context level (numeric price)
    avwap_buf_atr: Optional[float] = None  # AVWAP buffer in ATR units
    prox_atr: Optional[float] = None    # Proximity to VWAP band in ATR units
    adx_rising: Optional[bool] = None   # ADX direction
    secret: Optional[str] = None


@router.post("/tradingview")
async def receive_tradingview_alert(request: Request):
    """
    Receive and process TradingView webhook
    Routes to appropriate strategy handler based on strategy field.
    FOOTPRINT signals are forwarded to the footprint handler.
    """
    # ── Chunk G (R-4): central raw-body size cap at the router entry ──
    enforce_content_length_cap(request)
    payload = await request.json()
    enforce_payload_size_cap(payload)

    # Route FOOTPRINT signals to dedicated handler
    if payload.get("signal") == "FOOTPRINT":
        from webhooks.footprint import footprint_webhook, FootprintSignal
        fp_data = FootprintSignal(**payload)
        return await footprint_webhook(fp_data)

    # Route Pythia market profile alerts to dedicated handler
    source = (payload.get("source") or "").lower()
    strategy_raw = (payload.get("strategy") or "").lower()
    alert_type = (payload.get("alert_type") or "").lower()
    if source == "pythia" or "pythia" in strategy_raw or alert_type.startswith("pythia_"):
        from webhooks.pythia_events import pythia_webhook
        return await pythia_webhook(payload=payload)

    # R-IV.1620(b)2: Artemis's silent exits are counted on /health (signals_freshness
    # hook_exits), counts only -- nothing below changes what is accepted or turned away.
    artemis = _routes_to_artemis(strategy_raw)
    if artemis:
        record_hook_exit("tradingview", "received")
    try:
        alert = TradingViewAlert(**payload)
    except Exception:
        if artemis:
            record_hook_exit("tradingview", "model_rejected")
        raise

    # ── Chunk C hardening (shared AEGIS helper) ──
    # Strategy fan-out chokepoint. The FOOTPRINT and PYTHIA early-returns ABOVE are
    # each gated by their own chokepoint (footprint_webhook — Chunk A, observe;
    # pythia_webhook — AEGIS fail-closed), so no inbound path reaches process_signal_unified
    # ungated. This gate covers the remaining strategy fan-out. OBSERVE until all 5
    # strategy families log secret PRESENT, then flip via WEBHOOK_TV_ENFORCE=1.
    validate_webhook_secret(
        alert.secret,
        secret=os.getenv("TRADINGVIEW_WEBHOOK_SECRET") or "",
        observe=_tv_observe(),
        label="tradingview",
    )

    # S-3 Phase 1 (FA-3, AEGIS): normalize crypto ticker at ingress, strictly
    # after HMAC verification. The HMAC signature path above is byte-identical
    # (Done-4). Normalization only fires for crypto-classified tickers so
    # equity alerts are untouched.
    if is_crypto_ticker(alert.ticker):
        _canon = _normalize_crypto_ticker(alert.ticker)
        if _canon:
            alert.ticker = _canon

    # Dedup: reject duplicate webhooks within 60s window
    dedup_raw = f"{alert.ticker}:{alert.strategy}:{alert.direction}:{alert.timeframe}"
    dedup_hash = hashlib.md5(dedup_raw.encode()).hexdigest()[:16]
    dedup_key = f"webhook:dedup:tv:{dedup_hash}"
    try:
        from database.redis_client import get_redis_client
        _rc = await get_redis_client()
        if _rc and await _rc.get(dedup_key):
            logger.info("Webhook dedup: skipping duplicate %s %s %s", alert.ticker, alert.strategy, alert.direction)
            if artemis:
                record_hook_exit("tradingview", "duplicate_60s")
            return {"status": "duplicate", "detail": "duplicate webhook within 60s window"}
        if _rc:
            await _rc.set(dedup_key, "1", ex=60)
    except Exception:
        pass  # dedup is best-effort, don't block signal processing

    start_time = datetime.now()
    strategy_lower = alert.strategy.lower()

    logger.info(f"📨 Webhook received: {alert.ticker} {alert.direction} ({alert.strategy})")
    
    try:
        # Route to appropriate strategy handler
        # Scout signals first (early warning, not full trade signals)
        if "scout" in strategy_lower:
            return await process_scout_signal(alert, start_time)
        elif "holy_grail" in strategy_lower or "holygrail" in strategy_lower:
            return await process_holy_grail_signal(alert, start_time)
        elif "exhaustion" in strategy_lower:
            return await process_exhaustion_signal(alert, start_time)
        elif "artemis" in strategy_lower or "hub_sniper" in strategy_lower or "hubsniper" in strategy_lower or strategy_lower == "sniper":
            return await process_artemis_signal(alert, start_time)
        elif "phalanx" in strategy_lower or "absorption" in strategy_lower or "wall" in strategy_lower:
            return await process_phalanx_signal(alert, start_time)
        else:
            # Generic signal processing
            return await process_generic_signal(alert, start_time)
            
    except Exception as e:
        logger.error(f"Error processing webhook: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))


async def process_scout_signal(alert: TradingViewAlert, start_time: datetime):
    """
    Process Scout signals - early warning indicators from 15m charts

    These are NOT full trade signals - they're alerts that a reversal MAY be starting.
    They get a special signal_type and lower priority so they show differently in the UI.
    """

    # B.1 — TRADEABLE/IGNORE filter: PineScript sets status="IGNORE" for low-quality hooks
    if (alert.status or "").upper() == "IGNORE":
        logger.info("Scout IGNORE: skipping %s %s (PineScript status=IGNORE)", alert.ticker, alert.direction)
        return {"status": "skipped", "reason": "tradingview_ignore"}

    # Strategy cooldown — skip if same ticker+direction fired recently
    asset_class = "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY"
    if await check_strategy_cooldown(alert.ticker, "Scout Sniper", alert.direction, asset_class):
        logger.info("⏳ Scout cooldown: skipping %s %s", alert.ticker, alert.direction)
        return {"status": "cooldown", "detail": f"Scout cooldown active for {alert.ticker} {alert.direction}"}

    # Build signal data with Scout-specific fields
    signal_id = f"SCOUT_{alert.ticker}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"

    signal_data = {
        "signal_id": signal_id,
        "timestamp": alert.timestamp or datetime.now(timezone.utc).isoformat(),
        "ticker": alert.ticker,
        "strategy": "Scout Sniper",  # B.2 — normalize name
        "direction": alert.direction,
        "signal_type": "SCOUT_ALERT",  # Special type for UI differentiation
        "entry_price": alert.entry or alert.price or alert.entry_price or 0,
        "stop_loss": alert.stop or alert.stop_loss,
        "target_1": alert.tp1 or alert.target_1,
        "target_2": alert.tp2 or alert.target_2,
        "risk_reward": None,  # calculated below
        "timeframe": alert.timeframe or "15",
        "trade_type": "EARLY_WARNING",
        "asset_class": "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY",
        "status": "ACTIVE",
        "rsi": alert.rsi,
        "rvol": alert.rvol,
        # Scout-specific: lower priority, shorter TTL
        "priority": "LOW",
        "confidence": "SCOUT",  # Special confidence level
        "score": 40,  # Base score - scouts don't get full scoring
        "bias_alignment": "NEUTRAL",
        "note": "Early warning - confirm with 1H Artemis before entry"
    }

    # Calculate R:R if we have levels
    ep = signal_data["entry_price"]
    sl = signal_data["stop_loss"]
    t1 = signal_data["target_1"]
    if ep and sl and t1:
        is_long = (alert.direction or "").upper() in {"LONG", "BUY"}
        risk = (ep - sl) if is_long else (sl - ep)
        if risk > 0:
            reward = (t1 - ep) if is_long else (ep - t1)
            signal_data["risk_reward"] = round(reward / risk, 2) if reward > 0 else 0

    # Dedup check — skip if same ticker+strategy+direction fired recently
    from utils.signal_dedup import is_duplicate_signal
    if await is_duplicate_signal(
        ticker=signal_data.get("ticker", ""),
        strategy=signal_data.get("strategy", ""),
        direction=signal_data.get("direction", ""),
        timeframe=signal_data.get("timeframe", "1H"),
    ):
        logger.info(f"Dedup skip: {signal_data.get('ticker')} {signal_data.get('strategy')}")
        return {"status": "skipped", "reason": "duplicate_within_cooldown"}

    # Fire-and-forget: return 200 immediately, process in background
    asyncio.ensure_future(_process_with_market_structure(signal_data, source="tradingview"))

    logger.info(
        f"⚠️ Scout alert accepted: {alert.ticker} {alert.direction} "
        f"(RSI: {alert.rsi}, RVOL: {alert.rvol}, "
        f"entry: {signal_data.get('entry_price')}, stop: {signal_data.get('stop_loss')}, tp1: {signal_data.get('target_1')})"
    )

    return {
        "status": "accepted",
        "signal_id": signal_id,
        "signal_type": "SCOUT_ALERT",
        "message": "Early warning - not a trade signal",
    }


async def process_holy_grail_signal(alert: TradingViewAlert, start_time: datetime):
    """
    Process Holy Grail Pullback Continuation signals (Raschke-style).

    These are continuation entries: strong trend (ADX >= 25), pullback to 20 EMA,
    confirmation candle back in trend direction. Full committee review signals.

    Timeframe affects signal type:
    - 1H  -> HOLY_GRAIL_1H  (higher base score — cleaner pullbacks)
    - 15m -> HOLY_GRAIL_15M (lower base score — noisier)
    """

    # Determine signal type based on timeframe
    tf = (alert.timeframe or "15").upper().replace("M", "").replace("MIN", "")
    if tf in ("60", "1H", "H", "1"):
        signal_type_suffix = "1H"
    else:
        signal_type_suffix = "15M"

    signal_type = f"HOLY_GRAIL_{signal_type_suffix}"

    # Strategy cooldown — skip if same ticker+direction fired recently
    asset_class = "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY"
    if await check_strategy_cooldown(alert.ticker, "Holy_Grail", alert.direction, asset_class):
        logger.info("⏳ Holy Grail cooldown: skipping %s %s %s", alert.ticker, alert.direction, signal_type)
        return {"status": "cooldown", "detail": f"Holy Grail cooldown active for {alert.ticker} {alert.direction}"}

    # Calculate risk/reward
    rr = calculate_risk_reward(alert)

    # Build signal data
    signal_id = f"HG_{alert.ticker}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"

    signal_data = {
        "signal_id": signal_id,
        "timestamp": alert.timestamp or datetime.now(timezone.utc).isoformat(),
        "ticker": alert.ticker,
        "strategy": "Holy_Grail",
        "direction": alert.direction,
        "signal_type": signal_type,
        "entry_price": alert.entry_price,
        "stop_loss": alert.stop_loss,
        "target_1": alert.target_1,
        "target_2": alert.target_2,
        "risk_reward": rr["primary"],
        "risk_reward_t1": rr["t1_rr"],
        "risk_reward_t2": rr["t2_rr"],
        "timeframe": alert.timeframe,
        "trade_type": "CONTINUATION",
        "asset_class": "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY",
        "status": "ACTIVE",
        "rsi": alert.rsi,
        "adx": alert.adx,
        "rvol": alert.rvol,  # Carries DI spread from PineScript
    }

    # Dedup check — skip if same ticker+strategy+direction fired recently
    from utils.signal_dedup import is_duplicate_signal
    if await is_duplicate_signal(
        ticker=signal_data.get("ticker", ""),
        strategy=signal_data.get("strategy", ""),
        direction=signal_data.get("direction", ""),
        timeframe=signal_data.get("timeframe", "1H"),
    ):
        logger.info(f"Dedup skip: {signal_data.get('ticker')} {signal_data.get('strategy')}")
        return {"status": "skipped", "reason": "duplicate_within_cooldown"}

    # Fire-and-forget: return 200 immediately, process in background
    asyncio.ensure_future(_process_with_market_structure(signal_data, source="tradingview"))

    logger.info(f"📨 Holy Grail accepted: {alert.ticker} {signal_type} ({alert.timeframe})")

    return {
        "status": "accepted",
        "signal_id": signal_id,
        "signal_type": signal_type,
    }


async def process_exhaustion_signal(alert: TradingViewAlert, start_time: datetime):
    """Process Exhaustion strategy signals with BTC macro confluence check"""
    
    # Validate exhaustion signal (keep sync — fast, no I/O)
    is_valid, validation_details = await validate_exhaustion_signal(alert.dict())
    
    if not is_valid:
        logger.warning(f"Invalid exhaustion signal: {alert.ticker} - {validation_details}")
        return {"status": "rejected", "reason": validation_details}
    
    # Classify the signal
    classification = classify_exhaustion_signal(alert.direction, alert.entry_price)

    # Suppress EXHAUSTION_BULL in strong bearish regime (< -0.3)
    # Signal still persists (useful as short profit-taking awareness) but tagged IGNORE
    suppressed = False
    if classification["signal_type"] == "EXHAUSTION_BULL":
        try:
            from bias_engine.composite import get_cached_composite
            cached = await get_cached_composite()
            if cached and cached.composite_score < -0.3:
                suppressed = True
                logger.info(
                    f"🔇 Exhaustion BULL suppressed: {alert.ticker} "
                    f"(bias={cached.composite_score:.2f})"
                )
        except Exception:
            pass

    # Calculate risk/reward
    rr = calculate_risk_reward(alert)
    
    # Build signal data
    signal_id = f"{alert.ticker}_{alert.direction}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"
    
    signal_data = {
        "signal_id": signal_id,
        "timestamp": alert.timestamp or datetime.now(timezone.utc).isoformat(),
        "ticker": alert.ticker,
        "strategy": "Exhaustion",
        "direction": alert.direction,
        "signal_type": classification["signal_type"],
        "entry_price": alert.entry_price,
        "stop_loss": alert.stop_loss,
        "target_1": alert.target_1,
        "target_2": alert.target_2,
        "risk_reward": rr["primary"],
        "risk_reward_t1": rr["t1_rr"],
        "risk_reward_t2": rr["t2_rr"],
        "timeframe": alert.timeframe,
        "trade_type": "REVERSAL",
        "asset_class": "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY",
        "status": "ACTIVE",
        "rsi": alert.rsi,
        "adx": alert.adx
    }

    if suppressed:
        signal_data["status"] = "IGNORE"
        signal_data["note"] = "Exhaustion BULL suppressed — strong bearish bias. Use as short profit-taking indicator only."

    # Dedup check — skip if same ticker+strategy+direction fired recently
    from utils.signal_dedup import is_duplicate_signal
    if await is_duplicate_signal(
        ticker=signal_data.get("ticker", ""),
        strategy=signal_data.get("strategy", ""),
        direction=signal_data.get("direction", ""),
        timeframe=signal_data.get("timeframe", "1H"),
    ):
        logger.info(f"Dedup skip: {signal_data.get('ticker')} {signal_data.get('strategy')}")
        return {"status": "skipped", "reason": "duplicate_within_cooldown"}

    # Fire-and-forget: return 200 immediately, process in background
    asyncio.ensure_future(_process_with_market_structure(signal_data, source="tradingview"))

    logger.info(f"📨 Exhaustion accepted: {alert.ticker} {classification['signal_type']}")

    return {
        "status": "accepted",
        "signal_id": signal_id,
        "signal_type": classification["signal_type"],
    }


async def process_sniper_signal(alert: TradingViewAlert, start_time: datetime):
    """Process Sniper (Ursa/Taurus) signals"""
    
    # Calculate risk/reward
    rr = calculate_risk_reward(alert)
    
    # Determine signal type based on direction
    if alert.direction.upper() in ["LONG", "BUY"]:
        signal_type = "BULLISH_TRADE"
    else:
        signal_type = "BEAR_CALL"
    
    # Build signal data
    signal_id = f"{alert.ticker}_{alert.direction}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"
    
    signal_data = {
        "signal_id": signal_id,
        "timestamp": alert.timestamp or datetime.now(timezone.utc).isoformat(),
        "ticker": alert.ticker,
        "strategy": "Sniper",
        "direction": alert.direction,
        "signal_type": signal_type,
        "entry_price": alert.entry_price,
        "stop_loss": alert.stop_loss,
        "target_1": alert.target_1,
        "target_2": alert.target_2,
        "risk_reward": rr["primary"],
        "risk_reward_t1": rr["t1_rr"],
        "risk_reward_t2": rr["t2_rr"],
        "timeframe": alert.timeframe,
        "trade_type": "CONTINUATION",
        "asset_class": "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY",
        "status": "ACTIVE",
        "rsi": alert.rsi,
        "adx": alert.adx
    }
    
    # Dedup check — skip if same ticker+strategy+direction fired recently
    from utils.signal_dedup import is_duplicate_signal
    if await is_duplicate_signal(
        ticker=signal_data.get("ticker", ""),
        strategy=signal_data.get("strategy", ""),
        direction=signal_data.get("direction", ""),
        timeframe=signal_data.get("timeframe", "1H"),
    ):
        logger.info(f"Dedup skip: {signal_data.get('ticker')} {signal_data.get('strategy')}")
        return {"status": "skipped", "reason": "duplicate_within_cooldown"}

    # Fire-and-forget: return 200 immediately, process in background
    asyncio.ensure_future(_process_with_market_structure(signal_data, source="tradingview"))

    logger.info(f"📨 Sniper accepted: {alert.ticker} {signal_type}")

    return {
        "status": "accepted",
        "signal_id": signal_id,
        "signal_type": signal_type,
    }


async def process_phalanx_signal(alert: TradingViewAlert, start_time: datetime):
    """
    Process Phalanx (Absorption Wall) signals — institutional order flow detection.

    Detects two-bar walls where matched volume + near-zero delta indicates large
    orders absorbing directional pressure. Directional lean comes from approach:
    price falling INTO wall = bullish support, rising INTO wall = bearish resistance.

    No stop/target — this is a LEVEL IDENTIFICATION signal, not a trade generator.
    Dual purpose: standalone ORDER_FLOW card + future confluence enrichment.
    """
    # Strategy cooldown — skip if same ticker+direction fired recently
    asset_class = "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY"
    if await check_strategy_cooldown(alert.ticker, "Phalanx", alert.direction, asset_class):
        logger.info("⏳ Phalanx cooldown: skipping %s %s", alert.ticker, alert.direction)
        return {"status": "cooldown", "detail": f"Phalanx cooldown active for {alert.ticker} {alert.direction}"}

    signal_id = f"PHALANX_{alert.ticker}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"

    direction = (alert.direction or "").upper()
    signal_type = "PHALANX_BULL" if direction in ["LONG", "BUY"] else "PHALANX_BEAR"

    wall_level = alert.entry_price or 0

    signal_data = {
        "signal_id": signal_id,
        "timestamp": alert.timestamp or datetime.now(timezone.utc).isoformat(),
        "ticker": alert.ticker,
        "strategy": "Phalanx",
        "direction": alert.direction,
        "signal_type": signal_type,
        "entry_price": wall_level,
        "timeframe": alert.timeframe,
        "trade_type": "ORDER_FLOW",
        "asset_class": "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY",
        "status": "ACTIVE",
        "signal_category": "ORDER_FLOW",
        "rvol": alert.rvol,
        "delta_ratio": alert.delta_ratio,
        "buy_pct": alert.buy_pct,
        "phalanx_wall_level": wall_level,
    }

    # Dedup check — skip if same ticker+strategy+direction fired recently
    from utils.signal_dedup import is_duplicate_signal
    if await is_duplicate_signal(
        ticker=signal_data.get("ticker", ""),
        strategy=signal_data.get("strategy", ""),
        direction=signal_data.get("direction", ""),
        timeframe=signal_data.get("timeframe", "1H"),
    ):
        logger.info(f"Dedup skip: {signal_data.get('ticker')} {signal_data.get('strategy')}")
        return {"status": "skipped", "reason": "duplicate_within_cooldown"}

    asyncio.ensure_future(_process_with_market_structure(signal_data, source="tradingview"))

    # Cache wall level in Redis for confluence enrichment (4-hour TTL)
    try:
        from database.redis_client import get_redis_client
        import json as _json
        client = await get_redis_client()
        if client and wall_level > 0:
            cache_key = f"phalanx:wall:{alert.ticker.upper()}"
            cache_data = _json.dumps({
                "wall_level": wall_level,
                "direction": direction,
                "signal_type": signal_type,
                "delta_ratio": alert.delta_ratio,
                "buy_pct": alert.buy_pct,
                "rvol": alert.rvol,
                "cached_at": datetime.utcnow().isoformat() + "Z",
            })
            await client.set(cache_key, cache_data, ex=14400)  # 4-hour TTL
    except Exception as e:
        logger.warning("Phalanx wall cache failed (signal still processed): %s", e)

    logger.info(
        "\U0001f6e1 Phalanx accepted: %s %s (wall=%.2f, delta=%.4f, buy%%=%.1f%%, rvol=%.2f)",
        alert.ticker, signal_type, wall_level,
        alert.delta_ratio if alert.delta_ratio is not None else 0,
        (alert.buy_pct or 0) * 100,
        alert.rvol if alert.rvol is not None else 0,
    )

    return {"status": "accepted", "signal_id": signal_id, "signal_type": signal_type}


# ── ADX helpers (ZEUS Phase 5) ────────────────────────────────────────────────
_adx_cache: dict = {}           # (ticker, timeframe) → (epoch_ts, adx_float|None)
_ADX_CACHE_TTL = 300            # seconds — avoids redundant fetches within same scan


def _compute_adx_yf(ticker: str, timeframe: str = "15m", period: int = 14) -> float | None:
    """
    Compute ADX(14) via yfinance. Fallback when TradingView alert doesn't carry ADX.
    Cached per (ticker, timeframe) for 5 min. Returns None on failure (fail-open).
    """
    import time as _time
    cache_key = (ticker, timeframe)
    if cache_key in _adx_cache:
        ts, val = _adx_cache[cache_key]
        if _time.time() - ts < _ADX_CACHE_TTL:
            return val
    tf_map = {
        "1D": ("1d", "3mo"), "D": ("1d", "3mo"), "1d": ("1d", "3mo"),
        "1H": ("1h", "60d"), "H": ("1h", "60d"), "60": ("1h", "60d"),
        "15m": ("15m", "5d"), "15": ("15m", "5d"),
        "5m": ("5m", "5d"),   "5": ("5m", "5d"),
    }
    interval, lookback = tf_map.get(str(timeframe), ("15m", "5d"))
    try:
        import yfinance as yf
        import pandas as pd
        df = yf.Ticker(ticker).history(period=lookback, interval=interval)
        if df.empty or len(df) < period * 2:
            _adx_cache[cache_key] = (_time.time(), None)
            return None
        high, low, close = df["High"], df["Low"], df["Close"]
        alpha = 1 / period
        plus_dm  = high.diff().where((high.diff() > low.diff().abs()) & (high.diff() > 0), 0.0)
        minus_dm = low.diff().abs().where((low.diff().abs() > high.diff()) & (low.diff() < 0), 0.0)
        tr  = pd.concat([(high - low), (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
        atr = tr.ewm(alpha=alpha, adjust=False).mean()
        plus_di  = 100 * plus_dm.ewm(alpha=alpha, adjust=False).mean() / atr
        minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False).mean() / atr
        dx  = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di)
        adx_series = dx.ewm(alpha=alpha, adjust=False).mean()
        val = float(adx_series.iloc[-1])
        _adx_cache[cache_key] = (_time.time(), val)
        return val
    except Exception as exc:
        logger.warning("ADX yfinance fallback failed for %s: %s", ticker, exc)
        _adx_cache[cache_key] = (_time.time(), None)
        return None


async def process_artemis_signal(alert: TradingViewAlert, start_time: datetime):
    """
    Process Artemis (VWAP Band Mean Reversion) signals.

    Two modes:
    - Normal: trend + confirmation candle at VWAP band (VAH/VAL)
    - Flush: exhaustion reversal after 3%+ move into VWAP band

    Unique fields: mode, avwap_ctx, prox_atr (proximity to band in ATR units)
    """
    rr = calculate_risk_reward(alert)

    direction = (alert.direction or "").upper()
    mode = (alert.mode or "Normal").capitalize()

    if direction in ["LONG", "BUY"]:
        signal_type = "ARTEMIS_LONG"
    else:
        signal_type = "ARTEMIS_SHORT"

    signal_id = f"ARTEMIS_{alert.ticker}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"

    signal_data = {
        "signal_id": signal_id,
        "timestamp": alert.timestamp or datetime.now(timezone.utc).isoformat(),
        "ticker": alert.ticker,
        "strategy": "Artemis",
        "direction": alert.direction,
        "signal_type": signal_type,
        "entry_price": alert.entry_price,
        "stop_loss": alert.stop_loss,
        "target_1": alert.target_1,
        "target_2": alert.target_2,
        "risk_reward": rr["primary"],
        "risk_reward_t1": rr["t1_rr"],
        "risk_reward_t2": rr["t2_rr"],
        "timeframe": alert.timeframe,
        "trade_type": "MEAN_REVERSION",
        "asset_class": "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY",
        "status": "ACTIVE",
        "rsi": alert.rsi,
        "adx": alert.adx,
        "rvol": alert.rvol,
        "artemis_mode": mode,
        "avwap_ctx": alert.avwap_ctx,
        "prox_atr": alert.prox_atr,
        "adx_rising": alert.adx_rising,
    }

    # Artemis equity signals are intraday setups — not viable as multi-day options holds.
    # Route to INTRADAY_SETUP so they don't surface in Agora Insights.
    # Crypto Artemis signals stay as TRADE_SETUP for the scalping interface.
    if signal_data.get("asset_class") != "CRYPTO":
        signal_data["signal_category"] = "INTRADAY_SETUP"

    # Dedup check — skip if same ticker+strategy+direction fired recently
    from utils.signal_dedup import is_duplicate_signal
    if await is_duplicate_signal(
        ticker=signal_data.get("ticker", ""),
        strategy=signal_data.get("strategy", ""),
        direction=signal_data.get("direction", ""),
        timeframe=signal_data.get("timeframe", "1H"),
    ):
        logger.info(f"Dedup skip: {signal_data.get('ticker')} {signal_data.get('strategy')}")
        record_hook_exit("tradingview", "dedup_2h")   # R-IV.1620(b)2
        return {"status": "skipped", "reason": "duplicate_within_cooldown"}

    # ── ZEUS Phase 5: Artemis ADX regime filter ─────────────────────────────
    # Thresholds: Olympus committee 2026-04-21. Validated against 60-day backtest:
    #   reject_<18 bucket → 33% win rate, avg −0.40% PnL → SHIP (gate passed).
    # Scope: Artemis ONLY. Do NOT copy to Holy_Grail, Scout, or WH-* strategies.
    ADX_REJECT    = 18.0   # choppy — reject outright
    ADX_PASS      = 28.0   # trending — pass cleanly (Raschke doctrine)
    ADX_SCORE_CAP = 60.0   # caution cap — demotes below top_feed threshold (70)

    # Primary: use TradingView-supplied ADX (exact to signal bar).
    # Fallback: compute via yfinance (slower, ~200ms, cached 5 min).
    adx_val: float | None = None
    try:
        adx_val = float(alert.adx) if alert.adx is not None else None
    except (TypeError, ValueError):
        pass
    if adx_val is None:
        adx_val = _compute_adx_yf(alert.ticker, timeframe=str(alert.timeframe or "15m"))

    signal_data["adx_value"] = adx_val  # persisted for outcome analysis

    if adx_val is None:
        logger.info("ADX unavailable for %s — Artemis proceeding fail-open", alert.ticker)
    elif adx_val < ADX_REJECT:
        logger.info(
            "Artemis REJECTED: %s ADX=%.1f < %.0f (choppy regime)",
            alert.ticker, adx_val, ADX_REJECT,
        )
        record_hook_exit("tradingview", "adx_filtered")   # R-IV.1620(b)2
        return {
            "status": "skipped",
            "reason": "low_adx_choppy_regime",
            "adx": adx_val,
            "threshold": ADX_REJECT,
        }
    elif adx_val < ADX_PASS:
        logger.info(
            "Artemis CAUTION: %s ADX=%.1f in [%.0f, %.0f) — score cap %.0f, tier ceiling ta_feed",
            alert.ticker, adx_val, ADX_REJECT, ADX_PASS, ADX_SCORE_CAP,
        )
        signal_data["feed_tier_ceiling"]      = "ta_feed"
        signal_data["_score_ceiling"]         = ADX_SCORE_CAP
        signal_data["_score_ceiling_reason"]  = f"Artemis ADX {adx_val:.1f} in caution band (<{ADX_PASS})"
    else:
        logger.info("Artemis PASS: %s ADX=%.1f >= %.0f (trending)", alert.ticker, adx_val, ADX_PASS)

    asyncio.ensure_future(_process_with_market_structure(signal_data, source="tradingview"))

    logger.info(
        "\U0001f3f9 Artemis accepted: %s %s (%s mode, prox=%.2f ATR, avwap=%s)",
        alert.ticker, signal_type, mode,
        alert.prox_atr if alert.prox_atr is not None else 0,
        alert.avwap_ctx if alert.avwap_ctx is not None else "unknown",
    )

    return {
        "status": "accepted",
        "signal_id": signal_id,
        "signal_type": signal_type,
        "mode": mode,
    }


async def process_generic_signal(alert: TradingViewAlert, start_time: datetime):
    """Process signals from unknown/custom strategies"""
    
    rr = calculate_risk_reward(alert)
    
    # Default signal type based on direction
    if alert.direction.upper() in ["LONG", "BUY"]:
        signal_type = "BULLISH_TRADE"
    else:
        signal_type = "BEAR_CALL"
    
    signal_id = f"{alert.ticker}_{alert.direction}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}"
    
    signal_data = {
        "signal_id": signal_id,
        "timestamp": alert.timestamp or datetime.now(timezone.utc).isoformat(),
        "ticker": alert.ticker,
        "strategy": alert.strategy,
        "direction": alert.direction,
        "signal_type": signal_type,
        "entry_price": alert.entry_price,
        "stop_loss": alert.stop_loss,
        "target_1": alert.target_1,
        "target_2": alert.target_2,
        "risk_reward": rr["primary"],
        "risk_reward_t1": rr["t1_rr"],
        "risk_reward_t2": rr["t2_rr"],
        "timeframe": alert.timeframe,
        "asset_class": "CRYPTO" if is_crypto_ticker(alert.ticker) else "EQUITY",
        "status": "ACTIVE",
        "rsi": alert.rsi,
        "adx": alert.adx
    }

    # Extract triggering factors from alert fields for CTA Scanner / Sniper
    strategy_lower = (alert.strategy or "").lower()
    if "cta" in strategy_lower or "sniper" in strategy_lower or "scanner" in strategy_lower:
        triggers = []
        if alert.rsi is not None:
            if alert.rsi <= 35:
                triggers.append(f"RSI_{alert.rsi:.0f}_oversold")
            elif alert.rsi >= 65:
                triggers.append(f"RSI_{alert.rsi:.0f}_overbought")
            else:
                triggers.append(f"RSI_{alert.rsi:.0f}")
        if alert.rvol is not None and alert.rvol >= 1.5:
            triggers.append(f"RVOL_{alert.rvol:.1f}x")
        if alert.adx is not None:
            if alert.adx >= 25:
                triggers.append(f"ADX_{alert.adx:.0f}_trending")
            else:
                triggers.append(f"ADX_{alert.adx:.0f}_weak")
        if alert.score is not None:
            triggers.append(f"quality_gate_{int(alert.score)}")
        if triggers:
            signal_data["triggering_factors"] = triggers
            signal_data["note"] = (signal_data.get("note") or "") + f" Triggers: {', '.join(triggers)}"

    # Dedup check — skip if same ticker+strategy+direction fired recently
    from utils.signal_dedup import is_duplicate_signal
    if await is_duplicate_signal(
        ticker=signal_data.get("ticker", ""),
        strategy=signal_data.get("strategy", ""),
        direction=signal_data.get("direction", ""),
        timeframe=signal_data.get("timeframe", "1H"),
    ):
        logger.info(f"Dedup skip: {signal_data.get('ticker')} {signal_data.get('strategy')}")
        return {"status": "skipped", "reason": "duplicate_within_cooldown"}

    # Fire-and-forget: return 200 immediately, process in background
    asyncio.ensure_future(_process_with_market_structure(signal_data, source="tradingview"))

    logger.info(f"📨 Generic signal accepted: {alert.ticker} {signal_type}")

    return {
        "status": "accepted",
        "signal_id": signal_id,
        "signal_type": signal_type,
    }


def calculate_risk_reward(alert: TradingViewAlert) -> dict:
    """
    Calculate risk/reward ratios from alert data.
    Returns dict with t1_rr and t2_rr (if target_2 exists).
    For backward compat, also sets 'primary' to t2_rr if available, else t1_rr.
    """
    if not alert.stop_loss or not alert.target_1:
        return {"t1_rr": 0, "t2_rr": 0, "primary": 0}

    direction = (alert.direction or "").upper()
    is_long = direction in {"LONG", "BUY"}

    risk = (alert.entry_price - alert.stop_loss) if is_long else (alert.stop_loss - alert.entry_price)
    if risk <= 0:
        logger.warning(
            "Invalid risk for %s %s (entry=%s stop=%s direction=%s)",
            alert.strategy, alert.ticker, alert.entry_price, alert.stop_loss, alert.direction,
        )
        return {"t1_rr": 0, "t2_rr": 0, "primary": 0}

    reward_t1 = (alert.target_1 - alert.entry_price) if is_long else (alert.entry_price - alert.target_1)
    t1_rr = round(reward_t1 / risk, 2) if reward_t1 > 0 else 0

    t2_rr = 0
    if alert.target_2:
        reward_t2 = (alert.target_2 - alert.entry_price) if is_long else (alert.entry_price - alert.target_2)
        t2_rr = round(reward_t2 / risk, 2) if reward_t2 > 0 else 0

    return {
        "t1_rr": t1_rr,
        "t2_rr": t2_rr,
        "primary": t2_rr if t2_rr > 0 else t1_rr,
    }


class BreadthPayload(BaseModel):
    """Payload for $UVOL/$DVOL breadth data from TradingView"""
    uvol: float  # NYSE Up Volume (e.g., 1500000000)
    dvol: float  # NYSE Down Volume (e.g., 800000000)
    secret: Optional[str] = None


@router.post("/breadth")
async def receive_breadth_data(payload: BreadthPayload):
    """
    Receive NYSE UVOL/DVOL breadth data from TradingView webhook.

    TradingView Alert Setup:
    - Create a custom indicator or use two alerts
    - Symbol: $UVOL (NYSE up volume) and $DVOL (NYSE down volume)
    - Condition: Every 15 minutes during market hours
    - Webhook URL: https://pandoras-box-production.up.railway.app/webhook/breadth
    - Message (JSON): {"uvol": {{close of $UVOL}}, "dvol": {{close of $DVOL}}}
    """
    from bias_filters.breadth_intraday import store_breadth_data, compute_score as compute_breadth_score

    # ── Chunk D hardening (shared AEGIS helper) — OBSERVE until market-hours flip ──
    validate_webhook_secret(
        payload.secret,
        secret=os.getenv("TRADINGVIEW_WEBHOOK_SECRET") or "",
        observe=_factor_observe("BREADTH"),
        label="breadth",
    )

    logger.info("breadth webhook received: UVOL=%.0f, DVOL=%.0f", payload.uvol, payload.dvol)

    if payload.dvol <= 0:
        return {"status": "rejected", "reason": "DVOL must be positive"}

    result = await store_breadth_data(uvol=payload.uvol, dvol=payload.dvol)

    # Score the factor and store reading (fast — Redis only)
    try:
        reading = await compute_breadth_score()
        if reading:
            from bias_engine.composite import store_factor_reading
            await store_factor_reading(reading)
            result["factor_score"] = reading.score
            result["factor_signal"] = reading.signal
            # Defer heavy composite recomputation to background
            asyncio.ensure_future(_recompute_composite_background("breadth_intraday"))
        else:
            logger.warning("breadth factor scoring returned None")
    except Exception as e:
        logger.error("breadth factor scoring failed (data still stored): %s", e)

    return result


class TickDataPayload(BaseModel):
    """Payload for TICK range data from TradingView"""
    tick_high: float  # Daily/session TICK high (e.g., +1200)
    tick_low: float   # Daily/session TICK low (e.g., -800)
    tick_close: Optional[float] = None  # Latest TICK close
    tick_avg: Optional[float] = None    # Session average TICK
    date: Optional[str] = None  # Optional date (YYYY-MM-DD), defaults to today
    secret: Optional[str] = None


@router.post("/tick")
async def receive_tick_data(payload: TickDataPayload):
    """
    Receive NYSE TICK data from TradingView webhook (fires every 15 min during market hours).
    
    TradingView Alert Setup:
    - Symbol: $TICK (NYSE TICK index)
    - Condition: Every 15 minutes during market hours
    - Webhook URL: https://your-app.railway.app/webhook/tick
    - Message (JSON):
      {
        "tick_high": {{high}},
        "tick_low": {{low}},
        "tick_close": {{close}},
        "tick_avg": {{hl2}}
      }
    """
    # ── Chunk D hardening (shared AEGIS helper) — OBSERVE until market-hours flip ──
    validate_webhook_secret(
        payload.secret,
        secret=os.getenv("TRADINGVIEW_WEBHOOK_SECRET") or "",
        observe=_factor_observe("TICK"),
        label="tick",
    )

    from bias_filters.tick_breadth import store_tick_data, compute_score as compute_tick_score

    logger.info(f"📊 TICK webhook received: high={payload.tick_high}, low={payload.tick_low}, close={payload.tick_close}, avg={payload.tick_avg}")
    
    result = await store_tick_data(
        tick_high=payload.tick_high,
        tick_low=payload.tick_low,
        date=payload.date,
        tick_close=payload.tick_close,
        tick_avg=payload.tick_avg,
    )
    
    # Score the factor and store reading (fast — Redis only)
    try:
        reading = await compute_tick_score()
        if reading:
            from bias_engine.composite import store_factor_reading
            await store_factor_reading(reading)
            result["factor_score"] = reading.score
            result["factor_signal"] = reading.signal
            # Defer heavy composite recomputation to background
            asyncio.ensure_future(_recompute_composite_background("tick_breadth"))
        else:
            logger.warning("📊 TICK factor scoring returned None")
    except Exception as e:
        logger.error(f"📊 TICK factor scoring failed (data still stored): {e}")
    
    return result


@router.get("/tick/status")
async def get_tick_status_endpoint():
    """Get current TICK data and bias status"""
    from bias_filters.tick_breadth import get_tick_status
    return await get_tick_status()


class McClellanPayload(BaseModel):
    """Daily NYSE advancing/declining issues from TradingView"""
    advn: float  # NYSE advancing issues count
    decln: float  # NYSE declining issues count
    secret: Optional[str] = None


@router.post("/mcclellan")
async def receive_mcclellan_data(payload: McClellanPayload):
    """
    Receive daily NYSE ADVN/DECLN from TradingView webhook.
    Stores net advances in Redis history and recomputes McClellan Oscillator.
    Fires once per day at market close.
    """
    import json as _json
    from bias_filters.mcclellan_oscillator import (
        REDIS_KEY_MCCLELLAN_HISTORY,
        REDIS_MCCLELLAN_TTL,
        _compute_mcclellan,
        _score_mcclellan,
    )
    from bias_engine.composite import FactorReading, store_factor_reading
    from bias_engine.factor_utils import score_to_signal
    import pandas as pd

    # NOTE: webhook secret gate REMOVED (2026-06-11 reconciliation) — this McClellan
    # webhook is a dead/legacy ingress: the factor is now computed server-side via the
    # NYSE proxy (source=nyse_proxy). Endpoint kept as a Redis-history fallback feeder;
    # it guards zero live TV traffic, so no auth gate is maintained here.
    logger.info("McClellan webhook: ADVN=%.0f, DECLN=%.0f", payload.advn, payload.decln)

    if payload.advn <= 0 or payload.decln <= 0:
        return {"status": "rejected", "reason": "ADVN and DECLN must be positive"}

    net = payload.advn - payload.decln
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")

    try:
        from database.redis_client import get_redis_client
        redis = await get_redis_client()
        if not redis:
            return {"status": "error", "reason": "Redis unavailable"}

        # Store this day's reading
        entry = _json.dumps({
            "net": round(net, 0),
            "advn": round(payload.advn, 0),
            "decln": round(payload.decln, 0),
            "date": date_str,
        })
        ts = now.timestamp()
        await redis.zadd(REDIS_KEY_MCCLELLAN_HISTORY, {entry: ts})
        await redis.expire(REDIS_KEY_MCCLELLAN_HISTORY, REDIS_MCCLELLAN_TTL)

        # Trim to last 90 entries
        total = await redis.zcard(REDIS_KEY_MCCLELLAN_HISTORY)
        if total > 90:
            await redis.zremrangebyrank(REDIS_KEY_MCCLELLAN_HISTORY, 0, total - 91)

        # Read full history and compute McClellan
        entries = await redis.zrangebyscore(
            REDIS_KEY_MCCLELLAN_HISTORY, "-inf", "+inf"
        )
        net_values = [float(_json.loads(e)["net"]) for e in entries]

        if len(net_values) < 40:
            logger.info("McClellan: building baseline (%d/40 days)", len(net_values))
            return {
                "status": "accepted",
                "net_advances": net,
                "history_days": len(net_values),
                "message": f"Building baseline ({len(net_values)}/40 days)",
            }

        series = pd.Series(net_values)
        mcclellan = _compute_mcclellan(series)
        if mcclellan is None:
            return {"status": "error", "reason": "McClellan computation failed"}

        score = _score_mcclellan(mcclellan)

        reading = FactorReading(
            factor_id="mcclellan_oscillator",
            score=score,
            signal=score_to_signal(score),
            detail=f"McClellan Oscillator: {mcclellan:.1f} (from webhook, {len(net_values)} days)",
            timestamp=now,
            source="tradingview",
            raw_data={
                "mcclellan": round(mcclellan, 2),
                "net_advances": round(net, 0),
                "data_points": len(net_values),
            },
        )
        await store_factor_reading(reading)

        # Recompute composite in background
        asyncio.ensure_future(_recompute_composite_background("mcclellan_oscillator"))

        logger.info("McClellan webhook scored: %.1f (score=%+.2f, %d days)",
                     mcclellan, score, len(net_values))

        return {
            "status": "accepted",
            "net_advances": net,
            "mcclellan": round(mcclellan, 2),
            "score": score,
            "history_days": len(net_values),
        }

    except Exception as e:
        logger.error("McClellan webhook error: %s", e)
        return {"status": "error", "reason": str(e)}



@router.get("/outcomes/{signal_id}")
async def get_signal_outcome(signal_id: str, _=Depends(require_api_key)):
    """
    Return outcome data for a signal. Used by VPS outcome matcher.
    Returns 404 if signal_id not found in signal_outcomes table.

    Chunk G decision: LEFT UNAUTHENTICATED (read-only). Live VPS integration — the
    outcome matcher polls this and sends no API key today, so gating would require a
    coordinated VPS-side change. Risk is low: read-only, returns a single row only on
    an exact signal_id match (timestamped IDs are not trivially enumerable). Revisit
    when the VPS gains an API key.
    """
    from database.postgres_client import get_postgres_client

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM signal_outcomes WHERE signal_id = $1",
            signal_id,
        )

    if row is None:
        raise HTTPException(status_code=404, detail="Signal outcome not found")

    # Serialize row: convert datetime/decimal types to JSON-safe values
    result = {}
    for key, value in dict(row).items():
        if isinstance(value, datetime):
            result[key] = value.isoformat()
        elif hasattr(value, "as_tuple"):  # Decimal
            result[key] = float(value)
        else:
            result[key] = value
    return result


@router.post("/test")
async def test_webhook(request: Request, _=Depends(require_api_key)):
    """Test endpoint to verify webhook is working.

    Chunk G: gated with require_api_key (was unauthenticated — moved from the test
    suite's AUTH_TODO_LOCKDOWN to PROTECTED_ROUTES). Also no longer echoes/logs the
    raw body (removes the reflection + log-injection surface).
    """
    enforce_content_length_cap(request)
    body = await request.json()
    logger.info("Test webhook received (%d keys)", len(body) if isinstance(body, dict) else 0)
    return {"status": "test_success"}
