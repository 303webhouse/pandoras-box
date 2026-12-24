"""R-IV.1662: the phone's BOOK, worked out in Python. EVERY POSITION AND FIGURE HERE IS MADE UP."""
import json
import math
import random
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from models import book_reality_b7 as b7
from models import phone_book as pb
from models.accounts import CANONICAL_ACCOUNTS
from services.position_economics import economics

ET = ZoneInfo("America/New_York")
RH, CORE, ROTH = CANONICAL_ACCOUNTS[0], CANONICAL_ACCOUNTS[2], CANONICAL_ACCOUNTS[1]
NOW = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)                 # Wed 1:00 PM ET
NOW_ET = NOW.astimezone(ET)
TODAY = NOW_ET.date()
JAN15 = date(2027, 1, 15)
EVENTS = [{"label": "JOBS", "date": date(2027, 1, 8)}, {"label": "CPI", "date": date(2027, 1, 13)},
          {"label": "FOMC", "date": date(2027, 1, 27)}]
_n = [0]


def row(ticker, structure, qty, price, mark, *, account=RH, long=None, short=None, expiry=None, opened=None,
        fees=0, asset=None, direction="LONG", at=None, **kw):
    """One stored row with its derived block, through the hub's own arithmetic. `opened` is the size bought
    when part of it has been sold since."""
    _n[0] += 1
    pid = "P%d" % _n[0]
    lots = [{"qty": Decimal(str(opened or qty)), "price": Decimal(str(price)), "fees": Decimal(str(fees)),
             "fill_time": datetime(2026, 12, 1, 15, tzinfo=timezone.utc), "id": 1}]
    if opened and opened != qty:
        lots.append({"qty": Decimal(str(qty - opened)), "price": Decimal(str(price)), "fees": Decimal("0"),
                     "fill_time": datetime(2026, 12, 9, 15, tzinfo=timezone.utc), "id": 2})
    asset = asset or ("EQUITY" if structure == "stock" else "OPTION")
    r = {"position_id": pid, "ticker": ticker, "structure": structure, "asset_type": asset, "status": "OPEN",
         "account": account, "direction": direction, "quantity": opened or qty, "long_strike": long,
         "short_strike": short, "expiry": expiry.isoformat() if expiry else None, "current_price": mark,
         "entry_date": "2026-12-%02d" % (1 + _n[0] % 20), "price_updated_at": (at or NOW - timedelta(minutes=5)).isoformat(),
         "mark_before_last_close": False}
    r.update(kw)
    r["derived"] = economics(r, lots, mark)
    return r


def answer(rows, *, quotes=None, vols=None, betas=None, legs=None, ceiling=1000.0, now=NOW, session="regular",
           accounts=None, themes=None, earnings=None, rate=0.04, events=EVENTS):
    names = {r["ticker"] for r in rows}
    accounts = accounts or [{"key": k, "label": k[:4], "value": 10000.0, "partial": False, "cash": 500.0}
                            for k in CANONICAL_ACCOUNTS]
    return pb.assemble(rows, legs=legs or {}, accounts=accounts, days={}, ceiling={"ceiling": ceiling},
                       quotes=quotes if quotes is not None else {t: {"price": 100.0, "at": None, "day_pct": 1.0} for t in names},
                       vols=vols if vols is not None else {t: {"day": 0.3, "term": {}} for t in names},
                       betas=betas if betas is not None else {t: 1.0 for t in names}, rate=rate, events=events,
                       earnings=earnings or {}, themes=themes or {}, now=now, now_et=now.astimezone(ET), session=session)


def line(a, ticker):
    return next(x for x in a["lines"] if x["ticker"] == ticker)


# ── one line per instrument ─────────────────────────────────────────────────────────────────

def test_three_buys_of_one_fund_are_one_line_and_never_across_accounts():
    a = answer([row("FFF", "stock", 10, 50, 60, account=CORE, id=101), row("FFF", "stock", 5, 56, 60, account=CORE, id=102),
                row("FFF", "stock", 1, 62, 60, account=CORE, id=103), row("FFF", "stock", 4, 50, 60, account=ROTH, id=104)])
    got = [x for x in a["lines"] if x["ticker"] == "FFF"]
    assert [(x["account"], x["held"], len(x["pieces"])) for x in got] == [(CORE, 16.0, 3), (ROTH, 4.0, 1)] or \
        sorted((x["account"], x["held"], len(x["pieces"])) for x in got) == sorted([(CORE, 16.0, 3), (ROTH, 4.0, 1)])
    core = next(x for x in got if x["account"] == CORE)
    assert core["cost"] == 842.0 and core["value"] == 960.0 and core["pnl"] == 118.0
    assert core["average"] == round(842 / 16, 4) and core["pnl_pct"] == round(118 / 842 * 100, 1)
    assert core["since"] == min(p["since"] for p in core["pieces"]) and [p["average"] for p in core["pieces"]] == [50.0, 56.0, 62.0]
    assert sum(p["pnl"] for p in core["pieces"]) == core["pnl"] and [p["id"] for p in core["pieces"]] == [101, 102, 103]


