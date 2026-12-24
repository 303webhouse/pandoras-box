"""hub_get_positions — unified_positions accessor."""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Literal, Optional

from ..decorators import mcp_tool
from ..envelope import make_response
from services.position_economics import capital_at_risk_from_derived
from services.read_only.positions import list_positions

from models import position_taxonomy as _tx  # TA-123/R-IV.797(c): one author for the three axes
from .. import field_origin as _origin        # convention #42 (TA-177)
from models.accounts import CANONICAL_ACCOUNTS as _CANONICAL_TUPLE
from models.accounts import account_choices as _account_choices
from models.accounts import describe_accounts as _describe_accounts

DESCRIPTION = (
    "Returns positions from the unified_positions table — the canonical source "
    "of truth for Nick's trading book across " + _describe_accounts() +
    ", plus Breakout Prop (untracked). Optionally filtered by account or "
    "status. Use this whenever evaluating portfolio coherence (URSA's "
    "mandatory check), when a trade idea touches an existing position, when "
    "sizing recommendations need awareness of current exposure, when TORO is "
    "evaluating an \"add to existing position\" decision, when PYTHAGORAS is "
    "checking structural risk concentration, when PYTHIA is checking which "
    "positions sit at her key auction levels, when THALES is flagging sector "
    "concentration risk, when DAEDALUS is computing per-account exposure for "
    "sizing math, when PIVOT is pulling existing book context for synthesis, "
    'or when the user asks about "my positions," "open trades," "what am I '
    'holding," or any equivalent.\n\n'
    "Do NOT call this to check live account balances (use "
    "`hub_get_portfolio_balances` for cash/buying power). Do NOT call this "
    "for closed trade outcomes prior to position close (those live in "
    "`signal_outcomes`, a v2 tool).\n\n"
    "Returns full position records including structure, strikes, expiry, "
    "quantity, entry price, current value, unrealized PnL, stop loss, and "
    "account assignment.\n\n"
    # R-IV.780(e)1. Named in the DESCRIPTION, not only in the payload: a committee seat decides
    # whether it can enforce a bucket limit from what this text promises, and until now the text
    # promised nothing about classification because the field was being dropped.
    "**`status=CLOSED` returns CLOSED rows ONLY. EXPIRED and DUPLICATE_OF rows appear only "
    "under `ALL`** (TA-138). A CLOSED filter is not \"everything that has ended\".\n\n"
    # R-IV.1486(c): the one line owed, stated as a rule of its own.
    "**EXPIRED rows are separate from CLOSED rows; `status=ALL` returns both.**\n\n"
    "**`trade_outcome` is NOT an open-position filter. Select open rows with "
    "`open_quantity > 0`** — never by `trade_outcome`, and never by `strategy_tag` "
    "(R-IV.844(d)3, standing for every gate). `trade_outcome` is served AS STORED and is "
    "`UNKNOWN` on a row that ended without a recorded result; until R-IV.844(d)2 it wrongly read "
    "\"OPEN\" on 124 rows that were not open.\n\n"
    "**`strategy_tag` MIXES CLASSIFICATION, SLEEVE TAG AND BUCKET. NO CAP, GATE OR FILTER MAY "
    "BE COMPUTED FROM IT** (TA-123, R-IV.794(b)). It is a DISPLAY STRING only. One column holds "
    "three independent taxonomies, so each row shows whichever was written last and the other "
    "two are simply gone. That is not a presentation nuisance, it under-reads a hard cap: "
    "filtering it for the Roth's 20% tactical cap returned SOXS alone at 8.26% against the truth "
    "of SOXS + TSLQ at 19.50%, because TSLQ's `TACTICAL` had been overwritten by its bucket "
    "`B2`. A limit read off this field is a limit read off the last edit.\n\n"
    "**Read `classification` (`STRATEGIC`/`TACTICAL`), `sleeve_tag` (`TAIL`/`CONVEXITY`) and "
    "`bucket` (`B1`/`B2`/`B3`) instead.** Three independent nullable fields, served on every "
    "row. `classification` is what the hard cap depends on.\n\n"
    "**EVERY VALUE CARRIES ITS OWN BASIS** (TA-126, R-IV.804). `classification_reason` and "
    "`bucket_reason` are served on every row: the ruling the value was written under, or "
    "\"NO BASIS RECORDED — do not gate on this value\" when none was, or why the value is "
    "absent (\"not applicable: ROBINHOOD\" is a decision; \"not recorded\" is a gap). They are "
    "never null for a row carrying a value, because a null basis beside a confident verdict is "
    "how 11 cited classifications came to serve nothing at all.\n\n"
    "**`bucket` IS NOT SAFE TO GATE ON YET** (R-IV.804(c)). Today's buckets were inherited from "
    "the legacy display strings, so they carry no basis of their own. `bucket_coverage` reports "
    "`safe_to_gate`, how many bucketed rows have a basis, and which do not — check it exactly "
    "as you would `cap_enforceable`. TA's deliberate 32-row table (R-IV.803(b)) supplies the "
    "bases; until it lands, read `bucket` for information and gate on nothing.\n\n"
    "**A NULL `bucket` WITH a `bucket_reason` is a DELIBERATE exclusion, not a gap** "
    "(R-IV.807(c)) — a row expired before bucketing, or held as strategic core, or pre-scope. A "
    "null bucket reading \"not recorded\" is the gap. Exactly the distinction "
    "`classification_reason` draws between \"not applicable: ROBINHOOD\" and \"not recorded\".\n\n"
    "**`classification_reason_origin` SAYS WHOSE WORDS THE REASON IS** (R-IV.1048(c)): "
    "`\"stored\"` = the row's own recorded text; `\"computed\"` = this hub authored the sentence. "
    "All of \"NO BASIS RECORDED\", \"not applicable: ROBINHOOD\" and \"not recorded\" are "
    "computed. **486 rows store NULL and are served a confident reason**, so without this field "
    "a reader cites the hub's own sentence back as recorded provenance.\n\n"
    "**THE OWED COLUMNS, served STORED and uninterpreted** (R-IV.1043(e)): `sleeve_reason` (the "
    "third axis's basis — it has one now, R-IV.1041(e)), `orientation_at_entry` (+1/−1, which "
    "the B2 cut reads in preference to any whitelist), `x4_result` and `cut_due` (a date). All "
    "nullable and none written by the build lane, so a null means NOT RECORDED and nothing "
    "more.\n\n"
    "**`cut_status`: THE B2 CUT IS DECIDED ONCE** (R-IV.1665). Where the job has decided, it is "
    "the stored verdict in the typed words: PASSED, TRIGGERED, STRUCTURAL_EXPIRY_STOPPED or "
    "CLOSED_BEFORE_CUT, with the job's own word in `cut_verdict` and the moment in "
    "`cut_decided_at`. It never changes after that, whatever the position does next. Where "
    "`cut_verdict` is null the job has decided nothing, and `cut_status` is the value typed by "
    "POSITIONS, or null for NOT RECORDED.\n\n"
    "**`leverage_factor`: NEGATIVE MEANS INVERSE, and a NULL IS NOT 1x.** POSITIONS owns these "
    "figures. `leverage_factor_recorded` is served beside it precisely so an unrecorded −3x row "
    "cannot be quietly read as unlevered, which would understate its risk threefold. Do not "
    "size or gate on the value while `leverage_factor_recorded` is false.\n\n"
    "**AND CHECK `classification_backfilled` BEFORE ENFORCING ANYTHING.** While it is false the "
    "three fields are present but NOT yet populated, so a `null` there means \"not yet "
    "migrated\", NOT \"this row has no classification\". Reading the first as the second is how "
    "an unenforced cap reports itself as a satisfied one. Values are the principal's and are "
    "never inferred (R-IV.730(a)); an absent value is unknown, never a default.\n\n"
    "SIZE: TWO FIELDS, AND THEY ANSWER DIFFERENT QUESTIONS (convention #29, "
    "R-IV.660). `quantity` is the size the position was OPENED at, including any "
    "adds -- it does NOT shrink when part of the position is closed, because the "
    "cost basis and every percentage computed from it belong to the trade as "
    "taken. `open_quantity` is what is STILL OPEN: the sum of the position's lot "
    "quantities, with closes subtracted. For how much exposure the book carries "
    "right now -- sizing, risk, concentration, an add-to-position decision, or "
    "anything multiplied by a price -- READ `open_quantity`. Reading `quantity` "
    "for that overstates any position that has been partially closed. "
    "`open_quantity_basis` says where the figure came from: `lots` means "
    "measured; a null `open_quantity` means the position has no lots and its "
    "remainder is UNKNOWN -- that is not zero, and it must not be treated as a "
    "flat position. `open_remainder` is an older name for `open_quantity` and "
    "carries the identical value."
)

