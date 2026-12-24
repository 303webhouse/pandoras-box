"""Read-only Stable Engine endpoints.

Adapted from Stable Market Board by Ryan Scott (shared within The Stable, 2026).
All data comes from the precomputed stable_* tables (populated by the yfinance engine
jobs) — these endpoints issue ZERO UW calls and never touch the write path.

Every envelope carries the house labeling contract: as_of (ISO UTC), data_age_seconds,
anchor ('close'|'provisional'|null), degraded (bool). Unknown freshness = null + degraded,
never a fabricated zero.

Query logic for /themes, /regime, /theme/{t}/members, /movers, /rates, /fx lives in
services/read_only/stable.py (Brief 3, 2026-07-15 extraction) — these route bodies are
thin callers so the hub_mcp tool layer can share the exact same logic without importing
this module (AEGIS three-layer read-only enforcement). /index-strip and /sector-divergence
are out of Brief 3's scope and stay fully implemented here.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query

from database.postgres_client import get_postgres_client
from services.read_only import stable as stable_read
from utils.pivot_auth import require_api_key
from services.read_only.stable import _age_seconds, _envelope, _strip_rows

logger = stable_read.logger
router = APIRouter(prefix="/stable", tags=["stable"])

EXCLUDED_THEMES = ("Benchmark", "Scan Only")

# ── Static ETF -> theme map (c5 rider) ──────────────────────────────────────
# universe.csv only maps single stocks, so an ETF-heavy book reads "Unmapped" in the
# concentration lamp. This lets the lamp SEE ETF exposure. Direction-aware NETTING of
# inverse/leveraged funds against long books is a separate (post-flip) ticket — for now
# an inverse fund is themed to its underlying with inverse=True (renders "<Theme> (inverse)").
_ETF_THEME = {
    # 11 SPDR sector ETFs
    "XLK": ("Technology", False), "XLF": ("Financials", False), "XLV": ("Health Care", False),
    "XLY": ("Consumer Discretionary", False), "XLC": ("Communication Svcs", False),
    "XLI": ("Industrials", False), "XLP": ("Consumer Staples", False), "XLE": ("Energy", False),
    "XLU": ("Utilities", False), "XLRE": ("Real Estate", False), "XLB": ("Materials", False),
    # Precious metals
    "GLD": ("Precious Metals", False), "SLV": ("Precious Metals", False), "IAU": ("Precious Metals", False),
    "GDX": ("Precious Metals", False), "GDXJ": ("Precious Metals", False),
    # Rates / credit
    "TLT": ("Rates", False), "IEF": ("Rates", False), "SHY": ("Rates", False),
    "HYG": ("Credit", False), "LQD": ("Credit", False),
    # Energy complex (incl. leveraged/inverse)
    "USO": ("Energy", False), "GUSH": ("Energy", False), "DRIP": ("Energy", True),
    "ERX": ("Energy", False), "ERY": ("Energy", True),
    # Leveraged / inverse -> underlying theme (+ inverse flag)
    "SOXL": ("Semiconductors", False), "SOXS": ("Semiconductors", True),
    "TQQQ": ("Big Tech", False), "SQQQ": ("Big Tech", True),
    "UPRO": ("S&P 500", False), "SPXL": ("S&P 500", False),
    "SPXS": ("S&P 500", True), "SH": ("S&P 500", True), "SDS": ("S&P 500", True),
    "TNA": ("Small Caps", False), "TZA": ("Small Caps", True),
    "LABU": ("Biotech", False), "LABD": ("Biotech", True),
    "FAS": ("Financials", False), "FAZ": ("Financials", True),
}


@router.get("/themes")
async def get_themes():
    """Full ranked theme table (score, 1d delta, status, components) for the latest snapshot."""
    return await stable_read.get_themes()


@router.get("/regime")
async def get_regime():
    """Regime read: breadth counts + dominant/emerging/fading themes."""
    return await stable_read.get_regime()


@router.get("/regime-strategy")
async def get_regime_strategy():
    """The Regime Strategy card's v1 label (R-IV.1195(b)). DISPLAY ONLY (#42).

    A DIFFERENT READ from `/regime` above, which serves theme breadth. This one serves the §2
    regime label for the settled close, its hysteresis state, the since-yesterday diff and a
    three-state health block. It never falls back to the mock fixture: an unavailable read says
    so and the card shows "cannot confirm".

    Declared BEFORE `/theme/{theme}/members` purely by position in this file; it shares no
    prefix with any parameterised route, so ordering is not load-bearing here.
    """
    from services.read_only.regime_strategy import get_regime_strategy as _get

    return await _get()


@router.get("/notables")
async def get_notables(log: bool = True):
    """The live NOTABLES read (R-IV.1259, wired under R-IV.1265(g)2). DISPLAY ONLY (#42).

    `log=false` takes the read WITHOUT appending to `notables_log`, for a diagnostic look that
    must not inflate the day's candidate count. The surface's own fetch logs.

    The import and the whole body are inside the try: a deferred import that cannot resolve
    raises at REQUEST time, and outside the handler's error path that is a bare 500 with no log
    line of its own -- the `database.connection` fault, which the route registry now sweeps for.
    """
    try:
        from services.read_only.notables import payload as _notables

        return await _notables(log=bool(log))
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[notables] read failed: %s", type(exc).__name__)
        return {"live": True, "error": "%s" % type(exc).__name__,
                "cards": {"context": [], "watch": []},
                "note": ("the NOTABLES read failed; no card and no cached card is served, "
                         "because a card from an earlier minute shown as current is the one "
                         "thing this surface must not do")}


@router.post("/bars-audit")
async def post_bars_audit(
    sessions: int = Query(5, ge=1, le=30),
    repair: bool = Query(False),
    replace_equivalent: bool = Query(False),
    _auth=Depends(require_api_key),
):
    """Compare the last `sessions` stored bars for the CORE8 against Polygon. R-IV.1203(c).

    AUTHED, AND READ-ONLY BY DEFAULT. `repair=true` rewrites rows -- so it sits behind
    require_api_key like every other write on this hub, and the audit can be run and read
    without the power to change anything.

    Only rows convicted as UNSETTLED CAPTURES are rewritten. A basis difference is correct data
    on a different basis (this table is fully adjusted by design, R-IV.1203(c)) and an
    unexplained mismatch is not understood -- repairing either would turn a correct row wrong.
    """
    from database.postgres_client import get_postgres_client
    from jobs import bars_audit

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        report = await bars_audit.audit(conn, sessions=sessions)
        if repair:
            report["repair"] = await bars_audit.repair(conn, report)
        if replace_equivalent:
            # SEPARATE FLAG, SEPARATE MECHANISM (R-IV.1206(b)). This is not a conviction by the
            # shape test -- it replaces a row for a ticker whose split-only and fully-adjusted
            # bases are the same number, which is a different claim and gets its own switch so
            # nobody turns it on thinking they are running the audit's own repair.
            report["basis_equivalence"] = await bars_audit.replace_on_basis_equivalence(
                conn, report,
                already_fixed=(report.get("repair") or {}).get("repaired"))
    return report


@router.get("/theme/{theme}/members")
async def get_theme_members(theme: str, top: int = Query(5, ge=1, le=50), bottom: int = Query(5, ge=1, le=50)):
    """Members of a theme ranked by 1d %, with last price, 1d %, RS vs QQQ."""
    return await stable_read.get_theme_members(theme, top=top, bottom=bottom)


def _incoherent_rows(rows: list) -> list:
    """Symbols whose served change disagrees with their own served spot and prior close.

    R-IV.488(d). Two plus two makes four before the dot turns green: a percent is
    only believable if it equals spot/prior - 1. The 2026-09-23 failure passed
    every check the board had — fresh timestamp, degraded=false, lime dot — while
    QQQ carried +0.024% against a -0.69% tape, because nothing ever compared the
    number against the two numbers it was made from.

    Absent inputs are NOT incoherent; they are already covered by `reason` and the
    UNAVAILABLE render. This flags only a row that asserts all three and is wrong.

    Tolerance is the rounding the row itself carries: `extra` is stored to 2dp and
    `value` to 3dp, so the recomputation cannot be exact. Anything past that is
    arithmetic that does not close.
    """
    out = []
    for r in rows:
        val, spot, prior = r.get("value"), r.get("extra"), r.get("prior_close")
        if val is None or spot is None or prior in (None, 0):
            continue
        try:
            implied = (float(spot) / float(prior) - 1.0) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        tol = (0.005 / abs(float(prior))) * 100.0 + 0.002
        if abs(float(val) - implied) > max(tol, 0.02):
            out.append(r["symbol"])
    return out


@router.get("/index-strip")
async def get_index_strip():
    """Latest majors 1d % change (value) + last price (extra) + ATR extension vs 50MA.

    ATR extension is a daily-close measure from stable_metrics (atr_ext_50ma) attached
    read-time; null when the symbol isn't in the metrics snapshot (never fabricated).

    A row whose `value` is null carries a `reason`; the surface renders UNAVAILABLE
    with it. Any such row degrades the feed, so the health dot cannot read green
    over a value the pipeline could not source — the failure this endpoint served
    on 2026-09-23 was a *wrong* number under a green dot, not a missing one.
    """
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        rows, as_of, empty = await _strip_rows(conn, ("index",))
        syms = [r["symbol"] for r in rows]
        ext_map = {}
        if syms:
            ext_rows = await conn.fetch(
                """SELECT ticker, atr_ext_50ma FROM stable_metrics
                   WHERE date=(SELECT MAX(date) FROM stable_metrics) AND ticker = ANY($1::text[])""",
                syms,
            )
            ext_map = {r["ticker"]: r["atr_ext_50ma"] for r in ext_rows}
        for r in rows:
            r["atr_ext_50ma"] = ext_map.get(r["symbol"])
        unresolved = [r["symbol"] for r in rows if r.get("reason")]
        incoherent = _incoherent_rows(rows)
        return _envelope(as_of, "provisional", empty or bool(unresolved), feed="strip",
                         indices=rows, count=len(rows), unresolved=unresolved,
                         incoherent=incoherent)


@router.get("/futures")
async def get_futures():
    """Futures, metals, energy and bitcoin (all day, R-IV.1635(e)) + pre/after-hours ETF moves,
    each measured from the close of `base_session` -- 4 PM ET, 1 PM ET on a half day; the words
    are served as `base_label` / `base_close_words` (stable_engine/ext_hours.py).
    ~10 minutes delayed: each row's `minutes_late` is that lateness as read (fetch time minus
    the end of the newest bar). Bitcoin rides in `futures` with kind 'crypto'.

    ES=F, NQ=F, RTY=F and YM=F also carry `levels`: the night's high, low and halfway point since
    18:00 ET and the prior regular session's high and low (ext_hours.compute_levels states each
    rule). They are not stored -- the table has no column for them -- so they come from the
    loop's memory (`levels_source`) and are null until its first read after a restart.

    `market_session` is THE calendar's answer (sessions.session_at) for right now;
    the Agora index strip flips to this read whenever it is not 'regular'. `session`
    is the futures market's own open/closed (weekend, daily halt), which is what
    this feed's health dot should grey on -- the equity session being closed is the
    reason this feed exists, not a reason to call it quiet.
    """
    from stable_engine import ext_hours
    from stable_engine.sessions import envelope_session_fields

    now = datetime.now(timezone.utc)
    market_session = envelope_session_fields(now)["market_session"]
    try:
        _eb = ext_hours.base_session(now)
        expected_base = str(_eb)
        # R-IV.1637(a): the words come from the session's real close -- "since 1 PM ET Thu" after
        # a half day, never a hard-coded 4 PM. The desktop bar prints base_label as served.
        base_words = {"base_label": ext_hours.base_label(_eb),
                      "base_close_et": ext_hours.close_time(_eb).strftime("%H:%M"),
                      "base_close_words": ext_hours.close_words(_eb)}
    except Exception:
        expected_base = None
        base_words = {"base_label": None, "base_close_et": None, "base_close_words": None}
    extra = {
        **base_words,
        "market_session": market_session,
        "session": "open" if ext_hours.futures_open(now) else "closed",
        "data_delay_minutes": ext_hours.DATA_DELAY_MINUTES,
        "base_session_expected": expected_base,
        "levels_source": "computed by the loop from its 5-minute bars; held in memory, not stored",
        "backoff": ext_hours.backoff_state(),
    }
    try:
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT symbol, kind, label, leads, last, base, pct, bar_ts, base_session,
                          ext_session, reason, spark, fetched_at
                   FROM stable_ext_quotes"""
            )
    except Exception as e:
        # Includes the table not existing yet (created by the job's first run).
        logger.warning("[stable] futures read failed: %s", e)
        return _envelope(None, None, True, feed="ext_hours", futures=[], etfs=[], **extra)

    import json as _json
    order = {s: i for i, s in enumerate(list(ext_hours.FUTURES) + ext_hours.ETFS)}
    out = []
    for r in sorted(rows, key=lambda r: order.get(r["symbol"], 99)):
        d = dict(r)
        d["bar_ts"] = d["bar_ts"].isoformat() if d["bar_ts"] else None
        d["fetched_at"] = d["fetched_at"].isoformat() if d["fetched_at"] else None
        try:
            d["base_close_words"] = (ext_hours.close_words(r["base_session"])
                                     if r["base_session"] else None)
        except Exception:
            d["base_close_words"] = None
        d["base_session"] = str(d["base_session"]) if d["base_session"] else None
        try:
            d["spark"] = _json.loads(d["spark"]) if d["spark"] else []
        except (TypeError, ValueError):
            d["spark"] = []
        d["minutes_late"] = ext_hours.minutes_late(r["bar_ts"], r["fetched_at"])
        if d["symbol"] in ext_hours.LEVEL_SYMBOLS:
            d["levels"] = ext_hours.levels_for(d["symbol"])
        out.append(d)
    futures = [d for d in out if d["kind"] in ("future", "crypto")]
    etfs = [d for d in out if d["kind"] == "etf"]
    # The feed's age is its newest FUTURES bar -- the data's own time, not the fetch.
    stamps = [r["bar_ts"] for r in rows if r["kind"] == "future" and r["bar_ts"]]
    as_of = max(stamps) if stamps else None
    # A symbol still waiting for its first post-close bar is not a failure.
    unresolved = [d["symbol"] for d in futures
                  if d["pct"] is None and not (d["reason"] or "").startswith(ext_hours.WAITING)]
    stale_base = [d["symbol"] for d in futures if expected_base and d["base_session"] != expected_base]
    return _envelope(as_of, "provisional", (not futures) or bool(unresolved), feed="ext_hours",
                     futures=futures, etfs=etfs, unresolved=unresolved, stale_base=stale_base,
                     **extra)