def test_shares_and_options_of_one_name_stay_apart_and_so_do_two_expiries():
    a = answer([row("AAA", "stock", 10, 90, 100), row("AAA", "long_call", 1, 2, 3, long=110, expiry=JAN15),
                row("AAA", "long_call", 1, 2, 3, long=110, expiry=date(2027, 2, 19)),
                row("AAA", "long_call", 2, 2.5, 3, long=110, expiry=JAN15)])
    assert [(x["kind"], x["what"], x["held"]) for x in a["lines"]] == [
        ("option", "110 C", 3.0), ("option", "110 C", 1.0), ("shares", "SHARES", 10.0)]
    assert a["scopes"]["ALL"]["open"]["lines"] == 3
    assert len({x["id"] for x in a["lines"]}) == 3


def test_the_size_held_is_used_and_not_the_size_opened():
    whole = answer([row("AAA", "long_put", 2, 3, 4, long=100, expiry=JAN15)])
    part = answer([row("AAA", "long_put", 2, 3, 4, long=100, expiry=JAN15, opened=5)])
    for k in ("cost", "value", "pnl", "risk", "held"):
        assert line(whole, "AAA")[k] == line(part, "AAA")[k], k
    assert whole["scopes"]["ALL"]["moves"]["cells"] == part["scopes"]["ALL"]["moves"]["cells"]


# ── the payoff ──────────────────────────────────────────────────────────────────────────────

def test_a_call_spread_as_drawn():
    a = answer([row("CCC", "call_debit_spread", 3, 190 / 300, 302 / 300, long=80, short=85, expiry=JAN15)],
               quotes={"CCC": {"price": 78.9, "at": None, "day_pct": 1.3}})
    ln, one = line(a, "CCC"), line(a, "CCC")["one"]
    assert ln["what"] == "80/85 C" and ln["held"] == 3 and ln["days"] == 23
    assert ln["pnl"] == 112.0 and ln["pnl_pct"] == round(112 / 190 * 100, 1)
    assert (one["max_gain"], one["max_loss"], one["break_even"], one["needs_pct"]) == (1310.0, 190.0, 80.63, 2.2)
    assert one["made_pct"] == 9 and not one["gain_open"] and not one["loss_open"]
    xs = [p[0] for p in one["line"]]
    assert 80.0 in xs and 85.0 in xs and xs == sorted(xs) and xs[0] < 78.9 - 78.9 * 0.3 * math.sqrt(23 / 365)
    assert dict((x, y) for x, y in one["line"])[85.0] == 1310.0 and one["line"][0][1] == -190.0
    assert [e["label"] for e in ln["events"]] == ["JOBS", "CPI"]


@pytest.mark.parametrize("r,gain,loss,evens,open_side", [
    (dict(structure="put_debit_spread", qty=2, price=0.91, mark=0.7, long=50, short=45), 818.0, 182.0, [49.09], None),
    (dict(structure="long_call", qty=1, price=1.45, mark=0.8, long=120), None, 145.0, [121.45], "gain"),
    (dict(structure="long_put", qty=4, price=0.5, mark=0.4, long=30), 11800.0, 200.0, [29.5], None),
    (dict(structure="put_credit_spread", qty=1, price=1.2, mark=0.6, long=45, short=50), 120.0, 380.0, [48.8], None),
    (dict(structure="short_put", qty=1, price=2.0, mark=1.0, short=40), 200.0, 3800.0, [38.0], None),
    (dict(structure="short_call", qty=1, price=2.0, mark=1.0, short=40), 200.0, None, [42.0], "loss"),
])
def test_the_most_it_makes_and_loses(r, gain, loss, evens, open_side):
    r = dict(r)
    a = answer([row("AAA", r.pop("structure"), r.pop("qty"), r.pop("price"), r.pop("mark"), expiry=JAN15, **r)],
               quotes={"AAA": {"price": 47.0, "at": None, "day_pct": None}})
    one = line(a, "AAA")["one"]
    assert (one["max_gain"], one["max_loss"], one["break_evens"]) == (gain, loss, evens)
    assert (one["gain_open"], one["loss_open"]) == (open_side == "gain", open_side == "loss")


def test_fees_are_in_the_cost_and_so_in_the_break_even():
    one = line(answer([row("AAA", "long_call", 1, 1.0, 1.0, long=100, expiry=JAN15, fees=1.3)]), "AAA")["one"]
    assert one["max_loss"] == 101.3 and one["break_evens"] == [101.013]


def test_four_stored_legs_and_a_ratio():
    legs = {"X": [{"option_type": t, "side": s, "strike": k, "expiry": JAN15, "qty": 2} for t, s, k in
                  (("PUT", "LONG", 90), ("PUT", "SHORT", 95), ("CALL", "SHORT", 105), ("CALL", "LONG", 110))]}
    r = row("AAA", "iron_condor", 2, 1.5, 1.0, expiry=JAN15)
    r["position_id"] = "X"
    ln = line(answer([r], legs=legs), "AAA")
    assert ln["what"] == "90/95/105/110"
    r2 = row("BBB", "call_ratio_spread", 1, 1.0, 1.2, expiry=JAN15)
    r2["position_id"] = "Y"
    legs2 = {"Y": [{"option_type": "CALL", "side": "LONG", "strike": 100, "expiry": JAN15, "qty": 1},
                   {"option_type": "CALL", "side": "SHORT", "strike": 110, "expiry": JAN15, "qty": 2}]}
    one = line(answer([r2], legs=legs2), "BBB")["one"]
    assert one["loss_open"] and one["max_loss"] is None and one["max_gain"] == 900.0
    assert one["break_evens"] == [101.0, 119.0]


