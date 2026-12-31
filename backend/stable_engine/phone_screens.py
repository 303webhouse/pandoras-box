"""R-IV.1638(h): the seven swipe screens' reads, and the Home additions build 33 draws (its contract is
C:\\lane-state\\phone-r2\\CONTRACT.md). Built in the same 15-second cycle as the Home read, from the
same in-memory source reads (stable_engine.phone_home._sources), so a screen request is a dict
lookup: no vendor call, no query.

A card whose data does not exist yet is LEFT OUT (key absent): FLOW's movers and prints, VOL's put
markup, exit cost and cheapest-and-dearest are build 35. A card that exists but has nothing now is
{"state": "no_reading", "reason": ...}. Display only throughout.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from stable_engine import phone_levels as pl

OK, STALE, CLOSED, NO_READING = "ok", "stale", "closed", "no_reading"
SECTORS = ("XLK", "XLF", "XLV", "XLY", "XLP", "XLE", "XLI", "XLB", "XLU", "XLRE", "XLC")
SPARK_MAX = 40
TIDE_POINTS = 80


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _nr(reason: str, **extra) -> Dict[str, Any]:
    d = {"state": NO_READING, "reason": reason}
    d.update(extra)
    return d


def _thin(xs: List[Any], n: int = SPARK_MAX) -> List[float]:
    vals = [v for v in (_f(x if not isinstance(x, dict) else x.get("value")) for x in xs or []) if v is not None]
    if len(vals) <= n:
        return [round(v, 4) for v in vals]
    step = (len(vals) - 1) / (n - 1)
    return [round(vals[round(i * step)], 4) for i in range(n)]


def _fut(src, sym) -> Optional[dict]:
    fut = src.get("futures") or {}
    return next((r for r in (fut.get("futures") or []) + (fut.get("etfs") or [])
                 if (r or {}).get("symbol") == sym), None)


def _session(src) -> str:
    ix = src.get("index_strip") or {}
    return ix.get("market_session") or ix.get("session") or "unknown"


# ── FUTURES ──────────────────────────────────────────────────────────────────────────────────

FUT_INDEX = (("ES", "ES=F"), ("NQ", "NQ=F"), ("RTY", "RTY=F"), ("YM", "YM=F"))
FUT_OTHER = (("CL", "CL=F"), ("GC", "GC=F"), ("SI", "SI=F"), ("NG", "NG=F"), ("ZN", "ZN=F"),
             ("BTC", "BTC-USD"), ("HG", "HG=F"))


def _bar_ts(r) -> Optional[datetime]:
    try:
        t = datetime.fromisoformat(str((r or {}).get("bar_ts")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _fut_state(r, now: datetime) -> str:
    """R-IV.1646(c)2: the same rule as Home's tiles, judged as the row is served."""
    from stable_engine import ext_hours
    if _f((r or {}).get("pct")) is None:
        return NO_READING
    return ext_hours.row_state(r.get("symbol"), _bar_ts(r), now)


def futures_screen(src, now: datetime) -> Dict[str, Any]:
    fut = src.get("futures")
    if not isinstance(fut, dict):
        return {"indexes": _nr("no futures read"), "others": _nr("no futures read")}
    idx = []
    for name, sym in FUT_INDEX:
        r = _fut(src, sym) or {}
        lv = r.get("levels") or {}
        idx.append({"symbol": name, "state": _fut_state(r, now), "last": _f(r.get("last")), "pct": _f(r.get("pct")),
                    "night_low": _f(lv.get("overnight_low")), "night_high": _f(lv.get("overnight_high")),
                    "y_low": _f(lv.get("prior_rth_low")), "y_high": _f(lv.get("prior_rth_high")),
                    "close": _f(r.get("base")), "as_of": r.get("bar_ts")})
    oth = []
    for name, sym in FUT_OTHER:
        r = _fut(src, sym) or {}
        oth.append({"symbol": name, "state": _fut_state(r, now), "last": _f(r.get("last")), "pct": _f(r.get("pct")),
                    "spark": _thin(r.get("spark") or []), "as_of": r.get("bar_ts")})
    late = [r.get("minutes_late") for r in (fut.get("futures") or []) if r.get("minutes_late") is not None]
    return {"indexes": {"state": OK, "rows": idx}, "others": {"state": OK, "rows": oth},
            "minutes_late": int(round(max(late))) if late else fut.get("data_delay_minutes")}