# R-IV.638(b)4: BUILT from the registry, not typed. `brokerage_link_401k` is GONE from the
# offered values -- it is the retired merged snapshot of the parked 401(a)+403(b) under a
# disputed label, and offering it beside the traded accounts is how a committee member sizes
# off $11,642.35 that is in neither of them. `breakout_prop` stays: it is a real, separate,
# deliberately untracked account, not the retired snapshot.
Account = Literal[tuple(_account_choices() + ["breakout_prop"])]  # type: ignore[misc]
Status = Literal["OPEN", "CLOSED", "ALL"]

_VALID_ACCOUNTS = set(_account_choices()) | {"breakout_prop"}
_VALID_STATUS = {"OPEN", "CLOSED", "ALL"}


def _normalize_account(value: str) -> str:
    """Map our normalized snake_case account names to DB account column values."""
    mapping = {a.lower(): a for a in _CANONICAL_TUPLE}
    mapping["breakout_prop"] = "BREAKOUT_PROP"
    return mapping.get(value, value.upper())


def _classification_backfilled(positions: List[Dict[str, Any]]) -> bool:
    """Has R-IV.794(b)3's backfill run.

    DERIVED FROM THE DATA, deliberately: true as soon as any row carries a classification, so it
    flips by itself the moment the backfill writes its first row and cannot be left stale by a
    constant nobody remembered to bump.

    Its limit, stated rather than discovered: on an empty or fully-ambiguous selection it reads
    false, which is the safe direction — "cannot enforce" rather than "nothing to enforce".
    """
    return any(p.get("classification") for p in positions)