@pytest.mark.parametrize("held,opened,sizes,ratios", [
    (2, None, (2, 2, 2), [1, 1, 1]),             # two spreads and two puts, held whole
    (1, None, (2, 2, 1), [2, 2, 1]),             # one of a thing made of two spreads and a put
    (2, None, (4, 4, 2), [2, 2, 1]),
    (1, 2, (2, 2, 2), [2, 2, 2]),                # half sold and its legs never scaled: cannot be told apart, see below
])
def test_a_composite_is_divided_by_the_units_it_was_stored_for(held, opened, sizes, ratios):
    r = row("AAA", "put_debit_spread+long_put", held, 1, 1, expiry=JAN15, opened=opened)
    legs = [{"option_type": "PUT", "side": s, "strike": k, "expiry": JAN15, "qty": q}
            for (s, k), q in zip((("LONG", 100), ("SHORT", 95), ("LONG", 90)), sizes)]
    assert [l["ratio"] for l in pb.legs_of(r, legs)] == ratios


def test_a_named_structure_half_sold_keeps_its_shape_whatever_its_legs_say():
    r = row("AAA", "put_debit_spread", 2, 1, 1, expiry=JAN15, opened=5)
    legs = [{"option_type": "PUT", "side": s, "strike": k, "expiry": JAN15, "qty": 5} for s, k in (("LONG", 100), ("SHORT", 95))]
    assert [l["ratio"] for l in pb.legs_of(r, legs)] == [1, 1]


def test_a_calendar_has_no_single_result_at_expiry_and_is_still_priced():
    r = row("AAA", "calendar", 1, 1.0, 1.3, expiry=JAN15)
    r["position_id"] = "Z"
    legs = {"Z": [{"option_type": "CALL", "side": "SHORT", "strike": 100, "expiry": JAN15, "qty": 1},
                  {"option_type": "CALL", "side": "LONG", "strike": 100, "expiry": date(2027, 2, 19), "qty": 1}]}
    ln = line(answer([r], legs=legs), "AAA")
    assert "line" not in ln["one"] and "reach" not in ln and ln["pnl"] == 30.0


def test_a_structure_nobody_described_is_not_guessed_at():
    a = answer([row("AAA", "put_debit_spread+long_put", 1, 1.0, 1.3, long=50, short=45, expiry=JAN15)])
    ln = line(a, "AAA")
    assert "max_gain" not in ln["one"] and ln["one"]["model_why"] and ln["pnl"] == 30.0
    assert a["scopes"]["ALL"]["moves"]["state"] == "no_reading"


# ── REACH ───────────────────────────────────────────────────────────────────────────────────

def test_reach_is_the_break_even_in_usual_moves_left():
    vols = {"AAA": {"day": 0.3, "term": {JAN15.isoformat(): 0.4}}}
    usual = 100 * 0.4 * math.sqrt(23 / 365)
    far = line(answer([row("AAA", "long_call", 1, 2.0, 1.0, long=105, expiry=JAN15)], vols=vols), "AAA")
    assert far["reach"] == round((107 - 100) / usual, 2) and far["one"]["range"] == [round(100 - usual, 2), round(100 + usual, 2)]
    past = line(answer([row("AAA", "long_put", 1, 2.0, 9.0, long=110, expiry=JAN15)], vols=vols), "AAA")
    assert past["reach"] == -round(8 / usual, 2)


def test_a_stock_without_a_volatility_of_its_own_is_measured_with_the_options():
    r = row("AAA", "long_call", 1, 4.0, 3.9, long=100, expiry=JAN15)
    with_own = line(answer([r], vols={"AAA": {"day": 0.38, "term": {}}}), "AAA")
    l = line(answer([r], vols={}), "AAA")
    assert l["one"]["vol_from"] == "mark" and l["reach"] is not None and l["one"]["range"]
    assert l["one"]["range"][1] == pytest.approx(100 * (1 + l["one"]["vol"] * math.sqrt(23 / 365)), abs=0.02)
    assert "usual_day_pct" not in l["one"] and with_own["one"]["range"] != l["one"]["range"]


def test_volatility_between_two_expiries_is_read_in_variance():
    term = {"2027-01-08": 0.30, "2027-01-22": 0.36}
    v = pb.vol_at(term, JAN15, TODAY)
    t0, t1, t = 16, 30, 23
    assert v == pytest.approx(math.sqrt((0.09 * t0 + (0.1296 * t1 - 0.09 * t0) * (t - t0) / (t1 - t0)) / t))
    assert pb.vol_at(term, date(2027, 3, 19), TODAY) == 0.36 and pb.vol_at(term, date(2026, 12, 30), TODAY) == 0.30
    assert pb.vol_at({}, JAN15, TODAY) is None


