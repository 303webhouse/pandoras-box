"""R-IV.1082(b) — forward-only option bid/ask capture, 8 names, 0-3 DTE, 12 intraday slots.

THE COLLECTOR LAW APPLIES AND IS THE WHOLE POINT. No vendor call returns yesterday's bid/ask
as they stood at 11:30. A slot not captured is permanently absent, so this job's shedding
behaviour matters more than its throughput -- which is why it sheds on its own terms below
rather than letting the governor do it.

WHAT IT CAPTURES
    SPY QQQ IWM SMH NVDA AAPL MSFT TSLA, every expiry 0-3 DTE, +/-5 strikes around ATM, both
    types: strike, expiry, bid, ask, IV, delta, volume, open interest -- as published AT THE
    SLOT. THIRTEEN slots: 10:00 to 15:30 ET every 30 minutes, plus 15:59 (R-IV.1398(b)1), the
    last minute the book is unambiguously live. The 15:59 slot carries its own, much shorter
    grace; see SLOT_GRACE_OVERRIDE_MINUTES for why the default would have fabricated a close.

ONE CALL PER (TICKER, EXPIRY, SLOT), and it is NOT the shared chain helper
    `integrations.uw_api.get_options_snapshot` would have been the obvious reuse and is wrong
    here, twice over:

      * it hard-codes `caller="option_contracts"`, the DAEDALUS tag R-IV.1082(b) explicitly
        forbids touching. Every call would have been charged to it.
      * it reads and writes a shared response CACHE. A cache hit would hand back a chain
        fetched minutes earlier and this job would store it stamped with the current slot's
        time -- a stale quote wearing a fresh timestamp. For a job whose entire product is
        "what was the spread AT 11:30", that is not an optimisation, it is fabrication.

    So this calls `_uw_request` directly with its own tag and no cache layer.

HOW IT STAYS INSIDE ~300/day WITHOUT LOSING THE CLOSE
    Measured from the expiry calendar before this was written: 144/204/168/132/132 calls
    Mon-Fri if SPY/QQQ/IWM carry daily expiries and the other five are Friday-only (worst day
    204), but 384 on Mon and Tue if all eight turn out to have daily expiries. The second case
    overflows a 300 grant by 84.

    THE GOVERNOR SHEDS THE CALLS THAT ARRIVE LAST, which are the 15:00, 15:30 and 15:59 slots.
    Losing the close is the one loss that cannot be made good, and it would be invisible in the
    stored rows. So the job budgets itself instead:

      per-slot allowance = remaining session budget // remaining slots

    which can never starve the final slot, and within a slot the (ticker, expiry) pairs are
    attempted NEAREST EXPIRY FIRST. An overflow therefore costs the 3-DTE quote, which is
    recoverable tomorrow when it becomes 2-DTE, instead of the 15:30 quote, which is gone.

EXPIRY DISCOVERY COSTS NOTHING EXTRA
    Which expiries exist is a vendor fact, not a calendar fact -- "SMH has a Wednesday expiry"
    is not something to assume. Candidate weekday dates in the 0-3 DTE window are probed in
    DTE order, and a probe IS a capture call: an expiry that exists returns its chain and the
    rows are kept. An expiry that does not returns empty and is remembered as absent for the
    rest of the session, so it is probed once a day, not twelve times.

THE ATM STRIKE COMES FROM THE CHAIN, NOT FROM A SECOND CALL
    Centering +/-5 strikes needs spot, and a quote call per (ticker, slot) would add 96 calls a
    day. The chain already carries delta, and the ATM strike is where |delta| is nearest 0.50.
    Cascade, with the method RECORDED on every row so a later reader knows which was used:
    delta -> put/call parity (the strike minimising |call_mid - put_mid|) -> median strike.
    A row whose centre was chosen by the median fallback is much weaker evidence than one
    centred on delta, and that difference must survive into the data.
"""

from __future__ import annotations

import logging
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

JOB_NAME = "option_quote_capture"

#: Its OWN governor tag. Not `option_contracts` (R-IV.1082(b): do not touch it), not
#: `flow_per_expiry` (which funds it but is a different code path).
CALLER_TAG = "option_quote_capture"

TICKERS: Tuple[str, ...] = ("SPY", "QQQ", "IWM", "SMH", "NVDA", "AAPL", "MSFT", "TSLA")