# ── FLOW (tide only; movers and prints are build 35) ────────────────────────────────────────

_tide_day: Dict[str, Any] = {"day": None, "calls": [], "puts": [], "last_as_of": None}


def hold_tide(src, today: date) -> None:
    """R-IV.1638(h): the day's own tide readings, held in memory from the same read."""
    td = (src.get("tide") or {})
    t = td.get("tide") or {}
    nc, np_ = _f(t.get("net_call_premium")), _f(t.get("net_put_premium"))
    if _tide_day["day"] != today:
        _tide_day.update(day=today, calls=[], puts=[], last_as_of=None)
    if nc is None or np_ is None or td.get("as_of") == _tide_day["last_as_of"]:
        return
    _tide_day["calls"].append(round(nc))
    _tide_day["puts"].append(round(np_))
    _tide_day["last_as_of"] = td.get("as_of")


def flow_screen(home_tape: Dict[str, Any], tide_rows: Optional[List[dict]] = None,
                stored: Optional[Dict[str, Any]] = None, *, regular: bool = True,
                today: Optional[date] = None, market: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """TIDE and WHO MOVES THE TIDE. `stored` is the newest session's readings from the hub's own
    table (R-IV.1646(d)): outside the session it is that session's close, marked closed; inside it,
    it is the day so far when memory holds less of it, which is what a restart leaves."""
    tide = dict((home_tape or {}).get("tide") or _nr("no tide reading"))
    calls, puts = _tide_day["calls"], _tide_day["puts"]
    if tide.get("state") in (OK, STALE):
        if stored and today is not None and stored.get("day") == today.isoformat() \
                and len(stored["calls"]) > len(calls):
            calls, puts = stored["calls"] + calls[-1:], stored["puts"] + puts[-1:]
        tide["calls"], tide["puts"] = _thin(calls, TIDE_POINTS), _thin(puts, TIDE_POINTS)
        tide.pop("net_means", None)
    elif tide.get("state") == CLOSED and stored:
        from stable_engine.phone_home import tide_word
        nc, np_ = stored["net_call"], stored["net_put"]
        tide = {"state": CLOSED, "word": tide_word(nc, np_), "net": round(nc - np_),
                "calls": _thin(stored["calls"], TIDE_POINTS), "puts": _thin(stored["puts"], TIDE_POINTS),
                "as_of": stored["as_of"], "day": stored["day"]}
    out = {"tide": tide}
    # R-IV.1648: the whole market's movers when they are held, else the flow poller's 20 names.
    held = market or {}
    mv = held.get("movers")
    if mv is None:
        mv = movers_block(tide_rows)
        if mv is not None and not regular:
            mv["state"] = CLOSED
    if mv is not None:
        out["movers"] = mv
    if held.get("prints"):
        out["prints"] = held["prints"]
    return out


def movers_block(tide_rows: Optional[List[dict]]) -> Optional[Dict[str, Any]]:
    """WHO MOVES THE TIDE (R-IV.1638(i)5): five most bullish and five most bearish of the flow
    poller's fixed public universe by net bought premium. Left out (None) until a row carries the
    new net field -- the column fills from the first poll after the deploy. Rule (h): the universe
    is the poller's allowlist; positions are never read."""
    if not tide_rows:
        return None
    from jobs.uw_flow_poller import tide_leaders
    t = tide_leaders(tide_rows, n=5)
    if not t.get("covers"):
        return None
    conv = lambda rows: [{"symbol": r["ticker"], "net": round(r["net_m"] * 1e6)} for r in rows]  # noqa: E731
    return {"state": OK, "up": conv(t.get("bullish") or []), "down": conv(t.get("bearish") or []),
            "universe": t["covers"]}


# ── SECTORS ──────────────────────────────────────────────────────────────────────────────────

LEADS = {"RSP/SPY": "equal", "IWM/SPY": "small", "XLY/XLP": "spenders", "SMH/SPY": "chips",
         "COPPER/GOLD": "copper"}


def breadth_block(src) -> Dict[str, Any]:
    br = src.get("breadth") or {}
    b = br.get("breadth") or {}
    if _f(b.get("pct_above_50dma")) is None:
        return _nr("no breadth reading")
    return {"state": STALE if br.get("flatline") else OK, "d20": _f(b.get("pct_above_20dma")),
            "d50": _f(b.get("pct_above_50dma")), "d200": _f(b.get("pct_above_200dma")),
            "date": br.get("metrics_date"), "as_of": br.get("as_of")}


def sectors_screen(src, home_tape) -> Dict[str, Any]:
    from stable_engine import phone_daily as pd_
    sec = (home_tape or {}).get("sectors") or {}
    held = (src.get("daily") or {}).get("closes") or {}
    side = pd_.vs_spy(held) if held else {}
    if sec.get("state") == OK:
        # Outside the session these are the last session's moves: said, not implied.
        today = {"state": OK if _session(src) == "regular" else CLOSED, "spy": {"pct": sec.get("spy")},
                 "rows": [{"symbol": r["symbol"], "pct": r["pct"],
                           "vs_spy_20d": (side.get(r["symbol"]) or {}).get("side")}
                          for r in sec.get("rows") or []], "as_of": sec.get("as_of")}
    else:
        today = {"state": sec.get("state_hint") or sec.get("state") or NO_READING}
    out = {"today": today, "above": breadth_block(src)}
    held_leads = pd_.leads(held) if held else []
    if held_leads:
        out["leads"] = {"state": OK, "rows": held_leads}
        return out
    lead = ((src.get("sections") or {}).get("leadership") or {})
    if lead.get("available"):
        rows = [{"key": LEADS[r["name"]], "value": _f(r.get("change_pct"))}
                for r in lead.get("rows") or [] if r.get("name") in LEADS and r.get("available")]
        if rows:
            out["leads"] = {"state": OK, "rows": rows}
    return out


# ── RATES ────────────────────────────────────────────────────────────────────────────────────

def rates_screen(src, tiles, now: Optional[datetime] = None) -> Dict[str, Any]:
    from stable_engine import phone_daily as pd_
    from stable_engine.phone_home import currency_now, fx_row
    yc = src.get("yields") or {}
    by = {t.get("tenor"): t for t in yc.get("tenors") or []}
    live = src.get("live_yields") or {}
    held = (src.get("daily") or {}).get("closes") or {}
    size = pd_.sizes(held) if held else {}
    secs = src.get("sections") or {}
    moves = secs.get("moves") or {}

    def fred(k, name):
        """A FRED daily figure with its own newest daily change (never a live level beside it)."""
        t = by.get(k)
        if not t or _f(t.get("level_pct")) is None:
            return _nr("no %s yield" % k)
        return {"state": OK, "pct": round(_f(t["level_pct"]), 3), "change_bp": _f(t.get("change_bp")),
                "ud": (moves.get(name) or {}).get("ud"), "as_of": t.get("as_of")}

    def level(k):
        """The curve's newest level: the live index where one measures the same thing as FRED (the
        5, 10 and 30-year). The 3-month index is a discount rate, not a yield, so 3M stays FRED's."""
        got = live.get(k) or {}
        return _f(got.get("pct")) if _f(got.get("pct")) is not None else _f(by[k].get("level_pct"))

    tile = {t.get("key"): t for t in tiles or []}
    tnx, thirty = tile.get("tnx") or {}, live.get("30Y")
    out = {"ten": ({"state": tnx.get("state"), "pct": _f(tnx.get("last")), "change_bp": tnx.get("change_bp"),
                    "ud": tnx.get("ud"), "approx": bool(tnx.get("approx")), "as_of": tnx.get("as_of")}
                   if _f(tnx.get("last")) is not None else fred("10Y", "ten")),
           "two": fred("2Y", "two"),
           "thirty": (dict(thirty, ud=pd_.in_usual_days(thirty.get("change_bp"), size.get("30Y")))
                      if thirty else fred("30Y", "thirty")),
           "curve": ({"state": OK, "tenors": [{"tenor": k, "today": level(k),
                                               "month_ago": _f(by[k].get("month_ago_pct"))}
                                              for k in ("3M", "2Y", "5Y", "10Y", "30Y") if k in by]}
                     if by else _nr("no yield curve"))}
    s = (yc.get("spreads") or {}).get("2s10s") or {}
    if _f(s.get("bp")) is not None:
        bp = _f(s["bp"])
        out["s2s10"] = {"state": OK, "bp": bp,
                        "word": "inverted" if bp < 0 else "flat" if bp < 25 else "steep",
                        "ud": (moves.get("s2s10") or {}).get("ud"), "as_of": s.get("as_of")}
    cr = secs.get("credit") or {}
    if cr.get("available"):
        out["credit"] = {"state": OK, "bp": _f(cr.get("bp")), "change_20d_bp": _f(cr.get("change_20d_bp")),
                         "ud": (moves.get("credit") or {}).get("ud"), "as_of": cr.get("as_of")}
    for r in (secs.get("rates") or {}).get("rows") or []:
        key = {"real_10y": "real", "breakeven_10y": "breakeven"}.get(r.get("key"))
        if key and r.get("available"):
            out[key] = {"state": OK, "pct": _f(r.get("pct")), "change_20d_bp": _f(r.get("change_20d_bp")),
                        "ud": (moves.get(key) or {}).get("ud"), "as_of": r.get("as_of")}
    d = tile.get("dxy") or {}
    if d:
        out["dollar"] = {"state": d.get("state"), "last": d.get("last"), "pct": d.get("pct"), "ud": d.get("ud"),
                         "as_of": d.get("as_of")}
    now = now or datetime.now(timezone.utc)
    jpy, state = fx_row(src.get("fx"), "USDJPY", now)
    own = (src.get("currencies") or {}).get("USDJPY")
    night = None if state == OK else currency_now(own, now)
    if night:                                           # R-IV.1680: outside the session the yen's own newest bar
        pct = _f(own.get("pct"))
        out["yen"] = {"state": OK, "last": night["last"], "pct": pct, "ud": pd_.in_usual_days(pct, size.get("JPY")),
                      "as_of": night["as_of"]}
    elif jpy:
        out["yen"] = {"state": state, "last": _f(jpy["level"]), "pct": _f(jpy.get("day_change_pct")),
                      "ud": pd_.in_usual_days(jpy.get("day_change_pct"), size.get("JPY")),
                      "as_of": jpy.get("as_of")}
    g = tile.get("gold") or {}
    if g:
        out["gold"] = {"state": g.get("state"), "last": g.get("last"), "pct": g.get("pct"), "ud": g.get("ud"),
                       "as_of": g.get("as_of")}
    return out


# ── VOL (premium and curve; EXIT COST, PUT MARKUP and CHEAPEST AND DEAREST are build 35) ─────

#: EXIT COST is read from five-minute slots every five minutes; older than this it is stale.
EXIT_FRESH_S = 15 * 60


def _sessions_behind(session_iso: Any, now: datetime) -> Optional[int]:
    """How many sessions a once-a-day card is behind the newest settled one. None: unknown."""
    from datetime import date
    from stable_engine.market_calendar import last_settled_session, trading_days_between
    try:
        d, last = date.fromisoformat(str(session_iso)[:10]), last_settled_session(now)
        return 0 if d >= last else trading_days_between(d, last)
    except Exception:                                               # noqa: BLE001
        return None


def exit_cost_card(src, now: datetime) -> Dict[str, Any]:
    """{state, value (times normal), notable, as_of}. Outside the session it is closed."""
    c = src.get("vol_exit")
    if not isinstance(c, dict):
        return _nr("exit cost was not read")
    v = _f(c.get("value"))
    if c.get("state") != OK or v is None:
        return _nr(c.get("reason") or "no exit cost")
    state = CLOSED
    if _session(src) == "regular":
        try:
            age = (now - datetime.fromisoformat(str(c.get("as_of")))).total_seconds()
        except (TypeError, ValueError):
            age = None
        state = OK if age is not None and age <= EXIT_FRESH_S else STALE
    return {"state": state, "value": v, "notable": bool(c.get("notable")), "as_of": c.get("as_of")}


def _daily_state(session_iso: Any, now: datetime) -> str:
    """A once-a-day card is current through the session after its own: the next one is written
    after that session's close."""
    behind = _sessions_behind(session_iso, now)
    return OK if behind is not None and behind <= 1 else STALE


def put_markup_card(src, now: datetime) -> Dict[str, Any]:
    """{state, value (volatility points), usual, as_of}: the newest stored daily reading."""
    c = src.get("vol_markup")
    if not isinstance(c, dict):
        return _nr("no put markup is stored yet")
    v = _f(c.get("value"))
    if c.get("state") != OK or v is None:
        return _nr(c.get("reason") or "no put markup")
    return {"state": _daily_state(c.get("stored_for") or c.get("session"), now), "value": v,
            "usual": _f(c.get("usual")), "as_of": c.get("as_of")}


def cheap_dear_card(src, now: datetime) -> Dict[str, Any]:
    """{state, universe, cheap, dear}, each row {symbol, pct, earnings}. The names come from the
    fixed PUBLIC universe only (services.read_only.phone_vol); nothing else is passed on."""
    c = src.get("vol_cd")
    if not isinstance(c, dict):
        return _nr("the list was not read", universe=0, cheap=[], dear=[])
    rows = {side: [{"symbol": r.get("symbol"), "pct": _f(r.get("pct")), "earnings": r.get("earnings")}
                   for r in c.get(side) or [] if r.get("symbol") and _f(r.get("pct")) is not None]
            for side in ("cheap", "dear")}
    if c.get("state") != OK or not (rows["cheap"] and rows["dear"]):
        return _nr(c.get("reason") or "no list", universe=c.get("universe") or 0, cheap=[], dear=[])
    return {"state": _daily_state(c.get("session"), now), "universe": c.get("universe"),
            "as_of": c.get("as_of"), **rows}


def vol_screen(src, calls, now: Optional[datetime] = None) -> Dict[str, Any]:
    fp = src.get("premium") or {}
    prem = (calls or {}).get("premium") or {}
    rows = []
    for g in fp.get("gaps") or []:
        sym = g.get("symbol") or g.get("ticker")
        if sym in ("SPY", "QQQ", "IWM"):
            # R-IV.1649(c)3: Yahoo has given ^RVX no value since at least 12-04. IWM's row is left out
            # while that lasts and comes back by itself; SPY's and QQQ's still say "no reading".
            if sym == "IWM" and _f(g.get("implied")) is None:
                continue
            rows.append({"symbol": sym, "state": OK if _f(g.get("implied")) is not None else NO_READING,
                         "implied": _f(g.get("implied")), "realized": _f(g.get("realized"))})
    out = {"premium": ({"state": prem.get("state", OK), "word": prem.get("word"), "rows": rows}
                       if rows else _nr("no premium rows"))}
    cv = fp.get("curve") or {}
    pts = [{"tenor": t, "value": _f(v)} for t, v in zip(cv.get("tenors") or [], cv.get("values") or [])
           if _f(v) is not None]
    out["curve"] = {"state": OK, "points": pts} if pts else _nr("no VIX curve")
    if now is not None:
        out["exit_cost"] = exit_cost_card(src, now)
        out["put_markup"] = put_markup_card(src, now)
        out["cheap_dear"] = cheap_dear_card(src, now)
    return out


# ── LEVELS and the open map ──────────────────────────────────────────────────────────────────

def levels_rows(src, now: datetime) -> List[Dict[str, Any]]:
    from stable_engine import ext_hours
    li = src.get("levels_in") or {}
    try:
        session = ext_hours.base_session(now)
    except Exception:                                               # noqa: BLE001
        return [_nr("the market calendar cannot name yesterday", symbol=s) for s in pl.FUT_OF]
    in_session = _session(src) == "regular"
    ix = src.get("index_strip") or {}
    ol = src.get("overnight") or {}
    rows = []
    for sym, fsym in pl.FUT_OF.items():
        live = None
        if in_session:
            r = next((x for x in ix.get("indices") or [] if x.get("symbol") == sym), None)
            live = _f((r or {}).get("extra"))
        else:
            ln = next((x for x in ol.get("lines") or [] if x.get("symbol") == sym), None)
            if ln and ln.get("state") == OK:
                live = _f(ln.get("last"))
        fr = _fut(src, fsym)
        row = pl.level_row(sym, now=now, session=session, in_session=in_session,
                           bars=(li.get("bars") or {}).get(sym) or [],
                           etf_lv=ext_hours.etf_levels_for(sym),
                           events=(li.get("pythia") or {}).get(sym) or [],
                           fut_row=fr, live_price=live)
        if row.get("state") == OK and live is None and row.get("now") is not None:
            # "now" came from the future's percent, so it is only as current as that future: late
            # or closed is said, with the bar's own time (the R-IV.1646(c)2 rule).
            st = _fut_state(fr, now)
            if st != OK:
                row.update(state=st, as_of=(fr or {}).get("bar_ts"))
        # R-IV.1674, 1676(f): how busy today is for this hour, and where the last five days settled.
        if in_session and (src.get("volume") or {}).get(sym) is not None:
            row["volume_x"] = src["volume"][sym]
        days = pl.value_days((li.get("pythia") or {}).get(sym) or [], session)
        if days:
            row["value_days"] = days
        rows.append(row)
    return rows


def open_map(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    spy = next((r for r in rows if r.get("symbol") == "SPY"), None)
    if not spy or spy.get("state") not in (OK, STALE, CLOSED):
        return _nr((spy or {}).get("reason") or "no SPY levels")
    keep = ("state", "word", "y_low", "y_high", "val", "vah", "poc", "close", "now", "on_low",
            "on_high", "on_mid", "as_of", "y_date", "value_late", "value_as_of")
    return {k: spy.get(k) for k in keep}


# ── NEXT ─────────────────────────────────────────────────────────────────────────────────────

def _sessions_after(d: date, n: int) -> List[date]:
    from stable_engine import market_calendar as mc
    out, cur = [], d
    while len(out) < n:
        cur = cur + timedelta(days=1)
        try:
            if mc.is_trading_day_or_none(cur):
                out.append(cur)
        except Exception:                                           # noqa: BLE001
            break
        if (cur - d).days > 30:
            break
    return out


def next_screen(src, home_next: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    from stable_engine import market_calendar as mc
    li = src.get("levels_in") or {}
    term = li.get("term") or {}
    asof = term.get("session_date")
    out: Dict[str, Any] = {}
    events = {e["date"] for e in (home_next or {}).get("events") or []}
    if isinstance(asof, date):
        sess = _sessions_after(asof, pl.NEXT_N)
        bars = pl.session_bars(term.get("rows") or [], asof, sess)
        flags = pl.notable_flags([b["size_pct"] for b in bars])
        out["days"] = []
        for b, fl in zip(bars, flags):
            span = [s for s in sess if b["date"] <= s <= (b["joint_to"] or b["date"])]
            row = {"date": b["date"].isoformat(), "size_pct": b["size_pct"],
                   "kind": "half_day" if any(mc.early_close_time(s) for s in span) else "normal",
                   "notable": fl, "event": any(s.isoformat() in events for s in span)}
            if b["joint_to"] is not None:
                row["joint_to"] = b["joint_to"].isoformat()
            out["days"].append(row)
        out["asof"] = asof.isoformat()
    out["dates"] = next_dates(home_next, now)
    # R-IV.1646(d): a dated row carries its own session's cost. A session inside a joint bar has
    # no figure of its own, so its row has none either: the joint figure is for two sessions.
    own = {r["date"]: r for r in out.get("days") or [] if not r.get("joint_to")}
    for r in out["dates"]:
        d = own.get(r["date"])
        if d and d.get("size_pct") is not None:
            r["size_pct"], r["notable"] = d["size_pct"], d["notable"]
    if (src.get("reports") or {}).get("rows"):              # R-IV.1674; a fortnight without a large one has no card
        out["reports"] = src["reports"]
    return out


def next_dates(home_next: Dict[str, Any], now: datetime, n: int = 5) -> List[Dict[str, Any]]:
    """Half days and closed days in the next 30 days, and the reports, soonest first. What is over
    gives up its place: a half day once it has closed, a morning report from noon ET (they are out
    by 10:00). The Fed's two are afternoon items and stay for the day."""
    from stable_engine import market_calendar as mc
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    today = now.astimezone(et).date()
    rows = []
    for i in range(0, 31):
        d = today + timedelta(days=i)
        try:
            if d.weekday() < 5 and mc.is_market_holiday(d):
                rows.append({"date": d.isoformat(), "kind": "closed"})
            elif mc.early_close_time(d):
                close_at = datetime.combine(d, mc.early_close_time(d), tzinfo=et)
                if now < close_at:
                    rows.append({"date": d.isoformat(), "kind": "half_day", "close_at": close_at.isoformat()})
        except Exception:                                           # noqa: BLE001
            break
    # Two reports on one morning are one row ("GDP, PCE"), so they cannot push a date off the list.
    by_day: Dict[str, List[str]] = {}
    for e in (home_next or {}).get("events") or []:
        by_day.setdefault(e["date"], []).append(e["label"])
    afternoon = now.astimezone(et).hour >= 12
    for d, labels in by_day.items():
        if d == today.isoformat() and afternoon:
            labels = [x for x in labels if x.startswith(("FOMC", "Fed "))]
        labels = sorted(dict.fromkeys(labels), key=lambda x: x.startswith("FOMC"))   # its hour goes last
        if labels:
            rows.append({"date": d, "kind": "report", "label": ", ".join(labels)})
    op = (home_next or {}).get("opex") or {}
    if op.get("state") == OK:
        rows.append({"date": op["date"], "kind": "report", "label": "OpEx"})
    rows.sort(key=lambda r: r["date"])
    seen, out = set(), []
    for r in rows:
        k = (r["date"], r.get("label") or r["kind"])
        if k not in seen and r["date"] >= today.isoformat():
            seen.add(k)
            out.append(r)
    return out[:n]


# ── WORLD (Home, outside the session) ────────────────────────────────────────────────────────

WORLD_NAME = {"^N225": ("NIKKEI", "Tokyo"), "^HSI": ("H.SENG", "Hong Kong"), "^GDAXI": ("DAX", "Frankfurt"),
              "^FTSE": ("FTSE", "London"), "^STOXX50E": ("STOXX", "Europe")}


def world_block(src) -> Dict[str, Any]:
    w = src.get("world") or {}
    rows = []
    for ln in w.get("lines") or []:
        nm = WORLD_NAME.get(ln.get("symbol"))
        if nm and _f(ln.get("pct")) is not None:
            rows.append({"name": nm[0], "city": nm[1], "pct": _f(ln["pct"]), "open": ln.get("status") == "open",
                         "state": STALE if ln.get("state") == "stale" else OK})
    return {"state": OK, "rows": rows, "as_of": w.get("as_of")} if rows else _nr("no world markets read")


# ── WHEN SOMETHING BIG MOVES (R-IV.1638(g)) ─────────────────────────────────────────────────

ALARM_ON = {"regular": 2.5, "other": 1.5}
ALARM_OFF = {"regular": 2.0, "other": 1.2}
ALARM_PCT = 4.0
_alarm: Dict[str, Any] = {"on": False, "run_on": 0, "run_off": 0, "session": None}


def alarm_decide(session: str, pct: Optional[float], ud: Optional[float]) -> bool:
    """ON at 2.5 usual days in the session (1.5 outside) or 4% whatever a usual day is, two reads
    running; OFF under 2.0 (1.2), two reads running, and at every session change."""
    kind = "regular" if session == "regular" else "other"
    if _alarm["session"] != session:
        _alarm.update(on=False, run_on=0, run_off=0, session=session)
    big = (ud is not None and abs(ud) >= ALARM_ON[kind]) or (pct is not None and abs(pct) >= ALARM_PCT)
    small = (ud is None or abs(ud) < ALARM_OFF[kind]) and (pct is None or abs(pct) < ALARM_PCT)
    if not _alarm["on"]:
        _alarm["run_on"] = _alarm["run_on"] + 1 if big else 0
        if _alarm["run_on"] >= 2:
            _alarm.update(on=True, run_off=0)
    else:
        _alarm["run_off"] = _alarm["run_off"] + 1 if small else 0
        if _alarm["run_off"] >= 2:
            _alarm.update(on=False, run_on=0)
    return _alarm["on"]


def bonds_word(pct: Optional[float], ch: Optional[float]) -> Optional[str]:
    """Bonds beside a big move in stocks, from the 30-year yield (it falls when bonds rise). The up
    day has its own words (R-IV.1648): on it "FALLING TOO" was said while stocks were rising."""
    if ch is None:
        return None
    if abs(ch) < 1.0:
        return "FLAT"
    if (pct or 0) < 0:
        return "CUSHION" if ch < 0 else "FALLING TOO"
    return "RISING TOO" if ch < 0 else "FALLING"


def alarm_block(src, tiles, home_tape) -> Dict[str, Any]:
    session = _session(src)
    t = next((x for x in tiles or [] if x.get("key") == "spx"), {}) or {}
    # R-IV.1646(c)4: a late or closed tile is no evidence of a move happening now. It counts as a
    # missing reading does: it never switches the alarm on, and two of them running switch it off.
    live = t.get("state") in (None, OK)
    pct, ud = (_f(t.get("pct")), _f(t.get("ud"))) if live else (None, None)
    on = alarm_decide(session, pct, ud)
    if not on:
        return {"on": False}
    vix = next((x for x in tiles or [] if x.get("key") == "vix"), {}) or {}
    ratio = _f(vix.get("curve_ratio"))
    sec = ((home_tape or {}).get("sectors") or {}).get("rows") or []
    up = sum(1 for r in sec if (r.get("pct") or 0) >= 0.5)
    down = sum(1 for r in sec if (r.get("pct") or 0) <= -0.5)
    same = max(up, down)
    # R-IV.1646(d): the 30-year against yesterday's close, like the S&P beside it. The yield box's
    # own change_bp is since this morning's first bar, so a gap at the open would not have counted.
    b30 = (src.get("live_yields") or {}).get("30Y") or {}
    if _f(b30.get("change_bp")) is None:
        b30 = ((((src.get("yields") or {}).get("intraday") or {}).get("tenors") or {}).get("30Y") or {})
    ch = _f(b30.get("change_bp"))
    return {"on": True, "side": "down" if (pct or 0) < 0 else "up",
            "what": "ES" if t.get("symbol") == "ES=F" or (session != "regular" and not t.get("symbol"))
                    else "S&P", "pct": pct,
            "usual_x": None if ud is None else round(abs(ud), 1),
            "curve": {"ratio": ratio, "word": None if ratio is None else ("STRESS" if ratio >= 1.0 else "CALM")},
            "sectors": {"word": "ONE TRADE" if same >= 10 else "MIXED", "same_way": same, "of": len(sec)},
            # The 30-year yield falling is long Treasuries rising (no 20-year ETF is read).
            "bonds": {"word": bonds_word(pct, ch), "yield_30y_change_bp": ch}}


def reset_for_tests() -> None:
    _tide_day.update(day=None, calls=[], puts=[], last_as_of=None)
    _alarm.update(on=False, run_on=0, run_off=0, session=None)