def _iso_day(v: Any) -> Optional[str]:
    """A date field as a plain ISO day, whatever shape it arrives in.

    THREE SHAPES, because this field has two possible producers and a reader must not care
    which one ran. `_row_to_dict` stringifies a `date` to ISO and a `datetime` through
    `iso_utc`, so by the time the MCP sees a row the value is normally a `str` -- but a caller
    that hands over raw asyncpg rows passes the objects themselves.

    NOT a bare `str()`: a datetime would then serve a full timestamp into a field every reader
    treats as a day, which is a quieter wrong answer than the crash this replaces. A string is
    truncated to its first ten characters for the same reason.
    """
    if v is None or v == "":
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    return str(v)[:10]


async def _tactical_pct(rows, *, ticker, status, account) -> Dict[str, Any]:
    """`{ACCOUNT: verdict}` for the capped accounts — R-IV.1167(a). A REMINDER, never a gate.

    WHY IT REFUSES A FILTERED CALL. `tactical_share` filters the rows it is handed by account;
    it cannot know what the caller filtered out. On `ticker="GUSH"` it would report the Roth's
    tactical share as that one position's share of the account -- a number that looks like a
    measurement and understates a limit.

    The cap fields already on this payload do exactly that: measured live, an unfiltered call
    reported `cap_enforceable: true` and a `ticker="XLF"` call reported false, on the same book
    in the same minute. This one refuses instead, because an understated cap figure is worse
    than an absent one -- the entire purpose is noticing that a limit is near.

    So a percentage is produced only when the row set IS the whole open set of a capped
    account: no ticker filter, status OPEN, and either no account filter or a filter naming
    that capped account.
    """
    from models.roth_tactical_cap import CAP_ACCOUNTS, tactical_share

    out: Dict[str, Any] = {}
    blockers = []
    if ticker:
        blockers.append("this call filters on ticker %r, and one ticker is not an account"
                        % ticker)
    if (status or "").upper() != "OPEN":
        blockers.append("the tactical share is over OPEN positions and this call asked for %r"
                        % status)

    wanted = sorted(CAP_ACCOUNTS)
    if account:
        acct_up = (account or "").strip().upper()
        wanted = [a for a in wanted if a == acct_up]
        if not wanted:
            blockers.append("account %r is not one the cap reaches" % account)

    if blockers:
        # NAMED, not just absent. "Not computed" with no reason is indistinguishable from a
        # field nobody implemented.
        for acct in sorted(CAP_ACCOUNTS):
            out[acct] = {"account": acct, "pct": None, "at_or_over": False,
                         "reason": "not computed: " + "; ".join(blockers)}
        return out

    # R-IV.1482: the balances screen's DERIVED value, not the stored `account_balances.balance`
    # (the 401(a)'s stored figure was the 0.00 seed placeholder, the Roth's a 09-24 number).
    try:
        from services.read_only.balances import account_values

        balances = await account_values(wanted)
    except Exception as exc:                                        # noqa: BLE001
        # An unreadable balance means no denominator, and `tactical_share` already refuses to
        # report a percentage of an unusable total rather than calling it zero.
        for acct in wanted:
            out[acct] = {"account": acct, "pct": None, "at_or_over": False,
                         "reason": "not computed: account value unreadable (%s)"
                                   % type(exc).__name__}
        return out

    for acct in wanted:
        av = balances.get(acct) or {}
        out[acct] = tactical_share(rows, acct, av.get("value"),
                                   value_partial=av.get("partial", False),
                                   value_reason=av.get("reason") or (
                                       None if av else "no balances row for this account"))
    return out


