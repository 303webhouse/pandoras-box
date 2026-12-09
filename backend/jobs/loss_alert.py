"""R-IV.517(d) + R-IV.526(c) -- the FIDELITY_ROTH loss alert.

Three triggers, all pushed to Discord through the hub's alert webhook:

  T1  UNSTOPPED_LOSS   a FIDELITY_ROTH position with no live broker stop whose
                       open loss reaches LOSS_FRACTION of the account value.
  T2  CLOSE_STOP       a written daily-close stop in the notes, breached AT THE
                       CLOSE (never intraday -- that is a different instrument).
  T3  COST_RECOVERY    any long-premium position of COST_RECOVERY_MIN_CONTRACTS
                       or more contracts whose mark reaches COST_RECOVERY_MULTIPLE
                       times its cost. Book-wide: FIDELITY_ROTH holds no options,
                       so scoping this one to that account would make it dead code.

R-IV.526(c) -- WHAT THIS JOB IS NOT ALLOWED TO READ.

Trade Analysis found `max_loss`, `unrealized_pnl` and anything summed from them
carrying the wrong contract scope: WEAT 367's max_loss is six-lot on a three-lot
remainder, ABNB 379's unrealized_pnl is one contract of two. An alert built on
those columns would inherit the exact fault it exists to catch -- a loss alert
that under-reads a loss by half is worse than no alert, because it is trusted.

So every figure here comes from the position's LOTS -- open remainder = SUM(qty)
(convention #29), cost = SUM(qty x price) -- and from a live mark. The SELECT
names none of `max_loss`, `unrealized_pnl`, `cost_basis`, and the test module
asserts that by reading this module's own source.

A row with no lots therefore has no remainder and no cost, and NOTHING is
substituted for them: it is reported unmeasurable, once per session, on the same
webhook. Falling back to `quantity` and `entry_price` there would reintroduce the
scope the ruling just removed.

THE MARK. The alert does not re-price anything. It takes the hub's own marked
price, which the mark-to-market job writes through the payoff-bound and T1 guards,
and only when that mark is FRESH (`mark_status='OK'` and `mark_checked_at` inside
MARK_MAX_AGE_S). A stale or refused mark fires nothing and is named. Re-pricing
here would mean a second set of UW calls per cycle against a 17,000/day shed
threshold, and two independently-guarded marks that can disagree.

LOGS. R-IV.517(d): status codes and figures only. Rows are named by integer id;
no ticker, no note text, and never the webhook URL.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("loss_alert")

from models.accounts import FIDELITY_401A, FIDELITY_ROTH
from models.accounts import display_name as _account_display

# The DEFAULT scope of the pure functions, not the only account they can be asked about.
ACCOUNT = FIDELITY_ROTH

# ── Every account this job watches — R-IV.632(c)2 ───────────────────────────────────────────
# The alert was written for ONE account and the name was a module constant, so the second
# BrokerageLink account would have been invisible to it: its positions are in the book, its
# losses are real, and a 2% trigger computed from the Roth's value is not its trigger.
# "2% of THAT account's own value" means a threshold per account, from that account's own
# cash ledger and its own positions.
#
# ROBINHOOD is deliberately NOT here. It was never covered, and it is not the same problem:
# it holds options, where this job's T1 "unstopped loss" and the cost-recovery trigger were
# both reasoned about an account that holds none. Adding it is a ruling, not a loop entry.
LOSS_ALERT_ACCOUNTS = (FIDELITY_ROTH, FIDELITY_401A)

# The Roth total in the principal's own positions file, downloaded 2026-09-24 11:09 ET
# (R-IV.539(c); it superseded the ~$11,200 figure R-IV.517(d) started from). It is a
# CONSTANT on purpose: the hub's own account_balances row for this account is what
# money integrity is being built to make trustworthy, and sizing off an untrusted
# aggregate is the failure that ruling exists to stop. Money integrity replaces this
# read; the env var is the principal's lever until then.
DEFAULT_ACCOUNT_VALUE_USD = 11_319.53
ACCOUNT_VALUE_AS_OF = date(2026, 9, 24)

LOSS_FRACTION = 0.02                  # 2% of account value -> $226.39 at $11,319.53
COST_RECOVERY_MULTIPLE = 2.0          # X7, principal's call: 2x-3x cost
COST_RECOVERY_MIN_CONTRACTS = 2       # one contract cannot be half-sold

OPTION_MULTIPLIER = 100.0
MARK_MAX_AGE_S = 30 * 60              # a mark older than this is not a live mark

TICK_SECONDS = 15 * 60
CLOSE_STOP_FROM_HOUR_ET = 16          # the close exists from here...
CLOSE_STOP_UNTIL_HOUR_ET = 20         # ...and the verdict stops being asked for here

TRIGGER_UNSTOPPED_LOSS = "UNSTOPPED_LOSS"
TRIGGER_CLOSE_STOP = "CLOSE_STOP"
TRIGGER_COST_RECOVERY = "COST_RECOVERY"
NOTICE_UNMEASURABLE = "UNMEASURABLE"

#: R-IV.1033(d): what the PHONE calls each trigger. Separate from `_COLOR` and from the
#: Discord titles because the phone line must carry no figure at all -- naming the trigger is
#: the whole payload, and a wording that drifted from the Discord title would be a second
#: author of what the alert MEANS.
_NTFY_KIND = {
    TRIGGER_UNSTOPPED_LOSS: "unstopped loss",
    TRIGGER_CLOSE_STOP: "daily-close stop breached",
    TRIGGER_COST_RECOVERY: "cost recovery available",
}

_COLOR = {
    TRIGGER_UNSTOPPED_LOSS: 0xFF4444,
    TRIGGER_CLOSE_STOP: 0xFF8800,
    TRIGGER_COST_RECOVERY: 0x33CC77,
    NOTICE_UNMEASURABLE: 0x888888,
}

# Sent-this-session memory, so a Redis outage degrades to per-process dedupe rather
# than to no dedupe at all. Keyed (session, trigger, position_id).
_SENT_IN_PROCESS: set = set()


def account_value_usd() -> Optional[float]:
    """The env override, or None. R-IV.551(c) retired the standing constant.

    The figure is now COMPUTED -- derived cash plus the open positions at their marks
    -- so a constant here would be a second answer to a question that has one. The
    env var survives as the principal's lever for a day the ledger cannot answer.
    """
    raw = (os.getenv("LOSS_ALERT_ACCOUNT_VALUE") or "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        logger.warning("LOSS_ALERT_ACCOUNT_VALUE is not a number -- ignored")
        return None
    if v <= 0:
        logger.warning("LOSS_ALERT_ACCOUNT_VALUE is not positive -- ignored")
        return None
    return v


def account_value(rows: List[Dict[str, Any]], derived_cash: Optional[Any],
                  cash_reason: Optional[str] = None,
                  account: str = ACCOUNT) -> Dict[str, Any]:
    """The account's value: DERIVED CASH plus its open positions at their marks.

    `account` scopes which rows count (R-IV.632(c)2). It defaults to the Roth, so every
    existing caller is unchanged, and the pass passes each watched account explicitly --
    a value computed over the wrong account's rows is a threshold for no account at all.

    R-IV.551(c). The $11,319.53 constant is retired -- it was a figure typed off a
    statement, and money integrity now answers the same question from the book
    itself. A constant beside a computed figure is two answers to one question, and
    the stale one always wins the day nobody checks.

    PARTIAL RATHER THAN GUESSED. If a position in scope has no market value -- no
    lots, or no live mark -- its contribution is unknown, and the total says so. It
    is still returned: an understated account makes the 2% trigger SMALLER, so a
    partial figure errs toward alerting, which is the safe direction. What it must
    never do is fill the hole with a number.

    With no derived cash there is no value at all, and the reason travels with the
    None. Inventing zero cash would make the threshold a function of the positions
    alone, which is not the account.
    """
    from decimal import Decimal

    from services.position_economics import money

    cash = None if derived_cash is None else Decimal(str(derived_cash))
    positions = Decimal("0")
    missing: List[Any] = []
    counted = 0
    for r in rows:
        if (r.get("account") or "").upper() != account:
            continue
        if (r.get("status") or "OPEN").upper() != "OPEN":
            continue
        # The same `position_economics` the triggers use, so the account value and
        # the losses measured against it cannot be built from two arithmetics.
        econ = position_economics(_f(r.get("remainder")), _f(r.get("lot_cost")),
                                  _f(r.get("current_price")),
                                  (r.get("asset_type") or "").upper() == "OPTION")
        # This module's `position_economics` names the marked figure `value`; the
        # services module names the same thing `market_value`. Reading the wrong key
        # returns None, which this function would have reported as an unvalued
        # position -- a silently partial account value, which is the one failure it
        # exists to prevent. Its own test caught exactly that.
        mv = None if econ is None else econ.get("value")
        if mv is None:
            missing.append(r.get("id"))
            continue
        positions += Decimal(str(mv))
        counted += 1

    if cash is None:
        return {"value": None, "cash": None, "positions_value": money(positions),
                "positions_counted": counted, "positions_unvalued": missing,
                "partial": bool(missing),
                "reason": cash_reason or "the cash ledger cannot state a balance"}
    return {
        "value": money(cash + positions),
        "cash": money(cash),
        "positions_value": money(positions),
        "positions_counted": counted,
        "positions_unvalued": missing,
        "partial": bool(missing),
        "reason": ("%d position(s) in this account could not be valued, so the "
                   "account value is PARTIAL and understates the book"
                   % len(missing)) if missing else None,
    }


def loss_threshold_usd(value: Optional[float] = None) -> Optional[float]:
    """2% of the account value, rounded HALF-UP to the cent (convention #27).

    Through the same `money()` the position economics uses, so the alert's threshold
    and the figures it compares against cannot round by two different rules. None in,
    None out: no account value, no threshold, and T1 cannot fire on a guess.
    """
    from decimal import Decimal

    from services.position_economics import money

    if value is None:
        value = account_value_usd()
    if value is None:
        return None
    return money(Decimal(str(value)) * Decimal(str(LOSS_FRACTION)))


# -- the stop the hub cannot see ---------------------------------------------

def has_live_broker_stop(row: Dict[str, Any]) -> Optional[bool]:
    """Is a stop actually WORKING at the broker for this row? Returns None: unknown.

    The hub has no field that records it. `stop_loss` is a number the principal
    wrote down; it says nothing about whether an order exists at Fidelity. Stop TYPE
    is one of the positions-screen gaps (gap 3) and lands with it -- until then this
    function is honest about not knowing, rather than reading `stop_loss` as proof.

    The caller treats None as NOT stopped, which is the direction that fails toward
    an alert. An unstopped loss read as stopped is silence on the case the trigger
    was built for; a stopped loss read as unstopped is one Discord line.
    """
    return None


# -- the daily-close stop written in the notes -------------------------------

# "daily close below 43", "stop: close under $43.10", "daily-close stop 43".
# The word "close" is REQUIRED: a bare "stop 43" is the stop_loss column's job, and
# reading it as a close stop would invent an instrument the principal did not write.
_CLOSE_STOP_WITH_STOP_FIRST = re.compile(
    r"stop[\s:]*(?:on|at)?[\s:]*(?:a[\s]*)?(?:daily[\s-]*)?clos(?:e|ing)[\s:]*"
    r"(?P<dir>below|under|beneath|above|over|through)?[\s:]*"
    r"\$?(?P<level>\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_CLOSE_STOP = re.compile(
    r"(?:daily[\s-]*)?clos(?:e|ing)[\s-]*(?:stop)?[\s:]*"
    r"(?P<dir>below|under|beneath|above|over|through)?[\s:]*"
    r"\$?(?P<level>\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


def parse_daily_close_stop(notes: Optional[str],
                           direction: Optional[str]) -> Optional[Tuple[float, str]]:
    """(level, side) for a written daily-close stop, or None.

    `side` is "below" for a long (breached when the close is at or under the level)
    and "above" for a short. An explicit word in the text wins over the position's
    direction, because the principal writing "close above 43" on a long means it.
    """
    if not notes:
        return None
    m = _CLOSE_STOP_WITH_STOP_FIRST.search(notes) or _CLOSE_STOP.search(notes)
    if not m:
        return None
    try:
        level = float(m.group("level"))
    except (TypeError, ValueError):
        return None
    if level <= 0:
        return None
    word = (m.group("dir") or "").lower()
    if word in ("below", "under", "beneath"):
        side = "below"
    elif word in ("above", "over"):
        side = "above"
    else:
        side = "above" if (direction or "").upper() == "SHORT" else "below"
    return level, side


def close_stop_breached(close_price: float, level: float, side: str) -> bool:
    """At or through the level. A close exactly ON a stop is a breach, not a hold."""
    return close_price <= level if side == "below" else close_price >= level


# -- the arithmetic, from lots and a mark only -------------------------------

def _f(x: Any) -> Optional[float]:
    if x is None:
        return None
    if isinstance(x, Decimal):
        return float(x)
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def position_economics(remainder: Optional[float], lot_cost: Optional[float],
                       mark: Optional[float], is_option: bool) -> Optional[Dict[str, float]]:
    """{remainder, cost, value, pnl, unit_cost, multiple} from lots and a mark, or None.

    `lot_cost` is SUM(qty x price) in PRICE units -- dollars for a share, dollars per
    contract for an option -- so the multiplier is applied here, once, in the one
    place that knows the asset type.
    """
    if remainder is None or lot_cost is None or mark is None:
        return None
    if remainder <= 0:
        return None
    mult = OPTION_MULTIPLIER if is_option else 1.0
    cost = lot_cost * mult
    value = mark * remainder * mult
    unit_cost = lot_cost / remainder          # per share / per contract
    return {
        "remainder": remainder,
        "cost": round(cost, 2),
        "value": round(value, 2),
        "pnl": round(value - cost, 2),
        "unit_cost": unit_cost,
        "multiple": (mark / unit_cost) if unit_cost > 0 else 0.0,
    }


def mark_is_live(mark_status: Optional[str], mark_checked_at: Optional[datetime],
                 now: Optional[datetime] = None) -> Tuple[bool, str]:
    """A mark this job may use, or the reason it may not."""
    if (mark_status or "").upper() != "OK":
        return False, "mark_status is %s" % (mark_status or "unset")
    if mark_checked_at is None:
        return False, "the mark carries no check time"
    now = now or datetime.now(timezone.utc)
    if mark_checked_at.tzinfo is None:
        return False, "the mark's check time carries no timezone"
    age = (now - mark_checked_at).total_seconds()
    if age > MARK_MAX_AGE_S:
        return False, "the mark is %d minutes old" % int(age // 60)
    return True, "marked %d minutes ago" % int(max(age, 0) // 60)


# -- evaluation --------------------------------------------------------------

# Named here so the module's own test can assert the SELECT reads none of them.
FORBIDDEN_COLUMNS = ("max_loss", "unrealized_pnl", "cost_basis", "realized_pnl")

POSITION_SQL = """
    SELECT p.id, p.position_id, p.ticker, p.account, p.asset_type, p.structure,
           p.direction, p.notes, p.stop_loss, p.current_price, p.mark_status,
           p.mark_checked_at,
           l.remainder, l.lot_cost
      FROM unified_positions p
      LEFT JOIN (SELECT position_id,
                        SUM(qty)         AS remainder,
                        SUM(qty * price) AS lot_cost
                   FROM position_lots
                  GROUP BY position_id) l
        ON l.position_id = p.position_id
     WHERE p.status = 'OPEN'
"""


def evaluate_rows(rows: List[Dict[str, Any]], *, now: Optional[datetime] = None,
                  session_closes: Optional[Dict[str, float]] = None,
                  after_close: bool = False,
                  expect_live_mark: bool = True,
                  threshold: Optional[float] = None,
                  account_value_usd_: Optional[float] = None,
                  account: str = ACCOUNT) -> List[Dict[str, Any]]:
    """Every alert the book earns right now. Pure: no I/O, so the tests can drive it.

    `expect_live_mark` is False outside the hours when the mark job runs. A mark that
    is hours old at 02:00 ET is the market being shut, not a fault, and reporting it
    as one every night would train the principal to ignore the channel.
    """
    out: List[Dict[str, Any]] = []
    # R-IV.551(c): the threshold comes from the COMPUTED account value. With none,
    # T1 cannot fire -- 2% of an unknown number is not a number, and the caller
    # reports the absence rather than this function inventing a figure to compare.
    if threshold is None:
        threshold = loss_threshold_usd()
    session_closes = session_closes or {}

    for r in rows:
        pid = r.get("position_id")
        rid = r.get("id")
        ticker = r.get("ticker")
        is_option = (r.get("asset_type") or "").upper() == "OPTION"
        remainder = _f(r.get("remainder"))
        lot_cost = _f(r.get("lot_cost"))
        mark = _f(r.get("current_price"))
        in_account = (r.get("account") or "").upper() == account

        live, why = mark_is_live(r.get("mark_status"), r.get("mark_checked_at"), now)

        if remainder is None or lot_cost is None:
            # R-IV.526(b): no lots, no remainder, and nothing stands in for one.
            if in_account:
                out.append({
                    "trigger": NOTICE_UNMEASURABLE, "id": rid, "position_id": pid,
                    "ticker": ticker, "account": r.get("account"),
                    "reason": "it holds no lots, so it has no open remainder and no "
                              "lot cost -- the loss cannot be measured without "
                              "substituting the figures R-IV.526(b) removed",
                })
            continue

        if not live:
            if in_account and expect_live_mark:
                out.append({
                    "trigger": NOTICE_UNMEASURABLE, "id": rid, "position_id": pid,
                    "ticker": ticker, "account": r.get("account"),
                    "reason": "there is no live mark for it: %s" % why,
                })
            continue

        econ = position_economics(remainder, lot_cost, mark, is_option)
        if econ is None:
            continue

        # T1 -- unstopped loss, this account only.
        if (in_account and threshold is not None
                and econ["pnl"] <= -threshold and not has_live_broker_stop(r)):
            out.append({
                "trigger": TRIGGER_UNSTOPPED_LOSS, "id": rid, "position_id": pid,
                "ticker": ticker, "account": r.get("account"),
                "loss": econ["pnl"], "threshold": -threshold,
                "account_value": account_value_usd_,
                "remainder": econ["remainder"], "cost": econ["cost"],
                "value": econ["value"], "mark": mark,
                "written_stop": _f(r.get("stop_loss")),
            })

        # T2 -- a written daily-close stop, breached at the close.
        if after_close:
            parsed = parse_daily_close_stop(r.get("notes"), r.get("direction"))
            close_px = session_closes.get(ticker)
            if parsed and close_px is not None:
                level, side = parsed
                if close_stop_breached(close_px, level, side):
                    out.append({
                        "trigger": TRIGGER_CLOSE_STOP, "id": rid, "position_id": pid,
                        "ticker": ticker, "account": r.get("account"),
                        "close": close_px, "level": level, "side": side,
                        "remainder": econ["remainder"], "pnl": econ["pnl"],
                    })

        # T3 -- long premium, 2+ contracts, at the cost-recovery multiple. Book-wide.
        if (is_option and remainder >= COST_RECOVERY_MIN_CONTRACTS
                and econ["unit_cost"] > 0 and lot_cost > 0
                and econ["multiple"] >= COST_RECOVERY_MULTIPLE):
            out.append({
                "trigger": TRIGGER_COST_RECOVERY, "id": rid, "position_id": pid,
                "ticker": ticker, "account": r.get("account"),
                "multiple": round(econ["multiple"], 2), "mark": mark,
                "unit_cost": round(econ["unit_cost"], 4),
                "remainder": econ["remainder"], "cost": econ["cost"],
                "value": econ["value"], "pnl": econ["pnl"],
            })

    return out


# -- the push ----------------------------------------------------------------

def _body(a: Dict[str, Any]) -> Tuple[str, str]:
    t = a["trigger"]
    tk = a.get("ticker") or "?"
    if t == TRIGGER_UNSTOPPED_LOSS:
        stop_line = ("No field in the hub records whether a stop is live at the broker, "
                     "so this fires as unstopped. Written stop: %s."
                     % ("none" if a.get("written_stop") is None
                        else format(a["written_stop"], "g")))
        return (
            "Unstopped loss - %s" % tk,
            "**%s** (%s) is down **$%s** on %g held, at or past %d%% of the account "
            "($%s of $%s).\nCost $%s -> value $%s at %g.\n%s\nLoss measured from the "
            "lots (open remainder) and the live mark, never from the row's stored "
            "P&L figures (R-IV.526(c))."
            % (tk, a.get("account"), format(abs(a["loss"]), ",.2f"), a["remainder"],
               int(LOSS_FRACTION * 100), format(abs(a["threshold"]), ",.2f"),
               format(a.get("account_value") or 0.0, ",.0f"), format(a["cost"], ",.2f"),
               format(a["value"], ",.2f"), a["mark"], stop_line)
        )
    if t == TRIGGER_CLOSE_STOP:
        word = "at or below" if a["side"] == "below" else "at or above"
        return (
            "Daily-close stop breached - %s" % tk,
            "**%s** (%s) closed at **%g**, %s the written daily-close stop **%g**.\n"
            "%g held; open P&L $%s from lots and the close."
            % (tk, a.get("account"), a["close"], word, a["level"],
               a["remainder"], format(a["pnl"], ",.2f"))
        )
    if t == TRIGGER_COST_RECOVERY:
        return (
            "Cost recovery available - %s" % tk,
            "**%s** (%s) marks **%.2fx** cost (%g against %g paid) on %g contracts.\n"
            "Cost $%s -> value $%s (+$%s). Selling to recover cost leaves the rest free."
            % (tk, a.get("account"), a["multiple"], a["mark"], a["unit_cost"],
               a["remainder"], format(a["cost"], ",.2f"), format(a["value"], ",.2f"),
               format(a["pnl"], ",.2f"))
        )
    return (
        "Loss alert cannot measure %s" % tk,
        "**%s** (%s) is in scope for the loss alert but %s.\nNo trigger can fire on "
        "this row until that is fixed." % (tk, a.get("account"), a["reason"])
    )


def _digest_body(notices: List[Dict[str, Any]]) -> Tuple[str, str]:
    """One line per unmeasurable row, in ONE push.

    These do not resolve on their own -- a row with no lots stays lot-less until
    someone lots it -- so a message per row per session would arrive every day for
    each of them and become the noise the channel is worst at carrying.
    """
    lines = "\n".join(
        "- **%s** (%s): %s" % (n.get("ticker") or "?", n.get("account"), n["reason"])
        for n in notices
    )
    _acct = (notices[0].get("account") if notices else None) or ACCOUNT
    return (
        "Loss alert is blind on %d %s position%s"
        % (len(notices), _account_display(_acct) or _acct,
           "" if len(notices) == 1 else "s"),
        "The loss alert cannot measure these, so no trigger can fire on them:\n%s"
        % lines
    )


async def _post(title: str, description: str, color: int) -> Optional[int]:
    """One webhook post. Returns the HTTP status code, or None if it never left.

    AEGIS: the URL is never logged, and neither is the body -- the body names a
    ticker and can quote the principal's notes.
    """
    url = os.getenv("DISCORD_WEBHOOK_ALERTS") or os.getenv("DISCORD_WEBHOOK_CB") or ""
    if not url:
        logger.warning("no alert webhook configured -- push suppressed")
        return None
    import httpx
    payload = {"embeds": [{
        "title": title,
        "description": description,
        "color": color,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "footer": {"text": "Pandora's Box - position risk"},
    }]}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload)
            return resp.status_code
    except Exception as e:
        logger.error("alert post failed: %s", type(e).__name__)
        return None


def _seconds_to_utc_rollover() -> int:
    now = datetime.now(timezone.utc)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60, int((nxt - now).total_seconds()))


async def _claim(session: date, trigger: str, position_id: str) -> bool:
    """True if this (session, trigger, row) has not been pushed yet.

    Redis first, so the claim survives a redeploy. When Redis cannot answer, the
    in-process set still holds -- a duplicate line is a nuisance, a missed loss is
    the defect this job exists to remove, so an unreadable Redis must not silence it.
    """
    key = (str(session), trigger, position_id)
    if key in _SENT_IN_PROCESS:
        return False
    _SENT_IN_PROCESS.add(key)
    try:
        from database.redis_client import get_redis_client
        r = await get_redis_client()
        if r:
            ok = await r.set("loss_alert:%s:%s:%s" % (trigger, position_id, session),
                             "1", ex=_seconds_to_utc_rollover(), nx=True)
            return bool(ok)
    except Exception:
        logger.warning("dedupe store unreadable -- falling back to in-process memory")
    return True


# -- the tick ----------------------------------------------------------------

def marks_expected(et: datetime) -> bool:
    """Are the mark job's writes due right now? Trading day, 09:30 ET to 17:00 ET.

    The calendar answers whether the day is a session; a holiday it cannot answer for
    is treated as NOT a session here, because the cost of being wrong is a missing
    notice, not a missing alert -- the triggers themselves do not consult this.
    """
    try:
        from stable_engine.market_calendar import is_trading_day_or_none
        if is_trading_day_or_none(et.date()) is not True:
            return False
    except Exception:
        return False
    minutes = et.hour * 60 + et.minute
    return (9 * 60 + 30) <= minutes <= (17 * 60)


# -- what the alert can see (build 21, R-IV.1611(f)) -------------------------------------

#: The first mark run of a session (09:02 ET, the pre-open run; api/portfolio.FIRST_MARK_ET).
FIRST_MARK_ET = (9, 2)
VISION_SQL = "SELECT mark_status, mark_checked_at FROM unified_positions WHERE status = 'OPEN'"


def _et_words(instant: datetime) -> str:
    """'Wed 12/9 4:47 PM ET'."""
    from stable_engine.sessions import to_et
    t = to_et(instant)
    h = t.hour % 12 or 12
    return "%s %d/%d %d:%02d %s ET" % (("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[t.weekday()],
                                      t.month, t.day, h, t.minute, "AM" if t.hour < 12 else "PM")


def next_first_mark(now: datetime) -> Optional[datetime]:
    """The next session's first mark run (09:02 ET on the next trading day, or today's if it
    has not come yet). None when the calendar cannot answer."""
    from datetime import time as _time
    from stable_engine.market_calendar import is_trading_day, next_trading_day
    from stable_engine.sessions import ET, to_et
    try:
        et = to_et(now)
        first = _time(*FIRST_MARK_ET)
        d = et.date() if (is_trading_day(et.date()) and et.time() < first) else next_trading_day(et.date())
        return datetime.combine(d, first, tzinfo=ET)
    except Exception:  # noqa: BLE001
        return None


def vision(rows: List[Dict[str, Any]], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Can T1 and T3 fire right now? They need a mark under 30 minutes old (mark_is_live).

    PAUSED when no open row has one AND the mark job is not due (outside marks_expected): the
    normal state every night and weekend, said in words instead of silence. Inside the window a
    missing mark is the job's existing "no live mark" notice, not a pause. T2 is unaffected: it
    reads the official close. Times only -- no figure, no account, no position."""
    import pytz
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(pytz.timezone("America/New_York"))
    live = [r for r in rows if mark_is_live(r.get("mark_status"), r.get("mark_checked_at"), now)[0]]
    marks = [r["mark_checked_at"] for r in rows
             if r.get("mark_checked_at") is not None and getattr(r["mark_checked_at"], "tzinfo", None)]
    last = max(marks) if marks else None
    t2 = "T2 still reads the official close"
    if live:
        return {"state": "watching", "last_mark_at": last.isoformat() if last else None,
                "resumes_at": None, "t2": t2,
                "words": "Loss alert watching" + (" · last mark %s" % _et_words(last) if last else "")}
    if marks_expected(et):
        # Inside the mark job's window a missing live mark is a fault (the run's own "no live
        # mark" notice), not the nightly pause.
        return {"state": "waiting", "last_mark_at": last.isoformat() if last else None,
                "resumes_at": None, "t2": t2,
                "words": "Loss alert has no live mark" + (" since %s" % _et_words(last) if last else "")
                         + " · the mark job is due · " + t2}
    nxt = next_first_mark(now)
    words = ("Loss alert paused since the last mark%s · resumes at the next session's first mark%s · %s"
             % ((", %s" % _et_words(last)) if last else "",
                (", %s" % _et_words(nxt)) if nxt else "", t2))
    return {"state": "paused", "last_mark_at": last.isoformat() if last else None,
            "resumes_at": nxt.isoformat() if nxt else None, "t2": t2, "words": words}


