"""Read-only real-time quote accessor.

Wraps UW's /stock-state (live spot + OHLCV + tape_time) and /info (avg
volume, etc.) into the canonical hub_get_quote envelope.

UW does not expose a dedicated 52-week-stats endpoint — 52w high/low are
computed best-effort from /ohlc/1d (1-year daily bars). If that call fails
the 52w fields are returned as None; the rest of the quote is still valid.

Staleness rule: if the UW tape_time is more than 5 minutes old during
regular market hours, the quote is flagged status="stale". UW errors map
to status="unavailable", with `error` saying in words which negative it was.

R-IV.1686: every read here carries the tool's own tag, `hub_quote`. They were the last reads in
the hub without one, so they shared the 200 calls a day (50 outside the session) that the governor
leaves to unnamed code: about 66 quotes at three calls each. On Wed 2026-12-30, a blind-pick day,
the tool stopped before 20:11Z at 200 of 200 while UW itself answered everybody else.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from integrations.uw_api import _uw_request
from integrations.uw_governor import (ACCOUNT_EXHAUSTED, BREAKER_TRIPPED, CIRCUIT_OPEN, QUOTA_EXCEEDED,
                                      RATE_LIMITED, is_unavailable)

logger = logging.getLogger(__name__)


STALE_THRESHOLD_SECONDS = 5 * 60
CALLER = "hub_quote"                   # uw_governor.FOREIGN_RESERVE_QUOTAS
SLOW_FOR = timedelta(hours=1)          # the 30-day volume and the 52-week range hardly move in an hour
ROWS_FOR = timedelta(minutes=5)        # daily bars, as long as uw_api's own `ohlc` cache holds them
_slow: Dict[Tuple[str, str], Tuple[datetime, Any]] = {}


def why_unavailable(resp: Any) -> str:
    """In words, why there is no quote. "UW did not return data" was said of a call that never left the
    hub, and two chats went looking for an outage at the vendor."""
    if is_unavailable(resp):
        said = {QUOTA_EXCEEDED: "the hub's OWN daily allowance for quotes is used up (%s); it starts over at "
                                "20:00 ET. Unusual Whales was not asked" % (resp.detail or "?"),
                BREAKER_TRIPPED: "the Unusual Whales account has reached its daily limit; it starts over at 20:00 ET",
                ACCOUNT_EXHAUSTED: "the Unusual Whales account is near its daily limit; it starts over at 20:00 ET",
                RATE_LIMITED: "Unusual Whales refused the call (too many at once); try again in a minute",
                CIRCUIT_OPEN: "calls to Unusual Whales are paused for a moment after repeated errors"}
        return said.get(resp.reason, "the call was not made (%s)" % resp.reason)
    return "UW /stock-state did not return data."


def _keep(tkr: str, what: str, value: Any) -> None:
    if len(_slow) > 2000:
        _slow.clear()
    _slow[(tkr, what)] = (datetime.now(timezone.utc), value)


def _kept(tkr: str, what: str, how_long: timedelta) -> Any:
    at, value = _slow.get((tkr, what), (None, None))
    return value if at is not None and datetime.now(timezone.utc) - at < how_long else None


async def _held(tkr: str, what: str, read) -> Any:
    """`read()` for a slow fact, kept an hour a ticker. An answer without the fact is not kept."""
    value = _kept(tkr, what, SLOW_FOR)
    if value is None:
        value = await read()
        if value is not None:
            _keep(tkr, what, value)
    return value


def reset_for_tests() -> None:
    _slow.clear()


def _to_float(value: Any) -> Optional[float]:
    """UW returns numeric values as strings. Parse defensively."""
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _to_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        try:
            return int(float(value))
        except (ValueError, TypeError):
            return None


def _normalize_market_state(uw_market_time: Optional[str]) -> str:
    """Map UW's market_time to the canonical hub_get_quote market_state enum.

    UW values seen: "premarket", "regular", "postmarket", "overnight", and sometimes
    "closed". We surface them as: pre_market | open | post_market | overnight | closed.
    UW's "overnight" is MAPPED like the others (R-IV.1611(c)4), not passed through as a raw
    lower-cased value outside the documented set.
    """
    if not uw_market_time:
        return "closed"
    mapping = {
        "premarket": "pre_market",
        "regular": "open",
        "postmarket": "post_market",
        "overnight": "overnight",
        "closed": "closed",
        "halted": "halted",
    }
    return mapping.get(uw_market_time.lower(), uw_market_time.lower())


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


async def _compute_52w(ticker: str) -> Dict[str, Optional[float]]:
    """Best-effort 52-week high/low from /ohlc/1d. Returns {None, None} on failure."""
    try:
        today = datetime.now(timezone.utc).date()
        start = today - timedelta(days=380)  # ~53 weeks of calendar to be safe
        path = f"/api/stock/{ticker.upper()}/ohlc/1d"
        resp = await _uw_request(
            path,
            params={"date_from": start.isoformat(), "date_to": today.isoformat()},
            caller=CALLER,
        )
        if not resp or "data" not in resp:
            return {"high": None, "low": None}
        bars = resp["data"]
        if not isinstance(bars, list) or not bars:
            return {"high": None, "low": None}

        cutoff = today - timedelta(days=365)
        highs: list[float] = []
        lows: list[float] = []
        recent = []                        # the last ten days' rows: `_regular_closes` needs no second read
        for bar in bars:
            # Build 22 (R-IV.1611(g)1). REGULAR-SESSION ROWS ONLY: UW's daily rows carry a session
            # tag in `market_time` ('r' regular, 'pr' pre, 'po' post), and a pre- or post-market
            # print is not a 52-week high or low. An untagged row cannot be shown to be regular,
            # so it is left out. THE CUTOFF ALWAYS APPLIES: this loop used to read the date from
            # `market_time` FIRST -- that field is the session tag, so the parse failed and the
            # 365-day cutoff was skipped for every tagged row. The date now comes only from the
            # date fields, and a row without a readable date is left out rather than let in.
            if not isinstance(bar, dict) or str(bar.get("market_time") or "").lower() != "r":
                continue
            ts_raw = bar.get("date") or bar.get("start_time")
            try:
                bar_date = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).date() if ts_raw else None
            except (ValueError, TypeError):
                bar_date = None
            if bar_date is None or bar_date < cutoff:
                continue
            if bar_date >= today - timedelta(days=10):
                recent.append(bar)
            h = _to_float(bar.get("high"))
            l = _to_float(bar.get("low"))
            if h is not None:
                highs.append(h)
            if l is not None:
                lows.append(l)
        if recent:
            _keep(ticker.upper(), "rows", recent)
        return {
            "high": max(highs) if highs else None,
            "low": min(lows) if lows else None,
        }
    except Exception as exc:
        logger.warning("52w calc failed for %s: %s", ticker, exc)
        return {"high": None, "low": None}


# ── Build 11 (R-IV.1595(b)): labels that cannot be misread after the close ─────────────────
#
# UW's /stock-state fields change meaning with the session. After 16:00 ET (and all weekend)
# `close` is the post-market last trade and `prev_close` is TODAY's regular close, so `spot`,
# `prior_close` and `pct_change` read as "the price, yesterday's close, the day's change" while
# holding "the post-market last, today's close, the post-market move". On Sat 12-05 that showed
# IBIT -9.6% with market_state "post_market". The new fields say which is which, with dates.

#: The deprecated names, served one more release with what replaces each.
DEPRECATED_FIELDS = {
    "spot": "use last_price (with last_price_session and last_trade_at)",
    "prior_close": ("use regular_close / previous_regular_close: after 16:00 ET and on weekends "
                    "UW rolls prior_close forward to that day's regular close"),
    "pct_change": ("use day_change_pct (regular close vs the previous regular close) or "
                   "extended_change_pct (last price vs the regular close)"),
}

def _et(dt: datetime) -> datetime:
    from stable_engine.market_calendar import MARKET_TZ
    return dt.astimezone(MARKET_TZ)


def calendar_market_state(now: Optional[datetime] = None) -> Dict[str, Any]:
    """`market_state` from the hub's OWN calendar, with `next_open` when not open.

    THE session calendar (`sessions.session_at`, R-IV.1611(c)) in this tool's words:
    pre_market 04:00-09:30 ET, open 09:30 to the close (13:00 on a half day), post_market the
    close to 20:00, overnight 21:00-04:00 ET when the date it leads into trades, closed
    otherwise -- 20:00-21:00, weekends and holidays, which UW's own market_time does not say
    (it read "postmarket" on a Saturday)."""
    from datetime import time as _time
    from stable_engine import market_calendar as cal
    from stable_engine import sessions

    instant = now or datetime.now(timezone.utc)
    n = _et(instant)
    d, t = n.date(), n.time().replace(tzinfo=None)
    close = cal.session_close(d)
    # Past the calendar's horizon session_at answers None; this tool has no "unknown" state,
    # so it reads closed there (calendar_health warns 60 days before that can happen).
    state = _STATE_OF_SESSION.get(sessions.session_at(instant), "closed")

    next_open = None
    if state != "open":
        day = d if (close is not None and t < _time(9, 30)) else cal.next_trading_day(d)
        next_open = datetime.combine(day, _time(9, 30), tzinfo=cal.MARKET_TZ).isoformat()
    return {"market_state": state, "next_open": next_open}


_STATE_OF_SESSION = {"regular": "open", "pre_market": "pre_market",
                     "after_hours": "post_market", "overnight": "overnight", "closed": "closed"}
_TRADE_SESSION = {"regular": "regular", "pre_market": "pre", "after_hours": "post",
                  "overnight": "overnight", "closed": "closed"}


def _session_of(ts: Optional[datetime]) -> Optional[str]:
    """pre / regular / post / overnight / closed for a trade at `ts`, by THE session calendar.

    It used to read the ET clock on the trade's own date, so a 22:00 trade was "post" and a
    02:00 trade "pre" (R-IV.1611(c)4). None only when there is no trade time."""
    if ts is None:
        return None
    from stable_engine import sessions

    return _TRADE_SESSION.get(sessions.session_at(ts), "closed")


async def _regular_closes(tkr: str, now: Optional[datetime] = None, caller: str = "ohlc_quote") -> Dict[str, Any]:
    """The two most recent COMPLETED regular sessions, from UW's /ohlc/1d bars tagged 'r'.

    COMPLETED by the hub calendar (`last_settled_session`): during a session, today's 'r' bar
    is in progress and is not a close. Same fetch and cache key as `_get_regular_session_change`
    (no caller is part of that key), so a ticker that path has just read costs nothing here. The
    quote tool passes its OWN tag: `ohlc_quote` pays for the changes on every screen, and stood at
    84% of its allowance on 2026-12-30 (R-IV.1686). Rows of a year just read for the 52-week range
    serve here too."""
    from integrations.uw_api import get_ohlc
    from stable_engine.market_calendar import last_settled_session

    out = {"regular_close": None, "regular_close_date": None,
           "previous_regular_close": None, "previous_regular_close_date": None}
    try:
        bars = (_kept(tkr, "rows", ROWS_FOR)
                or await get_ohlc(tkr, "1d", lookback_days=10, caller=caller))
        edge = last_settled_session(now).isoformat()
    except Exception as exc:  # noqa: BLE001 -- labels are best-effort; the quote still answers
        logger.warning("quote(%s): regular-session closes unavailable: %s", tkr, type(exc).__name__)
        return out
    if not bars or not isinstance(bars, list):
        return out
    regular = []
    for b in bars:
        if not isinstance(b, dict) or (b.get("market_time") or "").lower() != "r":
            continue
        d = str(b.get("date") or b.get("start_time") or "")[:10]
        c = _to_float(b.get("close"))
        if d and c is not None and d <= edge:
            regular.append((d, c))
    regular.sort()
    if regular:
        out["regular_close_date"], out["regular_close"] = regular[-1]
    if len(regular) >= 2:
        out["previous_regular_close_date"], out["previous_regular_close"] = regular[-2]
    return out


def _pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b in (None, 0):
        return None
    return round((a - b) / b * 100, 4)


async def session_labels(tkr: str, last_price: Optional[float], tape_time: Optional[str],
                         now: Optional[datetime] = None) -> Dict[str, Any]:
    """The build 11 fields, computed beside the old ones."""
    cal_state = calendar_market_state(now)
    closes = await _regular_closes(tkr, now, caller=CALLER)
    ts = _parse_iso(tape_time)
    labels = {
        "last_price": last_price,
        "last_price_session": _session_of(ts),
        "last_trade_at": tape_time,
        **closes,
        "day_change_pct": _pct(closes["regular_close"], closes["previous_regular_close"]),
        # Null during the regular session: then the last price IS the session, not an extension.
        "extended_change_pct": (None if cal_state["market_state"] == "open"
                                else _pct(last_price, closes["regular_close"])),
        **cal_state,
    }
    return labels


async def get_quote(ticker: str, with_sessions: bool = False) -> Optional[Dict[str, Any]]:
    """Return real-time quote envelope, or a status='unavailable' shell on error.

    Always returns a dict with the canonical schema (never None) so the
    MCP tool layer can wrap it consistently. Errors surface as status fields.

    with_sessions (build 11): add the session labels -- last_price with its session and time,
    regular_close and previous_regular_close with their dates, day_change_pct and
    extended_change_pct, market_state and next_open from the hub calendar (UW's own value is
    kept as uw_market_state), and `deprecated` naming what replaces spot / prior_close /
    pct_change. OFF by default: portfolio.py and spot_price.py read only `spot`, and the labels
    cost a bar fetch they do not need. hub_get_quote asks for it.
    """
    if not ticker or not isinstance(ticker, str):
        return None

    tkr = ticker.strip().upper()
    base_shell = {
        "ticker": tkr,
        "spot": None,
        "prior_close": None,
        "open": None,
        "high": None,
        "low": None,
        "volume": None,
        "avg_volume_30d": None,
        "pct_change": None,
        "wk52_high": None,
        "wk52_low": None,
        "market_state": "closed",
        "source": "UW",
        "uw_timestamp": None,
        "status": "unavailable",
    }

    if with_sessions:
        # The hub's own calendar knows whether the market is open without UW. "closed" stood here at
        # 15:11 ET on 2026-12-30, and the blind-pick check skipped a step because it believed it.
        base_shell.update(calendar_market_state())

    try:
        state_resp = await _uw_request(f"/api/stock/{tkr}/stock-state", caller=CALLER)
    except Exception as exc:
        logger.warning("UW /stock-state errored for %s: %s", tkr, exc)
        return dict(base_shell, error="the read failed (%s)" % type(exc).__name__)

    if not state_resp or "data" not in state_resp:
        return dict(base_shell, error=why_unavailable(state_resp))

    state = state_resp["data"]
    spot = _to_float(state.get("close"))
    prior_close = _to_float(state.get("prev_close"))
    open_px = _to_float(state.get("open"))
    high = _to_float(state.get("high"))
    low = _to_float(state.get("low"))
    volume = _to_int(state.get("total_volume") or state.get("volume"))
    uw_ts_raw = state.get("tape_time")
    market_state = _normalize_market_state(state.get("market_time"))

    pct_change: Optional[float] = None
    if spot is not None and prior_close not in (None, 0):
        pct_change = round(((spot - prior_close) / prior_close) * 100, 4)

    # Determine live vs stale based on tape_time freshness during regular hours.
    status = "live"
    if uw_ts_raw:
        ts = _parse_iso(uw_ts_raw)
        if ts is not None:
            age_seconds = (datetime.now(timezone.utc) - ts).total_seconds()
            if market_state == "open" and age_seconds > STALE_THRESHOLD_SECONDS:
                status = "stale"

    # Secondary reads, best-effort and slow facts both: /info (avg30_volume) and the 52-week bars.
    # They were two of a quote's three calls; now a ticker asks for them once an hour.
    async def _avg() -> Optional[float]:
        try:
            info_resp = await _uw_request(f"/api/stock/{tkr}/info", caller=CALLER)
            if info_resp and "data" in info_resp:
                return _to_float(info_resp["data"].get("avg30_volume"))
        except Exception as exc:
            logger.warning("UW /info errored for %s: %s (continuing)", tkr, exc)
        return None

    async def _range() -> Optional[Dict[str, Optional[float]]]:
        got = await _compute_52w(tkr)
        return got if got["high"] is not None and got["low"] is not None else None

    avg_vol_30d = await _held(tkr, "avg", _avg)
    # Read again when the session changes, so the close brings the day's own high and low in at once;
    # and during the session a price beyond the held range IS the new extreme.
    wk52 = dict(await _held(tkr, "wk52 " + market_state, _range) or {"high": None, "low": None})
    if market_state == "open" and spot is not None and wk52["high"] is not None:
        wk52 = {"high": max(wk52["high"], spot), "low": min(wk52["low"], spot)}

    out = {
        "ticker": tkr,
        "spot": spot,
        "prior_close": prior_close,
        "open": open_px,
        "high": high,
        "low": low,
        "volume": volume,
        "avg_volume_30d": avg_vol_30d,
        "pct_change": pct_change,
        "wk52_high": wk52["high"],
        "wk52_low": wk52["low"],
        "market_state": market_state,
        "source": "UW",
        "uw_timestamp": uw_ts_raw,
        "status": status,
    }
    if with_sessions:
        labels = await session_labels(tkr, spot, uw_ts_raw)
        out["uw_market_state"] = market_state
        out.update(labels)
        out["deprecated"] = dict(DEPRECATED_FIELDS)
        # The open/stale rule reads the CALENDAR's state now: UW's says "postmarket" all weekend.
        if labels["market_state"] != "open" and out["status"] == "stale":
            out["status"] = "live"
    return out