# ── the ladder ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("structure,long,short,mark,price", [
    ("long_put", 95, None, 2.4, 3.0), ("long_call", 105, None, 2.0, 1.0),
    ("put_debit_spread", 95, 90, 1.1, 2.0), ("call_debit_spread", 106, 111, 1.0, 2.0), ("stock", None, None, 100.0, 90.0)])
@pytest.mark.parametrize("beta", [1.0, -2.9, 0.02, 1.7])
def test_the_same_cells_as_the_ladder_that_was_checked(structure, long, short, mark, price, beta):
    """QUERY recomputed b7's rows and they passed (R-IV.1654): the same inputs give the same cells here."""
    r = row("AAA", structure, 3, price, mark, long=long, short=short, expiry=None if structure == "stock" else JAN15)
    a = answer([r], betas={"AAA": beta})
    mine = {c["spy"]: c["usd"] for c in a["scopes"]["ALL"]["moves"]["cells"]}
    theirs = b7.position_cells(dict(r, quantity=3), spot=100.0, beta=beta, r=0.04, today=TODAY)
    assert theirs["cells"] is not None, theirs["reason"]
    for spy, usd in zip(b7.SCENARIOS, theirs["cells"]):
        assert mine[spy] == pytest.approx(usd, abs=0.75), (structure, spy)
    assert 10.0 in mine and list(mine) == [10.0, 5.0, 3.0, -3.0, -5.0, -10.0]


def test_what_he_owes_is_priced_with_its_sign():
    a = answer([row("AAA", "short_put", 1, 3.0, 2.4, short=95, expiry=JAN15)])
    cells = [c["usd"] for c in a["scopes"]["ALL"]["moves"]["cells"]]
    assert cells[0] > 0 > cells[-1] and cells == sorted(cells, reverse=True)
    mirror = answer([row("AAA", "long_put", 1, 3.0, 2.4, long=95, expiry=JAN15)])
    assert [c["usd"] for c in mirror["scopes"]["ALL"]["moves"]["cells"]] == [-c for c in cells]
    spread = answer([row("AAA", "put_credit_spread", 1, 1.5, 1.2, long=90, short=95, expiry=JAN15)])
    got = [c["usd"] for c in spread["scopes"]["ALL"]["moves"]["cells"]]
    assert got[0] > 0 > got[-1] and max(got) <= 121 and min(got) >= -381


def test_an_ordinary_spread_at_the_money_is_priced_from_its_own_mark():
    """Its value rises and then falls with volatility, so the two ends of the range both sit below it:
    the older solver refuses it (b7 says "outside the 1%-500% vol range")."""
    legs = [{"type": "CALL", "sign": 1, "strike": 100.0, "expiry": JAN15, "ratio": 1.0},
            {"type": "CALL", "sign": -1, "strike": 105.0, "expiry": JAN15, "ratio": 1.0}]
    years = [23 / 365] * 2
    worth = pb.unit_worth(legs, 100.0, years, 0.04, 0.25)
    refused = b7.position_cells({"ticker": "AAA", "structure": "call_debit_spread", "quantity": 1, "expiry": JAN15,
                                 "long_strike": 100, "short_strike": 105, "current_price": worth / 100}, spot=100.0,
                                beta=1.0, r=0.04, today=TODAY)
    assert refused["cells"] is None and "vol range" in refused["reason"]
    assert pb.vol_from_value(legs, 100.0, years, 0.04, worth, 0.25) == pytest.approx(0.25, abs=1e-6)
    owed = [dict(l, sign=-l["sign"]) for l in legs]
    assert pb.vol_from_value(owed, 100.0, years, 0.04, -worth, 0.25) == pytest.approx(0.25, abs=1e-6)
    a = answer([row("AAA", "call_debit_spread", 1, 2, round(worth / 100, 4), long=100, short=105, expiry=JAN15)])
    m = a["scopes"]["ALL"]["moves"]
    assert m["lines"] == 1 and m["stock_vol"] == 0 and line(a, "AAA")["one"]["vol_from"] == "mark"


def test_a_spread_no_single_volatility_explains_uses_the_stocks_own_and_says_so():
    a = answer([row("AAA", "call_debit_spread", 1, 2, 2.6, long=100, short=105, expiry=JAN15)])
    m = a["scopes"]["ALL"]["moves"]
    assert m["lines"] == 1 and m["stock_vol"] == 1 and line(a, "AAA")["one"]["vol_from"] == "stock"
    cells = [c["usd"] for c in m["cells"]]
    assert cells == sorted(cells, reverse=True) and cells[0] > 0 > cells[-1]
    a = answer([row("AAA", "call_debit_spread", 1, 2, 2.6, long=100, short=105, expiry=JAN15)], vols={})
    assert a["scopes"]["ALL"]["moves"]["left_out"] == [{"ticker": "AAA", "why": "no volatility explains its price"}]


@pytest.mark.parametrize("vol", [0.08, 0.2, 0.45, 1.3, 3.0])
@pytest.mark.parametrize("kind,sign,strike", [("CALL", 1, 104.0), ("PUT", -1, 97.0), ("PUT", 1, 120.0)])
def test_a_single_option_gives_its_volatility_back(vol, kind, sign, strike):
    legs, years = [{"type": kind, "sign": sign, "strike": strike, "expiry": JAN15, "ratio": 1.0}], [23 / 365]
    worth = pb.unit_worth(legs, 100.0, years, 0.04, vol)
    if abs(worth) > 0.5 and abs(worth - pb.unit_worth(legs, 100.0, years, 0.04, 0.01)) > 0.01:
        assert pb.vol_from_value(legs, 100.0, years, 0.04, worth) == pytest.approx(vol, rel=1e-4)