async def vision_now(now: Optional[datetime] = None) -> Dict[str, Any]:
    from database.postgres_client import get_postgres_client
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        rows = [dict(r) for r in await conn.fetch(VISION_SQL)]
    return vision(rows, now)


async def _session_closes(tickers: List[str], session: date) -> Dict[str, float]:
    """The session's CLOSING price per ticker, from a bar that IS that session.

    R-IV.487's rule: a bar is never named a session it was not stamped with. A
    ticker whose frame holds no bar dated `session` is simply absent here, and T2
    does not fire for it -- yesterday's close compared against today's stop is the
    defect, not a fallback.
    """
    if not tickers:
        return {}
    try:
        from stable_engine.bars_yf import fetch_batch
    except Exception:
        logger.warning("daily bars unavailable -- no close-stop evaluation this tick")
        return {}
    out: Dict[str, float] = {}
    try:
        frames = fetch_batch(sorted(set(tickers)), session - timedelta(days=7), session)
    except Exception as e:
        logger.warning("daily bar fetch failed: %s", type(e).__name__)
        return {}
    for tk, frame in (frames or {}).items():
        if frame is None or getattr(frame, "empty", True):
            continue
        try:
            for idx, row in frame.iterrows():
                d = idx.date() if hasattr(idx, "date") else idx
                if d == session:
                    out[tk] = float(row["Close"])
                    break
        except Exception:
            continue
    return out