@router.get("/overnight-line")
async def get_overnight_line():
    """SPY, QQQ and IWM outside the regular session (build 23, R-IV.1613(c)).

    One line per name with the last price, the percent against the last regular close, the
    session and the Eastern time of the price -- `text` is the line as drawn. `state` is ok,
    stale (the price is more than 15 minutes old; the age is in the text) or no_reading (with
    `reason`). In the regular session `drawn` is false. When closed, `closed_text` names the
    next session's start. Display only (#42).
    """
    import asyncio
    from stable_engine import overnight_line

    try:
        return await asyncio.to_thread(overnight_line.payload)
    except Exception as exc:  # noqa: BLE001 -- the line says it has no reading, never a 500
        logger.warning("[stable] overnight-line read failed: %s", type(exc).__name__)
        from stable_engine.sessions import session_at
        now = datetime.now(timezone.utc)
        s = session_at(now)
        return {"session": s, "as_of": now.isoformat(), "display_only": True, "drawn": s != "regular",
                "lines": [], "closed_text": None, "next_session": None,
                "error": "the stored reads could not be read"}


@router.get("/world-indexes")
async def get_world_indexes():
    """Five foreign cash indexes (build 27, R-IV.1614(c)3): Nikkei 225, Hang Seng, DAX, FTSE 100,
    Euro Stoxx 50 from Yahoo, each against its OWN previous close, in its own exchange's calendar,
    with the measured lateness. `text` is the line as drawn; `state` is ok, stale, closed or
    no_reading. `sharp_pct` is the alert line, served for reading; the alerts are OFF (`alerts_on`).
    """
    import asyncio
    from stable_engine import world_indexes

    try:
        return await asyncio.to_thread(world_indexes.payload)
    except Exception as exc:  # noqa: BLE001 -- the pages say NO READING, never a 500
        logger.warning("[stable] world-indexes read failed: %s", type(exc).__name__)
        return {"as_of": datetime.now(timezone.utc).isoformat(), "display_only": True, "alerts_on": False,
                "lines": [], "error": "the stored reads could not be read"}