def _build_position(row: Dict[str, Any]) -> Dict[str, Any]:
    expiry = row.get("expiry")
    dte = None
    if isinstance(expiry, str) and expiry:
        try:
            dte = (date.fromisoformat(expiry) - date.today()).days
        except ValueError:
            dte = None

    # R-IV.844(d)2: THE STORED VALUE IS SERVED, and a row that is not open is never "OPEN".
    #
    # This RECOMPUTED the outcome and defaulted to "OPEN" for ANY status, so only CLOSED rows
    # ever entered the derivation. Measured on the live book before the fix:
    #
    #   124 non-open rows were served as "OPEN"  -- 84 DUPLICATE_OF and 40 EXPIRED
    #   103 rows served something other than what they store, including 37 EXPIRED rows whose
    #       stored outcome is LOSS
    #   IWM 956 (EXPIRED, stored UNKNOWN) was served as "OPEN", which is how POSITIONS found it
    #
    # Two faults in one expression. It invented a verdict from realized/unrealized instead of
    # reading the column the book keeps, and its DEFAULT asserted the most consequential thing
    # it could -- that the position is still open -- about every status it had not been taught.
    #
    # The derivation is safe to delete: all 534 CLOSED rows carry a stored outcome, and zero of
    # them disagreed with the derived one, so nothing that was right becomes wrong.
    status = (row.get("status") or "").upper()
    stored_outcome = row.get("trade_outcome")
    if stored_outcome:
        outcome = stored_outcome
    elif status == "OPEN":
        outcome = "OPEN"
    else:
        # No result recorded on a row that has ended. "UNKNOWN" is the vocabulary's own word for
        # that -- and it is what the expiry sweep writes -- whereas "OPEN" would be a claim
        # about the book that the row itself contradicts.
        outcome = "UNKNOWN"

    return {
        "position_id": row.get("position_id") or row.get("id"),
        "ticker": row.get("ticker"),
        "account": (row.get("account") or "").lower(),
        "structure": row.get("structure"),
        "quantity": row.get("quantity"),
        "entry_price": row.get("entry_price"),
        "current_price": row.get("current_price"),
        "current_value": row.get("current_value"),
        # Both arrive already derived from the lots (R-IV.526(b)). The old
        # `max_loss or cost_basis` fallback is gone: it put a stored figure back
        # under a lot-derived name for exactly the rows that have no lots, which is
        # the substitution the ruling removes. A row that cannot state its own
        # basis says None, and `basis_reason` says why.
        "unrealized_pnl": row.get("unrealized_pnl"),
        "max_loss": row.get("max_loss"),
        # R-IV.660(b)2. TWO FIGURES, NEVER ONE. `quantity` above is the size OPENED;
        # `open_quantity` is what is still held. `open_remainder` is the older key for the
        # same figure, kept so nothing reading it breaks -- same author, not a second answer.
        "open_quantity": row.get("open_quantity"),
        "open_quantity_basis": row.get("open_quantity_basis"),
        "open_remainder": row.get("open_remainder"),
        "basis_reason": (row.get("derived") or {}).get("basis_reason"),
        "long_strike": row.get("long_strike"),
        "short_strike": row.get("short_strike"),
        "expiry": expiry,
        "dte": dte,
        "stop_loss": row.get("stop_loss"),
        "target": row.get("target") or row.get("target_price"),
        "opened_at": row.get("entry_date") or row.get("created_at"),
        "closed_at": row.get("closed_at"),
        "trade_outcome": outcome,
        # R-IV.780(e)1: SERVED AS STORED. `read_only/positions.py` selects * so the column was
        # always in the row -- it was THIS projection that dropped it, which is why no agent could
        # read a bucket and X4, X10 and B3's limits were unenforceable from the hub.
        #
        # One column, FOUR vocabularies (measured 2026-10-09 across 32 open rows):
        #   classification  STRATEGIC (8, rows 968-975), TACTICAL (1, row 976), CORE (1)
        #   sleeve          TAIL (10), CONVEXITY (8)
        #   TA buckets      B1 (7), B2 (6)
        # Served raw and UNINTERPRETED on purpose. A reader asking "is this tactical?" must not be
        # answered by this lane guessing that TAIL means tactical -- classification is the
        # principal's and is never inferred (R-IV.730(a)). The split into its own column comes
        # with the classification column; until then a consumer sees exactly what is stored.
        "strategy_tag": row.get("strategy_tag"),
        # TA-123 / R-IV.794(b)2: the three independent taxonomies, served separately. A cap is
        # computed from `classification`; `strategy_tag` above is a display string with no
        # authority, because it only ever kept whichever of the three was written last.
        "classification": row.get("classification"),
        "sleeve_tag": row.get("sleeve_tag"),
        "bucket": row.get("bucket"),
        # R-IV.797(c)2: WHY it is null, on the row. "not applicable: ROBINHOOD" and "not
        # recorded" are both NULL in the column and mean opposite things — one is a decision,
        # the other is a gap. Derived from the account rather than stored, so it cannot drift
        # away from the account it describes.
        # R-IV.827(e): the row says its MONEY is outstanding, and why. An expired row whose
        # legs finished in the money settles through assignment at a price only the broker
        # document states, so the sweep flags it rather than inventing one.
        "needs_document": row.get("needs_document"),
        "classification_reason": _tx.classification_reason(
            row.get("account"), row.get("classification"), row.get("classification_reason")),
        # R-IV.1048(c): WHOSE WORDS the line above is. "stored" = the row's own text;
        # "computed" = this hub authored it (NO BASIS RECORDED, "not applicable: ROBINHOOD",
        # "not recorded"). Without this a reader cites the hub's own sentence back as
        # recorded provenance -- 486 rows store NULL and are served a confident reason.
        "classification_reason_origin": _tx.classification_reason_origin(
            row.get("account"), row.get("classification"), row.get("classification_reason")),
        # R-IV.1043(e) + R-IV.1048(c): the five owed columns, served STORED and
        # uninterpreted. All nullable, none written by this lane, so a null here means NOT
        # RECORDED and nothing more.
        "sleeve_reason": row.get("sleeve_reason"),
        "orientation_at_entry": row.get("orientation_at_entry"),
        "x4_result": row.get("x4_result"),
        # NORMALISED, not assumed. This line used to call `.isoformat()` directly and took
        # the whole tool down with `'str' object has no attribute 'isoformat'` the moment a
        # non-null `cut_due` appeared: `_row_to_dict` has always stringified dates before this
        # code sees them. See `_iso_day` for why it accepts three input shapes.
        "cut_due": _iso_day(row.get("cut_due")),
        # R-IV.1665(e)2: the job's stored verdict in the typed words where it has decided, else the typed
        # value; the job's own word and the moment beside it.
        "cut_status": row.get("cut_status"),
        "cut_verdict": row.get("cut_verdict"),
        "cut_decided_at": row.get("cut_decided_at"),
        # R-IV.1052(e)(c)4: NEGATIVE means inverse (TSLQ -2, SRTY -3, SOXS -3). A null is
        # "not recorded", NEVER 1x -- the companion flag exists so a reader cannot quietly
        # treat an unrecorded -3x row as unlevered and understate its risk threefold.
        "leverage_factor": (float(row["leverage_factor"])
                            if row.get("leverage_factor") is not None else None),
        "leverage_factor_recorded": row.get("leverage_factor") is not None,
        # R-IV.804(c): same fail-loud shape. A bucket with no recorded basis says so here
        # rather than reading as a settled verdict.
        "bucket_reason": _tx.bucket_reason(row.get("bucket"), row.get("bucket_reason")),
    }