async def _account_value_now(rows: List[Dict[str, Any]],
                             account: str = ACCOUNT) -> Dict[str, Any]:
    """The account value from the live book: derived cash + open positions at marks.

    The env override still wins when set, because a day the ledger cannot answer is
    exactly when the principal needs a lever. It is a LEVER, not the default -- the
    default is now computed (R-IV.551(c)).
    """
    override = account_value_usd()
    if override is not None:
        return {"value": override, "cash": None, "positions_value": None,
                "positions_counted": 0, "positions_unvalued": [], "partial": False,
                "reason": "LOSS_ALERT_ACCOUNT_VALUE override is set"}
    try:
        from database.postgres_client import get_postgres_client
        from services.cash_ledger import balance_from_events

        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            events = await conn.fetch(
                """SELECT id, flow_type, amount, activity_date
                     FROM cash_flows WHERE account_name = $1
                    ORDER BY activity_date, id""", account)
        derived = balance_from_events([dict(e) for e in events])
        return account_value(rows, derived["balance"], derived["reason"], account=account)
    except Exception as exc:  # noqa: BLE001
        return account_value(rows, None,
                             "the cash ledger could not be read (%s)" % type(exc).__name__,
                             account=account)


async def run_loss_alert(*, injected_rows: Optional[List[Dict[str, Any]]] = None,
                         now: Optional[datetime] = None) -> Dict[str, Any]:
    """One pass. Never raises.

    `injected_rows` is an acceptance-test seam (convention #30 wants a positive
    control that actually fires); production always passes None.
    """
    result: Dict[str, Any] = {"evaluated": 0, "alerts": 0, "pushed": 0,
                              "suppressed": 0, "statuses": {}}
    try:
        import pytz
        now = now or datetime.now(timezone.utc)
        et = now.astimezone(pytz.timezone("America/New_York"))
        session = et.date()
        # The close-stop verdict is only asked for in a bounded evening window. It is
        # settled once the session's close exists, and the daily-bar fetch behind it
        # is not free -- leaving it open to midnight would re-fetch every 15 minutes
        # all evening for an answer that cannot change.
        after_close = CLOSE_STOP_FROM_HOUR_ET <= et.hour <= CLOSE_STOP_UNTIL_HOUR_ET

        if injected_rows is not None:
            rows = injected_rows
        else:
            from database.postgres_client import get_postgres_client
            pool = await get_postgres_client()
            async with pool.acquire() as conn:
                rows = [dict(r) for r in await conn.fetch(POSITION_SQL)]
        result["evaluated"] = len(rows)
        # R-IV.1611(f)1: the alert's own status says when it cannot see. Logged, never pushed (f)2.
        result["vision"] = vision(rows, now)

        closes: Dict[str, float] = {}
        if after_close:
            want = [r.get("ticker") for r in rows
                    if r.get("ticker") and parse_daily_close_stop(r.get("notes"),
                                                                  r.get("direction"))]
            if want:
                closes = await _session_closes(want, session)

        # ── ONE THRESHOLD PER ACCOUNT — R-IV.632(c)2 ───────────────────────────────
        # "2% of that account's own value". A single threshold across accounts is the
        # wrong number for every account but one: computed off the Roth it would be far
        # too large for a smaller book and too small for a larger one, and the trigger
        # this job exists for would be mis-set in both directions at once.
        #
        # One account's failure must not silence another's: each is valued, thresholded
        # and evaluated on its own, and `per_account` records what each one produced so a
        # reader can see which accounts actually ran.
        alerts: List[Dict[str, Any]] = []
        per_account: Dict[str, Any] = {}
        for _acct in LOSS_ALERT_ACCOUNTS:
            # R-IV.551(c): the account value, computed. Derived cash plus THIS account's
            # open positions at their marks -- not a constant typed off a statement.
            av = await _account_value_now(rows, _acct)
            threshold = loss_threshold_usd(av.get("value"))
            per_account[_acct] = {"account_display": _account_display(_acct),
                                  "account_value": av, "threshold": threshold}
            if threshold is None:
                # Loud: T1 is the trigger this job exists for, and it is not firing.
                logger.warning("loss_alert[%s]: no account value (%s) - the 2%% trigger "
                               "cannot fire this pass", _acct, av.get("reason"))
            elif av.get("partial"):
                logger.warning("loss_alert[%s]: account value is PARTIAL (%d position(s) "
                               "unvalued); the threshold understates and errs toward "
                               "alerting", _acct,
                               len(av.get("positions_unvalued") or []))

            acct_alerts = evaluate_rows(rows, now=now, session_closes=closes,
                                        after_close=after_close,
                                        expect_live_mark=marks_expected(et),
                                        threshold=threshold,
                                        account_value_usd_=av.get("value"),
                                        account=_acct)
            per_account[_acct]["alerts"] = len(acct_alerts)
            alerts.extend(acct_alerts)

        result["per_account"] = per_account
        # The default account's figures stay at the top level under their old keys, so
        # every existing reader of this result keeps working unchanged.
        _default = per_account.get(ACCOUNT) or {}
        av = _default.get("account_value") or {}
        threshold = _default.get("threshold")
        result["account_value"] = av
        result["threshold"] = threshold

        # An account whose value could not be computed says so ONCE, by name. Before, the
        # notice was hard-coded to the single account and would have reported the Roth
        # while a different account was the unmeasurable one.
        for _acct, _info in per_account.items():
            if _info.get("threshold") is not None:
                continue
            _av = _info.get("account_value") or {}
            _label = _info.get("account_display") or _acct
            alerts.append({
                "trigger": NOTICE_UNMEASURABLE, "id": None,
                "position_id": "ACCOUNT:%s" % _acct, "ticker": _label,
                "account": _acct, "account_display": _info.get("account_display"),
                "reason": "the account value cannot be computed (%s), so the "
                          "%d%% loss trigger did not run at all for %s"
                          % (_av.get("reason") or "no reason given",
                             int(LOSS_FRACTION * 100), _label),
            })
        result["alerts"] = len(alerts)

        async def _send(title: str, description: str, trigger: str,
                        claim_id: str, row_id: Any) -> None:
            if not await _claim(session, trigger, claim_id):
                result["suppressed"] += 1
                return
            code = await _post(title, description, _COLOR.get(trigger, 0xFF4444))
            result["statuses"].setdefault(str(code), 0)
            result["statuses"][str(code)] += 1
            if code in (200, 204):
                result["pushed"] += 1
            # R-IV.517(d): status codes and figures only. The row is its integer id.
            logger.info("loss_alert %s id=%s http=%s", trigger, row_id, code)

            # ── R-IV.1033(d): the PHONE gets a money-free line ────────────────────────
            # The Discord body above names the dollar loss, the account value AND the
            # position size -- all three forbidden on a third-party relay by
            # R-IV.901(b)2. So the phone is told WHICH position crossed WHICH threshold
            # and where to look, and every figure stays on the channel we own. This is
            # not a port of the Discord text; it is a different message with the same
            # trigger, which is why it is built here rather than scrubbed from `title`.
            #
            # Runs only AFTER a delivered Discord push and never affects the verdict: a
            # phone failure must not lose an alert that has already been delivered.
            if code in (200, 204):
                try:
                    from integrations.ntfy_push import is_configured
                    from integrations.ntfy_push import send as ntfy_send
                    if is_configured():
                        await ntfy_send(
                            (title.rsplit("-", 1)[-1].strip() or "?")[:12],
                            _NTFY_KIND.get(trigger, "loss threshold"),
                            "threshold crossed — open the hub for figures")
                except Exception as exc:                            # noqa: BLE001
                    logger.warning("loss_alert ntfy leg failed for %s: %s",
                                   trigger, type(exc).__name__)

        notices = [a for a in alerts if a["trigger"] == NOTICE_UNMEASURABLE]
        for a in (a for a in alerts if a["trigger"] != NOTICE_UNMEASURABLE):
            title, description = _body(a)
            await _send(title, description, a["trigger"], a["position_id"], a.get("id"))

        if notices:
            # One digest, claimed against the SET of blind rows: the same set stays
            # quiet, and a row joining or leaving it is news and re-fires.
            ids = ",".join(str(n.get("id")) for n in sorted(
                notices, key=lambda n: str(n.get("id"))))
            title, description = _digest_body(notices)
            await _send(title, description, NOTICE_UNMEASURABLE, ids, ids)

        logger.info("loss_alert pass: evaluated=%d alerts=%d pushed=%d suppressed=%d",
                    result["evaluated"], result["alerts"], result["pushed"],
                    result["suppressed"])
    except Exception as e:
        logger.error("loss_alert pass failed: %s", type(e).__name__)
        result["error"] = type(e).__name__
    return result
