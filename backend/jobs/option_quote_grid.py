"""R-IV.1398(b)1 — the 5-minute ATM-vertical quote grid. TRITON-R2 Stage A.

FAIL-CLOSED UNTIL FUNDED, AND THAT IS THE WHOLE TOP OF THIS FILE
    R-IV.1398(b)1 says report the added calls/day against the 40,000 account cap and the
    shed line BEFORE this ships. So the grid cannot spend a single call until its caller tag
    is in `uw_governor.QUOTAS`, and an unregistered tag is not a missing config -- it is the
    ruling not yet given. `preflight()` refuses on it and names which of the two gates is shut.

    An unregistered tag would otherwise run on DEFAULT_QUOTA 500: the job would quietly spend
    500 unbudgeted calls a day on a path nobody had approved, which is the `outcome_resolver`
    fault already recorded in the quota table -- 2,764 calls in a session on a default meant
    for unknown code paths. Registration is therefore the gate, not a formality.

WHAT IT CAPTURES
    Eight names, NEAREST EXPIRY ONLY, every five minutes from 09:45 to 15:55 ET -- 75 slots --
    and from each chain FOUR contracts: the ATM call and put, and the two short legs one
    implied move out. That is both sides of an ATM vertical, priced at the same instant.

    From 10:00 ET each slot ALSO stores a STRIKE BAND (R-IV.1469(e)2) in
    `option_quote_grid_band`: every listed strike TRITON-R2's money gate could pick for
    either leg, whatever minute in the slot the event lands. Same call, more rows; the rule
    and its inputs are under "the strike band" below.

    The existing 30-minute job (`option_quote_capture`) is unchanged and keeps running. It
    answers a different question -- the whole +/-5 strike neighbourhood across 0-3 DTE, twelve
    times a day -- and this one answers "what did the vertical cost at 11:25". Neither is a
    subsample of the other: this grid's time resolution is six times finer and its strike
    coverage is far narrower, deliberately, because that is what fits in the budget.

ONE IMPLIED MOVE, DEFINED ONCE
    "One implied move" here is ONE STANDARD DEVIATION of the underlying to this expiry. Two
    routes compute the same quantity and the one used is recorded on every row:

        straddle  (preferred)  move = (atm_call_mid + atm_put_mid) x sqrt(pi/2)
        iv        (fallback)   move = atm_strike x sigma x sqrt(T)

    sqrt(pi/2) = 1.2533 is not a rule of thumb: an ATM straddle is worth
    S*sigma*sqrt(2T/pi) = 0.7979 x S*sigma*sqrt(T), so dividing by 0.7979 recovers the
    one-sigma move exactly. The two routes therefore mean the same thing and are comparable
    across rows.

    THE STRADDLE IS PREFERRED, and this is the one design choice worth arguing. The IV route
    needs sigma from the vendor's `implied_volatility` field -- plan-tier gated, and seen
    absent -- and needs T, which needs a clock and an annualisation convention that has to
    match the vendor's. On a 0-DTE chain at 15:30 the IV route's answer moves with whether the
    vendor annualised on calendar or trading time; the straddle has no convention in it at
    all. It is the price of the move, quoted by the market, at the instant of capture.

    Neither route is fabricated when it cannot be computed: `implied_move` is NULL,
    `implied_move_method` is 'none', the two ATM rows are still stored, and the short legs are
    simply absent. A NULL with a recorded reason is not a gap (conventions #37/#41).

THE DEGENERATE VERTICAL IS LABELLED, NOT HIDDEN
    Near a 0-DTE close the one-sigma move falls below one strike increment, so the short strike
    rounds back onto the ATM strike. The job then takes the nearest strike STRICTLY beyond ATM
    and sets `short_leg_degenerate`. The spread is real and tradeable; it is just one increment
    wide because the move was smaller than one increment, and a reader must be able to tell
    that from a bug.

CALLS PER DAY, MEASURED BEFORE A LINE OF THIS RAN
    75 slots x 8 tickers x 1 expiry = 600, plus first-slot expiry discovery (below), worst
    case 32 on a Monday -- 632/day. Against a measured hub spend of 13,606-14,075/day
    (/api/uw/spend, UW days 2026-10-20 to 2026-10-23) and an account cap of 40,000.

EXPIRY DISCOVERY RUNS ONCE A DAY, AND THE WINDOW IS 0-7 DTE, NOT 0-3
    The 30-minute job's window is 0-3 DTE by ruling, and for a grid keyed on the NEAREST
    expiry that window has a hole: on a Monday the candidates are Mon/Tue/Wed/Thu, and a name
    whose only expiry is Friday has none of them. Its nearest expiry is 4 DTE, outside the
    window, so the grid would record nothing for it all day while burning four probes finding
    that out. 0-7 reaches Friday from any weekday. The first hit per ticker is remembered for
    the session, so discovery is once a day -- and a probe that finds a chain IS a capture, so
    only the empty probes cost anything.
"""

from __future__ import annotations

import logging
import math
import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")


#: R-IV.1577(d)3: how long after a slot comes DUE before /health lists it as MISSED. The job
#: writes a few seconds into its slot, so a read on the minute (12-03 15:05:01Z, grid 10:05)
#: listed a slot that was stored twelve seconds later. Inside the grace the slot is listed in
#: `slots_pending`, never silently dropped; after it, an absent slot is missed exactly as before.
MISSED_GRACE_S = 30


