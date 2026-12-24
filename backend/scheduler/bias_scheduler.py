"""
Automated Bias Scheduler

Handles automatic refresh of all bias indicators:
- Daily Bias: Refreshes at 9:45 AM ET every trading day (intraday factors)
- Weekly Bias: Refreshes at 9:45 AM ET every Monday (6-factor model)
- Cyclical Bias: Long-term macro indicators (200 SMA, yield curve, Sahm Rule, etc.)

Hierarchical system: Cyclical â†’ Weekly â†’ Daily (higher timeframes modify lower)

Stores historical values to show trends (vs previous period).
"""

import os
import json
import logging
import asyncio
import pytz
from datetime import datetime, timedelta, date
from typing import Dict, Any, Optional, List
from enum import Enum

from signals.pipeline import process_signal_unified
from jobs.crypto_bars import normalize_crypto_ticker as _normalize_crypto_ticker

logger = logging.getLogger(__name__)

# Eastern Time for market hours
ET = pytz.timezone('America/New_York')

def get_eastern_now() -> datetime:
    """Get current time in Eastern Time (market hours)"""
    return datetime.now(ET)


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


ENABLE_PRICE_HISTORY_COLLECTION = _bool_env("ENABLE_PRICE_HISTORY_COLLECTION", False)

# S-2 (R-1): crypto regime classifier job. Default ENABLED -- this is a kill
# switch for the shadow-logging job, not a launch switch (Fable amendment D,
# 2026-07-15). Set false to stop the hourly evaluation without a redeploy
# rollback; the job only ever writes to crypto_regime_log (shadow-only).
ENABLE_CRYPTO_REGIME_JOB = _bool_env("ENABLE_CRYPTO_REGIME_JOB", True)
# S-3 (R-2): Cycle Extremes dial job. Default ENABLED -- kill switch only.
# Writes to crypto_cycle_log only; never writes to signals table (D3 rule).
ENABLE_CRYPTO_CYCLE_JOB = _bool_env("ENABLE_CRYPTO_CYCLE_JOB", True)
# DEF-FEED-TRIAGE D3 (2026-07-20): tape-health (S-3b) was never actually
# scheduled -- compute_all_tape_health() has only ever been invoked by
# manual/deploy-verification curls, not a real cron. Default ENABLED, same
# kill-switch convention as its siblings above.
ENABLE_CRYPTO_TAPE_HEALTH_JOB = _bool_env("ENABLE_CRYPTO_TAPE_HEALTH_JOB", True)
ENABLE_PRICE_HISTORY_BACKFILL = _bool_env("ENABLE_PRICE_HISTORY_BACKFILL", False)

# State file for bias history
BIAS_HISTORY_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "data", "bias_history.json")
BASELINE_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "data", "weekly_baseline.json")

# Weekly baseline storage (Monday's reading)
_weekly_baseline = {
    "timestamp": None,
    "total_vote": None,
    "factors": {},
    "level": None
}

# Scheduler status tracking
_scheduler_status = {
    "cta_scanner": {
        "last_run": None,
        "signals_found": 0,
        "status": "idle",
        "interval": "15-30 min (market hours)"
    },
    "crypto_scanner": {
        "last_run": None,
        "signals_found": 0,
        "status": "idle",
        "interval": "30 min (24/7)"
    },
    "crypto_regime": {
        "last_run": None,
        "rows_written": 0,
        "status": "idle",
        "interval": "60 min (24/7, shadow-only)"
    },
    "crypto_cycle": {
        "last_run": None,
        "rows_written": 0,
        "status": "idle",
        "interval": "60 min (24/7, shadow-only, zero signals feed writes)"
    },
    "crypto_tape_health": {
        "last_run": None,
        "rows_written": 0,
        "status": "idle",
        "interval": "15 min (24/7, shadow-only -- events still gated by their own dedup/cooldown)"
    },
    "bias_refresh": {
        "last_run": None,
        "status": "idle"
    },
    "composite_bias": {
        "last_run": None,
        "status": "idle",
        "interval": "15 min"
    },
    "price_collection": {
        "last_run": None,
        "status": "idle",
        "interval": "5 min"
    },
    "benchmark_tracker": {
        "last_run": None,
        "status": "idle",
        "interval": "Daily 4:10 PM ET"
    },
    "portfolio_monitor": {
        "last_run": None,
        "status": "idle",
        "interval": "Daily 4:15 PM ET"
    },
    "health_monitor": {
        "last_run": None,
        "status": "idle",
        "interval": "Daily 4:30 PM ET"
    },
    "correlation_scan": {
        "last_run": None,
        "status": "idle",
        "interval": "Daily 4:35 PM ET"
    },
    "trip_wire_monitor": {
        "last_run": None,
        "status": "idle",
        "interval": "15 min (market hours)"
    },
    "flow_confluence": {
        "last_run": None,
        "status": "idle",
        "interval": "15 min (market hours)"
    },
    "scheduler_started": None
}

