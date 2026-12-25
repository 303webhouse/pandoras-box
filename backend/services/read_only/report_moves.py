"""REPORTS (R-IV.1674): what the options charge for a company's next report, beside what it usually does.

  priced   earnings_calendar.expected_move_perc, the vendor's own figure. The earnings calendar's job
           writes it every evening for the next ten sessions;
  usual    the average size of the stock's one-day move after its last four reports (report_moves,
           written once an evening by jobs.report_moves_job from the vendor's past reports).

THE PHONE'S OPEN SCREEN GETS largest(): the biggest companies that report in the window, whoever holds
them. Nothing in this file reads the book, and report_moves itself does not say why a name is in it.
What he holds is matched to it only behind the sign-in (services.read_only.phone_book).

READ-ONLY, no vendor call. A figure that is missing stays missing; the row stays without it.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

from services.read_only.earnings import pct, timing_label

ET = ZoneInfo("America/New_York")
#: Ten sessions, the calendar's own reach, never span more days than this.
WINDOW_DAYS = 18
SHOWN = 6
#: Past this hour (ET) today's report is out: before the open, after the close, or no hour given.
OUT_FROM = {"BMO": 9.5, "AMC": 17.0, "": 12.0}
WHEN = {"BMO": "AM", "AMC": "PM"}

LARGEST_SQL = """
    SELECT e.ticker, e.company_name, e.report_date, e.timing, e.market_cap, e.expected_move_perc,
           e.is_sp500, m.usual_pct
      FROM earnings_calendar e
      LEFT JOIN report_moves m ON m.ticker = e.ticker
     WHERE e.report_date BETWEEN $1 AND $2 AND e.market_cap IS NOT NULL
       AND (e.is_sp500 OR e.expected_move_perc IS NOT NULL)
     ORDER BY e.market_cap DESC, e.ticker
     LIMIT 60
"""


def window(now: datetime) -> tuple:
    today = now.astimezone(ET).date()
    return today, today + timedelta(days=WINDOW_DAYS)


def is_out(day: date, label: str, now: datetime) -> bool:
    et = now.astimezone(ET)
    return day < et.date() or (day == et.date() and et.hour + et.minute / 60.0 >= OUT_FROM.get(label, 12.0))


def pick(rows: Iterable[Any], now: datetime, n: int = SHOWN) -> List[Dict[str, Any]]:
    """The `n` largest that have not reported yet, by date. A company with two share classes is one:
    the first, which is the one with a price from the options when only one has it."""
    seen, out = set(), []
    ordered = sorted((dict(r) for r in rows), key=lambda r: (-(r["market_cap"] or 0), r["expected_move_perc"] is None, r["ticker"]))
    for r in ordered:
        label = timing_label(r["timing"])
        if is_out(r["report_date"], label, now):
            continue
        company = (str(r["company_name"] or r["ticker"]).strip().casefold(), r["report_date"])
        if company in seen:
            continue
        seen.add(company)
        usual = r["usual_pct"]
        out.append({"date": r["report_date"].isoformat(), "when": WHEN.get(label), "symbol": r["ticker"],
                    "priced_pct": pct(r["expected_move_perc"]), "usual_pct": None if usual is None else round(float(usual), 1)})
        if len(out) == n:
            break
    return sorted(out, key=lambda r: (r["date"], r["when"] != "AM", r["symbol"]))


async def largest(conn, now: Optional[datetime] = None, n: int = SHOWN) -> Dict[str, Any]:
    """The phone's card: {"state", "rows"}. No rows is a quiet fortnight, not a fault."""
    now = now or datetime.now(timezone.utc)
    return {"state": "ok", "rows": pick(await conn.fetch(LARGEST_SQL, *window(now)), now, n)}