def test_a_mark_is_read_against_the_stock_of_its_own_moment():
    """9:33 AM: the stock opened 5% lower, the option still carries last night's close (the 9:17 run)."""
    from utils.options_math import bs_price
    at = datetime(2026, 12, 23, 9, 33, tzinfo=ET)
    worth = lambda s, days, vol=0.30: bs_price(s, 100.0, days / 365.0, 0.04, vol, "CALL")       # noqa: E731
    r = row("AAA", "long_call", 2, 4.0, round(worth(100.0, 24), 4), long=100, expiry=JAN15,
            at=at.replace(minute=17), mark_run="pre-open")
    quote = {"price": 95.0, "at": None, "day_pct": -5.0, "day": TODAY, "kind": "now", "closes": {date(2026, 12, 22): 100.0}}
    one = line(answer([r], quotes={"AAA": quote}, now=at.astimezone(timezone.utc)), "AAA")["one"]
    assert one["vol"] == pytest.approx(0.30, abs=1e-3) and one["now"] == 95.0
    assert one["stock1"] == pytest.approx(200 * (worth(96.0, 23) - worth(95.0, 23)), abs=0.02)
    # the same minute with last night's close not known: the new price is all there is
    blind = line(answer([r], quotes={"AAA": dict(quote, closes={})}, now=at.astimezone(timezone.utc)), "AAA")["one"]
    assert blind["vol"] > 0.45


@pytest.mark.parametrize("at,run,want", [
    (datetime(2026, 12, 23, 9, 17), "pre-open", datetime(2026, 12, 22, 16, 0)),
    (datetime(2026, 12, 28, 9, 2), "pre-open", datetime(2026, 12, 25, 16, 0)),                   # the plain weekday rule
    (datetime(2026, 12, 23, 11, 47), None, datetime(2026, 12, 23, 11, 47)),
    (datetime(2026, 12, 23, 16, 47), "post-close", datetime(2026, 12, 23, 16, 47)),
    (datetime(2026, 12, 26, 12, 0), None, datetime(2026, 12, 25, 16, 0))])                       # a Saturday
def test_which_session_a_mark_speaks_of(at, run, want):
    r = {"mark_as_of": at.replace(tzinfo=ET).astimezone(timezone.utc).isoformat(), "mark_run": run}
    assert pb.marked_in([r], NOW_ET, pb._weekday_before) == want.replace(tzinfo=ET)
    assert pb.marked_in([r, {"mark_as_of": None}], NOW_ET, pb._weekday_before) is None


def test_now_times_the_size_is_what_a_share_line_is_worth():
    rows = [row("FFF", "stock", 10, 40.0, 50.10), row("FFF", "stock", 30, 44.0, 50.14)]
    quote = {"price": 50.90, "at": None, "day_pct": 1.8, "day": TODAY, "kind": "now", "closes": {date(2026, 12, 22): 50.0}}
    l = line(answer(rows, quotes={"FFF": quote}), "FFF")
    assert l["one"]["now"] * l["held"] == pytest.approx(l["value"]) and l["one"]["now"] == pytest.approx(50.13)
    assert l["one"]["day_pct"] == 0.26 and l["one"]["now_kind"] == "now"
    closed = [dict(r, mark_run="post-close") for r in rows]
    assert line(answer(closed, quotes={}), "FFF")["one"]["now_kind"] == "close"
    assert line(answer(closed, quotes={}), "FFF")["one"]["day_pct"] is None                      # no close to compare with
    old = [dict(r, price_updated_at=(NOW - timedelta(minutes=50)).isoformat()) for r in rows]
    assert line(answer(old, quotes={"FFF": quote}), "FFF")["one"]["now_kind"] == "late"


def test_a_line_that_cannot_be_priced_is_left_out_and_counted():
    a = answer([row("AAA", "stock", 10, 90, 100), row("BBB", "stock", 10, 90, 100),
                row("CCC", "long_call", 1, 2, None, long=110, expiry=JAN15)], betas={"AAA": 1.0, "BBB": None, "CCC": 1.0})
    m = a["scopes"]["ALL"]["moves"]
    assert m["lines"] == 1 and sorted(x["ticker"] for x in m["left_out"]) == ["BBB", "CCC"]
    assert {c["spy"]: c["usd"] for c in m["cells"]}[10.0] == 100
    assert a["scopes"]["ALL"]["spy1"] == {"state": "ok", "usd": 10, "lines": 1}


def test_one_day_and_one_point_of_volatility_have_the_signs_they_should():
    a = answer([row("AAA", "long_call", 2, 2, 3, long=102, expiry=JAN15)])
    one = line(a, "AAA")["one"]
    assert one["day1"] < 0 < one["vol1"] and 0 < one["stock1"] < 200
    s = a["scopes"]["ALL"]
    assert s["day1"]["usd"] == one["day1"] and s["vol1"] == {"state": "ok", "usd": one["vol1"], "of": 1, "priced": 1}
    short = line(answer([row("AAA", "short_call", 2, 2, 3, short=102, expiry=JAN15)]), "AAA")["one"]
    assert short["day1"] == -one["day1"] and short["vol1"] == -one["vol1"]