def _split_missed(expected, captured, now_et):
    """(missed, pending) among `expected` "HH:MM" slots not in `captured`."""
    missed, pending = [], []
    for s in expected:
        if s in captured:
            continue
        hh, mm = (int(x) for x in s.split(":"))
        due = datetime.combine(now_et.date(), time(hh, mm), tzinfo=ET)
        (pending if (now_et - due).total_seconds() < MISSED_GRACE_S else missed).append(s)
    return missed, pending

JOB_NAME = "option_quote_grid"

#: Its own tag, so its spend is attributable and it can be shed without touching the
#: 30-minute capture beside it. Registration in QUOTAS is the funding gate; see preflight().
CALLER_TAG = "option_quote_grid"

ENV_FLAG = "OPTION_QUOTE_GRID_ENABLED"

TICKERS: Tuple[str, ...] = ("SPY", "QQQ", "IWM", "SMH", "NVDA", "AAPL", "MSFT", "TSLA")

#: 09:45 -> 15:55 ET every 5 minutes. 75 slots.
SLOT_TIMES_ET: Tuple[time, ...] = tuple(
    time(9 + (45 + 5 * i) // 60, (45 + 5 * i) % 60) for i in range(75)
)

#: Two minutes, for the reason the 30-minute job's 15:59 override carries: the loop's wake-ups
#: land at an arbitrary phase within the minute, so a grace shorter than one poll interval
#: loses slots to phase alone. Two minutes is well under the 5-minute spacing, so no two slots
#: can ever contend, and a capture is always nearer its own slot than the next.
SLOT_GRACE_MINUTES = 2

#: Poll twice per grace window, so no slot depends on a single wake-up landing well.
POLL_SECONDS = 30

DTE_MAX = 7
UW_CONTRACT_CAP = 500

#: R-IV.1515(c)1: the most extra calls one slot may spend, only on a chain at the cap and
#: only to split it by contract type. Two calls is one split, so if two chains are capped in
#: the same slot the first (nearest DTE, then ticker) is split and the second stays marked.
GRID_SPLIT_EXTRA_MAX = 2

#: Fraction of the registered quota this job will spend in a session. NOT a literal ceiling:
#: a hard-coded number and a ruled quota drift apart, and the quota table is the record. The
#: haircut leaves room for a retry and for the governor's own accounting.
SESSION_CEILING_FRACTION = 0.96

#: sqrt(pi/2). An ATM straddle is worth S*sigma*sqrt(2T/pi); multiplying by this recovers the
#: one-sigma move. Written as the expression so nobody has to trust a decimal literal.
STRADDLE_TO_SIGMA = math.sqrt(math.pi / 2.0)

SECONDS_PER_YEAR = 365.25 * 24 * 3600

MOVE_FROM_STRADDLE = "straddle"
MOVE_FROM_IV = "iv"
MOVE_NONE = "none"

LEG_ATM_CALL = "atm_call"
LEG_ATM_PUT = "atm_put"
LEG_SHORT_CALL = "short_call"
LEG_SHORT_PUT = "short_put"

# ---------------------------------------------------------------------------
# the strike band (R-IV.1469(e)2, QUERY's relay of 2026-10-31, rule A)
# ---------------------------------------------------------------------------
#
# TRITON-R2's money gate prices an ATM debit vertical at an event's entry minute: long leg
# the listed strike nearest S0, short leg the listed strike nearest S0 +/- IM. The event is
# not known at the slot, so the slot stores every listed strike the two legs could land on:
#
#   calls  S - m <= K <= S + IM_slot + m      puts  S - IM_slot - m <= K <= S + m
#   plus the next LISTED strike beyond each end (nearest can land just outside a bound),
#   IM_slot = S * sigma * sqrt(tau_slot / (390 * 252)), m = 0.5% of S,
#   sigma = iv_snapshots.iv_near of the latest session BEFORE today (prior NYSE session),
#   tau_slot = minutes from the SLOT to the session close.
#
# IM_slot is an upper bound for any entry inside the slot (tau only shrinks), and m covers
# the underlying moving 0.5% between the slot and S0. "Listed" is the whole chain for the
# expiry: one call already returns it, so the band costs rows, not calls.

#: R2 reads 10:00 ET onward (window T1000); 09:45 and 09:50 keep their four legs only.
BAND_FROM_ET = time(10, 0)
BAND_MARGIN_FRACTION = 0.005
#: 390 minutes a session x 252 sessions a year: the registration's trading-time year.
BAND_YEAR_MINUTES = 390 * 252
#: SESSION_CLOSE_ET and early-close lookup now delegate to market_calendar (R-IV.1529(c)).
#: EARLY_CLOSES is kept as an alias so session_close_et() (called by tau_minutes and
#: the band computation) keeps working unchanged.
from stable_engine.market_calendar import (  # noqa: E402  (import mid-module is intentional here)
    EARLY_CLOSE_DATES as _EARLY_CLOSE_DATES,
    EARLY_CLOSE_ET as _EARLY_CLOSE_ET,
    SESSION_CLOSE_ET,
)
EARLY_CLOSES: Dict[date, time] = {d: _EARLY_CLOSE_ET for d in _EARLY_CLOSE_DATES}

SPOT_FROM_PARITY = "parity"      # median of K + call_mid - put_mid over the 3 strikes nearest ATM
SPOT_FROM_ATM = "atm_strike"     # no two-sided pair: the ATM strike itself, and labelled so
PARITY_STRIKES = 3

BAND_NO_SIGMA = "no_sigma"
BAND_NO_SPOT = "no_spot"

# ---------------------------------------------------------------------------
# per-session state
# ---------------------------------------------------------------------------

_session_et_date: Optional[str] = None
_calls_used = 0
_slots_done: set = set()
#: ticker -> expiry ISO once found for this session; present and None once 0-7 DTE is spent.
_nearest_expiry: Dict[str, Optional[str]] = {}
#: (ticker, expiry_iso) -> True when probed and empty. Absences only; a hit lands above.
_probed_empty: Dict[Tuple[str, str], bool] = {}
_last_result: Dict[str, object] = {}
_preflight_logged = False
#: ticker -> (sigma, its session) for this session. Read from the DB, re-read while any
#: ticker is missing (one 8-row query a slot), never invented.
_sigma: Dict[str, Tuple[float, date]] = {}


def reset_for_tests() -> None:
    """Clear per-session state. Tests only."""
    global _session_et_date, _calls_used, _slots_done, _nearest_expiry, _probed_empty
    global _last_result, _preflight_logged, _sigma
    _session_et_date = None
    _calls_used = 0
    _slots_done = set()
    _nearest_expiry = {}
    _probed_empty = {}
    _last_result = {}
    _preflight_logged = False
    _sigma = {}


def _roll_session(et_date: str) -> bool:
    """Start a new session when the ET date changes. True when a roll happened."""
    global _session_et_date, _calls_used, _slots_done, _nearest_expiry, _probed_empty, _sigma
    if _session_et_date == et_date:
        return False
    _session_et_date = et_date
    _calls_used = 0
    _slots_done = set()
    _nearest_expiry = {}
    _probed_empty = {}
    _sigma = {}
    return True


# ---------------------------------------------------------------------------
# the two gates
# ---------------------------------------------------------------------------

def tag_is_registered() -> bool:
    """Is CALLER_TAG in the governor's quota table?

    Imported inside the call rather than at module scope so the check reads the table AS IT
    IS at the moment of the call -- a test that registers the tag, and a deploy that lands the
    funding ruling, both take effect without a reimport.
    """
    try:
        from integrations.uw_governor import FOREIGN_RESERVE_QUOTAS, QUOTAS
        return CALLER_TAG in QUOTAS or CALLER_TAG in FOREIGN_RESERVE_QUOTAS
    except Exception:                                               # noqa: BLE001
        # An unreadable quota table is not a licence to spend.
        return False


def enabled() -> bool:
    """The env gate. DEFAULT OFF, and `or "false"` because Railway returns '' for an unset
    reference rather than None -- the pattern the whole repo uses for exactly that reason."""
    return (os.getenv(ENV_FLAG) or "false").strip().lower() == "true"


def preflight() -> Optional[str]:
    """None when the grid may run, else the reason it may not.

    Two independent gates, reported separately on purpose: "the ruling has not funded this"
    and "the operator has not switched it on" are different states with different fixes, and
    one message for both is the collapse this register keeps filing.
    """
    if not tag_is_registered():
        return ("caller tag %r is NOT in uw_governor.QUOTAS: R-IV.1398(b)1 requires the "
                "calls/day report and a funding ruling before this grid spends anything. "
                "Refusing rather than running on DEFAULT_QUOTA." % CALLER_TAG)
    if not enabled():
        return "%s is not 'true'" % ENV_FLAG
    return None


def session_ceiling() -> int:
    """Calls this job may spend in a session, derived from the RULED quota, not a literal."""
    if not tag_is_registered():
        return 0
    try:
        from integrations.uw_governor import quota_for
        quota, _tier = quota_for(CALLER_TAG)
    except Exception:                                               # noqa: BLE001
        return 0
    return int(quota * SESSION_CEILING_FRACTION)


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------

def candidate_expiries(session: date, dte_max: int = DTE_MAX) -> List[Tuple[date, int]]:
    """Weekday dates in the 0..dte_max window, nearest first. Weekends carry no expiry."""
    out = []
    for k in range(dte_max + 1):
        d = session + timedelta(days=k)
        if d.weekday() < 5:
            out.append((d, k))
    return out


def next_probe(ticker: str, session: date) -> Optional[Tuple[date, int]]:
    """The (expiry, dte) to try next for this ticker, or None when nothing is left to try.

    Once a hit is remembered this returns it unchanged for the rest of the session, which is
    what makes discovery a once-a-day cost rather than a per-slot one.
    """
    found = _nearest_expiry.get(ticker)
    if found:
        d = date.fromisoformat(found)
        return d, (d - session).days
    if ticker in _nearest_expiry:        # present and None: candidates exhausted today
        return None
    for expiry, dte in candidate_expiries(session):
        if _probed_empty.get((ticker, expiry.isoformat())):
            continue
        return expiry, dte
    _nearest_expiry[ticker] = None
    return None


def plan_pairs(session: date, tickers: Sequence[str] = TICKERS
               ) -> List[Tuple[str, date, int]]:
    """[(ticker, expiry, dte)] for this slot, one per ticker, nearest DTE first.

    Sorted by (dte, ticker) so that when the slot allowance binds, the call dropped belongs to
    the name whose expiry is furthest out -- the least time-critical quote in the slot.
    """
    pairs = []
    for t in tickers:
        nxt = next_probe(t, session)
        if nxt is None:
            continue
        pairs.append((t, nxt[0], nxt[1]))
    pairs.sort(key=lambda p: (p[2], p[0]))
    return pairs


def slot_allowance(calls_used: int, slots_remaining: int, ceiling: int) -> int:
    """`remaining // slots_remaining`: every later slot keeps a share no earlier one can eat.

    The same guarantee the 30-minute job relies on, for the same reason -- the governor sheds
    what arrives last, and what arrives last here is the 15:55 slot.
    """
    if slots_remaining <= 0:
        return 0
    return max(0, max(0, ceiling - calls_used) // slots_remaining)


def due_slot(now_et: datetime) -> Optional[time]:
    """The slot this instant belongs to, or None. Bounded grace; see SLOT_GRACE_MINUTES.

    Calendar awareness (R-IV.1524(f), R-IV.1529): on a full market closure this returns None.
    On an early-close day no slot at or after the early-close time (13:00 ET) is returned.
    Past CALENDAR_HORIZON falls back to the weekday rule (R-IV.1536(g)).
    """
    from stable_engine.market_calendar import CALENDAR_HORIZON, is_market_holiday
    d = now_et.date()
    if now_et.weekday() >= 5:
        return None
    if d <= CALENDAR_HORIZON and is_market_holiday(d):
        return None
    # Early-close cap: session_close_et() returns 13:00 on those days.
    close = session_close_et(d)
    t = now_et.time()
    due = None
    for s in SLOT_TIMES_ET:
        if s >= close:
            break
        if t >= s:
            due = s
        else:
            break
    if due is None:
        return None
    age = (datetime.combine(now_et.date(), t)
           - datetime.combine(now_et.date(), due)).total_seconds() / 60.0
    if age > SLOT_GRACE_MINUTES:
        return None
    return due


# ---------------------------------------------------------------------------
# the implied move
# ---------------------------------------------------------------------------

def years_to_expiry(now_et: datetime, expiry: date) -> float:
    """Calendar years from `now_et` to the 16:00 ET close on `expiry`. Never negative.

    Calendar time, matching the convention an annualised IV is quoted in -- mixing a
    trading-day T with a calendar-annualised sigma misprices the move by sqrt(252/365).
    """
    close = datetime.combine(expiry, time(16, 0), tzinfo=ET)
    return max(0.0, (close - now_et).total_seconds()) / SECONDS_PER_YEAR


def implied_move(atm_call: Optional[dict], atm_put: Optional[dict], strike: float,
                 now_et: datetime, expiry: date) -> Tuple[Optional[float], str]:
    """(one-sigma move in points, method). Straddle first, IV second, else (None, 'none')."""
    from jobs.option_quote_capture import _mid

    cm = _mid((atm_call or {}).get("bid"), (atm_call or {}).get("ask"))
    pm = _mid((atm_put or {}).get("bid"), (atm_put or {}).get("ask"))
    if cm is not None and pm is not None and (cm + pm) > 0:
        return (cm + pm) * STRADDLE_TO_SIGMA, MOVE_FROM_STRADDLE

    ivs = [c["iv"] for c in (atm_call, atm_put)
           if c and c.get("iv") is not None and c["iv"] > 0]
    if ivs and strike:
        t = years_to_expiry(now_et, expiry)
        if t > 0:
            sigma = sum(ivs) / len(ivs)
            return strike * sigma * math.sqrt(t), MOVE_FROM_IV
    return None, MOVE_NONE


def short_strike(strikes: Sequence[float], atm: float, move: float,
                 direction: int) -> Tuple[Optional[float], bool]:
    """(the listed strike ~one move out, degenerate?). `direction` is +1 call, -1 put.

    STRICTLY beyond ATM: a short leg at the ATM strike is not a vertical. When the move is
    smaller than one strike increment the target rounds back onto ATM, the adjacent strike is
    taken instead, and `degenerate` says so -- real, tradeable, one increment wide, and
    distinguishable from a bug.
    """
    side = sorted((s for s in strikes if (s - atm) * direction > 0),
                  key=lambda s: abs(s - atm))
    if not side:
        return None, False
    target = atm + direction * abs(move)
    best = min(side, key=lambda s: (abs(s - target), abs(s - atm)))
    return best, best == side[0] and abs(target - atm) < abs(side[0] - atm)


# ---------------------------------------------------------------------------
# the strike band
# ---------------------------------------------------------------------------

def session_close_et(session: date) -> time:
    """16:00 ET, or 13:00 ET on the registered half days."""
    return EARLY_CLOSES.get(session, SESSION_CLOSE_ET)


def tau_minutes(session: date, slot: time) -> float:
    """Minutes from the SLOT to the session close. Never negative."""
    close = datetime.combine(session, session_close_et(session))
    return max(0.0, (close - datetime.combine(session, slot)).total_seconds() / 60.0)


def spot_from_chain(contracts: List[dict], centre: Optional[float]
                    ) -> Tuple[Optional[float], str]:
    """(S, method) from the chain alone -- no quote call.

    Put-call parity: K + call_mid - put_mid at a strike is the forward, which on a 0-7 DTE
    chain is the spot to within carry (cents, far inside m = 0.5% of S). The median over the
    PARITY_STRIKES two-sided strikes nearest ATM, so one stale quote cannot move it. With no
    two-sided pair, the ATM strike itself, labelled -- the extra strike beyond each end of the
    band absorbs the half-increment that costs.
    """
    from jobs.option_quote_capture import _mid

    calls = {c["strike"]: c for c in contracts if c.get("type") == "call"}
    puts = {c["strike"]: c for c in contracts if c.get("type") == "put"}
    est = []
    for k in calls:
        p = puts.get(k)
        if p is None:
            continue
        cm = _mid(calls[k].get("bid"), calls[k].get("ask"))
        pm = _mid(p.get("bid"), p.get("ask"))
        if cm is None or pm is None:
            continue
        est.append((k, k + cm - pm))
    if est:
        ref = centre if centre is not None else sorted(e[0] for e in est)[len(est) // 2]
        near = sorted(est, key=lambda e: (abs(e[0] - ref), e[0]))[:PARITY_STRIKES]
        vals = sorted(v for _k, v in near)
        n = len(vals)
        s = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0
        if s > 0:
            return s, SPOT_FROM_PARITY
    if centre is not None and centre > 0:
        return float(centre), SPOT_FROM_ATM
    return None, SPOT_FROM_ATM


def band_implied_move(spot: float, sigma: float, tau_min: float) -> float:
    """IM_slot = S * sigma * sqrt(tau / (390 * 252)), the registration's trading-time year."""
    return spot * sigma * math.sqrt(max(0.0, tau_min) / BAND_YEAR_MINUTES)


def band_bounds(spot: float, im: float, kind: str) -> Tuple[float, float]:
    """(lo, hi) for one contract type. Calls reach up one move, puts down one move."""
    m = BAND_MARGIN_FRACTION * spot
    if kind == "call":
        return spot - m, spot + im + m
    return spot - im - m, spot + m


def band_strikes(listed: Sequence[float], lo: float, hi: float
                 ) -> Tuple[List[float], bool, bool]:
    """(strikes, beyond_lo_listed, beyond_hi_listed).

    Every listed strike in [lo, hi], plus the next listed strike below lo and above hi. The
    two flags say whether those beyond-strikes EXIST in the chain: False means the chain
    ends inside the band's reach, which a reader must be able to tell from a capture gap.
    """
    s = sorted(set(listed))
    inside = [k for k in s if lo <= k <= hi]
    below = [k for k in s if k < lo]
    above = [k for k in s if k > hi]
    out = list(inside)
    if below:
        out.append(below[-1])
    if above:
        out.append(above[0])
    return sorted(out), bool(below), bool(above)


def build_band(contracts: List[dict], spot: float, sigma: float, tau_min: float) -> dict:
    """{kind: (rows, lo, hi, beyond_lo, beyond_hi)} plus the shared inputs.

    Strikes are chosen over the WHOLE chain for the expiry, per type ("listed" in the
    relay's rule 6), never over a subset already stored.
    """
    im = band_implied_move(spot, sigma, tau_min)
    out = {"implied_move": im, "margin": BAND_MARGIN_FRACTION * spot, "types": {}}
    for kind in ("call", "put"):
        of_kind = [c for c in contracts if c.get("type") == kind]
        lo, hi = band_bounds(spot, im, kind)
        keep, b_lo, b_hi = band_strikes([c["strike"] for c in of_kind], lo, hi)
        ks = set(keep)
        rows = sorted((c for c in of_kind if c["strike"] in ks), key=lambda c: c["strike"])
        out["types"][kind] = (rows, lo, hi, b_lo, b_hi)
    return out


async def load_sigma(pool, session: date, tickers: Sequence[str] = TICKERS) -> None:
    """Fill `_sigma` with each ticker's iv_near from the latest session BEFORE `session`.

    The session is kept with the value, so a reader can see whether it was the prior NYSE
    session or an older one. Never raises: a failed read leaves the band off, with a reason.
    """
    missing = [t for t in tickers if t not in _sigma]
    if not missing or pool is None:
        return
    try:
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT DISTINCT ON (ticker) ticker, session_date, iv_near"
                " FROM iv_snapshots"
                " WHERE ticker = ANY($1::text[]) AND session_date < $2::date"
                " AND iv_near IS NOT NULL AND iv_near > 0"
                " ORDER BY ticker, session_date DESC", list(missing), session)
        for r in rows or []:
            _sigma[r["ticker"]] = (float(r["iv_near"]), r["session_date"])
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[oqg] sigma read failed: %s", type(exc).__name__)


# ---------------------------------------------------------------------------
# one slot
# ---------------------------------------------------------------------------

async def capture_slot(now: Optional[datetime] = None,
                       slot: Optional[time] = None) -> dict:
    """Capture one grid slot. Never raises."""
    global _calls_used, _preflight_logged

    block = preflight()
    if block is not None:
        if not _preflight_logged:
            logger.warning("[oqg] NOT RUNNING: %s", block)
            _preflight_logged = True
        return {"slot": None, "reason": block, "captured": 0, "blocked": True}

    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ET)
    _roll_session(et.date().isoformat())

    slot = slot or due_slot(et)
    if slot is None:
        return {"slot": None, "reason": "no slot due", "captured": 0}
    slot_key = slot.strftime("%H:%M")
    if slot_key in _slots_done:
        return {"slot": slot_key, "reason": "already captured", "captured": 0}

    session = et.date()
    ceiling = session_ceiling()
    remaining_slots = sum(1 for s in SLOT_TIMES_ET if s >= slot)
    allowance = slot_allowance(_calls_used, remaining_slots, ceiling)

    pairs = plan_pairs(session)
    summary = {
        "slot": slot_key, "session_date": session.isoformat(),
        "planned": len(pairs), "allowance": allowance, "ceiling": ceiling,
        "captured": 0, "rows": 0, "absent": 0, "unavailable": 0, "shed": 0,
        "calls": 0, "move_methods": {}, "degenerate": 0, "truncated": [], "split": {},
        "band_rows": 0, "band_tickers": 0, "band_skipped": {},
    }

    pool = None
    try:
        from database.postgres_client import get_postgres_client
        pool = await get_postgres_client()
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[oqg] no db pool, slot %s LOST: %s", slot_key, type(exc).__name__)

    band_on = slot >= BAND_FROM_ET
    if band_on:
        await load_sigma(pool, session)

    used_here = 0
    split_extra = 0
    for i, (ticker, expiry, dte) in enumerate(pairs):
        if used_here >= allowance:
            summary["shed"] += 1
            continue
        try:
            raw, n_raw = await _fetch(ticker, expiry)
        except Exception as exc:                                    # noqa: BLE001
            logger.warning("[oqg] %s %s fetch failed: %s", ticker, expiry,
                           type(exc).__name__)
            summary["unavailable"] += 1
            continue
        used_here += 1
        _calls_used += 1
        summary["calls"] += 1

        if raw is None:
            summary["unavailable"] += 1
            continue
        if n_raw >= UW_CONTRACT_CAP:
            # R-IV.1513(c)2: re-ask by contract type, out of SPARE budget only -- the 30-minute
            # job's helper and rule. R-IV.1515(c)1 funds that spare (allowance ~10 for 8 pairs)
            # and limits it to GRID_SPLIT_EXTRA_MAX calls in a slot.
            from jobs.option_quote_capture import (SPLIT_NO_BUDGET, SPLIT_TYPES,
                                                   split_by_type, split_spare)
            outcome = SPLIT_NO_BUDGET
            if (split_extra + len(SPLIT_TYPES) <= GRID_SPLIT_EXTRA_MAX
                    and split_spare(allowance, used_here, len(pairs) - i - 1)
                    >= len(SPLIT_TYPES)):
                s_raw, s_n, s_spent, outcome = await split_by_type(_fetch, ticker, expiry)
                split_extra += s_spent
                used_here += s_spent
                _calls_used += s_spent
                summary["calls"] += s_spent
                if s_raw is not None:
                    raw, n_raw = s_raw, s_n
            summary["split"]["%s:%s" % (ticker, expiry.isoformat())] = outcome
        if n_raw >= UW_CONTRACT_CAP:
            logger.error("[oqg] %s %s returned %d >= cap %d - CENSORED",
                         ticker, expiry, n_raw, UW_CONTRACT_CAP)
            summary["truncated"].append("%s:%s" % (ticker, expiry.isoformat()))

        from jobs.option_quote_capture import parse_chain
        contracts = parse_chain(raw, ticker, expiry)
        if not contracts:
            # An empty chain is an ABSENT EXPIRY -- a vendor fact, not a failure -- and
            # remembering it is what keeps discovery to once a day.
            _probed_empty[(ticker, expiry.isoformat())] = True
            summary["absent"] += 1
            continue
        _nearest_expiry[ticker] = expiry.isoformat()

        legs, centre, atm_method, move, move_method, degen = build_legs(
            contracts, et, expiry)
        summary["move_methods"][move_method] = \
            summary["move_methods"].get(move_method, 0) + 1
        if degen:
            summary["degenerate"] += 1

        if band_on:
            reason = None
            sig = _sigma.get(ticker)
            if sig is None:
                reason = BAND_NO_SIGMA
            else:
                spot, spot_method = spot_from_chain(contracts, centre)
                if spot is None:
                    reason = BAND_NO_SPOT
                else:
                    tau = tau_minutes(session, slot)
                    band = build_band(contracts, spot, sig[0], tau)
                    summary["band_rows"] += await _store_band(
                        pool, session, slot_key, now, ticker, expiry, dte, band,
                        spot, spot_method, sig, tau, n_raw)
                    summary["band_tickers"] += 1
            if reason:
                summary["band_skipped"][reason] = summary["band_skipped"].get(reason, 0) + 1

        if not legs:
            summary["absent"] += 1
            continue
        written = await _store(pool, session, slot_key, now, ticker, expiry, dte,
                               legs, centre, atm_method, move, move_method, degen, n_raw)
        summary["captured"] += 1
        summary["rows"] += written

    if used_here:
        _slots_done.add(slot_key)
    summary["calls_used_session"] = _calls_used
    _last_result.clear()
    _last_result.update(summary)
    logger.info("[oqg] slot %s: %d/%d captured, %d rows, %d absent, %d unavailable, %d shed, "
                "%d/%d calls; band %d rows over %d tickers, skipped %s",
                slot_key, summary["captured"], summary["planned"],
                summary["rows"], summary["absent"], summary["unavailable"],
                summary["shed"], _calls_used, ceiling, summary["band_rows"],
                summary["band_tickers"], summary["band_skipped"] or "none")
    return summary


async def _fetch(ticker: str, expiry: date,
                 option_type: Optional[str] = None) -> Tuple[Optional[list], int]:
    """ONE governed, UNCACHED call on this job's own tag.

    `_uw_request`, not `get_options_snapshot`, for the two reasons the 30-minute job records:
    the shared helper hard-codes the `option_contracts` tag (R-IV.1082(b) forbids touching it)
    and it reads a response cache -- and a cached chain stamped with this slot's time is a
    stale quote wearing a fresh timestamp. On a FIVE-minute grid that is worse, not better:
    the whole product is the difference between 11:25 and 11:30.
    """
    from integrations.uw_api import _uw_request

    # `option_type` is UW's native filter, used only by the split (R-IV.1513(c)2).
    params = {"expiry": expiry.isoformat()}
    if option_type:
        params["option_type"] = option_type
    data = await _uw_request(
        "/api/stock/%s/option-contracts" % ticker.upper(),
        params=params,
        caller=CALLER_TAG,
    )
    if not data or not isinstance(data, dict) or "data" not in data:
        return None, 0
    raw = data["data"] or []
    return raw, len(raw)


def build_legs(contracts: List[dict], now_et: datetime, expiry: date):
    """(legs, atm_strike, atm_method, move, move_method, degenerate).

    `legs` is up to four (role, contract) pairs. The two ATM rows are stored even when no move
    can be computed: a dated ATM straddle quote is evidence on its own, and withholding it
    because the short leg is missing would lose the slot entirely.
    """
    from jobs.option_quote_capture import atm_strike

    centre, atm_method = atm_strike(contracts)
    if centre is None:
        return [], None, atm_method, None, MOVE_NONE, False

    by_key = {(c["type"], c["strike"]): c for c in contracts}
    atm_c, atm_p = by_key.get(("call", centre)), by_key.get(("put", centre))

    move, move_method = implied_move(atm_c, atm_p, centre, now_et, expiry)

    legs = []
    if atm_c:
        legs.append((LEG_ATM_CALL, atm_c))
    if atm_p:
        legs.append((LEG_ATM_PUT, atm_p))

    degen = False
    if move is not None:
        strikes = sorted({c["strike"] for c in contracts})
        for role, kind, direction in ((LEG_SHORT_CALL, "call", 1),
                                      (LEG_SHORT_PUT, "put", -1)):
            k, d = short_strike(strikes, centre, move, direction)
            degen = degen or d
            if k is not None and (kind, k) in by_key:
                legs.append((role, by_key[(kind, k)]))
    return legs, centre, atm_method, move, move_method, degen


async def _store(pool, session: date, slot_key: str, captured_at: datetime,
                 ticker: str, expiry: date, dte: int, legs, centre: Optional[float],
                 atm_method: str, move: Optional[float], move_method: str,
                 degenerate: bool, n_raw: int) -> int:
    """Insert one (ticker, slot) batch. Never raises."""
    if pool is None:
        return 0
    from jobs.option_quote_capture import _mid

    written = 0
    try:
        async with pool.acquire() as conn:
            for role, r in legs:
                try:
                    await conn.execute(
                        """
                        INSERT INTO option_quote_grid
                            (session_date, slot_et, captured_at, ticker, expiry, dte,
                             leg_role, contract_type, strike, bid, ask, mid, iv, delta,
                             volume, open_interest, atm_strike, atm_method,
                             implied_move, implied_move_method, short_leg_degenerate,
                             raw_contract_count, truncated, caller_tag)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,
                                $17,$18,$19,$20,$21,$22,$23,$24)
                        ON CONFLICT (session_date, slot_et, ticker, expiry, leg_role)
                        DO UPDATE SET
                            captured_at = EXCLUDED.captured_at,
                            contract_type = EXCLUDED.contract_type,
                            strike = EXCLUDED.strike,
                            bid = EXCLUDED.bid, ask = EXCLUDED.ask, mid = EXCLUDED.mid,
                            iv = EXCLUDED.iv, delta = EXCLUDED.delta,
                            volume = EXCLUDED.volume,
                            open_interest = EXCLUDED.open_interest,
                            atm_strike = EXCLUDED.atm_strike,
                            atm_method = EXCLUDED.atm_method,
                            implied_move = EXCLUDED.implied_move,
                            implied_move_method = EXCLUDED.implied_move_method,
                            short_leg_degenerate = EXCLUDED.short_leg_degenerate,
                            raw_contract_count = EXCLUDED.raw_contract_count,
                            truncated = EXCLUDED.truncated
                        """,
                        session, slot_key, captured_at, ticker, expiry, dte,
                        role, r["type"], r["strike"], r["bid"], r["ask"],
                        _mid(r["bid"], r["ask"]), r["iv"], r["delta"],
                        int(r["volume"] or 0), int(r["open_interest"] or 0),
                        centre, atm_method, move, move_method, degenerate,
                        n_raw, n_raw >= UW_CONTRACT_CAP, CALLER_TAG,
                    )
                    written += 1
                except Exception as exc:                            # noqa: BLE001
                    logger.warning("[oqg] row insert failed %s %s %s: %s",
                                   ticker, expiry, role, type(exc).__name__)
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[oqg] store failed %s %s: %s", ticker, expiry, type(exc).__name__)
    return written


BAND_UPSERT = """
    INSERT INTO option_quote_grid_band
        (session_date, slot_et, captured_at, ticker, expiry, dte, contract_type, strike,
         bid, ask, mid, iv, delta, volume, open_interest,
         spot, spot_method, sigma, sigma_session, tau_minutes, implied_move, margin,
         band_lo, band_hi, beyond_lo_listed, beyond_hi_listed,
         raw_contract_count, truncated, caller_tag)
    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,
            $21,$22,$23,$24,$25,$26,$27,$28,$29)
    ON CONFLICT (session_date, slot_et, ticker, expiry, contract_type, strike)
    DO UPDATE SET
        captured_at = EXCLUDED.captured_at,
        bid = EXCLUDED.bid, ask = EXCLUDED.ask, mid = EXCLUDED.mid,
        iv = EXCLUDED.iv, delta = EXCLUDED.delta,
        volume = EXCLUDED.volume, open_interest = EXCLUDED.open_interest,
        spot = EXCLUDED.spot, spot_method = EXCLUDED.spot_method,
        sigma = EXCLUDED.sigma, sigma_session = EXCLUDED.sigma_session,
        tau_minutes = EXCLUDED.tau_minutes, implied_move = EXCLUDED.implied_move,
        margin = EXCLUDED.margin, band_lo = EXCLUDED.band_lo, band_hi = EXCLUDED.band_hi,
        beyond_lo_listed = EXCLUDED.beyond_lo_listed,
        beyond_hi_listed = EXCLUDED.beyond_hi_listed,
        raw_contract_count = EXCLUDED.raw_contract_count,
        truncated = EXCLUDED.truncated
"""


async def _store_band(pool, session: date, slot_key: str, captured_at: datetime,
                      ticker: str, expiry: date, dte: int, band: dict, spot: float,
                      spot_method: str, sig: Tuple[float, date], tau: float,
                      n_raw: int) -> int:
    """Insert one (ticker, slot) band in ONE round trip. Never raises; returns rows sent."""
    if pool is None:
        return 0
    from jobs.option_quote_capture import _mid

    args = []
    for kind, (rows, lo, hi, b_lo, b_hi) in band["types"].items():
        for r in rows:
            args.append((
                session, slot_key, captured_at, ticker, expiry, dte, kind, r["strike"],
                r["bid"], r["ask"], _mid(r["bid"], r["ask"]), r["iv"], r["delta"],
                int(r["volume"] or 0), int(r["open_interest"] or 0),
                spot, spot_method, sig[0], sig[1], tau, band["implied_move"],
                band["margin"], lo, hi, b_lo, b_hi,
                n_raw, n_raw >= UW_CONTRACT_CAP, CALLER_TAG,
            ))
    if not args:
        return 0
    try:
        async with pool.acquire() as conn:
            await conn.executemany(BAND_UPSERT, args)
        return len(args)
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[oqg] band store failed %s %s: %s", ticker, expiry, type(exc).__name__)
        return 0


# ---------------------------------------------------------------------------
# the loop and /health
# ---------------------------------------------------------------------------

async def run_forever() -> None:
    """Wake every POLL_SECONDS, capture a slot when one is due. Catches everything."""
    import asyncio

    await asyncio.sleep(90)
    while True:
        try:
            await capture_slot()
        except Exception as exc:                                    # noqa: BLE001
            logger.error("[oqg] slot error: %s", exc)
        await asyncio.sleep(POLL_SECONDS)


async def capture_status() -> dict:
    """For /health. Reports the session's coverage, not just the last slot.

    The two lessons already paid for by the 30-minute job's surface are carried over:
    expectation is built from the CLOCK, not from `due_slot` (which returns None after the
    last grace and would report `slots_missed: []` all evening), and coverage is the UNION of
    memory and stored rows (memory alone would cry "missed" after every deploy).
    """
    now_et = datetime.now(timezone.utc).astimezone(ET)
    block = preflight()

    # Calendar awareness (R-IV.1529(d)): holidays expect zero slots; early-close days expect
    # only slots before the early-close time. Past CALENDAR_HORIZON falls back to weekday rule.
    from stable_engine.market_calendar import (
        CALENDAR_HORIZON, early_close_time, is_market_holiday, calendar_expiry_state,
    )
    today = now_et.date()
    cal_state = calendar_expiry_state(today)
    if today <= CALENDAR_HORIZON and is_market_holiday(today):
        is_session_day = False
    else:
        is_session_day = now_et.weekday() < 5
    ec = early_close_time(today) if today <= CALENDAR_HORIZON else None
    if is_session_day and block is None:
        expected = [
            s.strftime("%H:%M") for s in SLOT_TIMES_ET
            if now_et.time() >= s and (ec is None or s < ec)
        ]
    else:
        expected = []

    captured, source = set(_slots_done), "memory"
    if block is None:
        try:
            from database.postgres_client import get_postgres_client
            pool = await get_postgres_client()
            if pool is not None:
                async with pool.acquire() as conn:
                    rows = await conn.fetch(
                        "SELECT DISTINCT slot_et FROM option_quote_grid"
                        " WHERE session_date = $1::date", now_et.date())
                captured |= {r["slot_et"] for r in rows}
                source = "stored_rows"
        except Exception as exc:                                    # noqa: BLE001
            source = "memory (db unreadable: %s)" % type(exc).__name__

    missed, pending = _split_missed(expected, captured, now_et)
    return {
        "job": JOB_NAME,
        "caller_tag": CALLER_TAG,
        #: The funding gate, ON THE SURFACE. An operator must be able to see that this is
        #: refusing BY RULING rather than broken, without reading the log.
        "blocked": block,
        "tag_registered": tag_is_registered(),
        "env_enabled": enabled(),
        "session_et_date": _session_et_date,
        "slots_total": len(SLOT_TIMES_ET),
        "slots_expected_so_far": len(expected),
        "slots_captured": len(captured),
        "slots_missed": missed,
        "slots_pending": pending,
        "coverage_source": source,
        "calls_used_session": _calls_used,
        "ceiling": session_ceiling(),
        "last_slot": dict(_last_result) if _last_result else None,
        # Calendar expiry warning (R-IV.1536(g)): surfaced when approaching or past the list end.
        **( {"calendar_state": cal_state} if cal_state != "ok" else {} ),
    }