@mcp_tool(name="hub_get_positions", description=DESCRIPTION)
async def hub_get_positions(
    account: Optional[Account] = None,
    status: Status = "OPEN",
    ticker: Optional[str] = None,
) -> dict:
    """Return positions matching the requested filters."""
    if account is not None and account not in _VALID_ACCOUNTS:
        return make_response(
            status="unavailable",
            error=f"Invalid account '{account}'.",
            summary="Invalid account filter.",
        )
    if status not in _VALID_STATUS:
        return make_response(
            status="unavailable",
            error=f"Invalid status '{status}'. Use OPEN, CLOSED, or ALL.",
            summary="Invalid status filter.",
        )

    rows = await list_positions(
        status=status,
        ticker=ticker,
        account=_normalize_account(account) if account else None,
    )
    if rows is None:
        return make_response(
            status="unavailable",
            error="Positions source unavailable.",
            summary="MCP: positions data unavailable.",
        )

    positions: List[Dict[str, Any]] = [_build_position(r) for r in rows]

    # R-IV.1167(a): the tactical share of each capped account, from the author that already
    # owns the arithmetic. ONLY when this call's rows are that account's whole open set --
    # see `_tactical_pct` for why a filtered call gets None and a reason instead.
    tactical = await _tactical_pct(rows, ticker=ticker, status=status, account=account)

    # R-IV.207(d) / R-IV.526(b): THIS LINE NO LONGER SUMS max_loss.
    #
    # It used to read `max_loss or cost_basis` across every open row, which was not
    # one number: a row with a max_loss contributed a worst case while its
    # neighbour contributed a cost. And max_loss itself carried the wrong contract
    # scope on ten of the seventeen lotted open rows -- WEAT 367 at six-contract
    # scope on three, GUSH frozen at its first lot -- so the published total was
    # understated by $632.08, 13.7%, when measured on 2026-09-24.
    #
    # What is published instead is cost-derived at the open remainder and says so.
    # Rows without lots are excluded and counted, never estimated: the figure is
    # labelled incomplete rather than quietly dropping five positions.
    risk = capital_at_risk_from_derived(rows)
    total_at_risk = risk["capital_at_risk_cost_basis"] or 0.0

    # R-IV.780(e)1: serving the field is not the same as the book being classified. Measured
    # 2026-10-09: 4 of 32 open rows carry NO strategy_tag (ABNB 379, HYG 516, META 527, XLF 978 --
    # all ROBINHOOD options), and for those four X4, X10 and B3 remain unenforceable no matter
    # what this payload carries. Published as a count and a list, because "the field is served"
    # and "every row can be classified" are different claims and only the second enforces a rule.
    untagged = [p["position_id"] for p in positions if not p.get("strategy_tag")]
    data = {
        "account": account,
        "status": status,
        "ticker": ticker.upper() if ticker else None,
        "positions": positions,
        "position_count": len(positions),
        "strategy_tag_basis": (
            "DISPLAY STRING ONLY -- strategy_tag mixes classification, sleeve tag and bucket; "
            "no cap, gate or filter may be computed from it (TA-123, R-IV.794(b)). One column "
            "held three independent taxonomies, so each row kept only whichever was written "
            "last: filtering it for the Roth's 20% tactical cap gave SOXS alone at 8.26% "
            "against the truth of SOXS + TSLQ at 19.50%, TSLQ's TACTICAL having been "
            "overwritten by its bucket B2. Read classification / sleeve_tag / bucket instead. "
            "Never inferred (R-IV.730(a))."),
        # The state flag, so a null in the three fields is not read as a decision. While this
        # is false they are present but unpopulated: null means "not yet migrated", NOT "this
        # row has no classification". Treating the first as the second is how an unenforced cap
        # reports itself as a satisfied one.
        "classification_backfilled": _classification_backfilled(positions),
        # R-IV.797(c)2: counted over the accounts the cap REACHES. Counting the whole book
        # reported 21 missing classifications that are not missing — ROBINHOOD rows are null
        # by design, because Part 4 v2 governs that account by its sleeve ceiling instead.
        "positions_without_classification": sum(
            1 for p in positions
            if _tx.in_cap_scope(p.get("account")) and not p.get("classification")),
        "position_ids_without_classification": [
            p["position_id"] for p in positions
            if _tx.in_cap_scope(p.get("account")) and not p.get("classification")],
        "cap_enforceable": _tx.cap_enforceable(positions),
        # R-IV.804(b): classified rows that serve no basis. Counted because a verdict without
        # a citation is the state TA-126 found on all 11 Fidelity rows, and nothing said so.
        "classifications_without_basis": sum(
            1 for p in positions
            if p.get("classification") and not _tx.has_basis(p, "classification")),
        # R-IV.804(c): the bucket mirror of cap_enforceable.
        "bucket_coverage": _tx.bucket_coverage(positions),
        # R-IV.1167(a): HOW CLOSE EACH CAPPED ACCOUNT IS, from the one author of the
        # arithmetic (`models.roth_tactical_cap.tactical_share`, which the push reminder also
        # uses). DERIVED and GATE-FORBIDDEN: R-IV.1033(e) settled that this cap REMINDS and
        # blocks nothing, so the figure must never become a block.
        #
        # None with a reason on a filtered call -- a share of a subset is not the account's
        # share, and an understated cap figure is worse than an absent one when the whole
        # purpose is noticing a limit being approached.
        "tactical_pct": tactical,
        "tactical_pct_basis": (
            "tactical market value as a percentage of the account's balance, over OPEN "
            "positions, by models.roth_tactical_cap.tactical_share. DERIVED and a REMINDER: "
            "R-IV.1033(e) -- nothing is blocked by it, and convention #42 forbids a gate on "
            "it. `pct` is null with a reason whenever this call's rows are not the whole open "
            "set of a capped account."),
        "cap_scope": list(_tx.CAP_ACCOUNTS),
        "cap_scope_basis": (
            "the 20%% tactical cap reaches %s only; ROBINHOOD is governed by its sleeve "
            "ceiling instead (Part 4 v2), so classification there is NULL by design and each "
            "row says so in `classification_reason`." % ", ".join(_tx.CAP_ACCOUNTS)),
        "positions_without_strategy_tag": len(untagged),
        "untagged_position_ids": untagged,
        **risk,
    }
    # R-IV.548(b): when the caller asked for CLOSED or ALL, say out loud that the
    # risk figure counted the open rows only. A bare "$0 capital at risk" against a
    # CLOSED filter reads as "the book carries no risk", which is a different claim.
    summary = (
        f"{len(positions)} {status.lower()} positions, "
        f"${total_at_risk:,.0f} capital at risk (cost at the open remainder"
        + (f"; {risk['positions_not_open']} closed or expired rows carry realized P&L "
           f"only and are not risk" if risk.get("positions_not_open") else "")
        + ("" if risk["complete"]
           else f"; {risk['positions_excluded']} excluded for want of lots")
        + ")."
        # R-IV.780(e)1: said in the summary too, because a committee seat enforcing a bucket
        # limit reads this line and needs to know the limit cannot be applied to every row.
        + (f" {len(untagged)} of {len(positions)} carry no strategy_tag, so a bucket limit "
           f"cannot be applied to them." if untagged else "")
    )
    if ticker:
        summary = f"{ticker.upper()}: " + summary
    # Convention #42 (TA-177): every served field declares STORED or DERIVED, and no cap, gate
    # or filter may be computed from a DERIVED one. Declared in hub_mcp/field_origin.py rather
    # than inline, so the declaration and the payload can be tested against each other -- a map
    # written beside the dict would drift from it the first time a field was added.
    return make_response(status="ok", data=data, summary=summary, staleness_seconds=60,
                         field_origin=_origin.origin_map("hub_get_positions"))
