"""
Committee Context Formatters + Bias Challenge + Technical Data + Playbook

Formats the raw context dict from build_market_context() into
readable text blocks for each LLM agent's user message.

Position data included via portfolio context (balances + open positions).
Focus: signal details, market regime, circuit breakers, earnings, zone shifts,
Twitter sentiment, lessons from recent reviews, live technical data (yfinance),
playbook rules, and per-agent performance feedback.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import time
from pathlib import Path

_log = logging.getLogger("committee_context")

# News context (Brief 06A)
try:
    from committee_news import fetch_news_context, format_news_context
    _HAS_NEWS = True
except ImportError:
    _HAS_NEWS = False
    _log.warning("committee_news not available — news context disabled")


def format_signal_context(signal: dict, context: dict) -> str:
    """
    Formats signal + market context into a readable text block
    shared by all four agents as the base user message.
    """
    bias = context.get("bias_composite") or {}
    cbs = context.get("circuit_breakers") or []
    earnings = context.get("earnings") or {}
    zone = context.get("zone") or {}

    sections = []

    # ── Macro backdrop (persistent regime narrative) ──
    macro_briefing = _get_macro_briefing_context()
    if macro_briefing:
        sections.append(macro_briefing)

    # ── Signal info ──
    metadata = signal.get("metadata") or {}
    sections.append(
        f"## SIGNAL\n"
        f"Ticker: {signal.get('ticker', 'N/A')}\n"
        f"Direction: {signal.get('direction', 'N/A')}\n"
        f"Alert Type: {signal.get('alert_type', signal.get('signal_type', 'N/A'))}\n"
        f"Score: {signal.get('score', 'N/A')}\n"
        f"Strategy: {metadata.get('strategy', signal.get('strategy', 'N/A'))}\n"
        f"Timeframe: {metadata.get('timeframe', 'N/A')}"
    )

    # ── Market regime ──
    regime_lines = [
        f"## MARKET REGIME",
        f"Composite: {bias.get('bias_level', 'UNKNOWN')} ({bias.get('composite_score', 'N/A')}) | Confidence: {bias.get('confidence', 'UNKNOWN')}",
    ]

    # Three-timeframe sub-scores (if available from build_market_context)
    timeframes = bias.get("timeframes") or {}
    tf_labels = {"intraday": "Intraday", "swing": "Swing", "macro": "Macro"}
    divergent_tfs = []
    for tf_key in ("intraday", "swing", "macro"):
        tf = timeframes.get(tf_key, {})
        if tf:
            tf_bias = tf.get("bias_level", "?")
            tf_score = tf.get("sub_score", "?")
            momentum = tf.get("momentum", "stable")
            arrow = {"strengthening": "\u2191", "weakening": "\u2193"}.get(momentum, "\u2192")
            regime_lines.append(f"  {tf_labels[tf_key]}: {tf_bias} ({tf_score:+.2f}) {arrow} {momentum}" if isinstance(tf_score, (int, float)) else f"  {tf_labels[tf_key]}: {tf_bias} ({tf_score}) {arrow} {momentum}")
            if tf.get("divergent"):
                divergent_tfs.append(tf_labels[tf_key])

    if divergent_tfs:
        regime_lines.append(f"DIVERGENCE: {', '.join(divergent_tfs)} diverging from composite")

    regime_lines.append(f"DEFCON: {context.get('defcon', 'UNKNOWN')}")

    # Key factor readings (extracted from composite response)
    factors = bias.get("factors") or {}
    key_factor_lines = []
    for fid, label in [("vix_term", "VIX"), ("gex", "GEX"), ("spy_trend", "SPY Trend"), ("spy_trend_intraday", "SPY Intraday")]:
        f = factors.get(fid)
        if isinstance(f, dict) and f.get("detail"):
            key_factor_lines.append(f"  {label}: {f['detail']} (score: {f.get('score', '?')})")
    if key_factor_lines:
        regime_lines.append("Key Factors:")
        regime_lines.extend(key_factor_lines)

    # Circuit breaker live status
    cb_live = context.get("circuit_breaker_status") or {}
    if cb_live.get("active"):
        regime_lines.append(
            f"CIRCUIT BREAKER ACTIVE: {cb_live.get('trigger', '?')} — "
            f"{cb_live.get('description', '')} "
            f"(cap: {cb_live.get('bias_cap', '?')}, floor: {cb_live.get('bias_floor', '?')}, "
            f"scoring modifier: {cb_live.get('scoring_modifier', '?')})"
        )

    sections.append("\n".join(regime_lines))

    # ── Macro prices (concrete numbers from factor raw_data + yfinance) ──
    macro_prices = _get_macro_prices_context(bias)
    if macro_prices:
        sections.append(macro_prices)

    # ── Circuit breaker alerts ──
    if cbs:
        cb_lines = []
        for cb in cbs:
            cb_lines.append(
                f"- [{cb.get('timestamp', '?')}] "
                f"{cb.get('ticker', '?')} {cb.get('direction', '?')} "
                f"@ ${cb.get('entry_price', '?')} — {cb.get('notes', '')}"
            )
        sections.append(f"## RECENT CIRCUIT BREAKER EVENTS\n" + "\n".join(cb_lines))

    # ── Earnings proximity ──
    if earnings.get("has_earnings"):
        sections.append(
            f"## EARNINGS WARNING\n"
            f"{signal.get('ticker', '?')} has earnings in "
            f"{earnings['days_until']} days ({earnings['date']})"
        )

    # ── Zone context ──
    if zone and zone.get("to_zone"):
        sections.append(
            f"## RECENT ZONE SHIFT\n"
            f"From {zone.get('from_zone', '?')} to {zone.get('to_zone', '?')} "
            f"at {zone.get('timestamp', '?')}"
        )

    # ── Whale context ──
    alert_type = signal.get("alert_type", signal.get("signal_type", ""))
    if alert_type == "whale_flow_confirmed":
        whale_meta = signal.get("metadata") or {}
        sections.append(
            f"## WHALE FLOW CONFIRMATION\n"
            f"Original alert: {whale_meta.get('original_whale_alert', {})}\n"
            f"UW analysis: {whale_meta.get('uw_screenshot_description', 'N/A')}\n"
            f"Confirmation delay: {whale_meta.get('confirmation_delay_seconds', 'N/A')}s"
        )

    # ── Whale volume context (Whale Hunter indicator) ──
    wv = context.get("whale_volume")
    if wv and isinstance(wv, dict):
        _ca = wv.get("cached_at", "")
        _age = "recently"
        try:
            import datetime as _dm
            _cd = _dm.datetime.fromisoformat(_ca.replace("Z","+00:00"))
            _nu = _dm.datetime.now(_dm.timezone.utc)
            _age = f"{int((_nu - _cd).total_seconds() / 60)} min ago"
        except Exception:
            pass
        _lean = wv.get("lean", "?")
        _rvol = wv.get("rvol", "?")
        _bars = wv.get("consec_bars", "?")
        _struct = "confirmed" if wv.get("structural") else "unconfirmed"
        _regime = wv.get("regime", "?")
        sections.append(
            f"## WHALE VOLUME DETECTED ({_age})\n"
            f"Lean: {_lean} | RVOL: {_rvol}x | Bars: {_bars}\n"
            f"Structural: {_struct} | Regime: {_regime}\n"
            f"NOTE: Volume-proxy, not dark pool data."
        )

    # Inject market news context (Brief 06A)
    if _HAS_NEWS:
        _polygon_key = _get_polygon_api_key()
        if _polygon_key:
            try:
                news_data = fetch_news_context(api_key=_polygon_key, ticker=signal.get("ticker"))
                news_text = format_news_context(news_data)
                if news_text:
                    sections.append(news_text)
            except Exception as e:
                _log.warning("News context injection failed: %s", e)

    # Inject Twitter sentiment context
    ticker = signal.get("ticker")
    twitter_ctx = _get_twitter_sentiment_context(ticker=ticker)
    if twitter_ctx:
        sections.append(twitter_ctx)

    # Inject raw headlines (actual tweet text, not just scores)
    headline_ctx = _get_headline_context(ticker=ticker, lookback_hours=4, max_headlines=8)
    if headline_ctx:
        sections.append(headline_ctx)

    # Inject recent lessons from weekly reviews (if any)
    lessons_text = _get_recent_lessons_context()
    if lessons_text:
        sections.append(lessons_text)

    # ── Options flow context (from UW Watcher via flow radar) ──
    flow = context.get("flow") or {}
    if flow:
        flow_lines = ["## OPTIONS FLOW (UW Watcher — last update)"]

        mp = flow.get("market_pulse", {})
        if mp:
            flow_lines.append(
                f"Market: P/C {mp.get('overall_pc_ratio', '?')} | "
                f"Sentiment: {mp.get('overall_sentiment', '?')} | "
                f"Premium: {mp.get('total_premium_display', '$?')} | "
                f"Tickers: {mp.get('tickers_with_flow', 0)}"
            )

        pf = flow.get("position_flow", [])
        if pf:
            flow_lines.append("Position Flow:")
            for p in pf[:5]:
                flow_lines.append(
                    f"  {p['ticker']} — {p['alignment']} ({p['strength']}) | "
                    f"P/C {p.get('pc_ratio', '?')} | {p.get('premium_display', '')}"
                )

        wu = flow.get("watchlist_unusual", [])
        if wu:
            flow_lines.append("Unusual Activity (watchlist):")
            for w in wu[:5]:
                div_tag = " [DIVERGENCE]" if w.get("divergence") else ""
                flow_lines.append(
                    f"  {w['ticker']} — {w['sentiment']} | "
                    f"P/C {w.get('pc_ratio', '?')} | {w.get('premium_display', '')}"
                    f"{div_tag}"
                )

        sf = flow.get("sector_flow", [])
        if sf:
            flow_lines.append("Sector Rotation:")
            for s in sf[:5]:
                flow_lines.append(
                    f"  {s['etf']} — {s['sentiment']} | "
                    f"P/C {s.get('avg_pc_ratio', '?')} | {s.get('premium_display', '')}"
                )

        if len(flow_lines) > 1:
            sections.append("\n".join(flow_lines))

    return "\n\n".join(sections)


def _get_twitter_sentiment_context(ticker: str | None = None, lookback_hours: int = 2) -> str:
    """Load recent Twitter signals for committee context injection."""
    signals_path = Path("/opt/openclaw/workspace/data/twitter_signals.jsonl")
    try:
        with open(signals_path, "r") as f:
            lines = f.readlines()
    except FileNotFoundError:
        return ""

    import datetime as dt
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=lookback_hours)
    recent = []
    for line in lines[-100:]:  # Only scan last 100 entries for speed
        try:
            entry = json.loads(line.strip())
            ts = dt.datetime.fromisoformat(entry["timestamp"])
            if ts < cutoff:
                continue
            recent.append(entry)
        except (json.JSONDecodeError, KeyError, ValueError):
            continue

    if not recent:
        return ""

    sections = ["\n\n## TWITTER SENTIMENT (last 2 hours)"]

    # Ticker-specific signals first (if we have a ticker)
    if ticker:
        ticker_upper = ticker.upper()
        ticker_hits = [s for s in recent if ticker_upper in [t.upper() for t in s.get("tickers", [])]]
        if ticker_hits:
            sections.append(f"\n### Mentions of {ticker_upper}:")
            for s in ticker_hits[-5:]:
                sections.append(
                    f"- @{s['username']} ({s.get('category','?')}): "
                    f"{s.get('signal','?')} (score: {s.get('score', 0):.1f}) — "
                    f"{s.get('summary', 'no summary')}"
                )

    # Top movers by absolute score
    strong = [s for s in recent if abs(s.get("score", 0)) >= 0.5]
    if strong:
        strong.sort(key=lambda x: abs(x.get("score", 0)), reverse=True)
        sections.append("\n### Strongest signals:")
        for s in strong[:5]:
            sections.append(
                f"- @{s['username']} ({s.get('category','?')}): "
                f"{s.get('signal','?')} (score: {s.get('score', 0):.1f}) — "
                f"{s.get('summary', 'no summary')}"
            )

    # Alert-level items
    alerts = [s for s in recent if s.get("alert")]
    if alerts:
        sections.append("\n### \u26a0\ufe0f ALERTS:")
        for s in alerts[-3:]:
            sections.append(f"- @{s['username']}: {s.get('summary', 'ALERT')}")

    return "\n".join(sections) if len(sections) > 1 else ""


def _get_headline_context(ticker: str | None = None, lookback_hours: int = 4, max_headlines: int = 8) -> str:
    """
    Extract top raw headlines from twitter_signals.jsonl.
    Returns actual headline text (not scores) so agents can interpret
    geopolitical events, macro shifts, and breaking news directly.
    """
    signals_path = Path("/opt/openclaw/workspace/data/twitter_signals.jsonl")
    try:
        with open(signals_path, "r") as f:
            lines = f.readlines()
    except FileNotFoundError:
        return ""

    cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=lookback_hours)
    headlines = []
    for line in lines[-200:]:
        try:
            entry = json.loads(line.strip())
            ts = _dt.datetime.fromisoformat(entry["timestamp"])
            if ts < cutoff:
                continue
            summary = (entry.get("summary") or "").strip()
            if not summary:
                continue
            headlines.append({
                "source": entry.get("username", "unknown"),
                "text": summary,
                "score": entry.get("score", 0),
                "ts": ts,
                "tickers": [t.upper() for t in entry.get("tickers", [])],
            })
        except (json.JSONDecodeError, KeyError, ValueError):
            continue

    if not headlines:
        return ""

    # Boost ticker-relevant headlines to the top
    ticker_upper = (ticker or "").upper()

    def sort_key(h):
        ticker_match = -1 if ticker_upper and ticker_upper in h["tickers"] else 0
        return (ticker_match, -abs(h["score"]), -h["ts"].timestamp())

    headlines.sort(key=sort_key)
    headlines = headlines[:max_headlines]

    lines_out = [f"## RECENT HEADLINES (last {lookback_hours}h)"]
    for h in headlines:
        lines_out.append(f"- @{h['source']}: {h['text']}")

    return "\n".join(lines_out)


def _get_macro_prices_context(bias_composite: dict) -> str:
    """
    Extract key macro price levels from bias composite factor raw_data.
    Gives agents concrete numbers: VIX, DXY, yields, SPY levels, oil, gold.
    """
    factors = bias_composite.get("factors") or {}
    lines = ["## MACRO PRICES"]

    # VIX
    vix_data = factors.get("vix_term")
    if isinstance(vix_data, dict):
        raw = vix_data.get("raw_data") or {}
        vix = raw.get("vix")
        vix3m = raw.get("vix3m")
        if vix is not None:
            vix_str = f"VIX: {float(vix):.1f}"
            if vix3m is not None:
                ratio = float(vix) / float(vix3m) if float(vix3m) > 0 else 0
                vix_str += f" (VIX/VIX3M: {ratio:.2f}{'  — BACKWARDATION' if ratio > 1.0 else ''})"
            lines.append(vix_str)

    # DXY
    dxy_data = factors.get("dxy_trend")
    if isinstance(dxy_data, dict):
        raw = dxy_data.get("raw_data") or {}
        dxy = raw.get("current")
        if dxy is not None:
            trend = raw.get("trend", "")
            lines.append(f"DXY (Dollar): {float(dxy):.2f} ({trend})" if trend else f"DXY: {float(dxy):.2f}")

    # Yield curve
    yc_data = factors.get("yield_curve")
    if isinstance(yc_data, dict):
        raw = yc_data.get("raw_data") or {}
        spread = raw.get("spread_pct")
        ten_y = raw.get("ten_year")
        two_y = raw.get("two_year")
        parts = []
        if ten_y is not None:
            parts.append(f"10Y: {float(ten_y):.2f}%")
        if two_y is not None:
            parts.append(f"2Y: {float(two_y):.2f}%")
        if spread is not None:
            parts.append(f"Spread: {float(spread):.2f}%")
        if parts:
            lines.append("Yields: " + " | ".join(parts))

    # Copper/Gold ratio
    cg_data = factors.get("copper_gold_ratio")
    if isinstance(cg_data, dict):
        raw = cg_data.get("raw_data") or {}
        cg_spread = raw.get("spread")
        if cg_spread is not None:
            lines.append(f"Copper vs Gold (20d): {float(cg_spread):.1f}% ({'risk-off' if float(cg_spread) < 0 else 'risk-on'})")

    # SPY vs SMAs
    for fid, sma_label in [("spy_50sma_distance", "50 SMA"), ("spy_200sma_distance", "200 SMA")]:
        f = factors.get(fid)
        if isinstance(f, dict):
            raw = f.get("raw_data") or {}
            price = raw.get("price")
            pct = raw.get("pct_distance")
            if price is not None and pct is not None:
                lines.append(f"SPY: ${float(price):.2f} ({float(pct):+.1f}% from {sma_label})")
                break  # Only show one SPY line

    # Oil + Gold via yfinance (best-effort, non-blocking)
    try:
        import yfinance as yf
        for symbol, label in [("CL=F", "Oil (WTI)"), ("GC=F", "Gold")]:
            try:
                info = yf.Ticker(symbol).fast_info
                price = info.get("last_price") or info.get("regularMarketPrice")
                if price:
                    lines.append(f"{label}: ${float(price):,.2f}")
            except Exception:
                pass
    except ImportError:
        pass

    if len(lines) <= 1:
        return ""
    return "\n".join(lines)


def _get_macro_briefing_context() -> str:
    """
    Load persistent macro briefing — the geopolitical/economic backdrop
    that persists across days/weeks and doesn't appear in any tweet window.
    Updated by Nick via /macro-update or manually.
    """
    briefing_path = Path("/opt/openclaw/workspace/data/macro_briefing.json")
    if not briefing_path.exists():
        return ""

    try:
        data = json.loads(briefing_path.read_text(encoding="utf-8"))
    except Exception:
        return ""

    # Check staleness — tiered: <24h clean, 24-48h warning, >48h stale
    updated = data.get("updated_at", "")
    stale_warning = ""
    try:
        updated_dt = _dt.datetime.fromisoformat(updated.replace("Z", "+00:00"))
        age_hours = (_dt.datetime.now(_dt.timezone.utc) - updated_dt).total_seconds() / 3600
        if age_hours > 48:
            stale_warning = f" (STALE: {age_hours:.0f}h old — pre-scan should refresh)"
        elif age_hours > 24:
            stale_warning = f" (WARNING: {age_hours:.0f}h old — verify before relying on details)"
    except Exception:
        pass

    regime = data.get("regime", "UNKNOWN")
    narrative = data.get("narrative", "")
    key_facts = data.get("key_facts", [])

    lines = [f"## MACRO BACKDROP{stale_warning}"]
    lines.append(f"Regime: {regime}")
    if narrative:
        lines.append(f"\n{narrative}")
    if key_facts:
        lines.append("\nKey facts:")
        for fact in key_facts[:10]:
            lines.append(f"- {fact}")

    sectors = data.get("sectors_to_watch", {})
    if sectors:
        bull = ", ".join(sectors.get("bullish", []))
        bear = ", ".join(sectors.get("bearish", []))
        if bull:
            lines.append(f"\nSectors favored: {bull}")
        if bear:
            lines.append(f"Sectors under pressure: {bear}")

    return "\n".join(lines)


def _get_recent_lessons_context() -> str:
    """Load recent lessons from lessons_bank.jsonl with 6-week recency cutoff."""
    lessons_path = Path("/opt/openclaw/workspace/data/lessons_bank.jsonl")
    try:
        with open(lessons_path, "r") as f:
            lines = f.readlines()

        cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(weeks=6)
        recent = []

        # Scan last 20 entries for recency-weighted lessons
        for line in lines[-20:]:
            try:
                entry = json.loads(line.strip())
                # Check timestamp if present
                ts_str = entry.get("timestamp", "")
                if ts_str:
                    ts = _dt.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                    if ts < cutoff:
                        continue
                recent.append(entry["lesson"])
            except (json.JSONDecodeError, KeyError, ValueError):
                continue

        # Keep last 5 recent lessons (more context than before, but only fresh ones)
        recent = recent[-5:]
        if recent:
            return (
                "\n\n## LESSONS FROM RECENT PERFORMANCE REVIEWS (last 6 weeks)\n"
                + "\n".join(f"- {l}" for l in recent)
                + "\n"
            )
    except FileNotFoundError:
        pass
    return ""


def _get_polygon_api_key() -> str | None:
    """Get Polygon API key from environment or OpenClaw config."""
    import os
    key = os.environ.get("POLYGON_API_KEY", "")
    if not key:
        try:
            cfg_path = Path("/home/openclaw/.openclaw/openclaw.json")
            if cfg_path.exists():
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                key = (cfg.get("env") or {}).get("POLYGON_API_KEY", "")
        except Exception:
            pass
    return key or None


def get_bias_challenge_context(signal: dict, context: dict) -> str:
    """
    Returns additional context to inject into Pivot's user message
    when the signal might trigger Nick's known biases.

    Nick's documented biases:
    1. Extremely bearish on Trump admin / US macro stability
    2. Extremely bullish on AI disruption as a trade thesis

    Pivot should challenge these when they might lead to bad trades.
    """
    challenges = []
    bias = context.get("bias_composite") or {}
    ticker = str(signal.get("ticker") or "").upper()
    direction = str(signal.get("direction") or "").upper()
    regime = str(bias.get("bias_level") or "").upper()

    # Challenge 1: Nick's bearish macro bias
    if direction in ("BEARISH", "SHORT", "SELL") and regime.startswith("TORO"):
        challenges.append(
            "BIAS CHECK: This is a BEARISH signal but the market regime "
            "is actually bullish. Nick has a documented bearish macro bias — "
            "make sure this trade is based on the chart, not on macro anxiety. "
            "Challenge him if the bear case relies on 'the market should be lower' "
            "rather than specific technical evidence."
        )

    # Challenge 2: Nick's AI bullish bias
    AI_TICKERS = {
        "NVDA", "AMD", "SMCI", "MSFT", "GOOGL", "GOOG", "META",
        "AMZN", "PLTR", "ARM", "TSM", "AVGO", "MRVL", "AI", "SNOW",
    }

    if ticker in AI_TICKERS and direction in ("BULLISH", "LONG", "BUY"):
        challenges.append(
            "BIAS CHECK: This is a BULLISH signal on an AI-related ticker. "
            "Nick has a documented bullish bias on AI disruption. "
            "Be extra critical of the bull case — is this actually a good entry "
            "or is Nick just bullish on the sector regardless of timing and price? "
            "Check if IV is elevated from AI hype cycles."
        )

    # Challenge 3: Bearish on AI ticker when he's usually bullish
    if ticker in AI_TICKERS and direction in ("BEARISH", "SHORT", "SELL"):
        challenges.append(
            "NOTE: Nick is typically very bullish on AI tickers, so a bearish "
            "signal here is counter to his usual bias. This might actually be a "
            "higher-quality signal since it's not confirmation bias. Evaluate on merits."
        )

    if challenges:
        return "\n\n## BIAS CHALLENGE NOTES (for Pivot only)\n" + "\n\n".join(challenges)
    return ""


# ── Technical Data Enrichment (yfinance) ─────────────────────

DATA_DIR = Path("/opt/openclaw/workspace/data")
TECH_CACHE_DIR = DATA_DIR / "tech_cache"
TECH_CACHE_TTL_SEC = 600  # 10 minutes


def fetch_technical_snapshot(ticker: str) -> dict:
    """
    Fetch live technical data for a ticker via yfinance.
    Returns dict with EMAs, RSI, MACD, ATR, volume ratio, 52-week range.
    Uses a 10-minute file cache to avoid redundant API calls.
    Returns empty dict on failure (committee runs without tech data).
    """
    if not ticker:
        return {}

    ticker = ticker.upper().strip()

    # Normalize crypto tickers for yfinance (BTC → BTC-USD, ETH → ETH-USD)
    _CRYPTO_BASE = {"BTC", "ETH", "SOL", "AVAX", "DOGE", "ADA", "XRP", "MATIC", "DOT", "LINK"}
    if ticker in _CRYPTO_BASE:
        ticker = f"{ticker}-USD"

    # Check cache
    cache_file = TECH_CACHE_DIR / f"{ticker}.json"
    try:
        if cache_file.exists():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            cached_at = cached.get("_cached_at", 0)
            if time.time() - cached_at < TECH_CACHE_TTL_SEC:
                _log.info("Using cached tech data for %s (age %.0fs)", ticker, time.time() - cached_at)
                return cached
    except Exception:
        pass

    try:
        import yfinance as yf
        import numpy as np

        df = yf.download(ticker, period="1y", interval="1d", progress=False)
        if df is None or df.empty or len(df) < 50:
            _log.warning("Insufficient yfinance data for %s (%d rows)", ticker, len(df) if df is not None else 0)
            return {}

        # Flatten MultiIndex columns if present
        if hasattr(df.columns, 'levels') and len(df.columns.levels) > 1:
            df.columns = df.columns.get_level_values(0)

        close = df["Close"].astype(float)
        high = df["High"].astype(float)
        low = df["Low"].astype(float)
        volume = df["Volume"].astype(float)

        price = float(close.iloc[-1])

        # EMAs
        ema20 = float(close.ewm(span=20, adjust=False).mean().iloc[-1])
        ema50 = float(close.ewm(span=50, adjust=False).mean().iloc[-1])
        ema200 = float(close.ewm(span=200, adjust=False).mean().iloc[-1])

        # EMA slopes (current vs 5 days ago)
        ema20_series = close.ewm(span=20, adjust=False).mean()
        ema50_series = close.ewm(span=50, adjust=False).mean()
        ema200_series = close.ewm(span=200, adjust=False).mean()

        def _slope(series):
            if len(series) < 6:
                return "flat"
            return "rising" if float(series.iloc[-1]) > float(series.iloc[-6]) else "falling"

        ema20_slope = _slope(ema20_series)
        ema50_slope = _slope(ema50_series)
        ema200_slope = _slope(ema200_series)

        # SMAs for CTA Three-Speed System (20/50/120 + 200)
        sma20 = float(close.rolling(20).mean().iloc[-1])
        sma50 = float(close.rolling(50).mean().iloc[-1])
        sma120 = float(close.rolling(min(120, len(close))).mean().iloc[-1])
        sma200 = float(close.rolling(min(200, len(close))).mean().iloc[-1])

        # CTA zone classification based on SMA alignment
        if price > sma20 and sma20 > sma50 and sma50 > sma120:
            cta_zone = "GREEN — max long, all SMAs aligned bullish"
        elif price < sma20 and sma20 < sma50 and sma50 < sma120:
            cta_zone = "RED — CTA capitulation, all SMAs aligned bearish"
        elif price > sma50 and sma50 > sma120:
            cta_zone = "YELLOW — above 50/120 SMA but 20 SMA crossing"
        elif price < sma50 and sma50 < sma120:
            cta_zone = "YELLOW-BEAR — below 50/120 SMA, bearish transition"
        else:
            cta_zone = "GREY — choppy, SMAs not cleanly aligned"

        # RSI 14 (Wilder's EWM method)
        delta = close.diff()
        gain = delta.clip(lower=0)
        loss = (-delta.clip(upper=0))
        avg_gain = gain.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
        rs = avg_gain / avg_loss.replace(0, np.nan)
        rsi_series = 100 - (100 / (1 + rs))
        rsi = float(rsi_series.iloc[-1]) if not np.isnan(rsi_series.iloc[-1]) else None

        # MACD (12, 26, 9)
        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        macd_line = ema12 - ema26
        signal_line = macd_line.ewm(span=9, adjust=False).mean()
        histogram = macd_line - signal_line

        macd_val = float(macd_line.iloc[-1])
        signal_val = float(signal_line.iloc[-1])
        hist_val = float(histogram.iloc[-1])

        # RSI / MACD divergence detection (last 30 bars)
        rsi_divergence = None
        macd_divergence = None
        try:
            lookback = min(30, len(close) - 1)
            if lookback >= 10:
                price_arr = close.iloc[-lookback:].to_numpy()
                rsi_arr = rsi_series.iloc[-lookback:].to_numpy()
                hist_arr = histogram.iloc[-lookback:].to_numpy()

                def _pivots(arr, w=3):
                    """Find (index, value) of swing highs and lows."""
                    highs, lows = [], []
                    for i in range(w, len(arr) - w):
                        seg = arr[i - w:i + w + 1]
                        if not np.any(np.isnan(seg)):
                            if arr[i] == np.max(seg):
                                highs.append((i, float(arr[i])))
                            if arr[i] == np.min(seg):
                                lows.append((i, float(arr[i])))
                    return highs, lows

                p_hi, p_lo = _pivots(price_arr)
                r_hi, r_lo = _pivots(rsi_arr)
                m_hi, m_lo = _pivots(hist_arr)

                # Bearish RSI: price higher high, RSI lower high
                if len(p_hi) >= 2 and len(r_hi) >= 2:
                    if p_hi[-1][1] > p_hi[-2][1] and r_hi[-1][1] < r_hi[-2][1]:
                        rsi_divergence = "bearish (price higher high, RSI lower high)"
                # Bullish RSI: price lower low, RSI higher low
                if rsi_divergence is None and len(p_lo) >= 2 and len(r_lo) >= 2:
                    if p_lo[-1][1] < p_lo[-2][1] and r_lo[-1][1] > r_lo[-2][1]:
                        rsi_divergence = "bullish (price lower low, RSI higher low)"

                # Bearish MACD: price higher high, histogram lower high
                if len(p_hi) >= 2 and len(m_hi) >= 2:
                    if p_hi[-1][1] > p_hi[-2][1] and m_hi[-1][1] < m_hi[-2][1]:
                        macd_divergence = "bearish (price higher high, histogram lower high)"
                # Bullish MACD: price lower low, histogram higher low
                if macd_divergence is None and len(p_lo) >= 2 and len(m_lo) >= 2:
                    if p_lo[-1][1] < p_lo[-2][1] and m_lo[-1][1] > m_lo[-2][1]:
                        macd_divergence = "bullish (price lower low, histogram higher low)"
        except Exception:
            pass

        # MACD crossover state (7-bar lookback for swing trading context)
        if len(histogram) >= 7:
            recent_hist = [float(histogram.iloc[i]) for i in range(-7, 0)]
            if hist_val > 0 and any(h <= 0 for h in recent_hist):
                macd_cross = "bullish crossover (recent)"
            elif hist_val < 0 and any(h >= 0 for h in recent_hist):
                macd_cross = "bearish crossover (recent)"
            elif hist_val > 0:
                macd_cross = "above signal (bullish)"
            else:
                macd_cross = "below signal (bearish)"
        else:
            macd_cross = "above signal" if hist_val > 0 else "below signal"

        # ATR 14
        tr = np.maximum(
            high - low,
            np.maximum(
                abs(high - close.shift(1)),
                abs(low - close.shift(1))
            )
        )
        atr = float(tr.ewm(alpha=1/14, min_periods=14, adjust=False).mean().iloc[-1])

        # Volume ratio vs 20-day average
        vol_current = float(volume.iloc[-1])
        vol_20d_avg = float(volume.rolling(20).mean().iloc[-1])
        vol_ratio = round(vol_current / vol_20d_avg, 2) if vol_20d_avg > 0 else None

        # Volume trend: up-volume vs down-volume (10-day window)
        price_change = close.diff()
        up_vol = volume.where(price_change > 0, 0).rolling(10).mean()
        down_vol = volume.where(price_change < 0, 0).rolling(10).mean()
        up_vol_avg = float(up_vol.iloc[-1]) if not np.isnan(float(up_vol.iloc[-1])) else 0
        down_vol_avg = float(down_vol.iloc[-1]) if not np.isnan(float(down_vol.iloc[-1])) else 0
        vol_ad_ratio = round(up_vol_avg / down_vol_avg, 2) if down_vol_avg > 0 else None

        # VWAP (5-day rolling — more useful than cumulative annual)
        typical_price = (high + low + close) / 3
        tp_vol = (typical_price * volume).rolling(5).sum()
        vol_5d = volume.rolling(5).sum()
        vwap_5d = round(float((tp_vol / vol_5d).iloc[-1]), 2) if float(vol_5d.iloc[-1]) > 0 else None

        # 52-week high/low
        high_52w = float(high.iloc[-252:].max()) if len(high) >= 252 else float(high.max())
        low_52w = float(low.iloc[-252:].min()) if len(low) >= 252 else float(low.min())
        pct_from_high = round((price - high_52w) / high_52w * 100, 1) if high_52w > 0 else None
        pct_from_low = round((price - low_52w) / low_52w * 100, 1) if low_52w > 0 else None

        # Relative strength vs SPY (20-day return comparison)
        rs_vs_spy = None
        if ticker.upper() != "SPY" and len(close) >= 20:
            try:
                spy_df = yf.download("SPY", period="1mo", interval="1d", progress=False)
                if len(spy_df) >= 20:
                    spy_close = spy_df["Close"]
                    # Handle MultiIndex columns from yfinance
                    if hasattr(spy_close, "columns"):
                        spy_close = spy_close.iloc[:, 0]
                    spy_close = spy_close.astype(float)
                    spy_ret = (float(spy_close.iloc[-1]) / float(spy_close.iloc[-20]) - 1) * 100
                    tick_ret = (price / float(close.iloc[-20]) - 1) * 100
                    rs_vs_spy = round(tick_ret - spy_ret, 2)
            except Exception:
                pass

        # Historical Volatility (20-day annualized) — proxy for IV assessment
        log_returns = np.log(close / close.shift(1)).dropna()
        hv20_series = log_returns.rolling(20).std() * np.sqrt(252) * 100
        hv20_series_clean = hv20_series.dropna()
        if len(hv20_series_clean) >= 20:
            hv20 = float(hv20_series_clean.iloc[-1])
            hv_min = float(hv20_series_clean.min())
            hv_max = float(hv20_series_clean.max())
            hv_percentile = round((hv20 - hv_min) / (hv_max - hv_min) * 100, 0) if hv_max > hv_min else 50
            hv_trend = "rising" if len(hv20_series_clean) > 11 and hv20 > float(hv20_series_clean.iloc[-11]) else "falling"
        else:
            hv20 = None
            hv_percentile = None
            hv_min = None
            hv_max = None
            hv_trend = None

        # Bollinger Bands (20, 2) + squeeze detection
        bb_sma = close.rolling(20).mean()
        bb_std = close.rolling(20).std()
        bb_upper = round(float((bb_sma + 2 * bb_std).iloc[-1]), 2)
        bb_lower = round(float((bb_sma - 2 * bb_std).iloc[-1]), 2)
        bb_width = round((bb_upper - bb_lower) / price * 100, 2) if price > 0 else 0
        # Squeeze: current bandwidth below 20th percentile of 90-day bandwidth history
        bb_width_series = ((bb_sma + 2 * bb_std) - (bb_sma - 2 * bb_std)) / close * 100
        bw_90 = bb_width_series.iloc[-90:].dropna()
        bb_squeeze = bool(bb_width < float(bw_90.quantile(0.20))) if len(bw_90) >= 20 else False

        snapshot = {
            "ticker": ticker,
            "price": round(price, 2),
            "ema20": round(ema20, 2),
            "ema50": round(ema50, 2),
            "ema200": round(ema200, 2),
            "ema20_slope": ema20_slope,
            "ema50_slope": ema50_slope,
            "ema200_slope": ema200_slope,
            "price_vs_ema20": "above" if price > ema20 else "below",
            "price_vs_ema50": "above" if price > ema50 else "below",
            "price_vs_ema200": "above" if price > ema200 else "below",
            "sma20": round(sma20, 2),
            "sma50": round(sma50, 2),
            "sma120": round(sma120, 2),
            "sma200": round(sma200, 2),
            "price_vs_sma20": "above" if price > sma20 else "below",
            "price_vs_sma50": "above" if price > sma50 else "below",
            "price_vs_sma120": "above" if price > sma120 else "below",
            "cta_zone": cta_zone,
            "rsi14": round(rsi, 1) if rsi is not None else None,
            "rsi_divergence": rsi_divergence,
            "macd_divergence": macd_divergence,
            "macd": round(macd_val, 4),
            "macd_signal": round(signal_val, 4),
            "macd_histogram": round(hist_val, 4),
            "macd_cross": macd_cross,
            "atr14": round(atr, 2),
            "volume_ratio": vol_ratio,
            "vol_ad_ratio": vol_ad_ratio,
            "vwap_5d": vwap_5d,
            "high_52w": round(high_52w, 2),
            "low_52w": round(low_52w, 2),
            "pct_from_52w_high": pct_from_high,
            "pct_from_52w_low": pct_from_low,
            "rs_vs_spy": rs_vs_spy,
            "bb_upper": bb_upper,
            "bb_lower": bb_lower,
            "bb_width": bb_width,
            "bb_squeeze": bb_squeeze,
            "hv20": round(hv20, 1) if hv20 is not None else None,
            "hv_percentile": int(hv_percentile) if hv_percentile is not None else None,
            "hv_min_1y": round(hv_min, 1) if hv_min is not None else None,
            "hv_max_1y": round(hv_max, 1) if hv_max is not None else None,
            "hv_trend": hv_trend,
            "_cached_at": time.time(),
        }

        # Write cache
        try:
            TECH_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
        except Exception as e:
            _log.warning("Failed to cache tech data for %s: %s", ticker, e)

        _log.info("Fetched live tech data for %s: price=$%.2f RSI=%.1f", ticker, price, rsi or 0)
        return snapshot

    except ImportError:
        _log.warning("yfinance not installed — skipping technical data enrichment")
        return {}
    except Exception as e:
        _log.warning("Failed to fetch tech data for %s: %s", ticker, e)
        return {}


def format_technical_data(snapshot: dict) -> str:
    """Render technical snapshot dict into a context block for LLM agents."""
    if not snapshot or not snapshot.get("price"):
        return ""

    price = snapshot["price"]
    lines = [f"## TECHNICAL DATA (live — {snapshot.get('ticker', '?')})"]

    # Price + 52-week range
    h52 = snapshot.get("high_52w")
    l52 = snapshot.get("low_52w")
    pct_h = snapshot.get("pct_from_52w_high")
    pct_l = snapshot.get("pct_from_52w_low")
    price_line = f"Price: ${price}"
    if h52 is not None:
        price_line += f" | 52w High: ${h52} ({pct_h:+.1f}%)"
    if l52 is not None:
        price_line += f" | 52w Low: ${l52} ({pct_l:+.1f}%)"
    lines.append(price_line)

    # 5-day VWAP
    vwap = snapshot.get("vwap_5d")
    if vwap is not None:
        vwap_pos = "above" if price > vwap else "below"
        lines.append(f"5d VWAP: ${vwap} (price {vwap_pos})")

    # EMAs
    ema_parts = []
    for period in (20, 50, 200):
        val = snapshot.get(f"ema{period}")
        pos = snapshot.get(f"price_vs_ema{period}", "?")
        slope = snapshot.get(f"ema{period}_slope", "?")
        if val is not None:
            ema_parts.append(f"EMA {period}: ${val} ({pos}, {slope})")
    if ema_parts:
        lines.append(" | ".join(ema_parts))

    # SMAs + CTA Zone
    sma_parts = []
    for period in (20, 50, 120):
        val = snapshot.get(f"sma{period}")
        pos = snapshot.get(f"price_vs_sma{period}", "?")
        if val is not None:
            sma_parts.append(f"SMA {period}: ${val} ({pos})")
    sma200_val = snapshot.get("sma200")
    if sma200_val is not None:
        sma_parts.append(f"SMA 200: ${sma200_val}")
    if sma_parts:
        lines.append(" | ".join(sma_parts))
    cta_zone = snapshot.get("cta_zone")
    if cta_zone:
        lines.append(f"CTA Zone: {cta_zone}")

    # Indicators
    ind_parts = []
    rsi = snapshot.get("rsi14")
    if rsi is not None:
        rsi_label = "oversold" if rsi < 30 else "overbought" if rsi > 70 else "neutral"
        rsi_str = f"RSI(14): {rsi} [{rsi_label}]"
        rsi_div = snapshot.get("rsi_divergence")
        if rsi_div:
            rsi_str += f" **DIVERGENCE: {rsi_div}**"
        ind_parts.append(rsi_str)

    macd_cross = snapshot.get("macd_cross")
    macd_val = snapshot.get("macd")
    if macd_val is not None and macd_cross:
        hist_val = snapshot.get("macd_histogram")
        hist_str = f" | hist: {hist_val:+.4f}" if hist_val is not None else ""
        macd_str = f"MACD: {macd_val:.4f}{hist_str} — {macd_cross}"
        macd_div = snapshot.get("macd_divergence")
        if macd_div:
            macd_str += f" **DIVERGENCE: {macd_div}**"
        ind_parts.append(macd_str)

    if ind_parts:
        lines.append(" | ".join(ind_parts))

    # ATR + Volume + Volume Trend
    misc_parts = []
    atr = snapshot.get("atr14")
    if atr is not None:
        misc_parts.append(f"ATR(14): ${atr}")
    vol_r = snapshot.get("volume_ratio")
    if vol_r is not None:
        misc_parts.append(f"Volume: {vol_r}x 20d avg")
    vol_ad = snapshot.get("vol_ad_ratio")
    if vol_ad is not None:
        ad_label = "accumulation" if vol_ad > 1.2 else "distribution" if vol_ad < 0.8 else "neutral"
        misc_parts.append(f"Up/Down Vol: {vol_ad} ({ad_label})")
    if misc_parts:
        lines.append(" | ".join(misc_parts))

    # Bollinger Bands
    bb_upper = snapshot.get("bb_upper")
    bb_lower = snapshot.get("bb_lower")
    bb_width = snapshot.get("bb_width")
    if bb_upper is not None and bb_lower is not None:
        bb_str = f"BB(20,2): ${bb_upper} / ${bb_lower} (width: {bb_width}%)"
        if snapshot.get("bb_squeeze"):
            bb_str += " **SQUEEZE — breakout imminent**"
        lines.append(bb_str)

    # Relative Strength vs SPY
    rs = snapshot.get("rs_vs_spy")
    if rs is not None:
        rs_label = "outperforming" if rs > 0 else "underperforming"
        lines.append(f"Relative Strength vs SPY (20d): {rs:+.1f}% ({rs_label})")

    # Volatility regime
    hv = snapshot.get("hv20")
    hv_pct = snapshot.get("hv_percentile")
    if hv is not None and hv_pct is not None:
        hv_min = snapshot.get("hv_min_1y")
        hv_max = snapshot.get("hv_max_1y")
        hv_trend = snapshot.get("hv_trend", "?")
        vol_line = f"HV(20): {hv:.1f}% [percentile: {hv_pct}%]"
        if hv_min is not None and hv_max is not None:
            vol_line += f" | 1Y range: {hv_min:.1f}%-{hv_max:.1f}%"
        vol_line += f" | Trend: {hv_trend}"
        lines.append(vol_line)
        # Regime guidance (HV percentile as IV proxy — HV and IV are highly correlated for swing timeframes)
        if hv_pct < 25:
            lines.append("Vol regime: Low HV — options premium is cheap relative to history. Debit structures (long options, debit spreads) are attractive.")
        elif hv_pct < 50:
            lines.append("Vol regime: Below-average HV — neutral premium environment.")
        elif hv_pct < 75:
            lines.append("Vol regime: Elevated HV — options are historically expensive. Lean toward selling premium (credit spreads).")
        else:
            lines.append("Vol regime: High HV — strong lean toward selling premium; avoid buying expensive options. Credit structures have structural edge.")

    return "\n".join(lines)


# ── Economic Calendar ─────────────────────────────────────────

# R-IV.1638(i)7: every data/econ_calendar_*.json, not one year's file. DATA_DIR is the old VPS path;
# the repo's own data/ folder is read too, so the dates are found wherever this runs.
ECON_CALENDAR_DIRS = (DATA_DIR, Path(__file__).resolve().parent.parent / "data")
ECON_CALENDAR_GLOB = "econ_calendar_*.json"


def _econ_calendar_files() -> list:
    """Every calendar file in every directory, sorted by file name, one path per file name."""
    found = {}
    for d in ECON_CALENDAR_DIRS:
        try:
            for f in sorted(Path(d).glob(ECON_CALENDAR_GLOB)):
                found.setdefault(f.name, f)
        except OSError:
            continue
    return [found[k] for k in sorted(found)]


def _load_econ_events() -> list:
    """All rows from all calendar files, de-duplicated by (date, event)."""
    rows, seen = [], set()
    for f in _econ_calendar_files():
        try:
            events = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            _log.warning("Failed to read economic calendar %s: %s", f.name, e)
            continue
        for ev in events:
            try:
                key = (ev["date"], ev["event"])
            except (KeyError, TypeError):
                continue
            if key in seen:
                continue
            seen.add(key)
            rows.append(ev)
    return rows


def fetch_economic_calendar(dte_days: int = 30) -> list[dict]:
    """
    Load upcoming economic events within dte_days from today.
    Reads every data/econ_calendar_*.json (static lists of known high-impact events).
    Returns list of {event, date, days_until, impact} dicts.
    """
    try:
        events = _load_econ_events()
        if not events:
            _log.debug("No economic calendar file found in %s", ECON_CALENDAR_DIRS)
            return []

        today = _dt.date.today()
        cutoff = today + _dt.timedelta(days=dte_days)

        upcoming = []
        for ev in events:
            try:
                ev_date = _dt.date.fromisoformat(ev["date"])
                if today <= ev_date <= cutoff:
                    upcoming.append({
                        "event": ev["event"],
                        "date": ev["date"],
                        "days_until": (ev_date - today).days,
                        "impact": ev.get("impact", "MEDIUM"),
                    })
            except (KeyError, ValueError):
                continue

        return sorted(upcoming, key=lambda x: x["days_until"])
    except Exception as e:
        _log.warning("Failed to load economic calendar: %s", e)
        return []


def format_economic_calendar(events: list[dict]) -> str:
    """Render upcoming economic events into a context block for LLM agents."""
    if not events:
        return ""

    lines = ["## ECONOMIC CALENDAR (within DTE window)"]
    for ev in events:
        d = _dt.date.fromisoformat(ev["date"])
        date_str = d.strftime("%b %d")
        days = ev["days_until"]
        impact = ev["impact"]
        day_label = "TODAY" if days == 0 else "TOMORROW" if days == 1 else f"{days} days away"
        lines.append(f"- {date_str}: {ev['event']} ({impact}) — {day_label}")

    return "\n".join(lines)


# ── UW Flow Context ──────────────────────────────────────────

def build_uw_flow_context(ticker: str, api_url: str, api_key: str) -> str:
    """Fetch UW flow data for a ticker from the Pandora API."""
    import urllib.request
    import urllib.error

    base = api_url.rstrip("/")
    parts = []

    # Fetch ticker update data (price, volume, P/C ratio)
    try:
        req = urllib.request.Request(f"{base}/api/uw/ticker/{ticker.upper()}")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("available") and data.get("ticker_data"):
                td = data["ticker_data"]
                parts.append(f"UW Flow Data ({ticker.upper()}):")
                parts.append(f"  P/C Ratio: {td.get('pc_ratio', 'N/A')}")
                if td.get("put_volume") is not None and td.get("call_volume") is not None:
                    parts.append(f"  Put Volume: {td['put_volume']:,} | Call Volume: {td['call_volume']:,}")
                if td.get("total_premium") is not None:
                    parts.append(f"  Total Premium: ${td['total_premium']:,.0f}")
                sentiment = td.get("flow_sentiment")
                if sentiment:
                    pct = td.get("flow_pct", "")
                    pct_str = f" ({pct}%)" if pct else ""
                    parts.append(f"  Flow Sentiment: {sentiment}{pct_str}")
    except Exception:
        pass

    # Fetch existing UW flow data (sweeps/blocks from discord bot)
    try:
        req = urllib.request.Request(f"{base}/api/uw/flow/{ticker.upper()}")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("available") and data.get("flow"):
                flow = data["flow"]
                if not parts:
                    parts.append(f"UW Flow Data ({ticker.upper()}):")
                sentiment = flow.get("sentiment", "UNKNOWN")
                parts.append(f"  UW Sweep Sentiment: {sentiment}")
                if flow.get("unusual_count"):
                    parts.append(f"  Unusual Activity Count: {flow['unusual_count']}")
    except Exception:
        pass

    return "\n".join(parts)


def build_market_flow_context(api_url: str, api_key: str) -> str:
    """Fetch aggregate UW market flow snapshot from the Pandora API."""
    import urllib.request
    import urllib.error

    base = api_url.rstrip("/")
    try:
        req = urllib.request.Request(f"{base}/api/uw/market-flow")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("available") and data.get("flow"):
                flow = data["flow"]
                lines = ["UW Market Flow Snapshot:"]
                spy_pc = flow.get("spy_pc_ratio")
                qqq_pc = flow.get("qqq_pc_ratio")
                if spy_pc is not None or qqq_pc is not None:
                    parts = []
                    if spy_pc is not None:
                        parts.append(f"SPY P/C: {spy_pc}")
                    if qqq_pc is not None:
                        parts.append(f"QQQ P/C: {qqq_pc}")
                    lines.append(f"  {' | '.join(parts)}")
                bear = flow.get("bearish_flow_count", 0)
                bull = flow.get("bullish_flow_count", 0)
                if bear or bull:
                    lines.append(f"  Bearish Flow Tickers: {bear} | Bullish: {bull}")
                return "\n".join(lines)
    except Exception:
        pass
    return ""


# ── Portfolio Context ─────────────────────────────────────────

def fetch_portfolio_context(api_url: str, api_key: str = "") -> dict:
    """
    Fetch portfolio balances + active positions from Railway API.
    Returns dict with 'balances' and 'positions' keys, or {} on failure.
    Never raises — committee runs without portfolio data if this fails.

    Book reads are AUTHENTICATED (R-IV.417). Without a key both reads 401, and the
    committee would deliberate with no portfolio at all while looking healthy — so a
    missing key and an auth rejection are logged as WARNINGS, not swallowed at debug.
    """
    import urllib.request
    import urllib.error

    base = api_url.rstrip("/")
    result = {}
    headers = {"X-API-Key": api_key} if api_key else {}
    if not api_key:
        _log.warning("fetch_portfolio_context: no PIVOT_API_KEY — book reads are gated, "
                     "so the committee will run WITHOUT portfolio context")

    # Fetch balances
    try:
        req = urllib.request.Request(f"{base}/api/portfolio/balances", headers=headers)
        with urllib.request.urlopen(req, timeout=8) as resp:
            result["balances"] = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        (_log.warning if e.code in (401, 403) else _log.debug)(
            "Portfolio balances unavailable: HTTP %s%s", e.code,
            " — AUTH REJECTED, committee runs without balances" if e.code in (401, 403) else "")
    except Exception as e:
        _log.debug("Portfolio balances unavailable: %s", e)

    # Fetch active positions
    try:
        req = urllib.request.Request(f"{base}/api/portfolio/positions", headers=headers)
        with urllib.request.urlopen(req, timeout=8) as resp:
            result["positions"] = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        (_log.warning if e.code in (401, 403) else _log.debug)(
            "Portfolio positions unavailable: HTTP %s%s", e.code,
            " — AUTH REJECTED, committee runs without positions" if e.code in (401, 403) else "")
    except Exception as e:
        _log.debug("Portfolio positions unavailable: %s", e)

    return result


def format_portfolio_context(portfolio: dict) -> str:
    """Render terse portfolio summary as a context block for LLM agents."""
    from datetime import datetime, timezone, timedelta

    if not portfolio:
        return ""

    lines = ["## PORTFOLIO CONTEXT"]

    # Account balance
    balances = portfolio.get("balances") or []
    rh = None
    account_balance = None
    for b in balances:
        if (b.get("broker") or "").lower() == "robinhood" or (b.get("account_name") or "").lower() == "robinhood":
            rh = b
            break
    if not rh and balances:
        rh = balances[0]  # fallback to first account

    if rh:
        account_balance = rh.get("balance")
        buying_power = rh.get("buying_power")
        bal_str = f"Account: ${account_balance:,.0f}" if account_balance else "Account: unknown"
        if buying_power:
            bal_str += f" | Buying power: ${buying_power:,.0f}"
        lines.append(bal_str)

        # Pre-calculated risk limits so agents don't need to do math
        if account_balance and account_balance > 0:
            standard_risk = round(account_balance * 0.025, 2)
            high_risk = round(account_balance * 0.035, 2)
            lines.append(f"Max risk per trade (2.5% standard): ${standard_risk:,.0f}")
            lines.append(f"Max risk per trade (3.5% high conviction): ${high_risk:,.0f}")
            lines.append(f"Max correlated exposure (2 positions): ${standard_risk * 2:,.0f}")

        # Balance staleness warning
        updated_at = rh.get("updated_at") or rh.get("last_updated") or ""
        if updated_at:
            try:
                bal_time = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                bal_age_hours = (datetime.now(timezone.utc) - bal_time).total_seconds() / 3600
                if bal_age_hours > 24:
                    lines.append(f"WARNING: BALANCE LAST UPDATED {bal_age_hours:.0f}h AGO — may be stale")
            except (ValueError, TypeError):
                pass

    # Active positions
    positions = portfolio.get("positions") or []
    if positions:
        total_cost = 0.0
        pos_parts = []
        for p in positions:
            ticker = p.get("ticker", "?")
            direction = (p.get("direction") or "?").upper()
            spread = p.get("spread_type") or p.get("option_type") or "option"
            cost = float(p.get("cost_basis") or 0)
            total_cost += cost
            pos_parts.append(f"{ticker} {direction} {spread}")
        lines.append(f"Open positions ({len(positions)}): {', '.join(pos_parts[:8])}")
        if len(pos_parts) > 8:
            lines.append(f"  ... and {len(pos_parts) - 8} more")
        if total_cost > 0:
            cap_str = f"Capital at risk: ~${total_cost:,.0f}"
            if account_balance and account_balance > 0:
                pct = (total_cost / account_balance) * 100
                cap_str += f" (~{pct:.1f}% of account)"
            lines.append(cap_str)

        # Position staleness warning
        try:
            timestamps = []
            for p in positions:
                ts = p.get("last_updated") or p.get("updated_at") or ""
                if ts:
                    timestamps.append(datetime.fromisoformat(ts.replace("Z", "+00:00")))
            if timestamps:
                newest = max(timestamps)
                age_hours = (datetime.now(timezone.utc) - newest).total_seconds() / 3600
                if age_hours > 4:
                    lines.append(f"WARNING: POSITION DATA IS {age_hours:.0f} HOURS OLD — may not reflect current holdings")
        except (ValueError, TypeError):
            pass
    else:
        lines.append("WARNING: NO POSITIONS RECORDED — Nick may have open trades not reflected here. Size conservatively.")

    return "\n".join(lines) if len(lines) > 1 else ""


# ── Recent P&L Context ───────────────────────────────────────

def fetch_recent_pnl_context() -> str:
    """
    Load last 5 trade outcomes from outcome_log.jsonl for loss streak tracking.
    Returns formatted context block with results and playbook warnings.
    Returns empty string if no data or on failure.
    """
    outcome_file = DATA_DIR / "outcome_log.jsonl"
    try:
        if not outcome_file.exists():
            return ""

        # Read last 5 entries from JSONL
        entries = []
        with open(outcome_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue

        if not entries:
            return ""

        # Sort by matched_at descending, take last 5
        entries.sort(key=lambda x: x.get("matched_at", ""), reverse=True)
        recent = entries[:5]

        results = [e.get("result", "UNKNOWN") for e in recent]
        if not results:
            return ""

        lines = ["## RECENT TRADE RESULTS"]
        lines.append(f"Last {len(results)}: {', '.join(results)}")

        # Count consecutive losses from most recent
        consec_losses = 0
        for r in results:
            if r in ("LOSS",):
                consec_losses += 1
            else:
                break

        if consec_losses >= 2:
            lines.append(f"Current streak: {consec_losses} consecutive losses")
            lines.append("PLAYBOOK RULE: After 2 consecutive losses, reduce position size to 50% until a winner lands.")
        elif consec_losses == 1:
            lines.append("Last trade was a loss — one more loss triggers the 50% size reduction rule.")

        return "\n".join(lines)
    except Exception as e:
        _log.debug("P&L context unavailable: %s", e)
        return ""


# ── Agent Feedback Injection ──────────────────────────────────

def _get_agent_feedback_context(agent_name: str) -> str:
    """
    Load per-agent performance feedback (generated weekly by committee_review.py).
    Returns a context block for the specific agent, or empty string.
    """
    feedback_file = DATA_DIR / "agent_feedback.json"
    try:
        if not feedback_file.exists():
            return ""
        data = json.loads(feedback_file.read_text(encoding="utf-8"))
        agent_key = agent_name.lower()
        agent_data = data.get(agent_key)
        if not agent_data:
            return ""

        parts = [f"\n\n## YOUR RECENT PERFORMANCE ({agent_name.upper()})"]
        if agent_data.get("accuracy_summary"):
            parts.append(agent_data["accuracy_summary"])
        if agent_data.get("strengths"):
            parts.append(f"Strengths: {agent_data['strengths']}")
        if agent_data.get("weaknesses"):
            parts.append(f"Weaknesses: {agent_data['weaknesses']}")
        if agent_data.get("directive"):
            parts.append(f"Directive: {agent_data['directive']}")
        return "\n".join(parts)
    except Exception as e:
        _log.warning("Failed to load agent feedback for %s: %s", agent_name, e)
        return ""


# ── Macro Pre-Scan ──────────────────────────────────────────

MACRO_BRIEFING_PATH = Path("/opt/openclaw/workspace/data/macro_briefing.json")
SONNET_MODEL = "claude-sonnet-4-5-20250929"


def _macro_briefing_age_hours() -> float | None:
    """Return the age of the macro briefing in hours, or None if missing/unparseable."""
    try:
        if not MACRO_BRIEFING_PATH.exists():
            return None
        data = json.loads(MACRO_BRIEFING_PATH.read_text(encoding="utf-8"))
        updated = data.get("updated_at", "")
        if not updated:
            return None
        updated_dt = _dt.datetime.fromisoformat(updated.replace("Z", "+00:00"))
        return (_dt.datetime.now(_dt.timezone.utc) - updated_dt).total_seconds() / 3600
    except Exception:
        return None


def ensure_fresh_macro_briefing(
    api_url: str,
    api_key: str,
    anthropic_key: str,
    polygon_key: str | None = None,
) -> dict:
    """
    Check macro briefing freshness and run a Pivot pre-scan if stale (>48h).

    Returns:
        {"status": "READY", "briefing": <current briefing dict>}
        {"status": "ASK_NICK", "reason": <str>}

    Staleness tiers:
        <24h  → READY (use as-is)
        24-48h → READY (warning prepended by _get_macro_briefing_context)
        >48h  → trigger Pivot scan → CONFIRM/UPDATE/UNCERTAIN
    """
    from committee_parsers import call_agent

    age = _macro_briefing_age_hours()

    # Load current briefing
    try:
        briefing = json.loads(MACRO_BRIEFING_PATH.read_text(encoding="utf-8"))
    except Exception:
        briefing = {}

    # Fresh enough — no scan needed
    if age is not None and age <= 48:
        _log.info("Macro briefing is %.1fh old — fresh enough, skipping pre-scan", age)
        return {"status": "READY", "briefing": briefing}

    _log.info("Macro briefing is %.1fh old — triggering Pivot pre-scan", age or 999)

    # ── Gather fresh data for the scan ──

    # 1. Polygon news (force fresh by deleting cache)
    news_text = ""
    if polygon_key:
        try:
            from committee_news import _write_cache, _fetch_polygon_news, format_news_context
            # Force fresh fetch by clearing market cache
            market_cache = Path("/opt/openclaw/workspace/data/news_cache/market.json")
            if market_cache.exists():
                market_cache.unlink()
            news = {"market": _fetch_polygon_news(polygon_key, limit=10, lookback_hours=6)}
            _write_cache("market", news["market"])
            news_text = format_news_context(news)
        except Exception as e:
            _log.warning("Pre-scan news fetch failed: %s", e)

    # 2. Twitter sentiment
    twitter_text = _get_twitter_sentiment_context(lookback_hours=4)
    headline_text = _get_headline_context(lookback_hours=6, max_headlines=10)

    # 3. Macro prices from bias composite
    macro_prices_text = ""
    try:
        import urllib.request as _ur
        base = api_url.rstrip("/")
        req = _ur.Request(f"{base}/api/bias/composite")
        with _ur.urlopen(req, timeout=10) as resp:
            composite = json.loads(resp.read().decode("utf-8"))
        macro_prices_text = _get_macro_prices_context(composite)
    except Exception as e:
        _log.warning("Pre-scan macro prices fetch failed: %s", e)

    # ── Build user message for Pivot scan ──
    parts = ["## CURRENT MACRO BRIEFING (written by Nick)"]
    parts.append(f"Updated: {briefing.get('updated_at', 'UNKNOWN')}")
    parts.append(f"Regime: {briefing.get('regime', 'UNKNOWN')}")
    parts.append(f"Narrative: {briefing.get('narrative', 'N/A')}")
    facts = briefing.get("key_facts", [])
    if facts:
        parts.append("Key facts:")
        for f in facts:
            parts.append(f"- {f}")
    sectors = briefing.get("sectors_to_watch", {})
    if sectors:
        for k, v in sectors.items():
            if v:
                parts.append(f"  {k}: {', '.join(v)}")

    parts.append("\n## FRESH MARKET DATA (gathered just now)")
    if macro_prices_text:
        parts.append(macro_prices_text)
    if news_text:
        parts.append(news_text)
    if headline_text:
        parts.append(headline_text)
    if twitter_text:
        parts.append(twitter_text)

    if not macro_prices_text and not news_text and not headline_text and not twitter_text:
        _log.warning("Pre-scan has no fresh data — cannot assess, returning ASK_NICK")
        return {"status": "ASK_NICK", "reason": "No fresh market data available for pre-scan comparison"}

    user_message = "\n\n".join(parts)

    # ── Call Sonnet ──
    from committee_prompts import PIVOT_MACRO_SCAN_PROMPT

    raw = call_agent(
        system_prompt=PIVOT_MACRO_SCAN_PROMPT,
        user_message=user_message,
        api_key=anthropic_key,
        max_tokens=800,
        temperature=0.2,
        agent_name="PIVOT_MACRO_SCAN",
        timeout=30,
        model=SONNET_MODEL,
    )

    if not raw:
        _log.error("Pre-scan LLM call returned None — returning ASK_NICK")
        return {"status": "ASK_NICK", "reason": "Pre-scan LLM call failed"}

    # ── Parse response ──
    verdict = None
    reasoning = ""
    briefing_json_str = ""
    uncertain_reason = ""

    in_json = False
    json_lines = []

    for line in raw.strip().split("\n"):
        stripped = line.strip()
        upper = stripped.upper()

        if upper.startswith("VERDICT:"):
            v = stripped[8:].strip().upper()
            if v in ("CONFIRM", "UPDATE", "UNCERTAIN"):
                verdict = v
        elif upper.startswith("REASONING:"):
            reasoning = stripped[10:].strip()
        elif upper.startswith("REASON:"):
            uncertain_reason = stripped[7:].strip()
        elif stripped == "```json":
            in_json = True
        elif stripped == "```" and in_json:
            in_json = False
            briefing_json_str = "\n".join(json_lines)
        elif in_json:
            json_lines.append(stripped)

    _log.info("Pre-scan verdict: %s — %s", verdict, reasoning)

    if verdict == "CONFIRM":
        # Touch updated_at to reset staleness clock
        try:
            briefing["updated_at"] = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            briefing["updated_by"] = "pivot_prescan_confirm"
            MACRO_BRIEFING_PATH.write_text(json.dumps(briefing, indent=2), encoding="utf-8")
            _log.info("Pre-scan CONFIRM — touched updated_at")
        except Exception as e:
            _log.warning("Failed to touch briefing updated_at: %s", e)
        return {"status": "READY", "briefing": briefing}

    elif verdict == "UPDATE" and briefing_json_str:
        try:
            new_data = json.loads(briefing_json_str)
            new_briefing = {
                "updated_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "updated_by": "pivot_prescan_update",
                "regime": new_data.get("regime", briefing.get("regime", "UNKNOWN")),
                "narrative": new_data.get("narrative", briefing.get("narrative", "")),
                "key_facts": new_data.get("key_facts", briefing.get("key_facts", [])),
                "sectors_to_watch": new_data.get("sectors_to_watch", briefing.get("sectors_to_watch", {})),
            }
            MACRO_BRIEFING_PATH.write_text(json.dumps(new_briefing, indent=2), encoding="utf-8")
            _log.info("Pre-scan UPDATE — wrote new briefing (regime: %s)", new_briefing["regime"])
            return {"status": "READY", "briefing": new_briefing}
        except (json.JSONDecodeError, Exception) as e:
            _log.error("Pre-scan UPDATE but failed to parse JSON: %s", e)
            return {"status": "ASK_NICK", "reason": f"Pre-scan suggested update but JSON parse failed: {e}"}

    elif verdict == "UNCERTAIN":
        reason = uncertain_reason or reasoning or "Pivot could not confidently assess macro state"
        return {"status": "ASK_NICK", "reason": reason}

    else:
        _log.warning("Pre-scan returned unrecognized verdict: %s", verdict)
        return {"status": "ASK_NICK", "reason": f"Pre-scan returned unrecognized verdict: {verdict}"}