@router.get("/rates")
async def get_rates():
    """Latest Treasury yields (percent + bp day change) and the 10y-3m spread."""
    return await stable_read.get_rates()


# ── Signal theme enrichment (read-time only) ─────────────────────────────────
async def enrich_tickers_with_theme(tickers: list[str]) -> dict:
    """Map ticker -> {theme, theme_score, theme_status} from the stable_* tables.

    READ-TIME only — no schema or write-path changes. Used to attach theme context to
    signals as they are served. Returns {} on any failure (never blocks the signal read).
    """
    tickers = sorted({(t or "").upper() for t in tickers if t})
    if not tickers:
        return {}
    try:
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            snap = await stable_read._latest_snapshot(conn)
            score_map = {}
            if snap:
                srows = await conn.fetch(
                    "SELECT theme, score, status FROM stable_theme_scores WHERE date=$1 AND anchor=$2",
                    snap["date"], snap["anchor"],
                )
                score_map = {r["theme"]: (r["score"], r["status"]) for r in srows}
            urows = await conn.fetch(
                "SELECT ticker, theme FROM stable_universe WHERE ticker = ANY($1::text[])", tickers
            )
            umap = {r["ticker"]: r["theme"] for r in urows}
            # Generic universe buckets carry no real sector signal — let the ETF map override
            # them (e.g. XLF 'Sector ETF' -> 'Financials'); keep specific universe themes.
            generic = {"Sector ETF", "Benchmark", "Scan Only"}
            out = {}
            for t in tickers:
                uni = umap.get(t)
                etf = _ETF_THEME.get(t)
                if uni and not (uni in generic and etf):
                    theme, inv = uni, False
                elif etf:
                    theme, inv = etf
                elif uni:
                    theme, inv = uni, False
                else:
                    continue  # truly unmapped
                sc, stt = score_map.get(theme, (None, None))
                out[t] = {"theme": theme, "theme_score": sc, "theme_status": stt, "inverse": inv}
            return out
    except Exception as e:
        logger.warning("[stable] theme enrichment failed: %s", e)
        return {}