def get_scheduler_status() -> Dict[str, Any]:
    """Get current scheduler status for all scheduled tasks"""
    now = get_eastern_now()
    is_market_hours = is_trading_day() and 9 <= now.hour <= 16
    
    # Calculate CTA interval based on time of day
    if is_market_hours:
        if now.hour == 9 or (now.hour == 10 and now.minute < 30) or now.hour >= 15:
            cta_interval = "15 min (volatility period)"
        else:
            cta_interval = "30 min (mid-day)"
    else:
        cta_interval = "Paused (after hours)"
    
    # Calculate next CTA run
    if is_market_hours:
        # Next 15 or 30 min mark
        if now.hour == 9 or (now.hour == 10 and now.minute < 30) or now.hour >= 15:
            # Every 15 min
            next_min = ((now.minute // 15) + 1) * 15
            if next_min >= 60:
                next_cta = now.replace(minute=0, second=0) + timedelta(hours=1)
            else:
                next_cta = now.replace(minute=next_min, second=0)
        else:
            # Every 30 min
            next_min = 30 if now.minute < 30 else 60
            if next_min >= 60:
                next_cta = now.replace(minute=0, second=0) + timedelta(hours=1)
            else:
                next_cta = now.replace(minute=next_min, second=0)
        next_cta_str = next_cta.strftime("%H:%M ET")
    else:
        next_open = now.replace(hour=9, minute=30, second=0, microsecond=0)
        if now.hour >= 16:
            next_open += timedelta(days=1)
        next_cta_str = f"Market open ({next_open.strftime('%Y-%m-%d %H:%M')} ET)"
    
    # Calculate next crypto run (always 30 min from last or next 30-min mark)
    next_crypto_min = 30 if now.minute < 30 else 60
    if next_crypto_min >= 60:
        next_crypto = now.replace(minute=0, second=0) + timedelta(hours=1)
    else:
        next_crypto = now.replace(minute=next_crypto_min, second=0)
    
    return {
        "current_time_et": now.strftime("%Y-%m-%d %H:%M:%S"),
        "is_trading_day": is_trading_day(),
        "is_market_hours": is_market_hours,
        "scheduler_started": _scheduler_status.get("scheduler_started"),
        "cta_scanner": {
            **_scheduler_status["cta_scanner"],
            "current_interval": cta_interval,
            "next_run_et": next_cta_str,
            "schedule": "First/last hour: 15min, Mid-day: 30min (market hours only)"
        },
        "crypto_scanner": {
            **_scheduler_status["crypto_scanner"],
            "next_run_et": next_crypto.strftime("%H:%M ET"),
            "schedule": "Every 30 minutes, 24/7"
        },
        "bias_refresh": {
            **_scheduler_status["bias_refresh"],
            "schedule": "9:45 AM ET on trading days"
        },
        "composite_bias": {
            **_scheduler_status["composite_bias"],
            "schedule": "Every 15 minutes"
        },
        "price_collection": {
            **_scheduler_status["price_collection"],
            "schedule": "Every 5 minutes (equities intraday in market hours, crypto 24/7)"
        },
        "benchmark_tracker": {
            **_scheduler_status["benchmark_tracker"],
            "schedule": "Daily at 4:10 PM ET"
        },
        "portfolio_monitor": {
            **_scheduler_status["portfolio_monitor"],
            "schedule": "Daily at 4:15 PM ET"
        },
        "health_monitor": {
            **_scheduler_status["health_monitor"],
            "schedule": "Daily at 4:30 PM ET"
        }
    }


class BiasTimeframe(str, Enum):
    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    CYCLICAL = "CYCLICAL"


class TrendDirection(str, Enum):
    IMPROVING = "IMPROVING"      # More bullish than previous
    DECLINING = "DECLINING"      # More bearish than previous
    STABLE = "STABLE"           # Same as previous
    NEW = "NEW"                 # No previous data


# Bias level numeric values for comparison (6-level system, no neutral)
BIAS_LEVELS = {
    "MAJOR_TORO": 6,
    "MAJOR TORO": 6,
    "MINOR_TORO": 5,
    "MINOR TORO": 5,
    "LEAN_TORO": 4,
    "LEAN TORO": 4,
    "LEAN_URSA": 3,
    "LEAN URSA": 3,
    "MINOR_URSA": 2,
    "MINOR URSA": 2,
    "MAJOR_URSA": 1,
    "MAJOR URSA": 1,
    # Legacy mappings for backward compatibility
    "TORO_MAJOR": 6,
    "TORO MAJOR": 6,
    "TORO_MINOR": 5,
    "TORO MINOR": 5,
    "NEUTRAL": 4,  # Map old neutral to LEAN_TORO (bullish default)
    "URSA_MINOR": 2,
    "URSA MINOR": 2,
    "URSA_MAJOR": 1,
    "URSA MAJOR": 1,
}

# Numeric value back to bias level name
LEVEL_TO_BIAS = {
    6: "MAJOR_TORO",
    5: "MINOR_TORO",
    4: "LEAN_TORO",
    3: "LEAN_URSA",
    2: "MINOR_URSA",
    1: "MAJOR_URSA",
}


def apply_hierarchical_modifier(
    base_level: str,
    modifier_level: str,
    modifier_name: str = "higher_timeframe"
) -> tuple[str, Dict[str, Any]]:
    """
    Apply hierarchical modification from a higher timeframe bias to a lower timeframe.
    
    6-Level System Rules:
    - MAJOR_TORO modifier (6): Boosts base by +1 level (max MAJOR_TORO)
    - MINOR_TORO modifier (5): Boosts base by +0.5
    - LEAN_TORO modifier (4): No change (already bullish lean)
    - LEAN_URSA modifier (3): No change (already bearish lean)
    - MINOR_URSA modifier (2): Reduces base by -0.5
    - MAJOR_URSA modifier (1): Reduces base by -1 level (min MAJOR_URSA)
    
    Args:
        base_level: The base bias level (e.g., from Daily calculation)
        modifier_level: The higher timeframe bias level (e.g., Weekly)
        modifier_name: Name for logging (e.g., "weekly" or "cyclical")
    
    Returns:
        Tuple of (modified_level, modification_details)
    """
    base_value = BIAS_LEVELS.get(base_level.upper().replace("_", " "), 4)  # Default to LEAN_TORO
    modifier_value = BIAS_LEVELS.get(modifier_level.upper().replace("_", " "), 4)
    
    original_value = base_value
    adjustment = 0
    adjustment_reason = "no_modifier"
    
    # Strong bullish modifier boosts by 1
    if modifier_value == 6:  # MAJOR_TORO
        adjustment = 1
        adjustment_reason = "strong_bullish_boost"
    # Minor bullish modifier boosts by 0.5
    elif modifier_value == 5:  # MINOR_TORO
        adjustment = 0.5
        adjustment_reason = "minor_bullish_boost"
    # Lean levels don't modify (they're already directional but not strong)
    elif modifier_value in [4, 3]:  # LEAN_TORO or LEAN_URSA
        adjustment = 0
        adjustment_reason = "lean_no_change"
    # Strong bearish modifier reduces by 1
    elif modifier_value == 1:  # MAJOR_URSA
        adjustment = -1
        adjustment_reason = "strong_bearish_drag"
    
    # Apply adjustment and clamp to valid range [1, 6]
    modified_value = base_value + adjustment
    modified_value = max(1, min(6, round(modified_value)))
    
    # Convert back to level name
    modified_level = LEVEL_TO_BIAS.get(modified_value, "LEAN_TORO")
    
    details = {
        "original_level": base_level,
        "original_value": original_value,
        "modifier_level": modifier_level,
        "modifier_value": modifier_value,
        "modifier_name": modifier_name,
        "adjustment": adjustment,
        "adjustment_reason": adjustment_reason,
        "modified_value": modified_value,
        "modified_level": modified_level,
        "was_modified": modified_level != base_level
    }
    
    if modified_level != base_level:
        logger.info(
            f"  Hierarchical modifier ({modifier_name}): {base_level} -> {modified_level} "
            f"({adjustment_reason}, adj={adjustment:+.1f})"
        )
    
    return modified_level, details


def get_effective_bias(timeframe: BiasTimeframe) -> Dict[str, Any]:
    """
    Get the effective bias for a timeframe, including hierarchical modifiers.
    
    Returns the raw bias AND the modified bias after applying higher timeframe influence.
    
    Daily Bias: Modified by Weekly + Cyclical
    Weekly Bias: Modified by Cyclical
    Cyclical Bias: No modifier (highest level)
    """
    history = _load_bias_history()
    
    # Get raw bias levels for each timeframe
    cyclical_data = history.get("cyclical", {}).get("current", {})
    weekly_data = history.get("weekly", {}).get("current", {})
    daily_data = history.get("daily", {}).get("current", {})
    
    cyclical_level = cyclical_data.get("level", "LEAN_TORO") if cyclical_data else "LEAN_TORO"
    weekly_level = weekly_data.get("level", "LEAN_TORO") if weekly_data else "LEAN_TORO"
    daily_level = daily_data.get("level", "LEAN_TORO") if daily_data else "LEAN_TORO"
    
    result = {
        "raw": {},
        "effective": {},
        "modifiers": {}
    }
    
    if timeframe == BiasTimeframe.CYCLICAL:
        # Cyclical has no modifier - it's the highest level
        result["raw"]["cyclical"] = cyclical_level
        result["effective"]["cyclical"] = cyclical_level
        result["modifiers"]["cyclical"] = None
        
    elif timeframe == BiasTimeframe.WEEKLY:
        # Weekly is modified by Cyclical
        modified_weekly, weekly_mod_details = apply_hierarchical_modifier(
            weekly_level, cyclical_level, "cyclical"
        )
        result["raw"]["weekly"] = weekly_level
        result["effective"]["weekly"] = modified_weekly
        result["modifiers"]["weekly"] = weekly_mod_details
        
    elif timeframe == BiasTimeframe.DAILY:
        # Weekly is first modified by Cyclical
        effective_weekly, weekly_mod_details = apply_hierarchical_modifier(
            weekly_level, cyclical_level, "cyclical"
        )
        
        # Then Daily is modified by the effective Weekly
        modified_daily, daily_mod_details = apply_hierarchical_modifier(
            daily_level, effective_weekly, "weekly"
        )
        
        result["raw"]["daily"] = daily_level
        result["raw"]["weekly"] = weekly_level
        result["raw"]["cyclical"] = cyclical_level
        result["effective"]["daily"] = modified_daily
        result["effective"]["weekly"] = effective_weekly
        result["modifiers"]["daily"] = daily_mod_details
        result["modifiers"]["weekly"] = weekly_mod_details
    
    return result


def _load_bias_history() -> Dict[str, Any]:
    """Load bias history from disk"""
    try:
        if os.path.exists(BIAS_HISTORY_FILE):
            with open(BIAS_HISTORY_FILE, 'r') as f:
                return json.load(f)
    except Exception as e:
        logger.error(f"Error loading bias history: {e}")
    
    return {
        "daily": {"current": None, "previous": None, "history": []},
        "weekly": {"current": None, "previous": None, "history": []},
        "cyclical": {"current": None, "previous": None, "history": []},
        "last_updated": None
    }


def _save_bias_history(data: Dict[str, Any]):
    """Save bias history to disk"""
    try:
        os.makedirs(os.path.dirname(BIAS_HISTORY_FILE), exist_ok=True)
        with open(BIAS_HISTORY_FILE, 'w') as f:
            json.dump(data, f, indent=2, default=str)
    except Exception as e:
        logger.error(f"Error saving bias history: {e}")


def _load_weekly_baseline() -> Dict[str, Any]:
    """Load weekly baseline from disk"""
    global _weekly_baseline
    try:
        if os.path.exists(BASELINE_FILE):
            with open(BASELINE_FILE, 'r') as f:
                baseline = json.load(f)
                # Check if baseline is from this week (Monday or later) in Eastern Time
                if baseline.get("timestamp"):
                    baseline_date = datetime.fromisoformat(baseline["timestamp"])
                    now = get_eastern_now()
                    # Make baseline_date timezone-aware if it isn't
                    if baseline_date.tzinfo is None:
                        baseline_date = ET.localize(baseline_date)
                    # If baseline is older than current Monday, reset it
                    days_since_baseline = (now - baseline_date).days
                    if days_since_baseline < 7 and baseline_date.weekday() == 0:
                        _weekly_baseline = baseline
                        return baseline
    except Exception as e:
        logger.error(f"Error loading weekly baseline: {e}")
    
    return {
        "timestamp": None,
        "total_vote": None,
        "factors": {},
        "level": None
    }


def _save_weekly_baseline():
    """Save weekly baseline to disk"""
    global _weekly_baseline
    try:
        os.makedirs(os.path.dirname(BASELINE_FILE), exist_ok=True)
        with open(BASELINE_FILE, 'w') as f:
            json.dump(_weekly_baseline, f, indent=2, default=str)
    except Exception as e:
        logger.error(f"Error saving weekly baseline: {e}")


def calculate_trend(current_level: str, previous_level: str) -> TrendDirection:
    """Calculate trend direction between two bias levels"""
    if not previous_level:
        return TrendDirection.NEW
    
    current_val = BIAS_LEVELS.get(current_level.upper().replace("_", " "), 3)
    previous_val = BIAS_LEVELS.get(previous_level.upper().replace("_", " "), 3)
    
    if current_val > previous_val:
        return TrendDirection.IMPROVING
    elif current_val < previous_val:
        return TrendDirection.DECLINING
    else:
        return TrendDirection.STABLE


def update_bias(
    timeframe: BiasTimeframe,
    new_level: str,
    details: Dict[str, Any] = None
) -> Dict[str, Any]:
    """
    Update bias for a timeframe, storing previous value for trend tracking
    
    Args:
        timeframe: DAILY, WEEKLY, or CYCLICAL
        new_level: The new bias level (e.g., "TORO_MAJOR", "NEUTRAL", etc.)
        details: Additional details to store (data sources, components, etc.)
    
    Returns:
        Dict with current, previous, trend, and timestamp
    """
    history = _load_bias_history()
    tf_key = timeframe.value.lower()
    
    # Get current data (will become previous)
    current_data = history.get(tf_key, {}).get("current")
    
    # Create new current entry (Eastern Time)
    now = get_eastern_now()
    new_entry = {
        "level": new_level,
        "timestamp": now.isoformat(),
        "details": details or {}
    }
    
    # Calculate trend
    previous_level = current_data.get("level") if current_data else None
    trend = calculate_trend(new_level, previous_level)
    
    # Update history
    if tf_key not in history:
        history[tf_key] = {"current": None, "previous": None, "history": []}
    
    # Shift current to previous
    if current_data:
        history[tf_key]["previous"] = current_data
        # Add to history (keep last 30 entries)
        history[tf_key]["history"] = [current_data] + history[tf_key].get("history", [])[:29]
    
    # Set new current
    history[tf_key]["current"] = new_entry
    history[tf_key]["trend"] = trend.value
    history["last_updated"] = now.isoformat()
    
    _save_bias_history(history)
    
    return {
        "timeframe": timeframe.value,
        "current": new_entry,
        "previous": current_data,
        "trend": trend.value,
        "trend_description": _get_trend_description(trend, previous_level, new_level)
    }


def _get_trend_description(trend: TrendDirection, previous: str, current: str) -> str:
    """Get human-readable trend description"""
    if trend == TrendDirection.NEW:
        return "First reading"
    elif trend == TrendDirection.IMPROVING:
        return f"â†‘ More bullish (was {previous})"
    elif trend == TrendDirection.DECLINING:
        return f"â†“ More bearish (was {previous})"
    else:
        return f"â†’ Unchanged from {previous}"


def calculate_shift_status(baseline_vote: int, current_vote: int) -> Dict[str, Any]:
    """
    Calculate shift status comparing current vote to baseline vote
    
    Args:
        baseline_vote: Monday's baseline vote (-12 to +12)
        current_vote: Current day's vote (-12 to +12)
    
    Returns:
        Dict with delta, status, and description
    """
    delta = current_vote - baseline_vote
    
    if delta >= 6:
        status = "STRONGLY_IMPROVING"
        description = "Sentiment strongly improving since Monday"
    elif delta >= 3:
        status = "IMPROVING"
        description = "Sentiment improving since Monday"
    elif delta <= -6:
        status = "STRONGLY_DETERIORATING"
        description = "Sentiment strongly deteriorating since Monday"
    elif delta <= -3:
        status = "DETERIORATING"
        description = "Sentiment deteriorating since Monday"
    else:
        status = "STABLE"
        description = "Sentiment stable since Monday"
    
    return {
        "delta": delta,
        "status": status,
        "description": description
    }


def get_weekly_baseline() -> Dict[str, Any]:
    """Get the current weekly baseline (Monday's reading)"""
    return _weekly_baseline.copy()


def get_bias_status(timeframe: BiasTimeframe = None) -> Dict[str, Any]:
    """
    Get current bias status with trend information
    
    Args:
        timeframe: Specific timeframe, or None for all
    
    Returns:
        Dict with bias data including trends
    """
    history = _load_bias_history()
    
    if timeframe:
        tf_key = timeframe.value.lower()
        tf_data = history.get(tf_key, {}) or {}
        current = tf_data.get("current") or {}
        previous = tf_data.get("previous") or {}
        
        return {
            "timeframe": timeframe.value,
            "level": current.get("level", "NEUTRAL") if current else "NEUTRAL",
            "timestamp": current.get("timestamp") if current else None,
            "details": current.get("details", {}) if current else {},
            "trend": tf_data.get("trend", "NEW"),
            "previous": {
                "level": previous.get("level") if previous else None,
                "timestamp": previous.get("timestamp") if previous else None
            }
        }
    
    # Return all timeframes
    result = {}
    for tf in BiasTimeframe:
        tf_key = tf.value.lower()
        tf_data = history.get(tf_key, {}) or {}
        current = tf_data.get("current") or {}
        previous = tf_data.get("previous") or {}
        
        result[tf_key] = {
            "level": current.get("level", "NEUTRAL") if current else "NEUTRAL",
            "timestamp": current.get("timestamp") if current else None,
            "trend": tf_data.get("trend", "NEW"),
            "previous_level": previous.get("level") if previous else None,
            "details": current.get("details", {}) if current else {}  # Include factor details
        }
    
    result["last_updated"] = history.get("last_updated")
    return result


def get_bias_history(timeframe: BiasTimeframe, limit: int = 10) -> List[Dict[str, Any]]:
    """Get historical bias values for a timeframe"""
    history = _load_bias_history()
    tf_key = timeframe.value.lower()
    
    tf_data = history.get(tf_key, {}) or {}
    entries = []
    
    # Add current
    current = tf_data.get("current")
    if current:
        entries.append(current)
    
    # Add history
    hist_list = tf_data.get("history") or []
    entries.extend(hist_list)
    
    return entries[:limit]


# =========================================================================
# REFRESH FUNCTIONS - Called by scheduler
# =========================================================================

async def refresh_daily_bias() -> Dict[str, Any]:
    """
    Refresh daily bias based on 7-FACTOR calculable analysis:
    1. SPY RSI - Momentum oscillator (overbought/oversold)
    2. VIX Level - Fear gauge
    3. Tech Leadership - QQQ vs SPY relative strength
    4. Small Cap Risk - IWM vs SPY (risk-on/off)
    5. SPY Trend - Price vs 9 EMA
    6. Breadth - RSP vs SPY (equal weight vs cap weight)
    7. TICK Range Breadth - Linda Raschke method (wide/narrow participation)
    
    All factors calculated from price data - no external feeds needed.
    """
    logger.info("ðŸ“Š Refreshing Daily Bias (6-Factor Calculable Model)...")
    
    factor_votes = []  # List of (name, vote, details)
    
    try:
        from scanners.hybrid_scanner import get_scanner
        scanner = get_scanner()
        
        # =====================================================================
        # FACTOR 1: SPY RSI (Momentum)
        # =====================================================================
        try:
            spy_data = scanner.get_technical_analysis("SPY", interval="1d")
            # Note: oscillators.rsi is lowercase in the scanner response
            rsi = spy_data.get("oscillators", {}).get("rsi", 50) or 50
            
            # RSI scoring: <30 = oversold (bullish), >70 = overbought (bearish)
            if rsi <= 30:
                rsi_vote = 2
                rsi_signal = "OVERSOLD"
            elif rsi <= 40:
                rsi_vote = 1
                rsi_signal = "LEAN_OVERSOLD"
            elif rsi >= 70:
                rsi_vote = -2
                rsi_signal = "OVERBOUGHT"
            elif rsi >= 60:
                rsi_vote = -1
                rsi_signal = "LEAN_OVERBOUGHT"
            else:
                rsi_vote = 0
                rsi_signal = "NEUTRAL"
            
            factor_votes.append(("spy_rsi", rsi_vote, {
                "rsi": round(rsi, 1) if rsi else 50,
                "signal": rsi_signal
            }))
            logger.info(f"  ðŸ“Š SPY RSI: {rsi:.1f} - {rsi_signal} (vote: {rsi_vote:+d})")
            
        except Exception as e:
            logger.warning(f"Error in SPY RSI factor: {e}")
            factor_votes.append(("spy_rsi", 0, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 2: VIX Level (Fear Gauge)
        # =====================================================================
        try:
            # Try multiple VIX proxies in order of preference
            # VIXY (1x VIX ETF) works on CBOE exchange
            vix_proxies = ["VIXY", "UVXY", "VXX"]
            vix_data = None
            vix_ticker_used = None
            
            for vix_proxy in vix_proxies:
                try:
                    vix_data = scanner.get_technical_analysis(vix_proxy, interval="1d")
                    if vix_data.get("signal") != "ERROR":
                        vix_ticker_used = vix_proxy
                        break
                except Exception:
                    continue
            
            if vix_data and vix_data.get("signal") != "ERROR":
                # Get the price from the nested structure
                vix_close = vix_data.get("price", {}).get("close", 0) or 0
                vix_signal_raw = vix_data.get("signal", "NEUTRAL")
                
                # Use VIX proxy signal: falling VIX = bullish, rising VIX = bearish
                if vix_signal_raw in ["SELL", "STRONG_SELL"]:
                    # VIX proxy falling = VIX falling = bullish
                    vix_vote = 2 if vix_signal_raw == "STRONG_SELL" else 1
                    vix_signal = "LOW_FEAR"
                elif vix_signal_raw in ["BUY", "STRONG_BUY"]:
                    # VIX proxy rising = VIX rising = bearish
                    vix_vote = -2 if vix_signal_raw == "STRONG_BUY" else -1
                    vix_signal = "HIGH_FEAR"
                else:
                    vix_vote = 0
                    vix_signal = "NEUTRAL"
                
                factor_votes.append(("vix_level", vix_vote, {
                    "vix_proxy": vix_ticker_used,
                    "price": round(vix_close, 2) if vix_close else 0,
                    "proxy_signal": vix_signal_raw,
                    "signal": vix_signal
                }))
                logger.info(f"  VIX Level: {vix_ticker_used} {vix_signal_raw} - {vix_signal} (vote: {vix_vote:+d})")
            else:
                # All VIX proxies failed - use neutral vote
                logger.warning("All VIX proxies failed, using neutral vote")
                factor_votes.append(("vix_level", 0, {"error": "No VIX proxy available"}))
            
        except Exception as e:
            logger.warning(f"Error in VIX factor: {e}")
            factor_votes.append(("vix_level", 0, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 3: Tech Leadership (QQQ vs SPY)
        # =====================================================================
        try:
            spy_data = scanner.get_technical_analysis("SPY", interval="1d")
            qqq_data = scanner.get_technical_analysis("QQQ", interval="1d")
            
            # Get change_pct from nested price structure
            spy_change = spy_data.get("price", {}).get("change_pct", 0) or 0
            qqq_change = qqq_data.get("price", {}).get("change_pct", 0) or 0
            diff = qqq_change - spy_change
            
            # QQQ outperforming = tech leading = bullish for growth
            if diff > 0.5:
                tech_vote = 2
                tech_signal = "TECH_LEADING"
            elif diff > 0.1:
                tech_vote = 1
                tech_signal = "TECH_SLIGHT_LEAD"
            elif diff < -0.5:
                tech_vote = -2
                tech_signal = "TECH_LAGGING"
            elif diff < -0.1:
                tech_vote = -1
                tech_signal = "TECH_SLIGHT_LAG"
            else:
                tech_vote = 0
                tech_signal = "BALANCED"
            
            factor_votes.append(("tech_leadership", tech_vote, {
                "qqq_change": round(qqq_change, 2),
                "spy_change": round(spy_change, 2),
                "diff": round(diff, 2),
                "signal": tech_signal
            }))
            logger.info(f"  ðŸ’» Tech Leadership: QQQ {qqq_change:+.2f}% vs SPY {spy_change:+.2f}% - {tech_signal} (vote: {tech_vote:+d})")
            
        except Exception as e:
            logger.warning(f"Error in Tech Leadership factor: {e}")
            factor_votes.append(("tech_leadership", 0, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 4: Small Cap Risk (IWM vs SPY)
        # =====================================================================
        try:
            spy_data = scanner.get_technical_analysis("SPY", interval="1d")
            iwm_data = scanner.get_technical_analysis("IWM", interval="1d")
            
            spy_change = spy_data.get("price", {}).get("change_pct", 0) or 0
            iwm_change = iwm_data.get("price", {}).get("change_pct", 0) or 0
            diff = iwm_change - spy_change
            
            # IWM outperforming = risk-on = bullish
            if diff > 0.5:
                risk_vote = 2
                risk_signal = "RISK_ON"
            elif diff > 0.1:
                risk_vote = 1
                risk_signal = "SLIGHT_RISK_ON"
            elif diff < -0.5:
                risk_vote = -2
                risk_signal = "RISK_OFF"
            elif diff < -0.1:
                risk_vote = -1
                risk_signal = "SLIGHT_RISK_OFF"
            else:
                risk_vote = 0
                risk_signal = "NEUTRAL"
            
            factor_votes.append(("small_cap_risk", risk_vote, {
                "iwm_change": round(iwm_change, 2),
                "spy_change": round(spy_change, 2),
                "diff": round(diff, 2),
                "signal": risk_signal
            }))
            logger.info(f"  ðŸƒ Small Cap Risk: IWM {iwm_change:+.2f}% vs SPY {spy_change:+.2f}% - {risk_signal} (vote: {risk_vote:+d})")
            
        except Exception as e:
            logger.warning(f"Error in Small Cap Risk factor: {e}")
            factor_votes.append(("small_cap_risk", 0, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 5: SPY Trend (Price vs 9 EMA)
        # =====================================================================
        try:
            spy_data = scanner.get_technical_analysis("SPY", interval="1d")
            price = spy_data.get("price", {}).get("close", 0) or 0
            ma_data = spy_data.get("moving_averages", {})
            
            # Get EMA20 value and compare to price
            ema20 = ma_data.get("ema20", 0) or 0
            spy_signal = spy_data.get("signal", "NEUTRAL")
            
            # Use the overall signal as trend indicator
            signal_to_vote = {"STRONG_BUY": 2, "BUY": 1, "NEUTRAL": 0, "SELL": -1, "STRONG_SELL": -2}
            trend_vote = signal_to_vote.get(spy_signal, 0)
            
            factor_votes.append(("spy_trend", trend_vote, {
                "price": round(price, 2) if price else 0,
                "signal": spy_signal,
                "ema20": round(ema20, 2) if ema20 else 0
            }))
            logger.info(f"  ðŸ“ˆ SPY Trend: {spy_signal} (vote: {trend_vote:+d})")
            
        except Exception as e:
            logger.warning(f"Error in SPY Trend factor: {e}")
            factor_votes.append(("spy_trend", 0, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 6: Market Breadth (RSP vs SPY)
        # =====================================================================
        try:
            spy_data = scanner.get_technical_analysis("SPY", interval="1d")
            rsp_data = scanner.get_technical_analysis("RSP", interval="1d")
            
            spy_change = spy_data.get("price", {}).get("change_pct", 0) or 0
            rsp_change = rsp_data.get("price", {}).get("change_pct", 0) or 0
            diff = rsp_change - spy_change
            
            # RSP outperforming = broad participation = bullish breadth
            if diff > 0.3:
                breadth_vote = 2
                breadth_signal = "BROAD_STRENGTH"
            elif diff > 0.1:
                breadth_vote = 1
                breadth_signal = "HEALTHY_BREADTH"
            elif diff < -0.3:
                breadth_vote = -2
                breadth_signal = "NARROW_RALLY"
            elif diff < -0.1:
                breadth_vote = -1
                breadth_signal = "WEAK_BREADTH"
            else:
                breadth_vote = 0
                breadth_signal = "NEUTRAL"
            
            factor_votes.append(("market_breadth", breadth_vote, {
                "rsp_change": round(rsp_change, 2),
                "spy_change": round(spy_change, 2),
                "diff": round(diff, 2),
                "signal": breadth_signal
            }))
            logger.info(f"  ðŸ“Š Breadth: RSP {rsp_change:+.2f}% vs SPY {spy_change:+.2f}% - {breadth_signal} (vote: {breadth_vote:+d})")
            
        except Exception as e:
            logger.warning(f"Error in SPY vs RSP factor: {e}")
            factor_votes.append(("spy_vs_rsp", 0, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 7: TICK Range Breadth (Linda Raschke method)
        # =====================================================================
        try:
            from bias_filters.tick_breadth import get_tick_status
            tick_status = await get_tick_status()
            
            tick_bias = tick_status.get("daily_bias", "NEUTRAL")
            tick_high = tick_status.get("tick_high", 0)
            tick_low = tick_status.get("tick_low", 0)
            
            # TICK logic:
            # Wide range (high > +1000 OR low < -1000) = TORO (bullish participation)
            # Narrow range (high < +500 AND low > -500) = URSA (weak participation)
            if tick_bias == "TORO_MINOR":
                tick_vote = 2
                tick_signal = "WIDE_RANGE"
            elif tick_bias == "URSA_MINOR":
                tick_vote = -2
                tick_signal = "NARROW_RANGE"
            else:
                tick_vote = 0
                tick_signal = "NEUTRAL"
            
            factor_votes.append(("tick_breadth", tick_vote, {
                "tick_high": tick_high,
                "tick_low": tick_low,
                "bias": tick_bias,
                "signal": tick_signal
            }))
            tick_high_disp = int(round(float(tick_high or 0)))
            tick_low_disp = int(round(float(tick_low or 0)))
            logger.info(
                f"  TICK Breadth: High {tick_high_disp:+d} / Low {tick_low_disp:+d} - {tick_signal} (vote: {tick_vote:+d})"
            )
            
        except Exception as e:
            logger.warning(f"Error in TICK Breadth factor: {e}")
            factor_votes.append(("tick_breadth", 0, {"error": str(e)}))
        
        # =====================================================================
        # CALCULATE TOTAL VOTE AND DETERMINE BIAS
        # =====================================================================
        total_vote = sum(vote for _, vote, _ in factor_votes)
        max_possible = 14  # 7 factors Ã— 2 max each
        
        # Thresholds for 7 factors (6-level system, no neutral)
        # Adjusted for 14 max possible (was 12)
        # Use weekly bias as tiebreaker when vote = 0
        if total_vote >= 8:  # Was 7
            new_level = "MAJOR_TORO"
        elif total_vote >= 4:  # Was 3
            new_level = "MINOR_TORO"
        elif total_vote > 0:
            new_level = "LEAN_TORO"
        elif total_vote == 0:
            # Tiebreaker: use weekly bias direction
            weekly_data = get_bias_status(BiasTimeframe.WEEKLY)
            weekly_level = weekly_data.get("level", "LEAN_TORO") if weekly_data else "LEAN_TORO"
            if "URSA" in weekly_level.upper():
                new_level = "LEAN_URSA"
            else:
                new_level = "LEAN_TORO"  # Default bullish
        elif total_vote > -4:  # Was -3
            new_level = "LEAN_URSA"
        elif total_vote > -8:  # Was -7
            new_level = "MINOR_URSA"
        else:
            new_level = "MAJOR_URSA"

        # =====================================================================
        # CIRCUIT BREAKER OVERRIDE
        # =====================================================================
        original_level = new_level
        circuit_breaker_applied = False

        try:
            from webhooks.circuit_breaker import get_circuit_breaker_state
            cb_state = get_circuit_breaker_state()

            if cb_state.get("active"):
                bias_cap = cb_state.get("bias_cap")
                bias_floor = cb_state.get("bias_floor")

                # Apply bias cap (maximum bullish level)
                if bias_cap:
                    cap_value = BIAS_LEVELS.get(bias_cap, 6)
                    current_value = BIAS_LEVELS.get(new_level, 4)

                    if current_value > cap_value:
                        new_level = bias_cap
                        circuit_breaker_applied = True
                        logger.warning(f"âš ï¸ Circuit breaker CAP applied: {original_level} -> {new_level}")

                # Apply bias floor (minimum bearish level)
                if bias_floor:
                    floor_value = BIAS_LEVELS.get(bias_floor, 1)
                    current_value = BIAS_LEVELS.get(new_level, 4)

                    if current_value > floor_value:
                        new_level = bias_floor
                        circuit_breaker_applied = True
                        logger.warning(f"âš ï¸ Circuit breaker FLOOR applied: {original_level} -> {new_level}")

        except Exception as e:
            logger.warning(f"Error applying circuit breaker: {e}")

        # Build details
        details = {
            "source": "7_factor_daily",
            "total_vote": total_vote,
            "max_possible": max_possible,
            "factors": {name: {"vote": vote, "details": det} for name, vote, det in factor_votes},
            "circuit_breaker": {
                "applied": circuit_breaker_applied,
                "original_level": original_level if circuit_breaker_applied else None,
                "trigger": cb_state.get("trigger") if circuit_breaker_applied else None
            } if circuit_breaker_applied else None
        }
        
        # Update bias with trend tracking
        result = update_bias(BiasTimeframe.DAILY, new_level, details=details)

        # Persist to Redis so /api/bias/daily returns live data
        try:
            from database.redis_client import set_bias as _set_bias
            await _set_bias(
                timeframe="DAILY",
                bias_level=new_level,
                bias_data={**(details or {}), "timestamp": result["current"]["timestamp"]},
            )
        except Exception as _re:
            logger.warning("Redis bias sync (DAILY) failed: %s", _re)

        logger.info(f"âœ… Daily Bias updated: {new_level} (total vote: {total_vote}/{max_possible})")
        return result
        
    except Exception as e:
        logger.error(f"Error refreshing daily bias: {e}")
        return {"error": str(e)}


async def refresh_weekly_bias() -> Dict[str, Any]:
    """
    Refresh weekly bias based on 6-FACTOR calculable analysis:
    1. Index Trends (SPY, QQQ, IWM, SMH weekly signals) - includes semiconductors
    2. Dollar Trend (DXY direction - weak dollar = bullish for stocks)
    3. Sector Rotation (XLK vs XLU - offensive vs defensive)
    4. Credit Spreads (HYG vs TLT - risk appetite)
    5. Market Breadth (RSP vs SPY weekly - participation)
    6. VIX Term Structure (VIX vs VIX3M - sentiment)
    
    All factors calculated from ETF prices - no external feeds needed.
    
    Runs daily at 9:45 AM ET. Monday's reading becomes the weekly baseline.
    Subsequent days are compared to Monday's baseline to detect shifts.
    """
    global _weekly_baseline
    
    logger.info("ðŸ“Š Refreshing Weekly Bias (6-Factor Calculable Model)...")
    
    # Check if it's Monday or if no baseline exists (Eastern Time)
    now = get_eastern_now()
    is_monday = now.weekday() == 0
    baseline_exists = _weekly_baseline.get("timestamp") is not None
    
    # Load baseline if not already loaded (in case of restart)
    if not baseline_exists:
        _weekly_baseline = _load_weekly_baseline()
        baseline_exists = _weekly_baseline.get("timestamp") is not None
    
    # Update baseline if it's Monday or no baseline exists
    if is_monday or not baseline_exists:
        logger.info("  ðŸ“Œ Setting new weekly baseline (Monday or first run)")
    
    factor_votes = []  # List of (factor_name, vote, details)
    
    try:
        from scanners.hybrid_scanner import get_scanner
        scanner = get_scanner()
    except Exception as e:
        logger.error(f"Failed to get scanner: {e}")
        return {"error": str(e)}
    
    # ========== FACTOR 1: Index Trends (SPY/QQQ/IWM/SMH) ==========
    try:
        indices = ["SPY", "QQQ", "IWM", "SMH"]
        index_signals = {}
        bullish_count = 0
        bearish_count = 0
        
        for ticker in indices:
            try:
                tech = scanner.get_technical_analysis(ticker, interval="1W")
                logger.debug(f"    {ticker} data: signal={tech.get('signal')}, error={tech.get('error')}")
                signal = tech.get("signal", "NEUTRAL")
                index_signals[ticker] = signal
                
                if signal in ["BUY", "STRONG_BUY"]:
                    bullish_count += 1
                elif signal in ["SELL", "STRONG_SELL"]:
                    bearish_count += 1
            except Exception as e:
                index_signals[ticker] = "ERROR"
                logger.warning(f"Error getting {ticker} signal: {e}")
        
        # Vote: 4/4 bullish = +2, 3/4 = +1, 3/4 bearish = -1, 4/4 bearish = -2
        if bullish_count >= 4:
            idx_vote = 2
            idx_signal = "ALL_BULLISH"
        elif bullish_count >= 3:
            idx_vote = 1
            idx_signal = "MOSTLY_BULLISH"
        elif bearish_count >= 4:
            idx_vote = -2
            idx_signal = "ALL_BEARISH"
        elif bearish_count >= 3:
            idx_vote = -1
            idx_signal = "MOSTLY_BEARISH"
        else:
            idx_vote = 0
            idx_signal = "MIXED"
        
        factor_votes.append(("index_trends", idx_vote, {
            "signals": index_signals,
            "bullish": bullish_count,
            "bearish": bearish_count,
            "signal": idx_signal
        }))
        logger.info(f"  ðŸ“ˆ Index Trends (SPY/QQQ/IWM/SMH): {bullish_count} bullish, {bearish_count} bearish - {idx_signal} (vote: {idx_vote:+d})")
        
    except Exception as e:
        logger.warning(f"Error in index trends factor: {e}")
        factor_votes.append(("index_trends", 0, {"error": str(e)}))
    
    # ========== FACTOR 2: Dollar Trend (using UUP - Dollar Bullish ETF) ==========
    try:
        # Use UUP (Invesco DB US Dollar Index Bullish Fund) instead of DXY
        uup_data = scanner.get_technical_analysis("UUP", interval="1W")
        uup_signal = uup_data.get("signal", "NEUTRAL")
        uup_change = uup_data.get("price", {}).get("change_pct", 0) or 0
        
        # Weak dollar = bullish for stocks (inverse relationship)
        # UUP rising = dollar strengthening = bearish for stocks
        if uup_signal in ["SELL", "STRONG_SELL"]:
            dollar_vote = 2 if uup_signal == "STRONG_SELL" else 1
            dollar_status = "WEAK_DOLLAR"
        elif uup_signal in ["BUY", "STRONG_BUY"]:
            dollar_vote = -2 if uup_signal == "STRONG_BUY" else -1
            dollar_status = "STRONG_DOLLAR"
        else:
            dollar_vote = 0
            dollar_status = "NEUTRAL"
        
        factor_votes.append(("dollar_trend", dollar_vote, {
            "uup_signal": uup_signal,
            "uup_change": round(uup_change, 2) if uup_change else 0,
            "status": dollar_status
        }))
        logger.info(f"  ðŸ’µ Dollar Trend: UUP {uup_signal} ({uup_change:+.2f}%) - {dollar_status} (vote: {dollar_vote:+d})")
        
    except Exception as e:
        logger.warning(f"Error in dollar trend factor: {e}")
        factor_votes.append(("dollar_trend", 0, {"error": str(e)}))
    
    # ========== FACTOR 3: Sector Rotation (XLK vs XLU) ==========
    try:
        xlk_data = scanner.get_technical_analysis("XLK", interval="1W")
        xlu_data = scanner.get_technical_analysis("XLU", interval="1W")
        
        xlk_change = xlk_data.get("price", {}).get("change_pct", 0) or 0
        xlu_change = xlu_data.get("price", {}).get("change_pct", 0) or 0
        diff = xlk_change - xlu_change
        
        # Tech outperforming utilities = risk-on = bullish
        if diff > 1.5:
            sector_vote = 2
            sector_signal = "STRONG_RISK_ON"
        elif diff > 0.5:
            sector_vote = 1
            sector_signal = "RISK_ON"
        elif diff < -1.5:
            sector_vote = -2
            sector_signal = "STRONG_RISK_OFF"
        elif diff < -0.5:
            sector_vote = -1
            sector_signal = "RISK_OFF"
        else:
            sector_vote = 0
            sector_signal = "NEUTRAL"
        
        factor_votes.append(("sector_rotation", sector_vote, {
            "xlk_change": round(xlk_change, 2),
            "xlu_change": round(xlu_change, 2),
            "diff": round(diff, 2),
            "signal": sector_signal
        }))
        logger.info(f"  ðŸ“Š Sector Rotation: XLK {xlk_change:+.2f}% vs XLU {xlu_change:+.2f}% - {sector_signal} (vote: {sector_vote:+d})")
        
    except Exception as e:
        logger.warning(f"Error in sector rotation factor: {e}")
        factor_votes.append(("sector_rotation", 0, {"error": str(e)}))
    
    # ========== FACTOR 4: Credit Spreads (HYG vs TLT) ==========
    try:
        hyg_data = scanner.get_technical_analysis("HYG", interval="1W")
        tlt_data = scanner.get_technical_analysis("TLT", interval="1W")
        
        hyg_change = hyg_data.get("price", {}).get("change_pct", 0) or 0
        tlt_change = tlt_data.get("price", {}).get("change_pct", 0) or 0
        diff = hyg_change - tlt_change
        
        # HYG outperforming TLT = risk appetite = bullish
        if diff > 1.0:
            credit_vote = 2
            credit_signal = "STRONG_RISK_APPETITE"
        elif diff > 0.3:
            credit_vote = 1
            credit_signal = "RISK_APPETITE"
        elif diff < -1.0:
            credit_vote = -2
            credit_signal = "FLIGHT_TO_SAFETY"
        elif diff < -0.3:
            credit_vote = -1
            credit_signal = "CAUTION"
        else:
            credit_vote = 0
            credit_signal = "NEUTRAL"
        
        factor_votes.append(("credit_spreads", credit_vote, {
            "hyg_change": round(hyg_change, 2),
            "tlt_change": round(tlt_change, 2),
            "diff": round(diff, 2),
            "signal": credit_signal
        }))
        logger.info(f"  ðŸ’³ Credit Spreads: HYG {hyg_change:+.2f}% vs TLT {tlt_change:+.2f}% - {credit_signal} (vote: {credit_vote:+d})")
        
    except Exception as e:
        logger.warning(f"Error in credit spreads factor: {e}")
        factor_votes.append(("credit_spreads", 0, {"error": str(e)}))
    
    # ========== FACTOR 5: Market Breadth (RSP vs SPY weekly) ==========
    try:
        spy_data = scanner.get_technical_analysis("SPY", interval="1W")
        rsp_data = scanner.get_technical_analysis("RSP", interval="1W")
        
        spy_change = spy_data.get("price", {}).get("change_pct", 0) or 0
        rsp_change = rsp_data.get("price", {}).get("change_pct", 0) or 0
        diff = rsp_change - spy_change
        
        # RSP outperforming = broad participation = bullish breadth
        if diff > 0.5:
            breadth_vote = 2
            breadth_signal = "BROAD_STRENGTH"
        elif diff > 0.15:
            breadth_vote = 1
            breadth_signal = "HEALTHY_BREADTH"
        elif diff < -0.5:
            breadth_vote = -2
            breadth_signal = "NARROW_LEADERSHIP"
        elif diff < -0.15:
            breadth_vote = -1
            breadth_signal = "WEAK_BREADTH"
        else:
            breadth_vote = 0
            breadth_signal = "NEUTRAL"
        
        factor_votes.append(("market_breadth", breadth_vote, {
            "rsp_change": round(rsp_change, 2),
            "spy_change": round(spy_change, 2),
            "diff": round(diff, 2),
            "signal": breadth_signal
        }))
        logger.info(f"  ðŸ“Š Market Breadth: RSP {rsp_change:+.2f}% vs SPY {spy_change:+.2f}% - {breadth_signal} (vote: {breadth_vote:+d})")
        
    except Exception as e:
        logger.warning(f"Error in market breadth factor: {e}")
        factor_votes.append(("market_breadth", 0, {"error": str(e)}))
    
    # ========== FACTOR 6: VIX Term Structure ==========
    try:
        from bias_filters.vix_term_structure import auto_fetch_and_update as fetch_vix_term, get_bias_for_scoring as get_vix_term_bias
        
        await fetch_vix_term()
        vix_term = get_vix_term_bias()
        vt_level = vix_term.get("bias_level", 3)
        
        vt_vote = vt_level - 3
        factor_votes.append(("vix_term_structure", vt_vote, {"bias_level": vt_level, "bias": vix_term.get("bias")}))
        
        logger.info(f"  ðŸ“‰ VIX Term Structure: {vix_term.get('bias')} (level {vt_level})")
        
    except Exception as e:
        logger.warning(f"Error in VIX term structure factor: {e}")
        factor_votes.append(("vix_term_structure", 0, {"error": str(e)}))
    
    # ========== AGGREGATE VOTES ==========
    total_vote = sum(v[1] for v in factor_votes)
    max_possible = len(factor_votes) * 2  # Each factor can vote -2 to +2
    
    # Map total vote to bias level
    # Range: -12 to +12 for 6 factors
    # Thresholds for 6 factors (6-level system, no neutral)
    # Use cyclical bias as tiebreaker when vote = 0
    if total_vote >= 7:
        new_level = "MAJOR_TORO"
    elif total_vote >= 3:
        new_level = "MINOR_TORO"
    elif total_vote > 0:
        new_level = "LEAN_TORO"
    elif total_vote == 0:
        # Tiebreaker: use cyclical bias direction
        cyclical_data = get_bias_status(BiasTimeframe.CYCLICAL)
        cyclical_level = cyclical_data.get("level", "LEAN_TORO") if cyclical_data else "LEAN_TORO"
        if "URSA" in cyclical_level.upper():
            new_level = "LEAN_URSA"
        else:
            new_level = "LEAN_TORO"  # Default bullish
    elif total_vote > -3:
        new_level = "LEAN_URSA"
    elif total_vote > -7:
        new_level = "MINOR_URSA"
    else:
        new_level = "MAJOR_URSA"
    
    # Build details
    details = {
        "source": "6_factor_weekly",
        "total_vote": total_vote,
        "max_possible": max_possible,
        "factors": {name: {"vote": vote, "details": det} for name, vote, det in factor_votes}
    }
    
    # Update baseline if it's Monday or no baseline exists
    if is_monday or not baseline_exists:
        _weekly_baseline = {
            "timestamp": now.isoformat(),
            "total_vote": total_vote,
            "factors": {name: {"vote": vote, "details": det} for name, vote, det in factor_votes},
            "level": new_level
        }
        _save_weekly_baseline()
        baseline_exists = True  # Update flag after setting baseline
        logger.info(f"  âœ… Weekly baseline set: {new_level} (vote: {total_vote})")
    
    # Calculate shift status compared to baseline (only on non-Monday days with existing baseline)
    shift_info = None
    if baseline_exists and not is_monday:
        baseline_vote = _weekly_baseline.get("total_vote", 0)
        shift_info = calculate_shift_status(baseline_vote, total_vote)
        logger.info(f"  ðŸ“Š Shift vs baseline: {shift_info['status']} (delta: {shift_info['delta']})")
    
    # Update bias with trend tracking
    result = update_bias(BiasTimeframe.WEEKLY, new_level, details=details)

    # Persist to Redis so /api/bias/weekly returns live data
    try:
        from database.redis_client import set_bias as _set_bias
        await _set_bias(
            timeframe="WEEKLY",
            bias_level=new_level,
            bias_data={**(details or {}), "timestamp": result["current"]["timestamp"]},
        )
    except Exception as _re:
        logger.warning("Redis bias sync (WEEKLY) failed: %s", _re)

    # Add baseline and shift info to result
    result["baseline"] = {
        "timestamp": _weekly_baseline.get("timestamp"),
        "total_vote": _weekly_baseline.get("total_vote"),
        "level": _weekly_baseline.get("level")
    } if _weekly_baseline.get("timestamp") else None
    
    if shift_info:
        result["shift"] = shift_info
        
        # Broadcast WebSocket alert for significant shifts
        if shift_info["status"] in ["STRONGLY_IMPROVING", "STRONGLY_DETERIORATING"]:
            try:
                from websocket.broadcaster import manager
                
                baseline_level = _weekly_baseline.get("level", "UNKNOWN")
                alert = {
                    "type": "BIAS_SHIFT_ALERT",
                    "timestamp": now.isoformat(),
                    "message": f"Weekly bias shift detected: {baseline_level} â†’ {new_level}",
                    "baseline_vote": _weekly_baseline.get("total_vote"),
                    "current_vote": total_vote,
                    "delta": shift_info["delta"],
                    "shift_status": shift_info["status"],
                    "baseline_level": baseline_level,
                    "current_level": new_level
                }
                await manager.broadcast({"type": "bias_alert", "data": alert})
                logger.info(f"  ðŸš¨ Alert broadcast: {shift_info['status']}")
            except Exception as e:
                logger.warning(f"Error broadcasting shift alert: {e}")
    
    logger.info(f"âœ… Weekly Bias updated: {new_level} (total vote: {total_vote}/{max_possible})")
    return result


async def refresh_cyclical_bias() -> Dict[str, Any]:
    """
    Refresh cyclical bias based on 9-FACTOR long-term macro analysis with TIERED VOTING:
    
    Standard Factors (Â±2 max):
    1. 200 SMA Positions (SPY, QQQ, IWM above/below 200-day SMA)
    2. Savita Indicator (BofA sentiment)
    3. Long-term Breadth (RSP vs SPY equal-weight performance)
    4. VIX Regime (fear/complacency gauge)
    5. Cyclical vs Defensive (XLY vs XLP sector rotation)
    6. Copper/Gold Ratio (economic activity vs safety)
    
    Crisis-Tiered Factors (can exceed Â±2 in extreme conditions):
    7. Yield Curve: Â±2 normal, Â±3 if deeply inverted (< -0.5%)
    8. Credit Spreads: Â±2 normal, Â±3 if extreme stress
    9. Sahm Rule (FRED): Â±2 normal, Â±4 if recession triggered (real unemployment data)
    
    Max possible: Â±18 normal, Â±22 crisis conditions
    Updates: Weekly or on significant macro changes
    """
    logger.info("ðŸ“Š Refreshing Cyclical Bias (9-Factor Tiered Macro Model)...")
    
    factor_votes = []  # List of (name, vote, max_vote, details)
    import yfinance as yf
    
    try:
        # =====================================================================
        # FACTOR 1: 200 SMA Positions (SPY, QQQ, IWM) - Standard Â±2
        # =====================================================================
        try:
            indices = ["SPY", "QQQ", "IWM"]
            above_200sma = 0
            below_200sma = 0
            sma_details = {}
            
            for ticker in indices:
                try:
                    stock = yf.Ticker(ticker)
                    hist = stock.history(period="1y")
                    
                    if len(hist) >= 200:
                        close_price = float(hist['Close'].iloc[-1])
                        sma200_value = float(hist['Close'].tail(200).mean())
                        
                        if close_price > sma200_value:
                            above_200sma += 1
                            sma_details[ticker] = f"above (${close_price:.2f} > ${sma200_value:.2f})"
                        else:
                            below_200sma += 1
                            sma_details[ticker] = f"below (${close_price:.2f} < ${sma200_value:.2f})"
                    else:
                        sma_details[ticker] = f"insufficient data ({len(hist)} days)"
                except Exception as e:
                    logger.warning(f"Error getting 200 SMA for {ticker}: {e}")
                    sma_details[ticker] = f"error: {str(e)}"
            
            # Standard voting: Â±2 max
            if above_200sma == 3:
                sma_vote = 2
            elif above_200sma >= 2:
                sma_vote = 1
            elif below_200sma == 3:
                sma_vote = -2
            elif below_200sma >= 2:
                sma_vote = -1
            else:
                sma_vote = 0
                
            factor_votes.append(("sma_200_positions", sma_vote, 2, {
                "above_count": above_200sma,
                "below_count": below_200sma,
                "details": sma_details,
                "tier": "standard"
            }))
            logger.info(f"  ðŸ“ˆ 200 SMA Positions: {above_200sma}/3 above (vote: {sma_vote:+d}/Â±2)")
            
        except Exception as e:
            logger.warning(f"Error in 200 SMA factor: {e}")
            factor_votes.append(("sma_200_positions", 0, 2, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 2: Yield Curve - TIERED: Â±2 normal, Â±3 if deeply inverted
        # =====================================================================
        try:
            tnx = yf.Ticker("^TNX")
            tnx_hist = tnx.history(period="5d")
            
            if len(tnx_hist) > 0:
                yield_10y = float(tnx_hist['Close'].iloc[-1])
                
                try:
                    two_year = yf.Ticker("^IRX")
                    two_hist = two_year.history(period="5d")
                    if len(two_hist) > 0:
                        yield_short = float(two_hist['Close'].iloc[-1])
                        yield_2y = yield_short + 0.5
                    else:
                        yield_2y = yield_10y - 0.3
                except:
                    yield_2y = yield_10y - 0.3
                
                spread = yield_10y - yield_2y
                
                # TIERED VOTING: Deeply inverted gets extra weight
                if spread > 0.5:
                    yc_vote = 2
                    max_vote = 2
                    tier = "standard"
                elif spread > 0:
                    yc_vote = 1
                    max_vote = 2
                    tier = "standard"
                elif spread > -0.5:
                    yc_vote = -1
                    max_vote = 2
                    tier = "standard"
                elif spread > -1.0:
                    yc_vote = -2
                    max_vote = 2
                    tier = "standard"
                else:
                    # DEEPLY INVERTED: Tiered up to Â±3
                    yc_vote = -3
                    max_vote = 3
                    tier = "crisis"
                    
                factor_votes.append(("yield_curve", yc_vote, max_vote, {
                    "spread": round(spread, 3),
                    "us10y": round(yield_10y, 2),
                    "us02y": round(yield_2y, 2),
                    "status": "normal" if spread > 0 else ("inverted" if spread > -0.5 else "deeply_inverted"),
                    "tier": tier,
                    "data_source": "yfinance"
                }))
                logger.info(f"  ðŸ“‰ Yield Curve: {spread:.2f}% spread (vote: {yc_vote:+d}/Â±{max_vote}, {tier})")
            else:
                raise Exception("No treasury yield data available")
            
        except Exception as e:
            logger.warning(f"Error in yield curve factor: {e}")
            factor_votes.append(("yield_curve", -1, 2, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 3: Credit Spreads - TIERED: Â±2 normal, Â±3 if extreme
        # =====================================================================
        try:
            from bias_filters.credit_spreads import auto_fetch_and_update as fetch_credit_spreads
            from bias_filters.credit_spreads import get_bias_for_scoring as get_credit_bias
            
            await fetch_credit_spreads()
            credit_result = get_credit_bias()
            
            credit_level = credit_result.get("bias_level", 3)
            credit_bias = credit_result.get("bias", "NEUTRAL")
            
            # TIERED VOTING: Extreme credit stress gets extra weight
            if credit_level == 5:  # TORO_MAJOR
                credit_vote = 2
                max_vote = 2
                tier = "standard"
            elif credit_level == 4:  # TORO_MINOR
                credit_vote = 1
                max_vote = 2
                tier = "standard"
            elif credit_level == 3:  # NEUTRAL
                credit_vote = 0
                max_vote = 2
                tier = "standard"
            elif credit_level == 2:  # URSA_MINOR
                credit_vote = -1
                max_vote = 2
                tier = "standard"
            else:  # credit_level == 1, URSA_MAJOR (extreme credit stress)
                credit_vote = -3
                max_vote = 3
                tier = "crisis"
            
            factor_votes.append(("credit_spreads", credit_vote, max_vote, {
                "bias": credit_bias,
                "bias_level": credit_level,
                "tier": tier,
                "last_updated": credit_result.get("last_updated"),
                "data_source": "yfinance"
            }))
            logger.info(f"  ðŸ’³ Credit Spreads: {credit_bias} (vote: {credit_vote:+d}/Â±{max_vote}, {tier})")
            
        except Exception as e:
            logger.warning(f"Error in credit spreads factor: {e}")
            factor_votes.append(("credit_spreads", 0, 2, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 4: Excess CAPE Yield (ECY) - Standard Â±2
        # Rate-adjusted valuation: compares equity yield to real bond yield
        # =====================================================================
        try:
            from bias_filters.excess_cape_yield import get_ecy_reading
            ecy_result = await get_ecy_reading()
            
            if ecy_result.get("status") == "success":
                ecy_vote = ecy_result.get("vote", 0)
                ecy_bias = ecy_result.get("bias", "NEUTRAL")
                
                factor_votes.append(("excess_cape_yield", ecy_vote, 2, {
                    "bias": ecy_bias,
                    "cape": ecy_result.get("cape"),
                    "earnings_yield": ecy_result.get("earnings_yield"),
                    "real_yield": ecy_result.get("real_yield"),
                    "ecy": ecy_result.get("ecy"),
                    "signal": ecy_result.get("signal"),
                    "interpretation": ecy_result.get("interpretation"),
                    "tier": "standard"
                }))
                logger.info(f"  ðŸ“Š Excess CAPE Yield: {ecy_result.get('ecy')}% -> {ecy_bias} (vote: {ecy_vote:+d}/Â±2)")
            else:
                logger.warning(f"ECY data unavailable: {ecy_result.get('message')}")
                factor_votes.append(("excess_cape_yield", 0, 2, {"error": ecy_result.get("message")}))
            
        except Exception as e:
            logger.warning(f"Error in ECY factor: {e}")
            factor_votes.append(("excess_cape_yield", 0, 2, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 4b: Savita Indicator (OPTIONAL) - Standard Â±2
        # Only active if manually updated with recent BofA data
        # =====================================================================
        try:
            from bias_filters.savita_indicator import get_savita_reading, is_savita_stale
            
            # Only include Savita if it has fresh data (not stale)
            if not is_savita_stale():
                savita_result = get_savita_reading()
                savita_bias = savita_result.get("bias", "NEUTRAL")
                savita_level = BIAS_LEVELS.get(savita_bias, 4)
                savita_vote = savita_level - 4
                
                factor_votes.append(("savita_indicator", savita_vote, 2, {
                    "bias": savita_bias,
                    "bias_level": savita_level,
                    "reading": savita_result.get("reading"),
                    "signal": savita_result.get("signal"),
                    "tier": "standard",
                    "optional": True,
                    "note": "Manual input - BofA data"
                }))
                logger.info(f"  ðŸŽ¯ Savita Indicator (optional): {savita_bias} (vote: {savita_vote:+d}/Â±2)")
            else:
                logger.info(f"  â¸ï¸ Savita Indicator: Skipped (stale data >30 days)")
            
        except Exception as e:
            logger.warning(f"Error checking Savita: {e}")
        
        # =====================================================================
        # FACTOR 5: Long-term Breadth (RSP vs SPY) - Standard Â±2
        # =====================================================================
        try:
            from bias_filters.market_breadth import auto_fetch_and_update as fetch_market_breadth
            from bias_filters.market_breadth import get_bias_for_scoring as get_longterm_breadth
            
            await fetch_market_breadth()
            breadth_result = get_longterm_breadth()
            
            breadth_level = breadth_result.get("bias_level", 3)
            breadth_vote = breadth_level - 3
            
            factor_votes.append(("longterm_breadth", breadth_vote, 2, {
                "bias": breadth_result.get("bias", "NEUTRAL"),
                "bias_level": breadth_level,
                "tier": "standard",
                "last_updated": breadth_result.get("last_updated"),
                "data_source": "yfinance"
            }))
            logger.info(f"  ðŸ“Š Long-term Breadth: {breadth_result.get('bias')} (vote: {breadth_vote:+d}/Â±2)")
            
        except Exception as e:
            logger.warning(f"Error in breadth factor: {e}")
            factor_votes.append(("longterm_breadth", 0, 2, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 6: VIX Regime (Fear/Complacency Gauge) - Standard Â±2
        # =====================================================================
        try:
            vix = yf.Ticker("^VIX")
            vix_hist = vix.history(period="3mo")
            
            vix_vote = 0
            vix_details = {}
            
            if len(vix_hist) >= 20:
                current_vix = float(vix_hist['Close'].iloc[-1])
                vix_20d_avg = float(vix_hist['Close'].tail(20).mean())
                vix_3mo_low = float(vix_hist['Close'].min())
                vix_3mo_high = float(vix_hist['Close'].max())
                
                vix_details = {
                    "current_vix": round(current_vix, 2),
                    "vix_20d_avg": round(vix_20d_avg, 2),
                    "vix_3mo_low": round(vix_3mo_low, 2),
                    "vix_3mo_high": round(vix_3mo_high, 2),
                    "vix_percentile": round((current_vix - vix_3mo_low) / (vix_3mo_high - vix_3mo_low) * 100, 1) if vix_3mo_high != vix_3mo_low else 50
                }
                
                # VIX levels: <15 = complacent (bullish), 15-20 = normal, 20-25 = elevated, >25 = fear
                if current_vix < 14:
                    vix_vote = 2
                    vix_details["regime"] = "extreme_complacency"
                elif current_vix < 17:
                    vix_vote = 1
                    vix_details["regime"] = "complacent"
                elif current_vix < 22:
                    vix_vote = 0
                    vix_details["regime"] = "normal"
                elif current_vix < 28:
                    vix_vote = -1
                    vix_details["regime"] = "elevated_fear"
                else:
                    vix_vote = -2
                    vix_details["regime"] = "high_fear"
                    
                vix_details["tier"] = "standard"
                vix_details["data_source"] = "yfinance"
            else:
                vix_details = {"error": "Insufficient VIX data", "regime": "unknown", "tier": "standard"}
            
            factor_votes.append(("vix_regime", vix_vote, 2, vix_details))
            logger.info(f"  ðŸ˜° VIX Regime: {vix_details.get('regime', 'unknown')} (VIX: {vix_details.get('current_vix', 'N/A')}, vote: {vix_vote:+d}/Â±2)")
            
        except Exception as e:
            logger.warning(f"Error in VIX Regime factor: {e}")
            factor_votes.append(("vix_regime", 0, 2, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 7: Cyclical vs Defensive Rotation (XLY vs XLP) - Standard Â±2
        # =====================================================================
        try:
            # XLY = Consumer Discretionary (cyclical), XLP = Consumer Staples (defensive)
            xly = yf.Ticker("XLY")
            xlp = yf.Ticker("XLP")
            
            xly_hist = xly.history(period="2mo")  # Get 2 months to ensure 20 trading days
            xlp_hist = xlp.history(period="2mo")
            
            if len(xly_hist) >= 20 and len(xlp_hist) >= 20:
                # Calculate 20-day performance
                xly_current = float(xly_hist['Close'].iloc[-1])
                xly_20d_ago = float(xly_hist['Close'].iloc[-20])
                xly_return = ((xly_current - xly_20d_ago) / xly_20d_ago) * 100
                
                xlp_current = float(xlp_hist['Close'].iloc[-1])
                xlp_20d_ago = float(xlp_hist['Close'].iloc[-20])
                xlp_return = ((xlp_current - xlp_20d_ago) / xlp_20d_ago) * 100
                
                # Spread: positive = cyclicals leading (risk-on)
                rotation_spread = xly_return - xlp_return
                
                if rotation_spread > 3.0:
                    rotation_vote = 2
                    status = "strong_risk_on"
                elif rotation_spread > 1.0:
                    rotation_vote = 1
                    status = "mild_risk_on"
                elif rotation_spread < -3.0:
                    rotation_vote = -2
                    status = "strong_defensive"
                elif rotation_spread < -1.0:
                    rotation_vote = -1
                    status = "mild_defensive"
                else:
                    rotation_vote = 0
                    status = "neutral"
                
                factor_votes.append(("cyclical_vs_defensive", rotation_vote, 2, {
                    "xly_return_20d": round(xly_return, 2),
                    "xlp_return_20d": round(xlp_return, 2),
                    "spread": round(rotation_spread, 2),
                    "status": status,
                    "tier": "standard",
                    "data_source": "yfinance"
                }))
                logger.info(f"  ðŸ”„ Cyclical vs Defensive: {status} (spread: {rotation_spread:+.1f}%, vote: {rotation_vote:+d}/Â±2)")
            else:
                raise Exception("Insufficient XLY/XLP data")
                
        except Exception as e:
            logger.warning(f"Error in Cyclical vs Defensive factor: {e}")
            factor_votes.append(("cyclical_vs_defensive", 0, 2, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 8: Copper/Gold Ratio - Standard Â±2
        # =====================================================================
        try:
            # COPX = Copper miners ETF, GLD = Gold ETF
            # Alternative: Use futures proxies
            copper = yf.Ticker("COPX")  # Copper miners
            gold = yf.Ticker("GLD")     # Gold ETF
            
            copper_hist = copper.history(period="2mo")  # Get 2 months to ensure 20 trading days
            gold_hist = gold.history(period="2mo")
            
            if len(copper_hist) >= 20 and len(gold_hist) >= 20:
                # Calculate 20-day performance
                copper_current = float(copper_hist['Close'].iloc[-1])
                copper_20d_ago = float(copper_hist['Close'].iloc[-20])
                copper_return = ((copper_current - copper_20d_ago) / copper_20d_ago) * 100
                
                gold_current = float(gold_hist['Close'].iloc[-1])
                gold_20d_ago = float(gold_hist['Close'].iloc[-20])
                gold_return = ((gold_current - gold_20d_ago) / gold_20d_ago) * 100
                
                # Spread: positive = copper leading (economic optimism)
                cg_spread = copper_return - gold_return
                
                if cg_spread > 5.0:
                    cg_vote = 2
                    status = "economic_optimism"
                elif cg_spread > 2.0:
                    cg_vote = 1
                    status = "mild_optimism"
                elif cg_spread < -5.0:
                    cg_vote = -2
                    status = "flight_to_safety"
                elif cg_spread < -2.0:
                    cg_vote = -1
                    status = "mild_caution"
                else:
                    cg_vote = 0
                    status = "neutral"
                
                factor_votes.append(("copper_gold_ratio", cg_vote, 2, {
                    "copper_return_20d": round(copper_return, 2),
                    "gold_return_20d": round(gold_return, 2),
                    "spread": round(cg_spread, 2),
                    "status": status,
                    "tier": "standard",
                    "data_source": "yfinance"
                }))
                logger.info(f"  ðŸ¥‡ Copper/Gold: {status} (spread: {cg_spread:+.1f}%, vote: {cg_vote:+d}/Â±2)")
            else:
                raise Exception("Insufficient COPX/GLD data")
                
        except Exception as e:
            logger.warning(f"Error in Copper/Gold factor: {e}")
            factor_votes.append(("copper_gold_ratio", 0, 2, {"error": str(e)}))
        
        # =====================================================================
        # FACTOR 9: Sahm Rule (Real FRED Data) - TIERED: Â±2 normal, Â±4 if triggered
        # =====================================================================
        try:
            import os
            fred_api_key = os.environ.get("FRED_API_KEY")
            
            if fred_api_key:
                from fredapi import Fred
                fred = Fred(api_key=fred_api_key)
                
                # Get the real Sahm Rule indicator from FRED
                # SAHMREALTIME: Real-time Sahm Rule Recession Indicator
                sahm_data = fred.get_series('SAHMREALTIME', observation_start='2024-01-01')
                
                sahm_triggered = False
                sahm_vote = 0
                max_vote = 2
                tier = "standard"
                
                if len(sahm_data) > 0:
                    current_sahm = float(sahm_data.iloc[-1])
                    previous_sahm = float(sahm_data.iloc[-2]) if len(sahm_data) > 1 else current_sahm
                    sahm_trend = "rising" if current_sahm > previous_sahm else ("falling" if current_sahm < previous_sahm else "stable")
                    
                    sahm_details = {
                        "current_reading": round(current_sahm, 3),
                        "previous_reading": round(previous_sahm, 3),
                        "trend": sahm_trend,
                        "threshold": 0.50,
                        "last_date": str(sahm_data.index[-1].date())
                    }
                    
                    # Sahm Rule scoring: Crisis indicator + Trend matters
                    # Only gives bullish signal when LOW and FALLING (relief)
                    # Otherwise it's a bearish/neutral indicator
                    #
                    # >= 0.50 = Recession triggered (-4, crisis)
                    # 0.40-0.50 = High warning (-2)
                    # 0.30-0.40 + rising = Deteriorating (-1)
                    # 0.30-0.40 + falling = Improving but elevated (0)
                    # < 0.30 + rising = Moving wrong direction (-1)
                    # < 0.30 + falling = Relief signal (+1) - ONLY bullish case
                    
                    if current_sahm >= 0.50:
                        # RECESSION TRIGGERED - Maximum crisis weight
                        sahm_triggered = True
                        sahm_vote = -4
                        max_vote = 4
                        tier = "crisis_extreme"
                        sahm_details["status"] = "recession_triggered"
                    elif current_sahm >= 0.40:
                        # HIGH WARNING - Crisis weight
                        sahm_vote = -2
                        max_vote = 4
                        tier = "crisis"
                        sahm_details["status"] = "high_warning"
                    elif current_sahm >= 0.30:
                        # WARNING ZONE - trend matters
                        if sahm_trend == "rising":
                            sahm_vote = -1
                            sahm_details["status"] = "warning_deteriorating"
                        else:
                            sahm_vote = 0
                            sahm_details["status"] = "warning_improving"
                    elif current_sahm < 0.30:
                        # BELOW WARNING - trend determines signal
                        if sahm_trend == "falling":
                            # Relief signal - only bullish case
                            sahm_vote = 1
                            sahm_details["status"] = "relief_signal"
                        elif sahm_trend == "rising":
                            # Moving wrong direction
                            sahm_vote = -1
                            sahm_details["status"] = "rising_concern"
                        else:
                            # Stable/normal - no signal
                            sahm_vote = 0
                            sahm_details["status"] = "stable"
                    
                    sahm_details["tier"] = tier
                    sahm_details["data_source"] = "FRED"
                    
                    factor_votes.append(("sahm_rule", sahm_vote, max_vote, {
                        "triggered": sahm_triggered,
                        **sahm_details
                    }))
                    logger.info(f"  ðŸš¨ Sahm Rule (FRED): {sahm_details['status']} (reading: {current_sahm:.3f}, vote: {sahm_vote:+d}/Â±{max_vote}, {tier})")
                else:
                    raise Exception("No Sahm Rule data returned from FRED")
            else:
                # No FRED API key - use placeholder
                factor_votes.append(("sahm_rule", 0, 2, {
                    "status": "no_api_key",
                    "tier": "standard",
                    "note": "Set FRED_API_KEY environment variable for real data"
                }))
                logger.warning("  ðŸš¨ Sahm Rule: No FRED API key configured")
                
        except Exception as e:
            logger.warning(f"Error in Sahm Rule factor: {e}")
            factor_votes.append(("sahm_rule", 0, 2, {"error": str(e), "tier": "standard"}))
        
        # =====================================================================
        # CALCULATE TOTAL VOTE AND DETERMINE BIAS (9-Factor Tiered System)
        # =====================================================================
        total_vote = sum(vote for _, vote, _, _ in factor_votes)
        max_possible_normal = 18  # 9 factors Ã— 2 max each (normal conditions)
        max_possible_crisis = sum(max_v for _, _, max_v, _ in factor_votes)  # Actual max based on current tier
        
        # Check if any crisis-tier factors are active
        crisis_active = any(det.get("tier", "standard").startswith("crisis") for _, _, _, det in factor_votes)
        
        # Thresholds for 9 factors with tiered voting
        # Adjusted for higher max possible vote range (Â±18 normal, Â±22 crisis)
        if total_vote >= 11:
            new_level = "MAJOR_TORO"
        elif total_vote >= 5:
            new_level = "MINOR_TORO"
        elif total_vote >= 0:
            new_level = "LEAN_TORO"
        elif total_vote > -5:
            new_level = "LEAN_URSA"
        elif total_vote > -11:
            new_level = "MINOR_URSA"
        else:
            new_level = "MAJOR_URSA"
        
        # Build details
        details = {
            "source": "9_factor_tiered_cyclical",
            "total_vote": total_vote,
            "max_possible_normal": max_possible_normal,
            "max_possible_current": max_possible_crisis,
            "crisis_mode_active": crisis_active,
            "factors": {name: {"vote": vote, "max_vote": max_v, "details": det} for name, vote, max_v, det in factor_votes}
        }
        
        # Update bias with trend tracking
        result = update_bias(BiasTimeframe.CYCLICAL, new_level, details=details)

        # Persist to Redis so /api/bias/cyclical returns live data
        try:
            from database.redis_client import set_bias as _set_bias
            await _set_bias(
                timeframe="CYCLICAL",
                bias_level=new_level,
                bias_data={**(details or {}), "timestamp": result["current"]["timestamp"]},
            )
        except Exception as _re:
            logger.warning("Redis bias sync (CYCLICAL) failed: %s", _re)

        mode_str = "CRISIS MODE" if crisis_active else "normal"
        logger.info(f"âœ… Cyclical Bias updated: {new_level} (vote: {total_vote}/Â±{max_possible_crisis}, {mode_str})")
        return result
        
    except Exception as e:
        logger.error(f"Error refreshing cyclical bias: {e}")
        return {"error": str(e)}


# =========================================================================
# SCHEDULER SETUP
# =========================================================================

_scheduler_started = False

def is_trading_day() -> bool:
    """Check if today is a trading day (Mon-Fri, not a holiday) in Eastern Time"""
    today = get_eastern_now().date()
    if today.weekday() >= 5:
        return False

    holiday_dates = (
        _nyse_holidays(today.year - 1)
        | _nyse_holidays(today.year)
        | _nyse_holidays(today.year + 1)
    )
    return today not in holiday_dates


def _observed_date(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    current = date(year, month, 1)
    while current.weekday() != weekday:
        current += timedelta(days=1)
    return current + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        current = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        current = date(year, month + 1, 1) - timedelta(days=1)
    while current.weekday() != weekday:
        current -= timedelta(days=1)
    return current


def _easter_date(year: int) -> date:
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nyse_holidays(year: int) -> set[date]:
    holidays: set[date] = set()

    holidays.add(_observed_date(date(year, 1, 1)))      # New Year's Day
    holidays.add(_nth_weekday(year, 1, 0, 3))           # MLK Day (3rd Monday Jan)
    holidays.add(_nth_weekday(year, 2, 0, 3))           # Presidents Day (3rd Monday Feb)

    good_friday = _easter_date(year) - timedelta(days=2)
    holidays.add(good_friday)

    holidays.add(_last_weekday(year, 5, 0))             # Memorial Day (last Monday May)
    holidays.add(_observed_date(date(year, 6, 19)))     # Juneteenth
    holidays.add(_observed_date(date(year, 7, 4)))      # Independence Day
    holidays.add(_nth_weekday(year, 9, 0, 1))           # Labor Day (1st Monday Sep)
    holidays.add(_nth_weekday(year, 11, 3, 4))          # Thanksgiving (4th Thursday Nov)
    holidays.add(_observed_date(date(year, 12, 25)))    # Christmas

    return holidays


def is_first_trading_day_of_month() -> bool:
    """Check if today is the first trading day of the month (Eastern Time)"""
    today = get_eastern_now()
    
    # Find first weekday of month
    first_day = today.replace(day=1, tzinfo=ET)
    while first_day.weekday() >= 5:  # Saturday or Sunday
        first_day += timedelta(days=1)
    
    return today.date() == first_day.date()


async def run_signal_scoring_job() -> None:
    """Score pending signals and clean up stale discovery tickers."""
    try:
        from jobs.score_signals import score_pending_signals, cleanup_stale_discovery_tickers
        await score_pending_signals()
        await cleanup_stale_discovery_tickers()
    except Exception as e:
        logger.warning(f"Signal scoring job failed: {e}")


async def run_savita_auto_search():
    """
    Run Gemini-powered search for latest Savita indicator reading.
    Called by scheduler from 12th-23rd of each month at 8:00 AM ET.
    """
    now = get_eastern_now()
    logger.info(f"ðŸ” Running Savita auto-search at {now.strftime('%Y-%m-%d %H:%M:%S %Z')}")
    
    try:
        from bias_filters.savita_indicator import auto_search_savita_update
        result = await auto_search_savita_update()
        
        if result.get("status") == "success":
            logger.info(f"âœ… Savita updated: {result.get('previous_reading')}% -> {result.get('new_reading')}%")
        elif result.get("status") == "no_update":
            logger.info(f"ðŸ“Š Savita unchanged: {result.get('message')}")
        else:
            logger.warning(f"âš ï¸ Savita search issue: {result.get('message')}")
            
    except Exception as e:
        logger.error(f"âŒ Savita auto-search error: {e}")


async def refresh_btc_bottom_signals():
    """
    Auto-refresh BTC Bottom Signals from all API sources
    Runs every 5 minutes, 24/7
    """
    try:
        from bias_filters.btc_bottom_signals import update_all_signals
        
        logger.info("ðŸ”„ Refreshing BTC Bottom Signals from APIs...")
        result = await update_all_signals()
        
        confluence = result.get('confluence', {})
        firing = confluence.get('firing', 0)
        total = confluence.get('total', 9)
        
        logger.info(f"âœ… BTC Signals refreshed: {firing}/{total} firing")
        
        # Log any API issues
        api_status = result.get('api_status', {})
        unavailable = [api for api, status in api_status.items() if not status]
        if unavailable:
            logger.warning(f"âš ï¸ Unavailable BTC data sources: {', '.join(unavailable)}")
            
    except Exception as e:
        logger.error(f"âŒ BTC Bottom Signals refresh error: {e}")


async def auto_dismiss_old_signals():
    """
    Auto-dismiss signals older than 24 hours to keep Trade Ideas fresh.
    Runs every hour.
    """
    try:
        from database.postgres_client import get_postgres_client
        
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            # Expire signals older than 24 hours that haven't been acted upon. A system
            # expiry, not a user dismissal (R-IV.434(b)): 'EXPIRED', so the legacy feeds'
            # 24-hour ticker hide (keyed on 'DISMISSED') does not fire. SHADOW rows are left
            # alone -- they are never on an actionable surface, and their notes carry a banner.
            #
            # R-IV.584(e): THROUGH THE ONE AUTHOR. This wrote `user_action` and left `status`
            # untouched, which is how 53 rows came to read COMMITTEE_REVIEW while already
            # carrying `user_action = 'EXPIRED'` -- swept, and still apparently pending.
            # WITHHELD is excluded alongside SHADOW: a withheld row is not an unattended one,
            # and stamping it EXPIRED would bury the reason it was withheld.
            from models.signal_lifecycle import EXPIRED as _EXPIRED, SHADOW as _SHADOW, WITHHELD as _WITHHELD
            from services.signal_lifecycle import ACTOR_AGE_SWEEP, set_state_many

            stale = await conn.fetch("""
                SELECT signal_id FROM signals
                 WHERE user_action IS NULL
                   AND COALESCE(status, 'ACTIVE') NOT IN ($1, $2)
                   AND created_at < NOW() - INTERVAL '24 hours'
            """, _SHADOW, _WITHHELD)
            outcome = await set_state_many(
                conn, [r["signal_id"] for r in stale], _EXPIRED,
                reason="no action inside 24 hours", actor=ACTOR_AGE_SWEEP,
                ruling="R-IV.584(e)", note="Auto-expired after 24h")
            count = outcome["changed"]
            if outcome["unchanged"]:
                logger.warning("age sweep: %d row(s) refused — %s",
                               outcome["unchanged"], outcome["refusals"][:3])
            await conn.execute("""
                UPDATE signals SET dismissed_at = NOW()
                 WHERE signal_id = ANY($1::text[]) AND dismissed_at IS NULL
            """, [r["signal_id"] for r in stale])
            
            if count > 0:
                logger.info(f"ðŸ—‘ï¸ Auto-expired {count} signals older than 24 hours")
            
    except Exception as e:
        logger.error(f"âŒ Auto-dismiss error: {e}")


async def run_price_collection_job(backfill: bool = False):
    """
    Collect and persist OHLCV price history.
    - backfill=True: one-time startup backfill window.
    - backfill=False: incremental append cadence.
    """
    now = get_eastern_now()
    if not ENABLE_PRICE_HISTORY_COLLECTION:
        _scheduler_status["price_collection"]["status"] = "disabled"
        _scheduler_status["price_collection"]["last_run"] = now.isoformat()
        return {"status": "disabled", "reason": "ENABLE_PRICE_HISTORY_COLLECTION=false"}

    if backfill and not ENABLE_PRICE_HISTORY_BACKFILL:
        _scheduler_status["price_collection"]["status"] = "backfill_disabled"
        _scheduler_status["price_collection"]["last_run"] = now.isoformat()
        return {"status": "backfill_disabled", "reason": "ENABLE_PRICE_HISTORY_BACKFILL=false"}

    _scheduler_status["price_collection"]["status"] = "running"
    try:
        from analytics.price_collector import collect_price_history_cycle, run_price_backfill_once

        if backfill:
            result = await run_price_backfill_once()
        else:
            result = await collect_price_history_cycle(backfill=False)

        _scheduler_status["price_collection"]["last_run"] = now.isoformat()
        _scheduler_status["price_collection"]["status"] = result.get("status", "completed")
        logger.info(
            "Price collection (%s): status=%s tickers=%s rows=%s",
            "backfill" if backfill else "incremental",
            result.get("status"),
            result.get("tickers"),
            result.get("rows_upserted"),
        )
    except Exception as e:
        _scheduler_status["price_collection"]["status"] = f"error: {e}"
        logger.error(f"Price collection error: {e}")


async def run_benchmark_tracker_job():
    """Update benchmark baselines at market close."""
    now = get_eastern_now()
    _scheduler_status["benchmark_tracker"]["status"] = "running"
    try:
        from analytics.benchmark_tracker import update_benchmarks

        result = await update_benchmarks()
        _scheduler_status["benchmark_tracker"]["last_run"] = now.isoformat()
        _scheduler_status["benchmark_tracker"]["status"] = result.get("status", "completed")
        logger.info("Benchmark tracker updated: %s", result.get("status"))
    except Exception as e:
        _scheduler_status["benchmark_tracker"]["status"] = f"error: {e}"
        logger.error(f"Benchmark tracker error: {e}")


async def run_portfolio_monitor_job():
    """Record each account's largest bet as a share of its own value (R-IV.1665(e)1). Sends nothing."""
    now = get_eastern_now()
    _scheduler_status["portfolio_monitor"]["status"] = "running"
    try:
        from analytics.portfolio_monitor import record_correlated_risk

        result = await record_correlated_risk()
        _scheduler_status["portfolio_monitor"]["last_run"] = now.isoformat()
        _scheduler_status["portfolio_monitor"]["status"] = result.get("status", "completed")
        logger.info("Portfolio monitor updated: %s", result.get("status"))
    except Exception as e:
        # Its kind only: the text of a database error can quote a row of the book.
        _scheduler_status["portfolio_monitor"]["status"] = f"error: {type(e).__name__}"
        logger.error("Portfolio monitor error: %s", type(e).__name__)


async def run_health_monitor_job():
    """Compute rolling strategy health grades and alert on degraded sources."""
    now = get_eastern_now()
    _scheduler_status["health_monitor"]["status"] = "running"
    try:
        from analytics.health_monitor import run_strategy_health_monitor

        result = await run_strategy_health_monitor(window_days=30)
        _scheduler_status["health_monitor"]["last_run"] = now.isoformat()
        _scheduler_status["health_monitor"]["status"] = result.get("status", "completed")
        logger.info(
            "Strategy health monitor updated: status=%s sources=%s alerts=%s",
            result.get("status"),
            result.get("sources"),
            result.get("alerts"),
        )
    except Exception as e:
        _scheduler_status["health_monitor"]["status"] = f"error: {e}"
        logger.error(f"Strategy health monitor error: {e}")


async def run_wrr_scan_job():
    """Run WRR Buy Model countertrend scanner after market close."""
    now = get_eastern_now()
    if not is_trading_day():
        logger.info("WRR scan skipped — not a trading day")
        return
    try:
        # R-IV.809(b): THE NAME DID NOT EXIST. This imported `run_wrr_scan`, which
        # `strategies.wrr_buy_model` has never defined -- it defines `scan_wrr()` and
        # `run_wrr_and_process()`. The ImportError was caught by the `except` below and logged
        # as an ordinary job error, while APScheduler reported the job "executed successfully".
        # Measured: 0 rows have ever been written with strategy='nemesis_wrr' or a NEMESIS%
        # signal_type, and the 2026-10-09 16:20 ET run logged
        #   WRR scan job error: cannot import name 'run_wrr_scan' from 'strategies.wrr_buy_model'
        #
        # `run_wrr_and_process` is the right target: it is the one that puts hits through
        # process_signal_unified, so they are governed, persisted and graded like every other
        # producer. `scan_wrr` alone would compute and discard.
        from strategies.wrr_buy_model import run_wrr_and_process
        logger.info("WRR Buy Model scan starting (scheduled)...")

        # R-IV.1059(b): RECORD THE RUN, and record it BEFORE `wrr_scanner` is judged on it.
        #
        # This job runs ONCE a day at 16:20 ET on weekdays and emits only when the
        # countertrend model finds hits -- one signal in its entire history. Judged against
        # signals_freshness' 4-hour default SLO it was a guaranteed false flatline for ~20 of
        # every 24 hours, and it is one of the two classes that has kept /health at `degraded`
        # while nothing was wrong.
        #
        # THE ORDER IS THE WHOLE POINT, and signals_freshness states why: "Switching the
        # source alone would have been WORSE than the bug ... with no job_runs row these
        # classes render `no_data`" -- which does not set any_flatline. Re-pointing the class
        # at job_runs without first writing job_runs would have turned the sentinel off and
        # called it a fix. So the write lands here, and the class is re-pointed only because
        # this exists.
        from jobs.stable_jobs import _record

        async def _scan():
            res = await run_wrr_and_process()
            # `rows_touched` is what the freshness surface reports as signals_emitted; a zero
            # is a quiet scan, not a fault, and must not be confused with a failed one.
            if isinstance(res, dict):
                res.setdefault("rows_touched", res.get("signals_persisted")
                               or res.get("hits") or 0)
            return res

        result = await _record("wrr_daily_scan", _scan, session_date=now.date())
        logger.info("WRR scan complete: %s", result)
    except Exception as e:
        logger.error(f"WRR scan job error: {e}")


async def run_strc_poller_job():
    """Poll STRC price and update Redis cache for circuit breaker banner."""
    try:
        from circuit_breakers.strc_monitor import check_strc_status
        result = await check_strc_status()
        logger.debug(f"STRC poller: {result.get('status')} ${result.get('price')}")
    except Exception as e:
        logger.warning(f"STRC poller error: {e}")


async def refresh_sector_sma_cache():
    """Refresh sector SMA cache from Polygon daily bars. Runs once daily after close."""
    try:
        from integrations.sector_snapshot import refresh_sma_cache
        result = await refresh_sma_cache()
        logger.info(f"Sector SMA cache refreshed: {len(result)} tickers")
    except Exception as e:
        logger.error(f"Sector SMA cache refresh failed: {e}")


async def reset_circuit_breaker_scheduled():
    """
    Reset circuit breaker at market open (9:30 AM ET)
    Clears any overnight risk events
    """
    try:
        from webhooks.circuit_breaker import self_resolve_if_due
        # R-IV.457(a): this job used to clear the breaker UNCONDITIONALLY at 09:30 -- memory
        # only at first, and durably once R-IV.455 made it persist. That made it fail OPEN: a
        # genuine crash that fired at 15:50 would have been wiped the next morning whether or
        # not the market had recovered. The ruled rule is condition-bound and time-bound: a
        # breaker clears when its condition has cleared AND a full session has passed. That is
        # what this job now applies; an armed breaker whose condition has NOT cleared stays.
        result = await self_resolve_if_due()
        logger.info(f"Circuit breaker market-open check: {result or 'nothing due'}")
    except Exception as e:
        logger.error(f"Error resetting circuit breaker: {e}")


async def run_scheduled_refreshes():
    """
    Run appropriate refreshes based on current time/day
    Called by the scheduler at 9:45 AM ET
    """
    now = get_eastern_now()
    logger.info(f"â° Running scheduled bias refresh at {now.strftime('%Y-%m-%d %H:%M:%S %Z')}")
    
    if not is_trading_day():
        logger.info("Not a trading day, skipping refresh")
        return
    
    # Always refresh daily
    await refresh_daily_bias()
    
    # Always refresh weekly (runs daily, Monday sets baseline)
    await refresh_weekly_bias()
    
    # Refresh cyclical on Mondays (long-term macro doesn't change daily)
    if now.weekday() == 0:  # Monday
        await refresh_cyclical_bias()
    
    # Sector strength scan now runs via dedicated 15-second loop
    
    # Compute sector rotation momentum
    try:
        from bias_filters.sector_momentum import refresh_sector_rotation
        await refresh_sector_rotation()
    except Exception as e:
        logger.warning(f"Sector rotation momentum refresh failed: {e}")
    
    # Update scheduler status
    _scheduler_status["bias_refresh"]["last_run"] = now.isoformat()
    _scheduler_status["bias_refresh"]["status"] = "completed"


async def refresh_composite_bias():
    """
    Refresh composite bias (15-minute safety net).
    Also refreshes sector rotation momentum during market hours.
    """
    # Refresh sector rotation momentum alongside composite
    try:
        from bias_filters.sector_momentum import refresh_sector_rotation
        await refresh_sector_rotation()
    except Exception as e:
        logger.debug(f"Sector rotation refresh during composite cycle: {e}")

    # Score all 20 factors (including FRED-sourced macro factors) and write to Redis
    # so that compute_composite() has fresh readings to aggregate.
    try:
        from bias_engine.factor_scorer import score_all_factors
        await score_all_factors()
    except Exception as e:
        logger.warning(f"Factor scoring failed during composite refresh: {e}")

    try:
        from bias_engine.composite import compute_composite
    except ImportError as e:
        logger.warning(f"Composite bias engine not available: {e}")
        return None

    now = get_eastern_now()
    try:
        result = await compute_composite()
        _scheduler_status["composite_bias"]["last_run"] = now.isoformat()
        _scheduler_status["composite_bias"]["status"] = "completed"
        logger.info(f"ðŸ§­ Composite bias refreshed: {result.bias_level} ({result.composite_score:.2f})")
        return result
    except Exception as e:
        _scheduler_status["composite_bias"]["status"] = f"error: {str(e)}"
        logger.warning(f"Error refreshing composite bias: {e}")
        return None


async def scan_sector_strength():
    """
    Scan sector ETFs to determine which sectors are leading/lagging.
    Uses Polygon.io bulk snapshot for real-time prices (1 API call).
    SMA data from Redis cache (refreshed daily via refresh_sector_sma_cache).

    Data source: Polygon.io (primary), yfinance (fallback).
    Runs every 15 seconds during market hours.
    """
    try:
        from integrations.sector_snapshot import compute_sector_strength

        sector_scores = await compute_sector_strength()

        if not sector_scores:
            logger.warning("Sector strength scan returned no data")
            return {}

        # Log top and bottom (only every 60s to avoid log spam)
        import time
        _now = time.time()
        if not hasattr(scan_sector_strength, "_last_log") or (_now - scan_sector_strength._last_log) > 60:
            scan_sector_strength._last_log = _now
            sorted_sectors = sorted(sector_scores.items(), key=lambda x: x[1]["strength"], reverse=True)
            if sorted_sectors:
                top = sorted_sectors[0]
                bottom = sorted_sectors[-1]
                logger.info(f"Sector scan: Leading={top[0]} ({top[1]['etf']}, score {top[1]['strength']}), Lagging={bottom[0]} ({bottom[1]['etf']}, score {bottom[1]['strength']})")

        # Update watchlist with sector strength
        try:
            from api.watchlist import SectorStrengthUpdate, update_sector_strength
            await update_sector_strength(SectorStrengthUpdate(sector_strength=sector_scores), _="internal")
        except Exception as e:
            logger.warning(f"Could not update watchlist with sector strength: {e}")

        return sector_scores

    except Exception as e:
        logger.error(f"Error in sector strength scan: {e}")
        return {}

async def run_correlation_scan_job():
    """Scheduled job: run correlation collapse scan and cache results."""
    _scheduler_status["correlation_scan"]["status"] = "running"
    try:
        from analysis.correlation_monitor import run_correlation_scan
        result = await run_correlation_scan()
        _scheduler_status["correlation_scan"]["last_run"] = get_eastern_now().isoformat()
        _scheduler_status["correlation_scan"]["status"] = "completed"
        collapses = result.get("collapse_count", 0)
        if collapses > 0:
            logger.warning("⚠️ Correlation collapse detected: %d pairs", collapses)
    except Exception as e:
        _scheduler_status["correlation_scan"]["status"] = f"error: {str(e)}"
        logger.error("Correlation scan job failed: %s", e)


async def run_trip_wire_job():
    """Scheduled job: check trip wire levels during market hours."""
    if not is_trading_day():
        return
    now = get_eastern_now()
    hour = now.hour + now.minute / 60.0
    if not (9.5 <= hour <= 16.25):
        return
    _scheduler_status["trip_wire_monitor"]["status"] = "running"
    try:
        from analysis.trip_wire_monitor import run_trip_wire_scan
        await run_trip_wire_scan()
        _scheduler_status["trip_wire_monitor"]["last_run"] = get_eastern_now().isoformat()
        _scheduler_status["trip_wire_monitor"]["status"] = "completed"
    except Exception as e:
        _scheduler_status["trip_wire_monitor"]["status"] = f"error: {str(e)}"
        logger.error("Trip wire scan failed: %s", e)


async def run_flow_confluence_job():
    """Scheduled job: detect flow-signal confluence during market hours."""
    if not is_trading_day():
        return
    now = get_eastern_now()
    hour = now.hour + now.minute / 60.0
    if not (9.5 <= hour <= 16.25):
        return
    _scheduler_status["flow_confluence"]["status"] = "running"
    try:
        from analysis.flow_confluence import run_flow_confluence_scan
        await run_flow_confluence_scan()
        _scheduler_status["flow_confluence"]["last_run"] = get_eastern_now().isoformat()
        _scheduler_status["flow_confluence"]["status"] = "completed"
    except Exception as e:
        _scheduler_status["flow_confluence"]["status"] = f"error: {str(e)}"
        logger.error("Flow confluence scan failed: %s", e)


async def run_iv_snapshot_job():
    """R-IV.866(b): ATM IV per expiry for the registered universe + open underlyings, after the
    close. Records itself (/health + job_runs) per session; catches up within its 250/day."""
    try:
        from jobs.iv_snapshot import run
        await run()
    except Exception as e:
        logger.error("IV snapshot job error: %s", e)


async def run_book_daily_job():
    """R-IV.1662: one Yahoo request a night for the names in the book (closes, raw betas, the
    three-month rate). Records itself per session; a run that finds the session done does nothing."""
    try:
        from jobs.book_daily_job import run
        await run()
    except Exception as e:
        logger.error("Book daily job error: %s", type(e).__name__)


async def run_b2_cut_alert_job():
    """TA-141 §3 / R-IV.888(c)1: the B2 three-day cut prompt. Runs after the close, because the
    cut is the CLOSE of the third full trading session — a pass during that session would read
    NOT_YET and do nothing. Records itself for /health via stable_jobs._record."""
    try:
        from jobs.b2_cut_alert_job import JOB_NAME, run
        from jobs.stable_jobs import _record
        await _record(JOB_NAME, run)
    except Exception as e:
        logger.error("B2 cut alert job error: %s", e)


async def run_zweig_job():
    """R-IV.877(b): Zweig indicators, display-only. First run backfills from 2006 (yfinance);
    then incremental from stable_daily_bars. Recorded for /health (stable_jobs)."""
    try:
        import asyncio as _aio
        from jobs.stable_jobs import _record
        from stable_engine.zweig import run_zweig_update

        async def _run():
            return await _aio.to_thread(run_zweig_update)

        await _record("zweig", _run)
    except Exception as e:
        logger.error("Zweig job error: %s", e)


async def run_lab_registered_shadow_job():
    """R-IV.855(d): the two registered SHADOW forward tests (NEMESIS long, PHOENIX washout).
    Runs before the open on the previous session's FINAL daily bar; records itself (/health +
    job_runs) per session and catches up on recent sessions it has not completed."""
    try:
        from strategies.registered_shadow import run
        await run()
    except Exception as e:
        logger.error("Lab registered shadow job error: %s", e)


async def run_darkpool_collector_job():
    """R-IV.823(e): the nightly Triton dark-pool collection. Recorded by the job itself (/health
    stable_jobs + job_runs); its own clock stops it before 19:50 ET and before the UW reset."""
    if not is_trading_day():
        return
    try:
        from jobs.darkpool_collector import run_nightly
        await run_nightly()
    except Exception as e:
        logger.error("Dark-pool collector job error: %s", e)


async def start_scheduler():
    """Start the background scheduler"""
    global _scheduler_started, _weekly_baseline, _scheduler_status
    
    if _scheduler_started:
        logger.info("Scheduler already running")
        return
    
    _scheduler_started = True
    _scheduler_status["scheduler_started"] = get_eastern_now().isoformat()
    logger.info("ðŸš€ Starting bias scheduler...")
    
    # Load weekly baseline from disk
    _weekly_baseline = _load_weekly_baseline()
    if _weekly_baseline.get("timestamp"):
        logger.info(f"  ðŸ“Œ Loaded weekly baseline: {_weekly_baseline.get('level')} (from {_weekly_baseline.get('timestamp')})")
    else:
        logger.info("  ðŸ“Œ No weekly baseline found - will be set on next Monday")
    
    # Run initial refresh on startup (Railway has ephemeral filesystem)
    logger.info("  ðŸ”„ Running initial bias refresh on startup...")
    try:
        await refresh_daily_bias()
        await refresh_weekly_bias()
        await refresh_cyclical_bias()
        # Seed sector SMA cache so the 15-second loop has data immediately
        try:
            from integrations.sector_snapshot import refresh_sma_cache
            await refresh_sma_cache()
            logger.info("  Sector SMA cache seeded")
        except Exception as sma_err:
            logger.warning(f"  Sector SMA seed failed: {sma_err}")
        # Score all composite factors (including FRED) so the composite engine
        # has data immediately on boot rather than waiting for the first 15-min cycle.
        try:
            from bias_engine.factor_scorer import score_all_factors
            await score_all_factors()
        except Exception as fs_err:
            logger.warning(f"  Initial factor scoring failed: {fs_err}")
        logger.info("  âœ… Initial bias refresh complete")
    except Exception as e:
        logger.error(f"  âŒ Error during initial refresh: {e}")

    # Kick off startup price-history backfill asynchronously (optional).
    if ENABLE_PRICE_HISTORY_COLLECTION and ENABLE_PRICE_HISTORY_BACKFILL:
        try:
            asyncio.create_task(run_price_collection_job(backfill=True))
            logger.info("  Price history backfill task started")
        except Exception as e:
            logger.warning(f"  Could not start price history backfill task: {e}")
    elif not ENABLE_PRICE_HISTORY_COLLECTION:
        logger.info("  Price history collection disabled via ENABLE_PRICE_HISTORY_COLLECTION=false")
    else:
        logger.info("  Price history backfill disabled via ENABLE_PRICE_HISTORY_BACKFILL=false")
    
    # Use APScheduler if available, otherwise use simple asyncio loop
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from apscheduler.triggers.cron import CronTrigger
        # R-IV.740(b): an 'interval' job with no next_run_time first fires one WHOLE INTERVAL
        # after boot, so every deploy discarded up to an hour and a sub-hourly deploy cadence
        # starved the job outright. prime() returns a primed first run (~boot+3min) unless the
        # job's last stored row is younger than 50/60 of its interval, in which case it returns
        # last row + interval so a deploy storm cannot multiply runs.
        from scheduler.job_priming import prime
        
        scheduler = AsyncIOScheduler(timezone=ET)

        # Circuit breaker reset at market open (9:30 AM ET)
        scheduler.add_job(
            reset_circuit_breaker_scheduled,
            CronTrigger(hour=9, minute=30, day_of_week='mon-fri'),
            id='circuit_breaker_reset',
            name='Circuit Breaker Daily Reset',
            replace_existing=True
        )

        # Daily refresh at multiple times throughout the day (9:45 AM, 11:00 AM, 1:00 PM, 3:00 PM ET)
        scheduler.add_job(
            run_scheduled_refreshes,
            CronTrigger(hour=9, minute=45, day_of_week='mon-fri'),
            id='bias_refresh_0945',
            name='Daily Bias Refresh (9:45 AM)',
            replace_existing=True
        )

        scheduler.add_job(
            run_scheduled_refreshes,
            CronTrigger(hour=11, minute=0, day_of_week='mon-fri'),
            id='bias_refresh_1100',
            name='Daily Bias Refresh (11:00 AM)',
            replace_existing=True
        )

        scheduler.add_job(
            run_scheduled_refreshes,
            CronTrigger(hour=13, minute=0, day_of_week='mon-fri'),
            id='bias_refresh_1300',
            name='Daily Bias Refresh (1:00 PM)',
            replace_existing=True
        )

        scheduler.add_job(
            run_scheduled_refreshes,
            CronTrigger(hour=15, minute=0, day_of_week='mon-fri'),
            id='bias_refresh_1500',
            name='Daily Bias Refresh (3:00 PM)',
            replace_existing=True
        )

        # Savita auto-search at 8:00 AM ET, days 12-23 of each month
        scheduler.add_job(
            run_savita_auto_search,
            CronTrigger(hour=8, minute=0, day='12-23'),
            id='savita_search',
            name='Savita Auto-Search (BofA Indicator)',
            replace_existing=True
        )
        
        # BTC Bottom Signals refresh every 5 minutes (24/7)
        scheduler.add_job(
            refresh_btc_bottom_signals,
            'interval',
            minutes=5,
            id='btc_signals_refresh',
            name='BTC Bottom Signals Auto-Refresh',
            replace_existing=True
        )
        
        # Auto-dismiss old signals every hour
        scheduler.add_job(
            auto_dismiss_old_signals,
            'interval',
            hours=1,
            next_run_time=await prime('auto_dismiss_signals', 3600),
            id='auto_dismiss_signals',
            name='Auto-Dismiss Old Signals',
            replace_existing=True
        )

        # S-2 (R-1): crypto regime classifier, hourly, all six symbols.
        # Shadow-only -- writes to crypto_regime_log only, never gates.
        if ENABLE_CRYPTO_REGIME_JOB:
            scheduler.add_job(
                run_crypto_regime_job_scheduled,
                'interval',
                hours=1,
                next_run_time=await prime('crypto_regime', 3600),
                id='crypto_regime',
                name='Crypto Regime Classifier',
                replace_existing=True
            )
        else:
            logger.info("Crypto regime classifier disabled via ENABLE_CRYPTO_REGIME_JOB=false")

        # S-3 (R-2): Cycle Extremes dial, hourly, all six symbols.
        # Shadow-only -- writes to crypto_cycle_log only, NEVER to signals table (D3).
        if ENABLE_CRYPTO_CYCLE_JOB:
            scheduler.add_job(
                run_crypto_cycle_job_scheduled,
                'interval',
                hours=1,
                next_run_time=await prime('crypto_cycle', 3600),
                id='crypto_cycle',
                name='Crypto Cycle Extremes Dial',
                replace_existing=True
            )
        else:
            logger.info("Crypto cycle extremes job disabled via ENABLE_CRYPTO_CYCLE_JOB=false")

        # DEF-FEED-TRIAGE D3 (2026-07-20): tape-health, every 15 min, all six
        # symbols. Was never scheduled at all (S-3b shipped the engine +
        # endpoint but not a caller) -- compute_all_tape_health() had only
        # ever been exercised by manual/deploy-verification curls, which is
        # why the log froze the moment that dev workstream closed. Shadow-
        # only -- CVD event detection inside compute_tape_health() has its
        # own cooldown/dedup and process_signal_unified() gating, unaffected
        # by this job's own cadence.
        if ENABLE_CRYPTO_TAPE_HEALTH_JOB:
            scheduler.add_job(
                run_crypto_tape_health_job_scheduled,
                'interval',
                minutes=15,
                next_run_time=await prime('crypto_tape_health', 900),
                id='crypto_tape_health',
                name='Crypto Tape Health (spot-vs-perp CVD)',
                replace_existing=True
            )
        else:
            logger.info("Crypto tape-health job disabled via ENABLE_CRYPTO_TAPE_HEALTH_JOB=false")

        # Composite bias refresh every 15 minutes
        scheduler.add_job(
            refresh_composite_bias,
            'interval',
            minutes=15,
            next_run_time=await prime('composite_bias_refresh', 900),
            id='composite_bias_refresh',
            name='Composite Bias Refresh',
            replace_existing=True
        )

        # STRC circuit breaker price poller (every 5 minutes)
        scheduler.add_job(
            run_strc_poller_job,
            'interval',
            minutes=5,
            id='strc_circuit_breaker_poller',
            name='STRC Circuit Breaker Poller',
            replace_existing=True
        )

        # Price history collection every 5 minutes (optional).
        if ENABLE_PRICE_HISTORY_COLLECTION:
            scheduler.add_job(
                run_price_collection_job,
                'interval',
                minutes=5,
                kwargs={"backfill": False},
                id='price_history_collection',
                name='Price History Collection',
                replace_existing=True,
                coalesce=True,
                max_instances=1
            )
        else:
            logger.info("Price history scheduler disabled via ENABLE_PRICE_HISTORY_COLLECTION=false")

        # Daily analytics updates at/after market close.
        scheduler.add_job(
            run_benchmark_tracker_job,
            CronTrigger(day_of_week='mon-fri', hour=16, minute=10, timezone=ET),
            id='benchmark_tracker',
            name='Benchmark Tracker',
            replace_existing=True
        )

        scheduler.add_job(
            run_portfolio_monitor_job,
            CronTrigger(day_of_week='mon-fri', hour=16, minute=15, timezone=ET),
            id='portfolio_monitor',
            name='Portfolio Risk Snapshot',
            replace_existing=True
        )

        scheduler.add_job(
            run_health_monitor_job,
            CronTrigger(day_of_week='mon-fri', hour=16, minute=30, timezone=ET),
            id='health_monitor',
            name='Strategy Health Monitor',
            replace_existing=True
        )

        # Sector SMA cache refresh (daily after close)
        scheduler.add_job(
            refresh_sector_sma_cache,
            CronTrigger(day_of_week='mon-fri', hour=16, minute=5, timezone=ET),
            id='sector_sma_refresh',
            name='Sector SMA Cache Refresh',
            replace_existing=True
        )

        # WRR Buy Model countertrend scanner (4:20 PM ET, after market close)
        scheduler.add_job(
            run_wrr_scan_job,
            CronTrigger(day_of_week='mon-fri', hour=16, minute=20, timezone=ET),
            id='wrr_daily_scan',
            name='WRR Buy Model Scanner',
            replace_existing=True
        )

        # Nightly signal outcome scoring + discovery cleanup (9:00 PM ET)
        scheduler.add_job(
            run_signal_scoring_job,
            CronTrigger(day_of_week='mon-fri', hour=21, minute=0, timezone=ET),
            id='signal_scoring',
            name='Signal Outcome Scoring',
            replace_existing=True
        )

        # Correlation collapse scan (daily after close, 4:35 PM ET)
        scheduler.add_job(
            run_correlation_scan_job,
            CronTrigger(day_of_week='mon-fri', hour=16, minute=35, timezone=ET),
            id='correlation_scan',
            name='Correlation Collapse Scan',
            replace_existing=True
        )

        # Trip wire monitor (every 15 min during market hours)
        scheduler.add_job(
            run_trip_wire_job,
            CronTrigger(day_of_week='mon-fri', minute='*/15', timezone=ET),
            id='trip_wire_monitor',
            name='Trip Wire Monitor',
            replace_existing=True
        )

        # Flow-signal confluence (every 15 min during market hours)
        scheduler.add_job(
            run_flow_confluence_job,
            CronTrigger(day_of_week='mon-fri', minute='5,20,35,50', timezone=ET),
            id='flow_confluence',
            name='Flow-Signal Confluence',
            replace_existing=True
        )

        # IV snapshot (R-IV.866(b)) -- after the close; feeds stage 2 joins and X4
        scheduler.add_job(
            run_iv_snapshot_job,
            CronTrigger(day_of_week='mon-fri', hour=16, minute=45, timezone=ET),
            id='iv_snapshot',
            name='IV Snapshot (ATM term structure)',
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )

        # BOOK's nightly closes and betas (R-IV.1662) -- 16:50 ET, then again each hour until one
        # run has the session. By day the same run asks once for a name bought since; with nothing new
        # it costs two indexed reads. It also looks 90 seconds after every start, so the first start
        # with this table does not leave BOOK without prices and betas until the next ten-to.
        scheduler.add_job(
            run_book_daily_job,
            CronTrigger(day_of_week='mon-fri', hour='8-21', minute=50, timezone=ET),
            next_run_time=datetime.now(ET) + timedelta(seconds=90),
            id='book_daily',
            name='BOOK nightly closes and betas',
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=1800,
        )

        # B2 three-day cut prompt (TA-141 §3) -- 16:15 ET, just after the close the cut is
        # measured at. The flag B2_CUT_ALERT_ENABLED gates the PUSH, not the evaluation.
        scheduler.add_job(
            run_b2_cut_alert_job,
            CronTrigger(day_of_week='mon-fri', hour=16, minute=15, timezone=ET),
            id='b2_cut_alert',
            name='B2 three-day cut alert',
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )

        # Zweig indicators (R-IV.877(b)) -- display only; after the Stable Engine's daily bars
        scheduler.add_job(
            run_zweig_job,
            CronTrigger(day_of_week='mon-fri', hour=22, minute=30, timezone=ET),
            id='zweig',
            name='Zweig Breadth Thrust + Four Percent (display only)',
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )

        # Registered SHADOW forward tests (R-IV.855(d)) -- 07:00 ET, previous session's final bar
        scheduler.add_job(
            run_lab_registered_shadow_job,
            CronTrigger(day_of_week='tue-sat', hour=7, minute=0, timezone=ET),
            id='lab_registered_shadow',
            name='LAB Registered Shadow (NEMESIS long, PHOENIX washout)',
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )

        # Triton dark-pool collection (R-IV.823(e)) -- after the close; stops itself by 19:50 ET
        scheduler.add_job(
            run_darkpool_collector_job,
            CronTrigger(day_of_week='mon-fri', hour=16, minute=30, timezone=ET),
            id='darkpool_collector',
            name='Triton Dark-Pool Collector',
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=1800,
        )

        scheduler.start()
        logger.info("âœ… APScheduler started - bias refresh scheduled for 9:45 AM ET")
        logger.info("âœ… Savita auto-search scheduled for 8:00 AM ET (days 12-23)")
        logger.info("âœ… BTC Bottom Signals refresh scheduled every 5 minutes")
        logger.info("âœ… Auto-dismiss old signals scheduled every hour")
        logger.info("âœ… Composite bias refresh scheduled every 15 minutes")
        logger.info("âœ… STRC circuit breaker poller scheduled every 5 minutes")
        logger.info("âœ… Price history collection scheduled every 5 minutes")
        logger.info("âœ… Benchmark tracker scheduled daily at 4:10 PM ET")
        logger.info("âœ… Portfolio monitor scheduled daily at 4:15 PM ET")
        logger.info("âœ… WRR Buy Model scanner scheduled daily at 4:20 PM ET")
        logger.info("âœ… Strategy health monitor scheduled daily at 4:30 PM ET")
        logger.info("âœ… Signal outcome scoring scheduled for 9:00 PM ET")
        logger.info("âœ… Correlation collapse scan scheduled daily at 4:35 PM ET")

        # Run initial correlation scan on startup
        asyncio.create_task(run_correlation_scan_job())

        # ALSO start the scanner loop (APScheduler doesn't handle the variable-interval scanners)
        asyncio.create_task(_scanner_loop())
        logger.info("âœ… Scanner loop started (CTA + Crypto)")

        asyncio.create_task(_sector_refresh_loop())
        logger.info("âœ… Sector refresh loop started (15s interval, market hours)")

        # DISABLED L1.0 Path A: get_flow_recent yields no usable writes, and leaving this
        # racing the Chunk-4 poller on uw:flow:* risks shape drift. The poller is now the
        # SINGLE uw:flow:* writer (canonical summary). Reclaims ~800 UW calls/session.
        # asyncio.create_task(_uw_flow_polling_loop())
        # logger.info("UW flow polling loop DISABLED (L1.0 Path A — poller is sole writer)")

        asyncio.create_task(_sector_3_10_refresh_loop())
        logger.info("âœ… Sector 3-10 cache loop started (15 min interval, market hours)")

    except ImportError:
        logger.warning("APScheduler not installed, using fallback scheduler")
        # Fallback: Simple asyncio-based scheduler (handles both bias refresh AND scanners)
        asyncio.create_task(_fallback_scheduler())


async def _uw_flow_polling_loop():
    """
    Poll UW API for flow data every 5 minutes during market hours.
    Writes to the SAME Redis keys (uw:flow:{SYM}) that downstream consumers
    (cta_scanner, hydra_squeeze, contrarian_qualifier) already read from.
    API data overwrites Discord scraper data (fresher).

    Cadence: 300s (was 30s). The 15-ticker poll at 30s consumed ~40-47% of the
    20k/day UW budget for data the scanners don't need that fresh — no consumer
    checks flow age, freshness is bounded only by the 30-min Redis TTL (ex=1800
    >> 300). Triton fetches flow on-demand (decoupled from this poll), so the
    cut does not starve it. See 2026-06-16-flow-radar-cleanup brief.
    """
    import pytz
    et = pytz.timezone('America/New_York')
    # Top tickers to poll flow for
    FLOW_TICKERS = ["SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA", "TSLA", "META",
                    "AMZN", "GOOGL", "AMD", "XLF", "SMH", "HYG", "TLT"]
    logger.info("Starting UW flow polling loop (300s interval, market hours, %d tickers)", len(FLOW_TICKERS))

    while True:
        try:
            now = datetime.now(et)
            hour = now.hour
            minute = now.minute
            time_decimal = hour + minute / 60.0
            is_market = is_trading_day() and 9.5 <= time_decimal <= 16.0

            if is_market:
                try:
                    from integrations.uw_api import get_flow_recent
                    from database.redis_client import get_redis_client
                    import json as _fj

                    redis = await get_redis_client()
                    if redis:
                        for ticker in FLOW_TICKERS:
                            try:
                                flow = await get_flow_recent(ticker)
                                if flow and isinstance(flow, list) and len(flow) > 0:
                                    # Compute summary matching uw:flow:{ticker} schema
                                    call_prem = sum(float(f.get("premium", 0)) for f in flow if f.get("option_type") == "call")
                                    put_prem = sum(float(f.get("premium", 0)) for f in flow if f.get("option_type") == "put")
                                    call_vol = sum(int(f.get("volume", 0) or 0) for f in flow if f.get("option_type") == "call")
                                    put_vol = sum(int(f.get("volume", 0) or 0) for f in flow if f.get("option_type") == "put")
                                    total_prem = call_prem + put_prem
                                    pc_ratio = put_vol / call_vol if call_vol > 0 else 0

                                    summary = {
                                        "ticker": ticker,
                                        "call_premium": round(call_prem, 2),
                                        "put_premium": round(put_prem, 2),
                                        "total_premium": round(total_prem, 2),
                                        "net_premium": round(call_prem - put_prem, 2),
                                        "call_volume": call_vol,
                                        "put_volume": put_vol,
                                        "pc_ratio": round(pc_ratio, 3),
                                        "sentiment": "BULLISH" if call_prem > put_prem * 1.3 else "BEARISH" if put_prem > call_prem * 1.3 else "NEUTRAL",
                                        "flow_count": len(flow),
                                        "source": "uw_api",
                                        "updated_at": datetime.now(timezone.utc).isoformat(),
                                    }
                                    await redis.set(f"uw:flow:{ticker}", _fj.dumps(summary), ex=1800)
                            except Exception as ft_err:
                                logger.debug("UW flow poll failed for %s: %s", ticker, ft_err)
                            await asyncio.sleep(0.5)  # Spread requests

                except Exception as loop_err:
                    logger.warning("UW flow polling cycle error: %s", loop_err)

            await asyncio.sleep(300)  # 5-min cadence (was 30s) — UW budget cut, see brief 2026-06-16-flow-radar-cleanup

        except Exception as e:
            logger.error("Error in UW flow polling loop: %s", e)
            await asyncio.sleep(30)


async def _sector_3_10_refresh_loop():
    """
    Refresh the sector-ETF 3-10 Oscillator cache every 15 minutes during
    market hours. Lazy first-run: enrichment pipeline triggers on-demand if
    this loop hasn't fired yet. Raschke Phase 3.
    """
    import pytz
    et = pytz.timezone('America/New_York')
    logger.info("Starting sector 3-10 refresh loop (15 min interval, market hours)")

    while True:
        try:
            now = datetime.now(et)
            time_decimal = now.hour + now.minute / 60.0
            is_market = is_trading_day() and 9.5 <= time_decimal <= 16.0
            if is_market:
                from indicators.sector_rotation_3_10 import refresh_sector_cache
                await refresh_sector_cache()
            await asyncio.sleep(900)  # 15 minutes
        except Exception as e:
            logger.error("Error in sector 3-10 refresh loop: %s", e)
            await asyncio.sleep(900)


async def _sector_refresh_loop():
    """
    Dedicated loop for real-time sector strength refresh.
    Runs every 15 seconds during market hours using Polygon bulk snapshot.
    Uses ONE Polygon API call per cycle (all 12 sector ETFs + SPY).
    """
    import pytz
    et = pytz.timezone('America/New_York')
    logger.info("Starting sector refresh loop (15s interval, market hours)")

    while True:
        try:
            now = datetime.now(et)
            hour = now.hour
            minute = now.minute
            time_decimal = hour + minute / 60.0

            # Only run during market hours (9:30 AM - 4:00 PM ET, weekdays)
            is_market = (
                is_trading_day()
                and 9.5 <= time_decimal <= 16.0
            )

            if is_market:
                await scan_sector_strength()

            await asyncio.sleep(15)

        except Exception as e:
            logger.error(f"Error in sector refresh loop: {e}")
            await asyncio.sleep(15)


async def _scanner_loop():
    """
    Dedicated scanner loop for CTA and Crypto scanners.
    Runs alongside APScheduler (which handles bias refresh).
    
    Schedule:
    - CTA Scanner (Equities): 
        - First hour (9:30-10:30): Every 15 min
        - Mid-day (10:30-15:00): Every 30 min  
        - Last hour (15:00-16:00): Every 15 min
    - Crypto Scanner: Every 30 min, 24/7
    """
    logger.info("Starting scanner loop (CTA + Crypto)")
    
    last_cta_scan_time = None
    last_crypto_scan_time = None
    
    while True:
        try:
            now = get_eastern_now()
            current_hour = now.hour
            current_minute = now.minute
            
            # =========================================
            # CTA SCANNER (EQUITIES): Smart frequency during market hours
            # =========================================
            if is_trading_day() and 9 <= current_hour <= 16:
                # Determine scan interval based on time of day
                if current_hour == 9 or (current_hour == 10 and current_minute < 30):
                    cta_interval_minutes = 15
                elif current_hour >= 15:
                    cta_interval_minutes = 15
                else:
                    cta_interval_minutes = 30
                
                should_scan_cta = False
                if last_cta_scan_time is None:
                    should_scan_cta = True
                else:
                    minutes_since_last = (now - last_cta_scan_time).total_seconds() / 60
                    should_scan_cta = minutes_since_last >= cta_interval_minutes
                
                if should_scan_cta:
                    last_cta_scan_time = now
                    _scheduler_status["cta_scanner"]["status"] = "running"
                    logger.info(f"â° CTA scan (interval: {cta_interval_minutes}min) - ET: {now.strftime('%H:%M')}")
                    await run_cta_scan_scheduled()
                    await asyncio.sleep(30)
                    continue
            
            # =========================================
            # CRYPTO SCANNER: 24/7, every 30 minutes
            # =========================================
            should_scan_crypto = False
            if last_crypto_scan_time is None:
                should_scan_crypto = True
            else:
                minutes_since_crypto = (now - last_crypto_scan_time).total_seconds() / 60
                should_scan_crypto = minutes_since_crypto >= 30
            
            if should_scan_crypto:
                last_crypto_scan_time = now
                _scheduler_status["crypto_scanner"]["status"] = "running"
                logger.info(f"â° Crypto scan (24/7) - ET: {now.strftime('%H:%M')}")
                await run_crypto_scan_scheduled()
                await asyncio.sleep(30)
                continue
            
            # Check every minute
            await asyncio.sleep(60)
            
        except Exception as e:
            logger.error(f"Error in scanner loop: {e}")
            await asyncio.sleep(60)


async def _fallback_scheduler():
    """
    Fallback scheduler using asyncio (runs in background)
    Used when APScheduler is not installed.
    
    Schedule:
    - Bias Refresh: 9:45 AM ET on trading days
    - CTA Scanner (Equities): 
        - First hour (9:30-10:30): Every 15 min
        - Mid-day (10:30-15:00): Every 30 min  
        - Last hour (15:00-16:00): Every 15 min
    - Crypto Scanner: Every 30 min, 24/7
    """
    logger.info("Starting fallback scheduler loop (using Eastern Time)")
    
    last_cta_scan_time = None
    last_crypto_scan_time = None
    last_bias_refresh_date = None
    last_composite_refresh_time = None
    last_price_collection_time = None
    last_benchmark_date = None
    last_portfolio_date = None
    last_health_monitor_date = None
    
    while True:
        now = get_eastern_now()
        current_hour = now.hour
        current_minute = now.minute
        
        # =========================================
        # BIAS REFRESH: 9:45 AM ET on trading days
        # =========================================
        if is_trading_day() and current_hour == 9 and 45 <= current_minute < 46:
            today_str = now.strftime("%Y-%m-%d")
            if last_bias_refresh_date != today_str:
                last_bias_refresh_date = today_str
                logger.info(f"â° 9:45 AM ET trigger - running bias refresh")
                await run_scheduled_refreshes()
                await asyncio.sleep(120)
                continue

        # =========================================
        # COMPOSITE BIAS: Every 15 minutes
        # =========================================
        should_refresh_composite = False
        if last_composite_refresh_time is None:
            should_refresh_composite = True
        else:
            minutes_since_composite = (now - last_composite_refresh_time).total_seconds() / 60
            should_refresh_composite = minutes_since_composite >= 15

        if should_refresh_composite:
            last_composite_refresh_time = now
            await refresh_composite_bias()
            await asyncio.sleep(10)
            continue

        # =========================================
        # PRICE COLLECTION: Every 5 minutes
        # =========================================
        should_collect_prices = False
        if last_price_collection_time is None:
            should_collect_prices = True
        else:
            minutes_since_prices = (now - last_price_collection_time).total_seconds() / 60
            should_collect_prices = minutes_since_prices >= 5

        if should_collect_prices:
            last_price_collection_time = now
            await run_price_collection_job(backfill=False)
            await asyncio.sleep(10)
            continue

        # =========================================
        # BENCHMARK TRACKER: Daily at 4:10 PM ET
        # =========================================
        if is_trading_day() and current_hour == 16 and 10 <= current_minute < 11:
            today_str = now.strftime("%Y-%m-%d")
            if last_benchmark_date != today_str:
                last_benchmark_date = today_str
                await run_benchmark_tracker_job()
                await asyncio.sleep(10)
                continue

        # =========================================
        # PORTFOLIO MONITOR: Daily at 4:15 PM ET
        # =========================================
        if is_trading_day() and current_hour == 16 and 15 <= current_minute < 16:
            today_str = now.strftime("%Y-%m-%d")
            if last_portfolio_date != today_str:
                last_portfolio_date = today_str
                await run_portfolio_monitor_job()
                await asyncio.sleep(10)
                continue

        # =========================================
        # HEALTH MONITOR: Daily at 4:30 PM ET
        # =========================================
        if is_trading_day() and current_hour == 16 and 30 <= current_minute < 31:
            today_str = now.strftime("%Y-%m-%d")
            if last_health_monitor_date != today_str:
                last_health_monitor_date = today_str
                await run_health_monitor_job()
                await asyncio.sleep(10)
                continue
        
        # =========================================
        # CTA SCANNER (EQUITIES): Smart frequency during market hours
        # =========================================
        if is_trading_day() and 9 <= current_hour <= 16:
            # Determine scan interval based on time of day
            if current_hour == 9 or (current_hour == 10 and current_minute < 30):
                # First hour: Every 15 minutes (high volatility at open)
                cta_interval_minutes = 15
            elif current_hour >= 15:
                # Last hour: Every 15 minutes (high volatility at close)
                cta_interval_minutes = 15
            else:
                # Mid-day: Every 30 minutes
                cta_interval_minutes = 30
            
            # Check if enough time has passed since last scan
            should_scan_cta = False
            if last_cta_scan_time is None:
                should_scan_cta = True
            else:
                minutes_since_last = (now - last_cta_scan_time).total_seconds() / 60
                should_scan_cta = minutes_since_last >= cta_interval_minutes
            
            if should_scan_cta:
                last_cta_scan_time = now
                _scheduler_status["cta_scanner"]["status"] = "running"
                logger.info(f"â° CTA scan (interval: {cta_interval_minutes}min) - ET: {now.strftime('%H:%M')}")
                await run_cta_scan_scheduled()
                await asyncio.sleep(30)
                continue
        
        # =========================================
        # CRYPTO SCANNER: 24/7, every 30 minutes
        # =========================================
        should_scan_crypto = False
        if last_crypto_scan_time is None:
            should_scan_crypto = True
        else:
            minutes_since_crypto = (now - last_crypto_scan_time).total_seconds() / 60
            should_scan_crypto = minutes_since_crypto >= 30
        
        if should_scan_crypto:
            last_crypto_scan_time = now
            _scheduler_status["crypto_scanner"]["status"] = "running"
            logger.info(f"â° Crypto scan (24/7) - ET: {now.strftime('%H:%M')}")
            await run_crypto_scan_scheduled()
            await asyncio.sleep(30)
            continue
        
        # Check every minute
        await asyncio.sleep(60)


# =========================================================================
# CTA SCANNER SCHEDULED TASK
# =========================================================================

async def _finish_cta_run(run_id, status: str, rows: int,
                          skip_reason=None, error=None) -> None:
    """Close the CTA scan's job_runs record. Never raises into the scan.

    Written beside `_finish_crypto_run` and deliberately not shared with it: the two differ in
    nothing today, and a single helper taking a job name would be the right move LATER, once a
    third caller exists. Two four-line functions that cannot affect each other are safer than
    one that both scans depend on while one of them is being changed.

    A failure to RECORD the run must not fail the run, but it must not look like success
    either -- the freshness check will read this row, so a silent write failure would leave the
    job looking dead. Logged at ERROR instead.
    """
    if run_id is None:
        return
    try:
        from jobs.job_runs import finish_run
        await finish_run(run_id, status, rows_touched=rows,
                         skip_reason=skip_reason, error=error)
    except Exception as exc:  # noqa: BLE001
        logger.error("CTA scan: could not close its job_runs record (%s): %s", status, exc)

async def run_cta_scan_scheduled():
    """
    Run CTA scanner automatically and push signals to Trade Ideas
    Scheduled: Every hour during market hours (9:30 AM - 4:00 PM ET)
    """
    logger.info("ðŸŽ¯ Running scheduled CTA scan...")
    
    # R-IV.1297(f)1: THE SCAN RECORDS THAT IT RAN, one row per scan.
    #
    # Until now it kept its state only in `_scheduler_status`, an in-memory dict lost on every
    # restart and served by NO route -- so the only thing /health could measure was the age of
    # the newest cta_scanner SIGNAL. That made a quiet tape indistinguishable from a dead job,
    # and on 2026-10-21 it raised a flatline while the scanner was running on cadence: 19 scans,
    # 43 setups found, 36 of them suppressed by the 24h per-ticker cooldown.
    #
    # THIS WRITE IS THE SENTINEL'S ONLY INPUT, and it must keep coming FIRST (R-IV.617(b),
    # R-IV.800(b), R-IV.1059(b) all insist on the order). `signals_freshness` judges
    # `cta_scanner` on job_runs since R-IV.1297(f)2, so if this write is ever removed while
    # that mapping stays, the class renders `no_data` -- which does NOT degrade -- and /health
    # goes green while the sentinel becomes incapable of ever firing.
    #
    # Step 2 was blocked on live evidence that the row actually appears, and R-IV.1398(a)
    # cleared it: 2026-10-23 carried 26 rows, all `ok`, the first in-RTH row 1.2 minutes after
    # the open. (2026-10-22's four-hour gap was this instrument shipping mid-session --
    # c7261e90 deployed 17:27:14Z against a 13:30Z open -- not a late scan.)
    _run_id = None
    try:
        from datetime import date as _date
        from jobs.job_runs import start_run as _start_run
        _run_id = await _start_run("cta_scanner", _date.today())
    except Exception as _jr:  # noqa: BLE001
        logger.warning("CTA scan: could not open a job_runs record: %s", _jr)

    try:
        from scanners.cta_scanner import run_cta_scan, CTA_SCANNER_AVAILABLE
        from websocket.broadcaster import manager
        from database.redis_client import cache_signal
        from database.postgres_client import log_signal, update_signal_with_score, has_recent_active_signal
        from scoring.trade_ideas_scorer import calculate_signal_score
        
        if not CTA_SCANNER_AVAILABLE:
            logger.warning("CTA Scanner not available - skipping scheduled scan")
            await _finish_cta_run(_run_id, "skipped", 0,
                                  skip_reason="CTA_SCANNER_AVAILABLE is False")
            return
        
        # Run the scan
        result = await run_cta_scan(include_watchlist=True)
        
        if result.get("error"):
            logger.error(f"CTA scan error: {result['error']}")
            await _finish_cta_run(_run_id, "error", 0, error=str(result["error"])[:300])
            return
        
        # Get all signals
        all_signals = result.get("top_signals", [])
        
        if not all_signals:
            logger.info("CTA scan complete - no new signals found")
            # A SCAN THAT FOUND NOTHING IS A SUCCESSFUL SCAN. This is the whole point of
            # judging the job rather than its output: `ok` with rows_touched 0.
            await _finish_cta_run(_run_id, "ok", 0)
            return
        
        logger.info(f"CTA scan found {len(all_signals)} signals")
        
        # Get current bias status for scoring
        current_bias = {
            "daily": get_bias_status().get("daily", {}),
            "weekly": get_bias_status().get("weekly", {}),
            "cyclical": get_bias_status().get("cyclical", {})
        }
        
        # Load watchlist for bonus scoring
        watchlist = []
        try:
            from database.postgres_client import get_postgres_client
            pool = await get_postgres_client()
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT symbol FROM watchlist_tickers "
                    "WHERE source IN ('manual', 'position') AND muted = false"
                )
            watchlist = [row["symbol"] for row in rows]
        except Exception as e:
            logger.warning(f"Failed to load watchlist symbols: {e}")
        
        # Get current bias status for alignment check
        bias_status = get_bias_status()
        
        # Score all signals first, then select top 10 by score for push/persistence
        scored_signals = []
        cooldown_hours = int(os.getenv("CTA_SIGNAL_COOLDOWN_HOURS", "24"))
        for signal in all_signals:
            ticker = signal.get("symbol")
            if not ticker:
                continue

            try:
                if await has_recent_active_signal(
                    ticker,
                    cooldown_hours,
                    strategy="CTA Scanner",
                    signal_type=signal.get("signal_type"),
                ):
                    logger.info(
                        f"â³ Skipping CTA signal for {ticker}/{signal.get('signal_type')} "
                        f"(cooldown {cooldown_hours}h)"
                    )

                    # R-IV.1297(f)3: A SUPPRESSION IS AN ATTEMPT THAT DID NOT PERSIST.
                    #
                    # This `continue` sits BEFORE `process_signal_unified`, which is where
                    # `record_attempt` is called -- so a cooldown skip reached no counter at
                    # all. /health read `deduped: 5` on 2026-10-21 while 36 suppressions had
                    # happened that session, and `deduped` is the ONE field that could have
                    # shown "the producer is working and its output is being held back". The
                    # field that would have answered the question was blind to it.
                    #
                    # TELEMETRY ONLY. `continue` still runs; no signal's fate changes. A
                    # cooldown skip is a DEDUPE in that counter's own vocabulary -- "ON
                    # CONFLICT DO NOTHING, a correct no-op" -- which is exactly what this is,
                    # one layer up.
                    try:
                        from stable_engine.signals_freshness import record_attempt
                        record_attempt("cta_scanner", persisted=False)
                    except Exception:  # noqa: BLE001
                        pass    # metrics must never break the pipeline

                    continue

            except Exception as dedupe_err:
                logger.warning(f"CTA cooldown check failed for {ticker}: {dedupe_err}")

            # NOTE: Legacy bonus block removed 2026-02. It computed watchlist/bias/flow
            # bonuses that were overwritten by calculate_signal_score(). The scorer is the
            # single source of truth for all score components.
            notes = signal.get("description", "")
            
            # Convert CTA signal format to standard signal format
            setup = signal.get("setup", {}) or {}
            trade_signal = {
                "signal_id": signal.get("signal_id"),
                "timestamp": signal.get("timestamp"),
                "ticker": ticker,
                "strategy": "CTA Scanner",
                "direction": signal.get("direction", "LONG"),
                "signal_type": signal.get("signal_type"),
                "entry_price": setup.get("entry"),
                "stop_loss": setup.get("stop"),
                "target_1": setup.get("t1") or setup.get("target"),
                "target_2": setup.get("t2") or setup.get("target"),
                "risk_reward": setup.get("rr_ratio"),
                "timeframe": "DAILY",
                "asset_class": "EQUITY",
                "status": "ACTIVE",
                "cta_zone": signal.get("cta_zone"),
                "notes": notes,
                "zone_upgrade_context": signal.get("zone_upgrade_context"),
                "zone_downgrade_context": signal.get("zone_downgrade_context"),
                "confluence": signal.get("confluence"),
            }
            
            # Fetch sector strength from Redis for scoring
            sector_strength_data = None
            try:
                from database.redis_client import get_redis_client
                import json as _json
                redis = await get_redis_client()
                if redis:
                    raw = await redis.get("sector:strength")
                    if raw:
                        sector_strength_data = _json.loads(raw)
            except Exception:
                pass

            # Calculate score using the new scoring algorithm (with sector strength)
            score, bias_alignment, triggering_factors = calculate_signal_score(
                trade_signal, current_bias, sector_strength=sector_strength_data
            )
            
            # Legacy bonuses removed - scorer handles all scoring
            
            trade_signal["score"] = score
            trade_signal["bias_alignment"] = bias_alignment
            trade_signal["triggering_factors"] = triggering_factors
            
            # Determine confidence based on score
            if score >= 75:
                trade_signal["confidence"] = "HIGH"
            elif score >= 55:
                trade_signal["confidence"] = "MEDIUM"
            else:
                trade_signal["confidence"] = "LOW"

            scored_signals.append({
                "trade_signal": trade_signal,
                "signal": signal,
                "setup": setup,
                "score": score,
                "bias_alignment": bias_alignment,
                "triggering_factors": triggering_factors,
            })

        # Sort by score (highest first) and push top 10
        scored_signals.sort(key=lambda x: x.get("score", 0), reverse=True)

        # Push each signal to Trade Ideas via unified pipeline
        pushed_count = 0
        for scored in scored_signals[:10]:
            trade_signal = scored["trade_signal"]
            signal = scored["signal"]
            setup = scored["setup"]

            # Populate pipeline-expected fields from the CTA setup dict
            trade_signal.setdefault("entry_price", setup.get("entry"))
            trade_signal.setdefault("stop_loss", setup.get("stop"))
            trade_signal.setdefault("target_1", setup.get("t1"))
            trade_signal.setdefault("target_2", setup.get("t2"))
            trade_signal.setdefault("invalidation_level", setup.get("invalidation_level"))

            try:
                await process_signal_unified(trade_signal, source="cta_scanner")
                pushed_count += 1
                logger.info(
                    "📡 CTA signal pushed via unified pipeline: %s %s "
                    "(score: %s, tier: %s)",
                    trade_signal.get("ticker"),
                    trade_signal.get("signal_type"),
                    trade_signal.get("score"),
                    trade_signal.get("feed_tier"),
                )
            except Exception as e:
                logger.error(
                    "CTA pipeline error for %s: %s",
                    trade_signal.get("signal_id"), e,
                )
        
        # Update scheduler status
        _scheduler_status["cta_scanner"]["last_run"] = get_eastern_now().isoformat()
        _scheduler_status["cta_scanner"]["signals_found"] = len(all_signals)
        _scheduler_status["cta_scanner"]["status"] = "completed"
        
        logger.info(
            f"âœ… CTA scheduled scan complete - {pushed_count}/"
            f"{min(10, len(scored_signals))} top-scored signals pushed "
            f"({len(scored_signals)} eligible after cooldown)"
        )

        await _finish_cta_run(_run_id, "ok", pushed_count)

    except Exception as e:
        _scheduler_status["cta_scanner"]["status"] = f"error: {str(e)}"
        logger.error(f"Error in scheduled CTA scan: {e}")
        await _finish_cta_run(_run_id, "error", 0, error=str(e)[:300])


async def trigger_cta_scan_now():
    """
    Manually trigger a CTA scan (called from API)
    """
    await run_cta_scan_scheduled()


async def check_bias_alignment_for_cta(direction: str) -> bool:
    """
    Check if current bias indicators align with signal direction
    Returns True if daily/weekly biases support the trade direction
    """
    try:
        bias_status = get_bias_status()
        
        # Map bias levels to numeric values
        daily_level = bias_status.get("daily", {}).get("level", "NEUTRAL")
        weekly_level = bias_status.get("weekly", {}).get("level", "NEUTRAL")
        
        daily_val = BIAS_LEVELS.get(daily_level.upper().replace("_", " "), 3)
        weekly_val = BIAS_LEVELS.get(weekly_level.upper().replace("_", " "), 3)
        
        if direction == "LONG":
            # LONG signals need bullish bias (>= 4)
            return daily_val >= 4 or weekly_val >= 4
        else:
            # SHORT signals need bearish bias (<= 2)
            return daily_val <= 2 or weekly_val <= 2
            
    except Exception as e:
        logger.warning(f"Error checking bias alignment: {e}")
        return False


async def check_flow_confirmation_for_cta(ticker: str, direction: str) -> bool:
    """
    Check if there's recent options flow supporting this trade
    Returns True if flow exists in the same direction within last 24 hours
    """
    try:
        # Try to get flow data from Redis
        from database.redis_client import get_redis_client
        import json
        
        client = await get_redis_client()
        
        # Check for recent UW flow alerts for this ticker
        flow_key = f"uw:flow:{ticker}"
        flow_data = await client.get(flow_key)
        
        if not flow_data:
            return False
        
        flow = json.loads(flow_data)
        flow_sentiment = flow.get("sentiment", "").upper()
        
        # Check if flow aligns with signal direction
        if direction == "LONG" and flow_sentiment == "BULLISH":
            return True
        elif direction == "SHORT" and flow_sentiment == "BEARISH":
            return True
        
        return False
        
    except Exception as e:
        logger.warning(f"Error checking flow confirmation: {e}")
        return False


# =========================================================================
# CRYPTO SCANNER SCHEDULED TASK (24/7)
# =========================================================================

# Top crypto tickers to scan
CRYPTO_TICKERS = [
    'BTC-USD', 'ETH-USD', 'SOL-USD', 'XRP-USD', 'ADA-USD',
    'AVAX-USD', 'DOGE-USD', 'DOT-USD', 'LINK-USD',
    'LTC-USD', 'ATOM-USD', 'NEAR-USD',
]
# S-3 Phase 1 (FA-1): MATIC-USD, UNI-USD, APT-USD removed — yfinance-delisted,
# outside the six-symbol v2 universe, zero open positions + zero unresolved
# signals confirmed via FA-1 pre-flight (2026-07-16). See s3-phase0-findings.md §1.6.

async def _finish_crypto_run(run_id, status: str, rows: int,
                             skip_reason=None, error=None) -> None:
    """Close the crypto scan's job_runs record. Never raises into the scan.

    A failure to RECORD the run must not fail the run, but it must not look like success
    either -- the check reads this row, so a silent write failure would leave the job
    looking dead. Logged loudly instead.
    """
    if run_id is None:
        return
    try:
        from jobs.job_runs import finish_run
        await finish_run(run_id, status, rows_touched=rows,
                         skip_reason=skip_reason, error=error)
    except Exception as exc:  # noqa: BLE001
        logger.error("crypto scan: could not close its job_runs record (%s): %s", status, exc)


async def run_crypto_scan_scheduled():
    """
    Run crypto scanner 24/7 and push signals to Trade Ideas.
    Scheduled: Every 30 minutes around the clock.

    Uses Hunter Scanner logic but focused on crypto tickers.

    S-1 F-4 cutover (2026-07-15, Fable-directed "inverted shadow"): the
    unified governance pipeline (process_signal_unified) is now the PRIMARY
    writer for these signals -- persistence, Discord alerts, WebSocket
    broadcast, committee flagging, and cross-strategy conflict-dismissal all
    run for real, same as every other signal source. The original direct
    log_signal() bypass is demoted to a shadow-logger (see
    jobs/crypto_dual_write_shadow.py::log_bypass_shadow_comparison) -- its
    score is computed for comparison only and never persisted to the real
    `signals` table. The diff report (scripts/crypto_dual_write_diff_report.py)
    keeps running until n>=30 real (unified-path) signals accumulate, at
    which point the bypass shadow-logger retires entirely per Fable's ruling.
    See docs/strategy-reviews/stater-swap-redesign/s1-phase4-findings.md.
    """
    logger.info("ðŸª™ Running scheduled Crypto scan...")

    # R-IV.617(b): THE SCAN RECORDS THAT IT RAN.
    #
    # It kept its state only in `_scheduler_status`, an in-memory dict lost on every restart and
    # unreadable by the freshness check -- so the only thing /health could measure was the age of
    # the newest crypto SIGNAL. That made a quiet regime indistinguishable from a dead job, and
    # it raised eleven false flatlines in sixty days.
    #
    # `job_runs` is durable and is what the check now reads for "job alive". `rows_touched` is
    # the signals emitted, which is informational and never degrades anything.
    _run_id = None
    _zones_seen: set = set()
    try:
        from datetime import date as _date
        from jobs.job_runs import start_run as _start_run
        _run_id = await _start_run("crypto_scanner", _date.today())
    except Exception as _jr:
        logger.warning("crypto scan: could not open a job_runs record: %s", _jr)

    try:
        from scanners.cta_scanner import analyze_ticker_cta as analyze_single_ticker, CTA_SCANNER_AVAILABLE as SCANNER_AVAILABLE
        from scoring.trade_ideas_scorer import calculate_signal_score
        from signals.pipeline import process_signal_unified

        if not SCANNER_AVAILABLE:
            logger.warning("CTA Scanner not available for crypto scan")
            _scheduler_status["crypto_scanner"]["status"] = "unavailable"
            await _finish_crypto_run(_run_id, "error", 0,
                                     error="CTA Scanner unavailable")
            return
        
        # Get current bias for scoring
        bias_status = get_bias_status()
        current_bias = {
            "daily": bias_status.get("daily", {}),
            "weekly": bias_status.get("weekly", {}),
            "cyclical": bias_status.get("cyclical", {})
        }
        
        signals_found = 0
        
        for ticker in CRYPTO_TICKERS:
            try:
                # Analyze ticker
                result = await analyze_single_ticker(ticker)
                if not result or result.get("error"):
                    continue

                _zone = (result.get("cta_analysis") or {}).get("cta_zone")
                if _zone:
                    _zones_seen.add(str(_zone))

                signals = result.get("signals", [])
                if not signals:
                    continue

                best_signal = max(signals, key=lambda s: s.get("priority", 0))
                cta_analysis = result.get("cta_analysis", {})

                direction = best_signal.get("direction", "LONG")
                signal_type = best_signal.get("signal_type", "CTA_SIGNAL")
                signal_id = f"{ticker}_{direction}_{get_eastern_now().strftime('%Y%m%d_%H%M%S')}"

                setup = best_signal.get("setup", {}) or {}
                trade_signal = {
                    "signal_id": signal_id,
                    "timestamp": get_eastern_now().isoformat(),
                    "ticker": _normalize_crypto_ticker(ticker) or ticker,
                    "strategy": "Crypto Scanner",
                    "direction": direction,
                    "signal_type": signal_type,
                    "entry_price": setup.get("entry") or cta_analysis.get("current_price"),
                    "stop_loss": setup.get("stop"),
                    "target_1": setup.get("t1") or setup.get("target"),
                    "target_2": setup.get("t2") or setup.get("target"),
                    "risk_reward": setup.get("rr_ratio"),
                    "timeframe": "DAILY",
                    "asset_class": "CRYPTO",
                    "status": "ACTIVE",
                    "cta_zone": cta_analysis.get("cta_zone"),
                    "confidence": best_signal.get("confidence", "MEDIUM"),
                    "zone_upgrade_context": best_signal.get("zone_upgrade_context"),
                    "zone_downgrade_context": best_signal.get("zone_downgrade_context"),
                    "confluence": best_signal.get("confluence"),
                }
                
                # Fetch sector strength from Redis for scoring
                sector_strength_data = None
                try:
                    from database.redis_client import get_redis_client
                    import json as _json
                    redis = await get_redis_client()
                    if redis:
                        raw = await redis.get("sector:strength")
                        if raw:
                            sector_strength_data = _json.loads(raw)
                except Exception:
                    pass

                # S-1 F-4 bypass shadow-logger (demoted, 2026-07-15): the ad hoc
                # scorer this path used to persist with directly. Kept ONLY as
                # the comparison side of the retirement-tracking diff below --
                # no longer authoritative, no longer written to `signals`.
                bypass_score, bypass_bias_alignment, bypass_triggering_factors = calculate_signal_score(
                    trade_signal, current_bias, sector_strength=sector_strength_data
                )

                # REAL PATH (post S-1 F-4 cutover): unified governance
                # chokepoint. Persists, scores (apply_scoring), feed-tier
                # classifies, caches, broadcasts, flags for committee, and can
                # dismiss on cross-strategy conflict -- exactly like every
                # other signal source (crypto_setups.py, TradingView webhook,
                # equity CTA scanner).
                result_data = await process_signal_unified(trade_signal, source="crypto_scanner")

                logger.info(
                    "ðŸª™ Crypto signal via unified pipeline: %s %s (score: %s, tier: %s, status: %s)",
                    ticker, signal_type, result_data.get("score"),
                    result_data.get("feed_tier"), result_data.get("status"),
                )
                signals_found += 1

                # Demoted bypass shadow-logger. Runs AFTER the real path above
                # has already completed -- never delays or risks the real
                # signal. Records what the OLD ad hoc scorer would have
                # produced into crypto_dual_write_shadow (migration 024,
                # reused, roles inverted) for the retirement-tracking diff.
                # Never persisted to `signals`, never Discord/WS/committee.
                try:
                    from jobs.crypto_dual_write_shadow import log_bypass_shadow_comparison
                    await log_bypass_shadow_comparison(
                        unified_result=result_data,
                        bypass_score=bypass_score,
                        bypass_bias_alignment=bypass_bias_alignment,
                        bypass_triggering_factors=bypass_triggering_factors,
                    )
                except Exception as shadow_err:
                    logger.warning("Bypass shadow-logger skipped for %s: %s", signal_id, shadow_err)

            except Exception as ticker_err:
                logger.warning(f"Error scanning {ticker}: {ticker_err}")
                continue
        
        # Update scheduler status
        _scheduler_status["crypto_scanner"]["last_run"] = get_eastern_now().isoformat()
        _scheduler_status["crypto_scanner"]["signals_found"] = signals_found
        _scheduler_status["crypto_scanner"]["status"] = "completed"
        _scheduler_status["crypto_scanner"]["zones"] = sorted(_zones_seen)

        # A completed scan that emitted nothing is QUIET, not broken -- and the reason is which
        # zones the assets were in. Measured 2026-10-01: all twelve read MAX_LONG, whose own
        # recommendation is HOLD_OR_WAIT_PULLBACK, so no entry signal exists to emit.
        _quiet = None
        if signals_found == 0 and _zones_seen:
            _quiet = "quiet: all assets in no-signal zones (%s)" % ", ".join(sorted(_zones_seen))
        await _finish_crypto_run(_run_id, "ok", signals_found, skip_reason=_quiet)

        logger.info("Crypto scan complete - %d signals found%s",
                    signals_found, (" | " + _quiet) if _quiet else "")

    except Exception as e:
        _scheduler_status["crypto_scanner"]["status"] = f"error: {str(e)}"
        await _finish_crypto_run(_run_id, "error", 0, error=str(e)[:400])
        logger.error(f"Error in crypto scan: {e}")
        import traceback
        traceback.print_exc()


async def trigger_crypto_scan_now():
    """Manually trigger a crypto scan"""
    await run_crypto_scan_scheduled()


async def run_crypto_regime_job_scheduled():
    """S-2 (R-1): hourly crypto regime classifier. Shadow-only -- writes to
    crypto_regime_log only, never gates or touches a real signal. Wrapped so
    a failure here never takes down the scheduler loop.
    """
    logger.info("Running scheduled crypto regime classification...")
    try:
        from jobs.crypto_regime import run_crypto_regime_job

        _scheduler_status["crypto_regime"]["status"] = "running"
        written = await run_crypto_regime_job()
        _scheduler_status["crypto_regime"]["last_run"] = get_eastern_now().isoformat()
        _scheduler_status["crypto_regime"]["rows_written"] = written
        _scheduler_status["crypto_regime"]["status"] = "completed"
        logger.info("Crypto regime classification complete - %d rows written", written)
    except Exception as e:
        _scheduler_status["crypto_regime"]["status"] = f"error: {str(e)}"
        logger.error("Error in crypto regime job: %s", e)


async def run_crypto_cycle_job_scheduled():
    """S-3 (R-2): hourly Cycle Extremes dial evaluation. Shadow-only -- writes to
    crypto_cycle_log only. NEVER writes to the signals table (D3 rule).
    Failure here must never take down the scheduler loop.
    """
    logger.info("Running scheduled Cycle Extremes evaluation (all six symbols)...")
    try:
        from bias_filters.crypto_cycle_engine import evaluate_all_symbols

        _scheduler_status["crypto_cycle"]["status"] = "running"
        results = await evaluate_all_symbols()
        rows_written = sum(1 for r in results.values() if "error" not in r)
        _scheduler_status["crypto_cycle"]["last_run"] = get_eastern_now().isoformat()
        _scheduler_status["crypto_cycle"]["rows_written"] = rows_written
        _scheduler_status["crypto_cycle"]["status"] = "completed"
        logger.info("Cycle Extremes evaluation complete -- %d/%d symbols logged", rows_written, len(results))
    except Exception as e:
        _scheduler_status["crypto_cycle"]["status"] = f"error: {str(e)}"
        logger.error("Error in crypto cycle extremes job: %s", e)


async def run_crypto_tape_health_job_scheduled():
    """DEF-FEED-TRIAGE D3: 15-min tape-health (spot-vs-perp CVD) evaluation,
    all six symbols. Writes to crypto_tape_health_log; CVD event detection
    inside compute_tape_health() persists via process_signal_unified() only,
    under its own cooldown/dedup -- this job doesn't touch signals directly.
    Failure here must never take down the scheduler loop.
    """
    logger.info("Running scheduled tape-health evaluation (all six symbols)...")
    # R-IV.800(b): THIS JOB RECORDS THAT IT RAN, so `crypto_cvd_engine` can be judged on being
    # ALIVE instead of on whether it emitted. The CVD engine lives inside this job's
    # compute_all_tape_health(), and it emits only when a divergence/absorption condition
    # fires -- which, with DEF-CVD-QUARANTINE's fail-closed gate, may be never. Judged on
    # signal age that reads as a dead engine forever; judged on this row it reads as what it
    # is, a live job with nothing to say.
    _run_id = None
    try:
        from datetime import date as _date
        from jobs.job_runs import start_run as _start_run
        _run_id = await _start_run("crypto_tape_health", _date.today())
    except Exception as _jr:                                    # noqa: BLE001
        logger.warning("tape-health: could not open a job_runs record: %s", _jr)

    try:
        from bias_filters.crypto_tape_health_engine import compute_all_tape_health

        _scheduler_status["crypto_tape_health"]["status"] = "running"
        results = await compute_all_tape_health()
        # compute_all_tape_health() always writes one crypto_tape_health_log
        # row per symbol (persist happens even on the honest-NA path) -- this
        # counts symbols that got a real, non-NA classification, not total
        # rows written (every symbol writes a row regardless).
        rows_written = sum(1 for r in results.values() if r.get("state") != "NA")
        _scheduler_status["crypto_tape_health"]["last_run"] = get_eastern_now().isoformat()
        _scheduler_status["crypto_tape_health"]["rows_written"] = rows_written
        _scheduler_status["crypto_tape_health"]["status"] = "completed"
        logger.info("Tape-health evaluation complete -- %d/%d symbols logged", rows_written, len(results))
        # `rows_touched` is the symbols that got a real classification. INFORMATIONAL: a zero
        # means "nothing qualified", which is not a fault and never degrades (R-IV.617(b)).
        await _finish_crypto_run(_run_id, "ok", rows_written)
    except Exception as e:
        _scheduler_status["crypto_tape_health"]["status"] = f"error: {str(e)}"
        logger.error("Error in crypto tape-health job: %s", e)
        # An errored run is recorded AS errored, so the class reads flatline rather than
        # no_data -- `last_run` is deliberately not blind to failure for an alive-judged class.
        await _finish_crypto_run(_run_id, "error", 0, error=str(e)[:400])