#: 10:00 -> 15:30 ET every 30 minutes (R-IV.1082(b)), PLUS 15:59 (R-IV.1398(b)1). Thirteen.
#:
#: WHY 15:59 AND NOT 16:00. The spread a trade actually pays is the one on the book while the
#: book is still live. 16:00 is the close itself, and a call issued at 16:00:00 is answered
#: after it -- the first quote outside the session, which is the one quote this series must
#: never contain. 15:59 is the last minute that is unambiguously inside.
SLOT_TIMES_ET: Tuple[time, ...] = tuple(
    time(10 + (30 * i) // 60, (30 * i) % 60) for i in range(12)
) + (time(15, 59),)

DTE_MAX = 3
STRIKE_WINDOW = 5          # +/-5 strikes around ATM

#: How long after its time a slot may still be captured. Under the 30-minute spacing so two
#: slots never contend, and short enough that a capture is always about its own slot.
SLOT_GRACE_MINUTES = 25

#: PER-SLOT OVERRIDE, and the 15:59 slot is the reason it exists.
#:
#: The 25-minute default was written for 30-minute spacing and is SAFE THERE: the last slot was
#: 15:30, so its grace expired at 15:55, inside the session. Applied unchanged to a 15:59 slot
#: it would keep that slot "due" until 16:24 -- and a loop that woke at 16:20, or a Railway
#: deploy that restarted the process at 16:15, would fetch the post-close book, store it, and
#: stamp it `15:59`. Wide, untradeable quotes wearing the label of the closing minute. That is
#: EXACTLY the fabrication the `due_slot` docstring below was written to forbid, and the
#: default would have walked straight into it: the comment naming the hazard is three lines
#: from the constant that would have caused it.
#:
#: TWO MINUTES, not one. The loop wakes every POLL_SECONDS (60), so its wake-ups land at an
#: arbitrary phase within the minute: a one-minute grace is missed outright whenever the phase
#: puts a wake-up at :59:05 and the next at 16:00:05, which is a coin flip on the one slot
#: that cannot be recovered. Two minutes guarantees at least one wake-up inside the window
#: while reaching no further than 16:01 -- where the closing book is still the closing book.
#:
#: And `captured_at` on every row is the real instant regardless. The slot label is the
#: intent; `captured_at` is the measurement, and a reader who cares can always tell a
#: 15:59:12 capture from a 16:00:58 one.
SLOT_GRACE_OVERRIDE_MINUTES = {time(15, 59): 2}
#: The close. Beside its +/-5 window it also stores every strike the 5-minute grid stored
#: that session (R-IV.1469(e)2 rule B): R2's close leg is the strike chosen at ENTRY, and it
#: can sit far from the 15:59 price.
CLOSE_SLOT = time(15, 59)
UW_CONTRACT_CAP = 500      # the documented per-call ceiling (uw_api.py)

#: Fraction of the RULED quota this job will spend in a session. R-IV.1415(c)2: its own
#: fail-closed ceiling, like the grid's.
#:
#: THE OLD FORM WAS THE LITERAL 288, which is exactly 0.96 x 300 -- the fraction was already
#: there, frozen into a number. Two faults followed from that. A quota raise did not move the
#: ceiling, so R-IV.1415(c)'s +20 would have funded nothing; and an UNREGISTERED tag would
#: still have spent 288, on the governor's DEFAULT_QUOTA of 500, which is the
#: `outcome_resolver` fault this register already carries. Derived, it is 0 when the tag is
#: absent and follows the table when it is present.
SESSION_CEILING_FRACTION = 0.96


def tag_is_registered() -> bool:
    """Is CALLER_TAG in the governor's quota table? An unreadable table is not a licence."""
    try:
        from integrations.uw_governor import FOREIGN_RESERVE_QUOTAS, QUOTAS
        return CALLER_TAG in QUOTAS or CALLER_TAG in FOREIGN_RESERVE_QUOTAS
    except Exception:                                               # noqa: BLE001
        return False


def session_ceiling() -> int:
    """Calls this job may spend in a session, from the RULED quota. 0 when unregistered."""
    if not tag_is_registered():
        return 0
    try:
        from integrations.uw_governor import quota_for
        quota, _tier = quota_for(CALLER_TAG)
    except Exception:                                               # noqa: BLE001
        return 0
    return int(quota * SESSION_CEILING_FRACTION)

#: How close a call's delta must be to 0.50 before it is trusted as the ATM marker. Beyond
#: this the chain is too sparse or deltas are missing, and the parity fallback is used.
_ATM_DELTA_TOLERANCE = 0.25

ATM_FROM_DELTA = "delta"
ATM_FROM_PARITY = "parity"
ATM_FROM_MEDIAN = "median"

# ---------------------------------------------------------------------------
# per-session state. Reset when the ET date rolls.
# ---------------------------------------------------------------------------

_session_et_date: Optional[str] = None
_calls_used = 0
_slots_done: set = set()
#: slot_key -> calls the slot may still spend on a re-ask (R-IV.1513(c)1). A slot that stays due
#: re-asks out of the share it was first given, never a fresh one.
_slot_share_left: Dict[str, int] = {}
#: (ticker, expiry_iso) -> True when the vendor has served it, False when probed and empty.
_expiry_known: Dict[Tuple[str, str], bool] = {}
_last_result: Dict[str, object] = {}


def reset_for_tests() -> None:
    """Clear per-session state. Tests only."""
    global _session_et_date, _calls_used, _slots_done, _expiry_known, _last_result
    global _slot_share_left
    _session_et_date = None
    _calls_used = 0
    _slots_done = set()
    _slot_share_left = {}
    _expiry_known = {}
    _last_result = {}


def _roll_session(et_date: str) -> bool:
    """Start a new session when the ET date changes. True when a roll happened."""
    global _session_et_date, _calls_used, _slots_done, _expiry_known, _slot_share_left
    if _session_et_date == et_date:
        return False
    _session_et_date = et_date
    _calls_used = 0
    _slots_done = set()
    _slot_share_left = {}
    _expiry_known = {}
    return True


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------

def candidate_expiries(session: date, dte_max: int = DTE_MAX) -> List[Tuple[date, int]]:
    """[(expiry, dte)] for weekday dates within the window, nearest first.

    Weekends are skipped because no contract expires on one. Whether a given weekday actually
    HAS an expiry for a given ticker is the vendor's answer, not this function's.
    """
    out = []
    for k in range(dte_max + 1):
        d = session + timedelta(days=k)
        if d.weekday() < 5:
            out.append((d, k))
    return out


def plan_pairs(session: date, tickers: Sequence[str] = TICKERS) -> List[Tuple[str, date, int]]:
    """[(ticker, expiry, dte)] to attempt this slot, NEAREST EXPIRY FIRST.

    Pairs already known absent for this session are dropped -- probed once a day, not twelve
    times. Ordering is (dte, ticker) so that when the per-slot allowance binds, the call that
    gets dropped is the FARTHEST expiry rather than whichever ticker happened to sort last.
    """
    pairs = []
    for expiry, dte in candidate_expiries(session):
        for t in tickers:
            if _expiry_known.get((t, expiry.isoformat())) is False:
                continue
            pairs.append((t, expiry, dte))
    pairs.sort(key=lambda p: (p[2], p[0]))
    return pairs


def close_order(pairs: List[Tuple[str, date, int]]) -> List[Tuple[str, date, int]]:
    """The 15:59 slot's ask order: EVERY TICKER'S NEAREST EXPIRY FIRST, whatever its DTE
    (R-IV.1628(d)1, from QUERY's R-IV.1629(d) read).

    `plan_pairs` orders by (dte, ticker), so a ticker whose nearest expiry is 2 or 3 days out
    (a holiday week, a Friday-only weekly) sorts behind every other ticker's 1-DTE pair and is
    the first shed when the allowance binds. At the close that is the one row R2 must have. Here
    each pair is ranked by its place among its own ticker's pairs (0 = that ticker's nearest not
    known absent), and the close asks rank 0 for every ticker, then rank 1, and so on; inside a
    rank the nearer expiry, then the ticker, goes first. Earlier slots keep `plan_pairs`' order.
    """
    rank: Dict[str, int] = {}
    keyed = []
    for t, e, d in sorted(pairs, key=lambda p: (p[1], p[0])):
        r = rank.get(t, 0)
        rank[t] = r + 1
        keyed.append(((r, e, t), (t, e, d)))
    return [p for _k, p in sorted(keyed, key=lambda kp: kp[0])]


async def calls_used_from_governor(in_memory: int) -> Dict[str, Optional[int]]:
    """R-IV.1626(b)1: the session's calls so far, as the LARGER of this process's count and the
    governor's shared count for the tag.

    `_calls_used` lives in memory and a Railway restart sets it to 0; the governor's count for
    CALLER_TAG is the shared counter and does not reset. On 12-07 two deploys inside the session
    (slot rows at 17:19:37Z and 17:54:22Z) let the job plan as though its whole ceiling were
    still unspent, twice, and at 15:59 the governor refused the close at 320 of 320. Starting
    every slot from the larger count means a restart can no longer spend the quota twice.

    The shared counter is UW's day (00:00Z reset), which contains the whole session. An
    unreadable counter (None, or any error) keeps the in-memory count: today's behaviour, never
    a larger budget than before.
    """
    shared: Optional[int] = None
    try:
        from integrations.uw_api_cache import get_caller_count_or_none
        shared = await get_caller_count_or_none(CALLER_TAG)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[oqc] shared call count unreadable: %s", type(exc).__name__)
        shared = None
    if not isinstance(shared, int) or isinstance(shared, bool) or shared < 0:
        shared = None
    used = in_memory if shared is None else max(in_memory, shared)
    if shared is not None and shared > in_memory:
        logger.info("[oqc] session calls taken from the governor's count: %d (this process had %d)",
                    shared, in_memory)
    return {"memory": in_memory, "shared": shared, "used": used}


#: R-IV.1626(b)2, P-A part 2 (PREPARED, NOT PUSHED; SPINE rules it after QUERY's R-IV.1627(b)):
#: calls held back for the 15:59 close from every earlier slot. The close planned 16, 22, 22 and
#: 19 pairs on 12-11, 12-14, 12-15 and 12-16; +4 covers its split re-asks. 26 = 22 + 4.
CLOSE_RESERVE_CALLS = 26


def slot_allowance(calls_used: int, slots_remaining: int,
                   ceiling: Optional[int] = None, reserve: int = 0) -> int:
    """How many calls this slot may make.

    `remaining // slots_remaining` is the whole guarantee: every later slot, including the
    15:30 one, keeps a reserved share no earlier slot can consume. A greedy early slot cannot
    eat the close.

    `reserve` (R-IV.1626(b)2): calls an EARLIER slot must leave for the close whatever it
    plans. They come off the top, and the close is then not counted among the slots sharing
    the rest -- it holds the reserve instead of a share. The close itself passes 0 and may spend
    everything left, reserve included.
    """
    if slots_remaining <= 0:
        return 0
    if ceiling is None:
        ceiling = session_ceiling()
    reserve = max(0, int(reserve or 0))
    remaining = max(0, ceiling - reserve - calls_used)
    sharing = slots_remaining - 1 if reserve and slots_remaining > 1 else slots_remaining
    return max(0, remaining // sharing)


def due_slot(now_et: datetime) -> Optional[time]:
    """The slot this instant belongs to, or None.

    A slot stays due for SLOT_GRACE_MINUTES so a loop that wakes late still captures it -- a
    missed wake-up should cost freshness, not the whole slot.

    BUT THE GRACE IS BOUNDED, AND THAT BOUND IS THE POINT. Without it the 15:30 slot would
    still be "due" at 16:30, and a restart after the close would store post-close quotes --
    wide, stale, untradeable -- stamped as the 15:30 snapshot. That is not a late capture, it
    is a fabricated one, and nothing downstream could tell the difference. Same reasoning as
    the uncached fetch: a quote is only evidence about the moment it was published.

    Calendar awareness (R-IV.1524(f), R-IV.1529): on a full market closure this returns None.
    On an early-close day no slot at or after the early-close time (13:00 ET) is returned,
    and the closing-book slot (15:59) is excluded. Past CALENDAR_HORIZON falls back to the
    weekday rule (R-IV.1536(g)).
    """
    from stable_engine.market_calendar import (
        CALENDAR_HORIZON, early_close_time, is_market_holiday,
    )
    d = now_et.date()
    if now_et.weekday() >= 5:
        return None
    # Full holiday: no capture at all.
    if d <= CALENDAR_HORIZON and is_market_holiday(d):
        return None
    # Early-close cap: no slot at or after the early close time.
    ec = early_close_time(d) if d <= CALENDAR_HORIZON else None
    t = now_et.time()
    due = None
    for s in SLOT_TIMES_ET:
        # Exclude slots at or after the early-close time (R-IV.1529(b)).
        if ec is not None and s >= ec:
            break
        if t >= s:
            due = s
        else:
            break
    if due is None:
        return None
    age = (datetime.combine(now_et.date(), t)
           - datetime.combine(now_et.date(), due)).total_seconds() / 60.0
    if age > SLOT_GRACE_OVERRIDE_MINUTES.get(due, SLOT_GRACE_MINUTES):
        return None
    return due


# ---------------------------------------------------------------------------
# the chain -> rows
# ---------------------------------------------------------------------------

def _f(v) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _mid(bid: Optional[float], ask: Optional[float]) -> Optional[float]:
    if bid is None or ask is None:
        return None
    if ask < bid:
        return None
    return (bid + ask) / 2.0


def atm_strike(contracts: List[dict]) -> Tuple[Optional[float], str]:
    """(strike, method). The centre for the +/-5 window, from the chain alone.

    Three routes, best first, and the one used is returned so it lands on every row.
    """
    calls = [c for c in contracts if c.get("type") == "call"]

    # 1. delta nearest 0.50
    with_delta = [c for c in calls if c.get("delta") is not None]
    if with_delta:
        best = min(with_delta, key=lambda c: abs(abs(c["delta"]) - 0.50))
        if abs(abs(best["delta"]) - 0.50) <= _ATM_DELTA_TOLERANCE:
            return best["strike"], ATM_FROM_DELTA

    # 2. put/call parity: the strike where call and put mids are closest
    puts = {c["strike"]: c for c in contracts if c.get("type") == "put"}
    parity = []
    for c in calls:
        p = puts.get(c["strike"])
        if not p:
            continue
        cm, pm = _mid(c.get("bid"), c.get("ask")), _mid(p.get("bid"), p.get("ask"))
        if cm is None or pm is None:
            continue
        parity.append((abs(cm - pm), c["strike"]))
    if parity:
        parity.sort()
        return parity[0][1], ATM_FROM_PARITY

    # 3. median strike -- weak, and labelled so
    strikes = sorted({c["strike"] for c in contracts if c.get("strike") is not None})
    if strikes:
        return strikes[len(strikes) // 2], ATM_FROM_MEDIAN
    return None, ATM_FROM_MEDIAN


def parse_chain(raw: list, ticker: str, expiry: date) -> List[dict]:
    """Flatten UW contracts for ONE expiry. Never raises on a bad contract."""
    from integrations.uw_api import _parse_option_symbol

    out = []
    for c in raw or []:
        try:
            sym = c.get("option_symbol") or ""
            parsed = _parse_option_symbol(sym)
            if not parsed:
                continue
            if parsed["expiry"] != expiry.isoformat():
                continue
            out.append({
                "symbol": sym,
                "ticker": ticker,
                "expiry": expiry,
                "type": parsed["type"],
                "strike": parsed["strike"],
                "bid": _f(c.get("nbbo_bid")),
                "ask": _f(c.get("nbbo_ask")),
                "iv": _f(c.get("implied_volatility")),
                "delta": _f(c.get("delta")),
                "volume": c.get("volume") or 0,
                "open_interest": c.get("open_interest") or 0,
            })
        except Exception:                                           # noqa: BLE001
            continue
    return out


def select_window(contracts: List[dict], window: int = STRIKE_WINDOW
                  ) -> Tuple[List[dict], Optional[float], str]:
    """(+/-window strikes around ATM, both types; atm_strike; atm_method).

    The window counts STRIKES, not dollars, so it adapts to each ticker's strike spacing
    without a per-ticker table.
    """
    centre, method = atm_strike(contracts)
    if centre is None:
        return [], None, method
    strikes = sorted({c["strike"] for c in contracts})
    try:
        i = strikes.index(centre)
    except ValueError:
        return [], centre, method
    keep = set(strikes[max(0, i - window): i + window + 1])
    return [c for c in contracts if c["strike"] in keep], centre, method


# ---------------------------------------------------------------------------
# one call
# ---------------------------------------------------------------------------

async def fetch_expiry(ticker: str, expiry: date,
                       option_type: Optional[str] = None) -> Tuple[Optional[list], int]:
    """(raw contracts, raw count). ONE governed, UNCACHED call on this job's own tag.

    `_uw_request` rather than `get_options_snapshot`: see the module docstring. A falsy
    response comes back as None and the caller records the slot as incomplete rather than as
    empty.

    R-IV.1513(c)1: A REFUSAL THAT NEVER LEFT THIS PROCESS comes back AS the governor's
    sentinel, so the caller can leave it out of the session's call count. Until a slot that
    stored nothing stayed due, a refusal cost the slot once; now the slot is re-asked each
    minute of its grace, and counting every refused re-ask as a spent call would eat the
    budget the later slots are owed. A 429 is NOT one of these: UW answered it, the governor
    counted it, and it still comes back as None and counts.

    `option_type` ("call" / "put") is UW's native filter, used only by `split_by_type`.
    """
    from integrations.uw_api import _uw_request

    global _last_refusal
    _last_refusal = None
    params = {"expiry": expiry.isoformat()}
    if option_type:
        params["option_type"] = option_type
    data = await _uw_request(
        "/api/stock/%s/option-contracts" % ticker.upper(),
        params=params,
        caller=CALLER_TAG,
    )
    if _never_sent(data):
        return data, 0
    if not data or not isinstance(data, dict) or "data" not in data:
        # Build 28: WHY it is None (a 429 still comes back as None and counts as a call).
        _last_refusal = refusal_word(data) if _is_sentinel(data) else "no_payload"
        return None, 0
    raw = data["data"] or []
    return raw, len(raw)


# ── Build 28 (R-IV.1614(c)4): WHY a pair was refused, recorded on the slot's job_runs row ──
# The governor already names its refusal on the sentinel; until now the job kept only the count
# ("unavailable"), so on 12-08 whether the close was lost to this job's own quota or to the
# account shed could be read only from Railway's log lines. The words:
#   own_quota       the job's own daily UW quota (uw_governor QUOTAS, QUOTA_EXCEEDED)
#   account_shed    the account shed: STANDARD tier stops near the account's day (ACCOUNT_NEAR_LIMIT)
#   account_limit   the account's daily limit breaker (ACCOUNT_DAILY_LIMIT)
#   rate_limited    UW answered 429 (the call counted)
#   circuit_open / no_api_key   the client's own blocks
#   slot_allowance  this job's own per-slot budgeting ("shed" in the summary)
#   no_payload      a call that returned nothing usable, no sentinel
#   exception:<T>   the fetch raised
# No quota and no shed changes here: this only records.
_REFUSAL_WORDS = {
    "QUOTA_EXCEEDED": "own_quota",
    "ACCOUNT_NEAR_LIMIT": "account_shed",
    "ACCOUNT_DAILY_LIMIT": "account_limit",
    "RATE_LIMITED": "rate_limited",
    "CIRCUIT_OPEN": "circuit_open",
    "NO_API_KEY": "no_api_key",
}
_last_refusal: Optional[str] = None


def _is_sentinel(obj) -> bool:
    try:
        from integrations.uw_governor import is_unavailable
        return is_unavailable(obj)
    except Exception:                                               # noqa: BLE001
        return False


def refusal_word(obj) -> str:
    reason = getattr(obj, "reason", None)
    return _REFUSAL_WORDS.get(reason, "other:%s" % (reason or "unknown"))


def _count(refusals: Dict[str, int], word: str) -> None:
    refusals[word] = refusals.get(word, 0) + 1


def refusal_text(refusals: Dict[str, int]) -> str:
    """'; refused: account_shed 22' -- largest first; '' when nothing was refused."""
    if not refusals:
        return ""
    parts = sorted(refusals.items(), key=lambda kv: (-kv[1], kv[0]))
    return "; refused: " + ", ".join("%s %d" % kv for kv in parts)


def _never_sent(obj) -> bool:
    """True for a governor sentinel whose call never reached UW (quota, breaker, account
    shed, circuit). False for everything else, including a 429 and an unreadable governor."""
    try:
        from integrations.uw_governor import VENDOR_ANSWERED, is_unavailable
    except Exception:                                               # noqa: BLE001
        return False
    return is_unavailable(obj) and getattr(obj, "reason", None) not in VENDOR_ANSWERED


# ---------------------------------------------------------------------------
# a capped chain, re-asked by contract type (R-IV.1513(c)2)
# ---------------------------------------------------------------------------
#
# 11-20 was a monthly expiry and QQQ's same-day chain came back at the 500-contract cap in
# every grid slot (74/74) and every 30-minute slot (12/12, the close included). The legs and the
# band were stored, but a response at the cap may have been cut, and which strikes it lost
# cannot be told from what it kept. UW filters natively by type, so the same chain asked as
# calls and then as puts is two responses of roughly half the size.

SPLIT_TYPES: Tuple[str, ...] = ("call", "put")

SPLIT_OK = "split"                   # both halves under the cap: the chain is complete
SPLIT_CAPPED = "split_capped"        # a half is itself at the cap: still truncated
SPLIT_FAILED = "split_failed"        # a half did not come back, or came back the wrong type
SPLIT_NO_BUDGET = "split_no_budget"  # the slot had no spare calls; the capped chain is kept


def split_spare(allowance: int, used_here: int, pairs_after: int) -> int:
    """Calls this slot can spend on a split WITHOUT shedding a pair it has not reached yet.

    The split is paid for out of spare budget only. Funding it by shedding a later ticker
    would trade one name's complete chain for another name's whole quote.
    """
    return allowance - used_here - pairs_after


async def split_by_type(fetch, ticker: str, expiry: date
                        ) -> Tuple[Optional[list], int, int, str]:
    """(raw, n_raw, calls_spent, outcome). Never raises.

    `raw` is both halves together, or None when the split failed (the caller keeps the capped
    chain it already has). `n_raw` is the LARGER HALF -- the size of the biggest single
    response, which is what the cap applies to -- so `truncated = n_raw >= cap` keeps meaning
    exactly what it meant, and a half still at the cap is still marked truncated.

    A half carrying a contract of the other type means the filter was not honoured; the halves
    would then overlap, so that is a failure, not a merge.
    """
    from integrations.uw_api import _parse_option_symbol

    halves: List[list] = []
    spent = 0
    for kind in SPLIT_TYPES:
        try:
            raw, _n = await fetch(ticker, expiry, option_type=kind)
        except Exception as exc:                                    # noqa: BLE001
            logger.warning("[oqc] %s %s %s split failed: %s", ticker, expiry, kind,
                           type(exc).__name__)
            return None, 0, spent, SPLIT_FAILED
        if _never_sent(raw):
            return None, 0, spent, SPLIT_FAILED
        spent += 1
        if raw is None:
            return None, 0, spent, SPLIT_FAILED
        for c in raw:
            parsed = _parse_option_symbol((c or {}).get("option_symbol") or "")
            if parsed and parsed.get("type") != kind:
                logger.error("[oqc] %s %s: the %s half holds a %s -- filter not honoured",
                             ticker, expiry, kind, parsed.get("type"))
                return None, 0, spent, SPLIT_FAILED
        halves.append(list(raw))
    n_max = max(len(h) for h in halves)
    return ([c for h in halves for c in h], n_max, spent,
            SPLIT_CAPPED if n_max >= UW_CONTRACT_CAP else SPLIT_OK)


# ---------------------------------------------------------------------------
# one slot
# ---------------------------------------------------------------------------

async def capture_slot(now: Optional[datetime] = None,
                       slot: Optional[time] = None) -> dict:
    """Capture one slot. Never raises.

    Returns a summary that distinguishes, deliberately:
      captured        pairs whose rows were stored
      absent          pairs the vendor has no expiry for (a fact, not a failure)
      unavailable     pairs whose call returned nothing (governor, circuit, vendor)
      shed            pairs dropped because the slot's allowance ran out
    `shed` is reported separately from `unavailable` because one is this job's own budgeting
    and the other is something going wrong; a single "missing" count would hide which.
    """
    global _calls_used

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
    # R-IV.1415(c)3: the run opens HERE, past both early returns -- "no slot due" and "already
    # captured" are not runs, and recording them would write ~1,440 rows a day.
    _run_id = None
    try:
        from jobs.job_runs import JOB_OPTION_QUOTE_CAPTURE, start_run
        _run_id = await start_run(JOB_OPTION_QUOTE_CAPTURE, session)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[oqc] could not open a job_runs record: %s", type(exc).__name__)

    remaining_slots = sum(1 for s in SLOT_TIMES_ET if s >= slot)
    ceiling = session_ceiling()
    seed = await calls_used_from_governor(_calls_used)
    _calls_used = seed["used"]
    reserve = 0 if slot == CLOSE_SLOT else CLOSE_RESERVE_CALLS
    allowance = slot_allowance(_calls_used, remaining_slots, ceiling, reserve=reserve)
    # R-IV.1513(c)1: A RE-ASK SPENDS ONLY WHAT IS LEFT OF THIS SLOT'S OWN SHARE. Recomputed
    # fresh, `remaining // remaining_slots` would hand every re-ask a new share -- this slot is
    # still counted among the remaining -- and a vendor answering empty for the whole 25-minute
    # grace would spend (1 - 1/n)^25 of the budget: from 12:30 (n = 8), all but ~4% of what the
    # close is owed. Capped, the slot's attempts together never exceed its first share.
    if slot_key in _slot_share_left:
        allowance = min(allowance, _slot_share_left[slot_key])

    pairs = plan_pairs(session)
    summary = {
        "slot": slot_key, "session_date": session.isoformat(),
        "planned": len(pairs), "allowance": allowance,
        "captured": 0, "rows": 0, "absent": 0, "unavailable": 0, "shed": 0,
        "truncated": [], "calls": 0, "atm_methods": {}, "refused": 0, "split": {},
        "refusals": {},
        "calls_seed": seed,
    }

    pool = None
    try:
        from database.postgres_client import get_postgres_client
        pool = await get_postgres_client()
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[oqc] no db pool, slot %s LOST: %s", slot_key, type(exc).__name__)

    # R-IV.1469(e)2 rule B: at the close, every strike the grid stored today, per expiry.
    union: Dict[Tuple[str, str], set] = {}
    if slot == CLOSE_SLOT:
        union, union_err = await grid_union(pool, session)
        summary.update({"union_strikes": sum(len(v) for v in union.values()),
                        "union_rows": 0, "union_missing": 0,
                        "union_read": union_err or "ok"})
        planned = {(t, e.isoformat()) for t, e, _d in pairs}
        extra = sorted({(t, e) for t, e in union if (t, e) not in planned
                        and date.fromisoformat(e) >= session},
                       key=lambda p: (p[1], p[0]))
        # An expiry outside 0-3 DTE that the grid used (its window is 0-7) costs one call
        # here; none has occurred in the grid's first six sessions.
        pairs = pairs + [(t, date.fromisoformat(e), (date.fromisoformat(e) - session).days)
                         for t, e in extra]
        summary["planned"] = len(pairs)
        summary["union_extra_pairs"] = len(extra)
        pairs = close_order(pairs)

    # PER TICKER, for the status (R-IV.1503(b)): a ticker is SAVED when a pair of it stored
    # rows, LOST when a pair of it was shed, failed or came back with nothing and none was
    # saved. A ticker whose every pair the vendor answered as absent is neither: it had
    # nothing to save. 11-13's close saved AAPL and lost the other seven, and logged "ok".
    saved_tickers: set = set()
    lost_tickers: set = set()

    used_here = 0
    for i, (ticker, expiry, dte) in enumerate(pairs):
        if used_here >= allowance:
            summary["shed"] += 1
            _count(summary["refusals"], "slot_allowance")
            lost_tickers.add(ticker)
            continue
        try:
            raw, n_raw = await fetch_expiry(ticker, expiry)
        except Exception as exc:                                    # noqa: BLE001
            logger.warning("[oqc] %s %s fetch failed: %s", ticker, expiry, type(exc).__name__)
            summary["unavailable"] += 1
            _count(summary["refusals"], "exception:%s" % type(exc).__name__)
            lost_tickers.add(ticker)
            continue
        if _never_sent(raw):
            # R-IV.1513(c)1: refused before it left this process -- unavailable, LOST, and
            # not a spent call.
            summary["unavailable"] += 1
            summary["refused"] += 1
            _count(summary["refusals"], refusal_word(raw))
            lost_tickers.add(ticker)
            continue
        used_here += 1
        _calls_used += 1
        summary["calls"] += 1

        if raw is None:
            summary["unavailable"] += 1
            _count(summary["refusals"], _last_refusal or "no_payload")
            lost_tickers.add(ticker)
            continue
        if n_raw >= UW_CONTRACT_CAP:
            # R-IV.1513(c)2: re-ask by contract type, out of spare budget only.
            outcome = SPLIT_NO_BUDGET
            if split_spare(allowance, used_here, len(pairs) - i - 1) >= len(SPLIT_TYPES):
                s_raw, s_n, s_spent, outcome = await split_by_type(fetch_expiry, ticker, expiry)
                used_here += s_spent
                _calls_used += s_spent
                summary["calls"] += s_spent
                if s_raw is not None:
                    raw, n_raw = s_raw, s_n
            summary["split"]["%s:%s" % (ticker, expiry.isoformat())] = outcome
            logger.warning("[oqc] %s %s at the cap: %s", ticker, expiry, outcome)
        if n_raw >= UW_CONTRACT_CAP:
            # Per-expiry calls should sit far under the cap; if one does not, the capture is
            # censored and that must be visible rather than averaged over later.
            logger.error("[oqc] %s %s returned %d >= cap %d — CENSORED",
                         ticker, expiry, n_raw, UW_CONTRACT_CAP)
            summary["truncated"].append("%s:%s" % (ticker, expiry.isoformat()))

        contracts = parse_chain(raw, ticker, expiry)
        if not contracts:
            _expiry_known[(ticker, expiry.isoformat())] = False
            summary["absent"] += 1
            continue
        _expiry_known[(ticker, expiry.isoformat())] = True

        rows, centre, method = select_window(contracts)
        summary["atm_methods"][method] = summary["atm_methods"].get(method, 0) + 1
        keep = union.get((ticker, expiry.isoformat()))
        if keep:
            rows, added, missing = merge_union(rows, contracts, keep)
            summary["union_rows"] += added
            summary["union_missing"] += missing
        if not rows:
            summary["absent"] += 1
            continue

        written = await _store(pool, session, slot_key, now, ticker, expiry, dte,
                               rows, centre, method, n_raw)
        summary["captured"] += 1
        summary["rows"] += written
        (saved_tickers if written > 0 else lost_tickers).add(ticker)

    summary["tickers_saved"] = sorted(saved_tickers)
    summary["tickers_missing"] = sorted(lost_tickers - saved_tickers)

    # R-IV.1513(c)1: A SLOT THAT STORED NOTHING STAYS DUE while it is inside its grace. On
    # 11-20 one 429 at 12:20:11 ET shed this job until 12:30:12; the 12:30 slot fired at
    # 12:30:01, stored nothing, and was marked done, so the wake-up at 12:31 -- which would
    # have been served -- found it "already captured". A slot whose every pair the vendor
    # answered as absent had nothing to store and is done; a slot that saved even one ticker
    # is done too, because re-asking it would overwrite those rows with later quotes.
    # `due_slot` still bounds the retry: past the grace the slot is gone, as before.
    #
    # THE CLOSE NEVER RE-ASKS. Its 2-minute grace exists for wake-up phase, not for a second
    # attempt: the loop wakes on 15:59:01, so a re-ask lands at 16:00:01 -- after the close, the
    # one quote this series must never contain, stamped 15:59. A refused close is therefore done
    # once it has been tried, refused calls included.
    stored_nothing = summary["rows"] == 0 and bool(summary["tickers_missing"])
    attempted = bool(used_here or summary["refused"])
    _slot_share_left[slot_key] = max(0, allowance - used_here)
    if slot == CLOSE_SLOT and attempted:
        _slots_done.add(slot_key)
    elif stored_nothing:
        summary["stays_due_until"] = (
            datetime.combine(session, slot)
            + timedelta(minutes=SLOT_GRACE_OVERRIDE_MINUTES.get(slot, SLOT_GRACE_MINUTES))
        ).strftime("%H:%M")
    elif used_here:
        _slots_done.add(slot_key)
    summary["calls_used_session"] = _calls_used
    summary["ceiling"] = ceiling
    await _finish(_run_id, summary, pool)
    _last_result.clear()
    _last_result.update(summary)
    logger.info("[oqc] slot %s: %d pairs captured, %d rows, %d absent, %d unavailable, "
                "%d shed, tickers saved %d, missing %s, %d/%d calls this session%s",
                slot_key, summary["captured"], summary["rows"], summary["absent"],
                summary["unavailable"], summary["shed"], len(summary["tickers_saved"]),
                ",".join(summary["tickers_missing"]) or "none", _calls_used, ceiling,
                ("; grid union %d strikes, %d rows added, %d not in the close chain, read %s"
                 % (summary["union_strikes"], summary["union_rows"],
                    summary["union_missing"], summary["union_read"]))
                if "union_read" in summary else "")
    return summary


def _strike_key(kind: str, strike) -> Tuple[str, float]:
    """(type, strike) with the strike rounded, so NUMERIC(12,4) from the DB and a float
    parsed from an option symbol compare equal."""
    return str(kind), round(float(strike), 4)


async def grid_union(pool, session: date) -> Tuple[Dict[Tuple[str, str], set], Optional[str]]:
    """({(ticker, expiry_iso): {(type, strike)}}, error) -- every strike the 5-minute grid
    stored this session: its strike band and its four named legs.

    Never raises. An unreadable union is reported (summary `union_read`), and the close is
    still captured with its +/-5 window: losing the extra strikes is recoverable for no one,
    but losing the whole close would be worse.
    """
    if pool is None:
        return {}, "no pool"
    out: Dict[Tuple[str, str], set] = {}
    try:
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT ticker, expiry, contract_type, strike FROM option_quote_grid_band"
                " WHERE session_date = $1::date"
                " UNION"
                " SELECT ticker, expiry, contract_type, strike FROM option_quote_grid"
                " WHERE session_date = $1::date", session)
        for r in rows or []:
            exp = r["expiry"]
            exp = exp.isoformat() if hasattr(exp, "isoformat") else str(exp)[:10]
            out.setdefault((r["ticker"], exp), set()).add(
                _strike_key(r["contract_type"], r["strike"]))
        return out, None
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[oqc] grid union unreadable for %s: %s", session, type(exc).__name__)
        return {}, "unreadable: %s" % type(exc).__name__


def merge_union(rows: List[dict], contracts: List[dict], keep: set
                ) -> Tuple[List[dict], int, int]:
    """(rows + the chain's contracts at the union's strikes, added, missing).

    `missing` counts union strikes the close chain no longer lists -- a vendor fact worth
    counting, never filled in.
    """
    have = {_strike_key(r["type"], r["strike"]) for r in rows}
    listed = {_strike_key(c["type"], c["strike"]): c for c in contracts}
    added = [listed[k] for k in sorted(keep) if k in listed and k not in have]
    missing = sum(1 for k in keep if k not in listed)
    return rows + added, len(added), missing


async def _finish(run_id, summary: dict, pool) -> None:
    """Close the slot's job_runs row. Never raises.

    ZERO ROWS IS A FAULT, NOT A SUCCESS -- and under the collector law it is a permanent one:
    the slot it describes cannot be captured again. `completed_defective` is the existing
    vocabulary for "ran to the end and its own output check failed" (R-IV.426(b)), and a
    missing pool is an `error` because the slot is LOST rather than empty.

    FEWER TICKERS THAN IT SHOULD IS ALSO A FAULT (R-IV.1503(b)). Some rows is not every ticker:
    11-13's close stored 22 rows of AAPL, lost the other seven to the governor, and logged
    `ok`. A ticker in `tickers_missing` was lost, not absent, so the slot is
    `completed_defective` and says which.
    """
    if run_id is None:
        return
    try:
        from jobs.job_runs import (STATUS_COMPLETED_DEFECTIVE, STATUS_ERROR, STATUS_OK,
                                   finish_run)
        rows = int(summary.get("rows") or 0)
        missing = list(summary.get("tickers_missing") or [])
        refusals = dict(summary.get("refusals") or {})
        why = refusal_text(refusals)
        # Build 28: the reasons ride on EVERY closed row (an ok slot carries {} -- "nothing was
        # refused" is a reading too), in job_runs.detail, and in the error text when there are any.
        detail = {"refusals": refusals, "planned": summary.get("planned") or 0,
                  "unavailable": summary.get("unavailable") or 0, "shed": summary.get("shed") or 0,
                  # R-IV.1632(c)2, display only: each capped chain's split outcome ("ticker:expiry"
                  # -> split | split_capped | split_failed | split_no_budget) and the chains still
                  # at the 500-contract page after it. {} and [] are readings too.
                  "split": dict(summary.get("split") or {}),
                  "truncated": list(summary.get("truncated") or [])}
        again = summary.get("stays_due_until")
        again_txt = ("; stays due until %s ET" % again) if again else ""
        if pool is None:
            await finish_run(run_id, STATUS_ERROR, rows_touched=rows,
                             error=(("no database pool: slot %s stored nothing%s"
                                     % (summary.get("slot"), again_txt)) if again else
                                    ("no database pool: slot %s is LOST and cannot be recaptured"
                                     % summary.get("slot"))) + why, detail=detail)
        elif rows > 0 and missing:
            saved = len(summary.get("tickers_saved") or [])
            await finish_run(
                run_id, STATUS_COMPLETED_DEFECTIVE, rows_touched=rows,
                error="saved %d of %d tickers; missing %s (%d unavailable, %d shed of %d planned)%s"
                      % (saved, saved + len(missing), ",".join(missing),
                         summary.get("unavailable") or 0, summary.get("shed") or 0,
                         summary.get("planned") or 0, why), detail=detail)
        elif rows > 0:
            await finish_run(run_id, STATUS_OK, rows_touched=rows, detail=detail)
        else:
            await finish_run(
                run_id, STATUS_COMPLETED_DEFECTIVE, rows_touched=0,
                error="stored no rows (%d absent, %d unavailable, %d shed of %d planned)%s%s"
                      % (summary.get("absent") or 0, summary.get("unavailable") or 0,
                         summary.get("shed") or 0, summary.get("planned") or 0, again_txt, why),
                detail=detail)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[oqc] could not close the job_runs record: %s", type(exc).__name__)


async def _store(pool, session: date, slot_key: str, captured_at: datetime,
                 ticker: str, expiry: date, dte: int, rows: List[dict],
                 centre: Optional[float], method: str, n_raw: int) -> int:
    """Insert one (ticker, expiry, slot) batch. Never raises."""
    if pool is None:
        return 0
    written = 0
    try:
        async with pool.acquire() as conn:
            for r in rows:
                try:
                    await conn.execute(
                        """
                        INSERT INTO option_quote_capture
                            (session_date, slot_et, captured_at, ticker, expiry, dte,
                             contract_type, strike, bid, ask, mid, iv, delta,
                             volume, open_interest, atm_strike, atm_method,
                             raw_contract_count, truncated, caller_tag)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,
                                $16,$17,$18,$19,$20)
                        ON CONFLICT (session_date, slot_et, ticker, expiry,
                                     contract_type, strike)
                        DO UPDATE SET
                            captured_at = EXCLUDED.captured_at,
                            bid = EXCLUDED.bid, ask = EXCLUDED.ask, mid = EXCLUDED.mid,
                            iv = EXCLUDED.iv, delta = EXCLUDED.delta,
                            volume = EXCLUDED.volume,
                            open_interest = EXCLUDED.open_interest,
                            atm_strike = EXCLUDED.atm_strike,
                            atm_method = EXCLUDED.atm_method,
                            raw_contract_count = EXCLUDED.raw_contract_count,
                            truncated = EXCLUDED.truncated
                        """,
                        session, slot_key, captured_at, ticker, expiry, dte,
                        r["type"], r["strike"], r["bid"], r["ask"],
                        _mid(r["bid"], r["ask"]), r["iv"], r["delta"],
                        int(r["volume"] or 0), int(r["open_interest"] or 0),
                        centre, method, n_raw, n_raw >= UW_CONTRACT_CAP, CALLER_TAG,
                    )
                    written += 1
                except Exception as exc:                            # noqa: BLE001
                    logger.warning("[oqc] row insert failed %s %s %s: %s",
                                   ticker, expiry, r.get("strike"), type(exc).__name__)
    except Exception as exc:                                        # noqa: BLE001
        logger.error("[oqc] store failed %s %s: %s", ticker, expiry, type(exc).__name__)
    return written


# ---------------------------------------------------------------------------
# the loop and /health
# ---------------------------------------------------------------------------

POLL_SECONDS = 60

#: How far past a slot's opening minute the loop wakes for it (R-IV.1503(b)).
#:
#: A plain 60-second sleep wakes at whatever phase the process started on, so the first
#: wake-up inside a slot lands anywhere in its first minute. For the close that is the whole
#: margin: on 11-13 it landed at 15:59:59.9 ET, the first call went out inside the session,
#: and every call after 16:00:00 met the governor's off-hours quota (320 x 0.25 = 80, with
#: 193 already spent) and came back empty. Measured over the ten sessions before it, the
#: close took 4.2-7.9 s. Waking ONE SECOND after the slot opens leaves ~50 s of it.
SLOT_WAKE_OFFSET_SECONDS = 1.0


def seconds_to_next_wake(now: datetime) -> float:
    """POLL_SECONDS, or less when a slot opens sooner: the loop wakes ON the slot.

    Weekends and holidays need no special case: a wake-up with no slot due costs nothing.
    """
    et = now.astimezone(ET)
    for s in SLOT_TIMES_ET:
        opens = (datetime.combine(et.date(), s, tzinfo=ET)
                 + timedelta(seconds=SLOT_WAKE_OFFSET_SECONDS))
        wait = (opens - et).total_seconds()
        if 0 < wait < POLL_SECONDS:
            return wait
    return float(POLL_SECONDS)


async def run_forever() -> None:
    """Wake every minute and on each slot's opening, capture a slot when one is due.
    Catches everything."""
    import asyncio

    await asyncio.sleep(75)
    while True:
        try:
            await capture_slot()
        except Exception as exc:                                    # noqa: BLE001
            logger.error("[oqc] slot error: %s", exc)
        await asyncio.sleep(seconds_to_next_wake(datetime.now(timezone.utc)))


async def capture_status() -> dict:
    """For /health. A FORWARD collection needs a surface that shows a missed slot.

    Reports the session's slot coverage, not just the last result: "the last slot worked" and
    "every slot worked" are different claims and only the second one means the series is
    usable.
    """
    now_et = datetime.now(timezone.utc).astimezone(ET)

    # EXPECTATION IS NOT CAPTURABILITY, and conflating them hid every miss. Built from
    # `due_slot` first, this list went EMPTY after 15:55 ET -- because `due_slot` returns None
    # once the last slot's grace expires -- so from the close until midnight the surface
    # reported `slots_missed: []` no matter how many slots had actually been lost. The quietest
    # possible reading of a totally failed session, at exactly the hour someone would look.
    #
    # A slot is EXPECTED once its time has passed on a trading day, whether or not it can still
    # be captured. Only then does `slots_missed` mean what its name says.
    # Calendar awareness (R-IV.1529(d)): holidays have zero expected slots; early-close days
    # expect only slots before the early-close time (13:00 ET). Past CALENDAR_HORIZON falls
    # back to the weekday rule.
    from stable_engine.market_calendar import (
        CALENDAR_HORIZON, early_close_time, is_market_holiday,
        calendar_expiry_state,
    )
    today = now_et.date()
    cal_state = calendar_expiry_state(today)
    if today <= CALENDAR_HORIZON and is_market_holiday(today):
        is_session_day = False
    else:
        is_session_day = now_et.weekday() < 5
    ec = early_close_time(today) if today <= CALENDAR_HORIZON else None
    if is_session_day:
        expected = [
            s.strftime("%H:%M") for s in SLOT_TIMES_ET
            if now_et.time() >= s and (ec is None or s < ec)
        ]
    else:
        expected = []

    # THE STORED ROWS ARE THE TRUTH; `_slots_done` IS A PROXY THAT RESETS ON RESTART.
    # Railway restarts on every deploy, so a deploy at 13:00 would empty the in-memory set and
    # this surface would report the morning's slots as MISSED when they were captured and are
    # sitting in the table. That is the same fault as the post-close blindness above, pointing
    # the other way: one hid real misses, this would invent them -- and a surface that cries
    # after every deploy stops being read, which costs the real alarm.
    captured, source = set(_slots_done), "memory"
    try:
        from database.postgres_client import get_postgres_client
        pool = await get_postgres_client()
        if pool is not None:
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT DISTINCT slot_et FROM option_quote_capture"
                    " WHERE session_date = $1::date", now_et.date())
            # Union, not replacement: the DB is authoritative for what was stored, and the
            # in-memory set still knows about a slot captured seconds ago.
            captured |= {r["slot_et"] for r in rows}
            source = "stored_rows"
    except Exception as exc:                                        # noqa: BLE001
        # Named, never silent: "no slot was captured" and "I could not ask" are different
        # claims and only one of them is a fault in the capture.
        source = "memory (db unreadable: %s)" % type(exc).__name__

    missed, pending = _split_missed(expected, captured, now_et)
    result = {
        "job": JOB_NAME,
        "caller_tag": CALLER_TAG,
        "session_et_date": _session_et_date,
        "slots_expected_so_far": len(expected),
        "slots_captured": sorted(captured),
        "slots_missed": missed,
        "slots_pending": pending,
        #: Which of the two sources answered. `memory` after a restart means the figures
        #: describe this process only, not the session -- so the reader knows how far to
        #: trust `slots_missed` instead of assuming it is the session's truth.
        "coverage_source": source,
        "calls_used_session": _calls_used,
        "ceiling": session_ceiling(),
        "tag_registered": tag_is_registered(),
        "last_slot": dict(_last_result) if _last_result else None,
    }
    # Calendar expiry warning (R-IV.1536(g)): surface to /health when approaching or past the
    # list end so a renewer knows before jobs silently revert to weekday-only logic.
    if cal_state != "ok":
        result["calendar_state"] = cal_state
    return result