@router.get("/enrich")
async def enrich_endpoint(tickers: str = Query(..., description="comma-separated tickers")):
    """Standalone read-time theme enrichment for a set of tickers."""
    mapping = await enrich_tickers_with_theme(tickers.split(","))
    return {"enrichment": mapping, "count": len(mapping)}


# ── Addendum A3: sector divergence, FX, rates curve ──────────────────────────
SECTOR_ETFS = ["XLK", "XLF", "XLV", "XLY", "XLC", "XLI", "XLP", "XLE", "XLU", "XLRE", "XLB"]


@router.get("/movers")
async def get_movers():
    """Latest movers snapshot: {gainers:[15], losers:[15]} with theme where applicable.

    Serves the last stored snapshot with an honest data_age — a failed screener leaves
    the snapshot in place (stale-labeled), never an empty-but-fresh response.
    """
    return await stable_read.get_movers()


@router.get("/sector-divergence")
async def get_sector_divergence(window: str = Query("1d", pattern="^(1d|5d)$")):
    """Per-sector %-change series (1d intraday / 5d daily) + above 50/200 DMA booleans."""
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        # DMA states from latest close metrics
        dma_rows = await conn.fetch(
            """SELECT ticker, above_ma50, above_ma200 FROM stable_metrics
               WHERE date=(SELECT MAX(date) FROM stable_metrics) AND ticker = ANY($1::text[])""",
            SECTOR_ETFS,
        )
        dma = {r["ticker"]: r for r in dma_rows}

        series = {}
        as_of = None
        if window == "1d":
            pts = await conn.fetch(
                """SELECT symbol, ts, value FROM stable_intraday_points
                   WHERE symbol = ANY($1::text[]) AND ts >= NOW() - INTERVAL '1 day'
                   ORDER BY symbol, ts""",
                SECTOR_ETFS,
            )
            for r in pts:
                series.setdefault(r["symbol"], []).append({"ts": r["ts"].isoformat(), "value": r["value"]})
                as_of = r["ts"] if as_of is None or r["ts"] > as_of else as_of
        else:  # 5d daily closes, normalized to % change from the first close
            bars = await conn.fetch(
                """SELECT ticker, date, c FROM stable_daily_bars
                   WHERE ticker = ANY($1::text[])
                     AND date >= (SELECT MAX(date) - INTERVAL '8 days' FROM stable_daily_bars)
                   ORDER BY ticker, date""",
                SECTOR_ETFS,
            )
            by_t = {}
            for r in bars:
                by_t.setdefault(r["ticker"], []).append((r["date"], r["c"]))
            for t, rows in by_t.items():
                rows = rows[-6:]
                base = rows[0][1] if rows else None
                series[t] = [{"date": str(d), "value": round((c / base - 1.0) * 100, 3) if base else None}
                             for d, c in rows]
                if rows:
                    as_of = datetime.combine(rows[-1][0], datetime.min.time(), tzinfo=timezone.utc)

        out = []
        for t in SECTOR_ETFS:
            d = dma.get(t)
            out.append({
                "symbol": t,
                "above_50dma": bool(d["above_ma50"]) if d and d["above_ma50"] is not None else None,
                "above_200dma": bool(d["above_ma200"]) if d and d["above_ma200"] is not None else None,
                "series": series.get(t, []),
            })
        degraded = all(len(s["series"]) == 0 for s in out)
        return _envelope(as_of, "provisional", degraded, feed="strip", window=window, sectors=out, count=len(out))


@router.get("/zweig")
async def get_zweig(days: int = Query(60, ge=1, le=6000)):
    """Zweig breadth thrust + four percent model: DISPLAY-ONLY regime context, substitute inputs
    labelled on the payload (R-IV.877(b)). Not a signal, a filter or a gate."""
    return await stable_read.get_zweig(days)


@router.get("/fx")
async def get_fx():
    """DXY + USDJPY latest level, day change, and intraday series."""
    return await stable_read.get_fx()