def test_the_last_day_counts_hours_and_ends_at_the_close():
    at = lambda h, m=0: datetime(2027, 1, 15, h, m, tzinfo=ET)                                 # noqa: E731
    assert pb.years_left(JAN15, at(10)) == pytest.approx(6 / 24 / 365)
    assert pb.years_left(JAN15, at(16, 30)) == 0.0 and pb.years_left(JAN15, at(9) + timedelta(days=1)) == 0.0
    assert pb.years_left(JAN15, at(9) - timedelta(days=1)) == 1 / 365


# ── an unknown stays unknown ────────────────────────────────────────────────────────────────

def test_a_piece_without_a_price_leaves_its_line_without_a_result():
    rows = [row("AAA", "stock", 10, 90, 100), row("AAA", "stock", 5, 90, None), row("BBB", "stock", 2, 10, 11)]
    a = answer(rows)
    ln = line(a, "AAA")
    assert ln["pnl"] is None and ln["value"] is None and ln["held"] == 15.0 and ln["cost"] == 1350.0 and ln["why"]
    o = a["scopes"]["ALL"]["open"]
    assert (o["usd"], o["priced"], o["lines"], o["pct"]) == (2.0, 1, 2, 10.0)


def test_a_book_with_no_price_at_all_has_no_result_and_no_zero():
    o = answer([row("AAA", "stock", 10, 90, None)])["scopes"]["ALL"]["open"]
    assert o == {"state": "no_reading", "lines": 1, "priced": 0}


@pytest.mark.parametrize("session,minutes,before_close,late", [
    ("regular", 5, False, False), ("regular", 34, False, False), ("regular", 36, False, True),
    ("after_hours", 300, False, False), ("overnight", 900, False, False), ("closed", 4000, True, True), ("regular", 1, True, True)])
def test_late_is_from_before_the_last_close_or_two_missed_runs(session, minutes, before_close, late):
    r = row("AAA", "stock", 1, 9, 10, at=NOW - timedelta(minutes=minutes), mark_before_last_close=before_close)
    assert line(answer([r], session=session), "AAA")["late"] is late


# ── ROOM, expiries, the top bet ─────────────────────────────────────────────────────────────

def test_room_counts_the_option_account_only_and_a_credit_at_its_worst_case():
    rows = [row("AAA", "long_call", 1, 3, 4, long=110, expiry=JAN15),                          # 300 paid
            row("BBB", "put_credit_spread", 1, 1.2, 1.0, long=45, short=50, expiry=JAN15),     # worst 380
            row("CCC", "stock", 10, 50, 55), row("DDD", "stock", 10, 50, 55, account=CORE)]
    a = answer(rows, ceiling=1000.0)
    want = {"state": "ok", "usd": 320, "used_pct": 68, "ceiling": 1000, "at_risk": 680}
    assert a["scopes"]["ALL"]["room"] == want and a["scopes"][RH]["room"] == want and "room" not in a["scopes"][CORE]


@pytest.mark.parametrize("ceiling", [None, 0])
def test_room_is_blank_without_a_ceiling(ceiling):
    a = pb.room_block({"ceiling": ceiling, "partial_reason": "an account is short a price"}, [])
    assert a == {"state": "no_reading", "reason": "an account is short a price"}


def test_over_the_ceiling_is_said_and_not_hidden():
    r = pb.room_block({"ceiling": 100}, [{"account": RH, "kind": "option", "risk": 150.0}])
    assert r["usd"] == -50 and r["used_pct"] == 150


def test_at_risk_by_expiry_with_the_report_that_falls_before_each():
    d = [date(2026, 12, 30), date(2027, 1, 8), date(2027, 1, 15), date(2027, 2, 19)]
    rows = [row("AAA", "long_call", 1, 1.82, 2, long=110, expiry=d[0]), row("BBB", "long_call", 1, 1.45, 2, long=110, expiry=d[1]),
            row("CCC", "long_call", 2, 3, 2, long=110, expiry=d[2]), row("DDD", "long_call", 1, 2, 2, long=110, expiry=d[3])]
    e = answer(rows)["scopes"]["ALL"]["expiry"]
    assert e["total"] == 1127 and e["missing"] == 0
    assert [(x["date"], x["usd"], x["soon"], (x.get("event") or {}).get("label")) for x in e["days"]] == [
        ("2026-12-30", 182, True, None), ("2027-01-08", 145, False, "JOBS"), ("2027-01-15", 600, False, "CPI"),
        ("2027-02-19", 200, False, "FOMC")]


def test_more_expiries_than_fit_are_added_up_in_the_last_column():
    rows = [row("AAA", "long_call", 1, 1, 2, long=110, expiry=date(2027, 1, 8) + timedelta(days=7 * i)) for i in range(9)]
    e = answer(rows)["scopes"]["ALL"]["expiry"]
    assert len(e["days"]) == pb.MAX_EXPIRIES and e["days"][-1]["more"] == 3 and e["days"][-1]["usd"] == 400 and e["total"] == 900


def test_the_top_bet_is_a_share_of_what_the_lines_can_lose_and_cash_is_not_a_bet():
    """Shares count what a 10% move of SPY against them costs, options what is still paid for them."""
    rows = [row("AAA", "stock", 1, 460, 500), row("BBB", "stock", 1, 300, 310), row("CCC", "stock", 1, 240, 230),
            row("SGOV", "stock", 100, 100, 100), row("DDD", "long_put", 1, 0.60, 0.5, long=20, expiry=JAN15)]
    themes = {"AAA": {"theme": "AI"}, "BBB": {"theme": "Banks", "inverse": True}, "DDD": {"theme": "Sector ETF"}}
    t = answer(rows, themes=themes, betas={"AAA": 1.0, "BBB": -2.0, "CCC": 1.0, "SGOV": 0.0})["scopes"]["ALL"]["top"]
    # AAA 50, BBB 62, CCC 23, DDD 60: the whole is 195
    assert t == {"state": "ok", "theme": "Banks", "pct": 32, "side": "down", "lines": 1, "usd": 62}
    assert answer(rows[:1] + rows[3:4])["scopes"]["ALL"]["top"]["theme"] == "AAA"                # no theme: under its own name
    assert answer(rows[3:4])["scopes"]["ALL"]["top"]["state"] == "no_reading"


def test_two_sides_of_one_theme_are_two_bets():
    rows = [row("AAA", "stock", 10, 50, 50), row("BBB", "put_debit_spread", 1, 1.0, 1.0, long=50, short=45, expiry=JAN15),
            row("CCC", "long_put", 1, 0.8, 0.8, long=30, expiry=JAN15), row("INV", "stock", 10, 20, 20),
            row("DDD", "iron_condor", 1, -0.5, -0.4, long=40, short=45, expiry=JAN15)]
    themes = {t: {"theme": "AI", "inverse": t == "INV"} for t in ("AAA", "BBB", "CCC", "INV")}
    a = answer(rows, themes=themes, betas={"AAA": 1.5, "INV": -3.0, "BBB": 1.0, "CCC": 1.0, "DDD": 1.0})
    got = {(g["name"], g["side"]): (round(g["usd"]), g["lines"]) for g in pb.bets(a["lines"], themes)["groups"]}
    assert got[("AI", "up")] == (75, 1) and got[("AI", "down")] == (240, 3)                       # 100 + 80 + 60
    assert [line(a, t)["side"] for t in ("AAA", "BBB", "CCC", "INV")] == ["up", "down", "down", "up"]


@pytest.mark.parametrize("legs,side", [
    ([("CALL", 1, 80), ("CALL", -1, 85)], "up"), ([("PUT", -1, 80), ("PUT", 1, 75)], "up"),       # a credit put spread
    ([("CALL", 1, 80), ("PUT", 1, 80)], None), ([("PUT", 1, 80), ("PUT", -2, 75), ("PUT", 1, 70)], None)])
def test_which_way_a_structure_wants_the_stock_to_go(legs, side):
    lg = [{"option_type": k, "side": "LONG" if s > 0 else "SHORT", "strike": x, "expiry": JAN15, "qty": abs(s)} for k, s, x in legs]
    r = row("AAA", "custom", 1, 1.0, 1.0, expiry=JAN15)
    assert line(answer([r], legs={r["position_id"]: lg}), "AAA")["side"] == side


def test_an_earnings_date_inside_the_life_of_the_option_is_marked():
    a = answer([row("AAA", "long_call", 1, 1, 2, long=110, expiry=JAN15)], earnings={"AAA": date(2027, 1, 12)})
    assert {"label": "EARN", "date": "2027-01-12"} in line(a, "AAA")["events"]
    a = answer([row("AAA", "long_call", 1, 1, 2, long=110, expiry=JAN15)], earnings={"AAA": date(2027, 1, 20)})
    assert [e["label"] for e in line(a, "AAA")["events"]] == ["JOBS", "CPI"]


def test_a_share_of_the_account_is_blank_while_the_account_is_short_a_price():
    acc = [{"key": k, "label": k, "value": 5000.0, "partial": k == ROTH, "cash": 1.0} for k in CANONICAL_ACCOUNTS]
    a = answer([row("AAA", "stock", 10, 90, 100, account=CORE), row("BBB", "stock", 10, 90, 100, account=ROTH)], accounts=acc)
    assert line(a, "AAA")["share_pct"] == 20 and "share_pct" not in line(a, "BBB")


# ── the day ─────────────────────────────────────────────────────────────────────────────────

SESS = [date(2026, 12, 1) + timedelta(days=i) for i in range(22) if (date(2026, 12, 1) + timedelta(days=i)).weekday() < 5]


def test_a_day_is_measured_against_the_last_session_with_deposits_taken_out():
    acc = [{"key": "A", "value": 1120.0, "partial": False}, {"key": "B", "value": 500.0, "partial": False}]
    snaps = {"A": {SESS[-1]: 1000.0}, "B": {SESS[-1]: 505.0}}
    d = pb.days_from(acc, snaps, {"A": {TODAY: 100.0}}, prior=SESS[-1], sessions=SESS, label="Wed 12/23", finished=False)
    assert (d["A"]["usd"], d["A"]["pct"]) == (20.0, round(20 / 1100 * 100, 2)) and d["B"]["usd"] == -5.0
    assert (d["ALL"]["usd"], d["ALL"]["counted"], d["ALL"]["of"]) == (15.0, 2, 2)
    assert "ud" not in d["ALL"]


def test_an_account_short_a_price_is_left_out_on_both_sides_and_said():
    acc = [{"key": "A", "value": 1010.0, "partial": False}, {"key": "B", "value": 90.0, "partial": True}]
    d = pb.days_from(acc, {"A": {SESS[-1]: 1000.0}, "B": {SESS[-1]: 500.0}}, {}, prior=SESS[-1], sessions=SESS,
                     label="x", finished=False)
    assert d["ALL"]["usd"] == 10.0 and d["ALL"]["counted"] == 1 and d["B"]["state"] == "no_reading"


def test_the_usual_day_is_the_median_change_and_a_gap_makes_no_change():
    hist = [(d, 1000.0 + 10 * (i % 2), 0.0) for i, d in enumerate(SESS)]
    assert pb.usual_change(hist, SESS) == 10.0
    hist[5] = (hist[5][0], hist[5][1] + 5000.0, 5000.0)                    # a deposit is not a change ...
    for i in range(6, len(hist)):
        hist[i] = (hist[i][0], hist[i][1] + 5000.0, 0.0)
    assert pb.usual_change(hist, SESS) == 10.0
    assert pb.usual_change([h for i, h in enumerate(hist) if i % 2], SESS) is None
    d = pb.days_from([{"key": "A", "value": 6030.0, "partial": False}], {"A": {h[0]: h[1] for h in hist}},
                     {"A": {SESS[5]: 5000.0}}, prior=SESS[-1], sessions=SESS, label="x", finished=False)
    assert d["A"]["usual_usd"] == 10.0 and d["A"]["ud"] == round(d["A"]["usd"] / 10, 2) == d["ALL"]["ud"]


# ── the whole ───────────────────────────────────────────────────────────────────────────────

def test_the_accounts_add_up_to_all_on_random_books():
    rng = random.Random(1662)
    for _ in range(40):
        rows = []
        for i in range(rng.randint(1, 14)):
            acct, t, exp = rng.choice(CANONICAL_ACCOUNTS), rng.choice("ABCDEF") * 3, JAN15 + timedelta(days=7 * rng.randint(0, 9))
            if rng.random() < 0.5:
                rows.append(row(t, "stock", rng.randint(1, 50), rng.uniform(80, 120), 100.0, account=acct))
            else:
                k = rng.choice((90, 95, 100, 105, 110))
                s = rng.choice(("long_put", "long_call"))
                rows.append(row(t, s, rng.randint(1, 4), rng.uniform(1, 12),
                                round((max(0, k - 100) if s == "long_put" else max(0, 100 - k)) + rng.uniform(1, 4), 2),
                                account=acct, long=k, expiry=exp))
        a = answer(rows, betas={c * 3: rng.uniform(-3, 2) for c in "ABCDEF"})
        s, parts = a["scopes"]["ALL"], [a["scopes"][k] for k in CANONICAL_ACCOUNTS]
        assert s["open"]["usd"] == pytest.approx(sum(p["open"].get("usd", 0) for p in parts), abs=0.05)
        assert s["open"]["lines"] == len(a["lines"]) == sum(p["open"]["lines"] for p in parts)
        for i in range(6):
            got = [p["moves"]["cells"][i]["usd"] for p in parts if p["moves"]["state"] == "ok"]
            assert s["moves"]["cells"][i]["usd"] == pytest.approx(sum(got), abs=2.0)
        assert s["expiry"]["total"] == pytest.approx(sum(p["expiry"]["total"] for p in parts), abs=2)
        for ln in a["lines"]:
            if ln["kind"] == "option":
                assert ln["one"]["max_loss"] == pytest.approx(ln["cost"], abs=0.01)
                assert ln["one"]["line"][0][0] < ln["one"]["now"] < ln["one"]["line"][-1][0]


def test_the_answer_is_plain_json_and_in_the_order_drawn():
    a = answer([row("FFF", "stock", 1, 9, 10), row("BBB", "long_call", 1, 1, 2, long=110, expiry=date(2027, 2, 19)),
                row("AAA", "long_call", 1, 1, 2, long=110, expiry=date(2026, 12, 30)), row("GGG", "stock", 9, 9, 10)])
    text = json.dumps(a, allow_nan=False)
    assert '"_' not in text and "NaN" not in text
    assert [x["ticker"] for x in a["lines"]] == ["AAA", "BBB", "GGG", "FFF"] and line(a, "AAA")["soon"]
    assert list(a["scopes"]) == ["ALL"] + list(CANONICAL_ACCOUNTS) and a["display_only"] is True


def test_an_empty_book_answers_without_a_figure():
    a = answer([])
    s = a["scopes"]["ALL"]
    assert a["lines"] == [] and s["open"]["state"] == "none" and s["expiry"]["state"] == "none"
    assert s["moves"]["state"] == "no_reading" and s["day1"] == {"state": "none", "usd": 0, "of": 0, "priced": 0}
