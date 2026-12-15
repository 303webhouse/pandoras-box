"""F: export — R-IV.955 / R-IV.964(d)(e) / R-IV.968(c)(d).

WHAT THIS WRITES, all free and with no UW calls:
  F:\\pandora-data\\bars1m\\<YYYY-MM-DD>\\<TICKER>.parquet   1-minute bars, the 8 census names
  F:\\pandora-data\\bars1d\\<TICKER>.parquet                 BTC-USD / ETH-USD daily from 2017
  F:\\pandora-data\\darkpool\\README.md                      the Parquet fields + condition codes
  F:\\pandora-data\\MANIFEST.tsv                             path, rows, bytes, sha256
  C:\\temp\\cc-query-handoff\\lab\\triton\\F-README.md        LAB's copy (it cannot read F:)

ATOMIC WRITES, following the house convention in
docs/edge/results/2026-09-11-uw-forward-logger-transfer-plan.md: mkstemp -> to_parquet ->
os.replace, so a killed run never leaves a half-written Parquet that reads as real. Every file
is then READ BACK and its row count and sha256 recorded in the manifest -- a copy nobody
verified is not a backup.

WHAT I DO NOT HOLD: R-IV.955's own text. Nothing in the repo or the lane file references it, so
the dark-pool Parquet layout here follows the house convention above (`darkpool/<TICKER>/
<YYYYMM>.parquet`) rather than a spec I was given. Flagged in the report; say the word and I
will reshape it.
"""
from __future__ import annotations

import asyncio
import csv
import glob
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import warnings
from datetime import date, datetime, timedelta, timezone

warnings.filterwarnings("ignore")

import pandas as pd  # noqa: E402
import yfinance as yf  # noqa: E402

HERE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = r"F:\pandora-data"
LAB_COPY = r"C:\temp\cc-query-handoff\lab\triton\F-README.md"

CENSUS = ["SPY", "QQQ", "IWM", "SMH", "NVDA", "AAPL", "MSFT", "TSLA"]
CRYPTO = ["BTC-USD", "ETH-USD"]
CRYPTO_START = "2017-01-01"

MANIFEST = os.path.join(ROOT, "MANIFEST.tsv")
_manifest_rows: list = []


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_parquet(df: pd.DataFrame, path: str) -> dict:
    """mkstemp -> to_parquet -> os.replace, then READ BACK. Returns the manifest row."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".parquet", dir=os.path.dirname(path))
    os.close(fd)
    try:
        df.to_parquet(tmp, index=True)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    back = pd.read_parquet(path)
    row = {"path": path, "rows_written": len(df), "rows_read_back": len(back),
           "bytes": os.path.getsize(path), "sha256": sha256_of(path)}
    # A copy nobody verified is not a backup.
    if len(back) != len(df):
        row["MISMATCH"] = "wrote %d, read back %d" % (len(df), len(back))
    _manifest_rows.append(row)
    return row


def write_text(path: str, text: str) -> dict:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".md", dir=os.path.dirname(path))
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)
    row = {"path": path, "rows_written": text.count("\n") + 1,
           "rows_read_back": open(path, encoding="utf-8").read().count("\n") + 1,
           "bytes": os.path.getsize(path), "sha256": sha256_of(path)}
    _manifest_rows.append(row)
    return row


# ── 1-minute bars, the 8 census names ───────────────────────────────────

#: R-IV.1378(c). Sessions whose files must not be rewritten until QUERY's R-IV.1377
#: reproduction lands. READS ARE ALLOWED; only writing over them is held.
#:
#: TWO VALUES THAT MUST MOVE TOGETHER: the flag and the dates. Lifting the hold is flipping
#: `HOLD_ACTIVE` to False, and a test asserts the dates are still here when it is True -- a
#: flag cleared while the range stayed, or a range emptied while the flag stood, would each
#: read as "the hold is honoured" while doing the opposite.
R1378C_HOLD_ACTIVE = True
R1378C_HELD_FROM = date(2026, 9, 25)
R1378C_HELD_TO = date(2026, 10, 15)


def session_is_held(d: date) -> bool:
    """Is this session inside R-IV.1378(c)'s held range, with the hold still in force?

    Inclusive at BOTH ends: the ruling names "09-25 to 10-15", and a half-open reading would
    leave 10-15 writable. Censoring scans are half-open and date RANGES in rulings are not --
    that distinction has already produced one withdrawn finding in this register.
    """
    if not R1378C_HOLD_ACTIVE:
        return False
    return R1378C_HELD_FROM <= d <= R1378C_HELD_TO


# ── R-IV.1456(g): write-once, and the record of what the vendor changes ─────────────────

#: Extended hours end 20:00 ET; five minutes' margin before a session counts as closed.
SESSION_CLOSED_AT_ET = (20, 5)
PRICE_COLS = ("Open", "High", "Low", "Close")
#: One line per (night, session, ticker) whose vendor copy differs from the kept file, in
#: ROOTars1m-revisions.tsv.
REVISIONS_FILE = "bars1m-revisions.tsv"
REVISIONS_HEADER = ("logged_utc", "session", "ticker", "bars_changed", "bars_added",
                    "bars_removed", "volume_bars_changed", "largest_price_change",
                    "largest_at", "kept_fp", "vendor_fp")


def _et_zone():
    from zoneinfo import ZoneInfo
    return ZoneInfo("America/New_York")


def session_closed(d: date, now_et: datetime) -> bool:
    """A past session is closed; today's only after its extended hours have ended."""
    today = now_et.date()
    if d < today:
        return True
    if d > today:
        return False
    return (now_et.hour, now_et.minute) >= SESSION_CLOSED_AT_ET


def frame_fingerprint(df: pd.DataFrame) -> str:
    """Which VERSION of a session this is: OHLC and volume, rounded, hashed. Two nights that
    served the same version print the same fingerprint, so the alternation is visible."""
    cols = [c for c in PRICE_COLS + ("Volume",) if c in df.columns]
    return hashlib.sha256(df[cols].astype(float).round(6).to_csv().encode()).hexdigest()[:12]


def _same_clock(df: pd.DataFrame) -> pd.DataFrame:
    """One index convention before two frames are compared: ET, nanoseconds. Polygon's frames
    arrive in milliseconds and yfinance's in nanoseconds, and pandas will not intersect the
    two as times."""
    out = df.copy()
    ix = pd.DatetimeIndex(out.index)
    if ix.tz is None:
        ix = ix.tz_localize("UTC")
    out.index = ix.tz_convert(_et_zone()).as_unit("ns")
    return out


# ── R-IV.1469(e)1: write-once never locks a PARTIAL session ──────────────────────────────
#
# Write-once (R-IV.1456(g)1) froze whatever copy landed first. A vendor that served a session
# short on the first night would have made the short copy the permanent record. So a session
# file is written once only when it is COMPLETE in regular hours; a short copy is written beside
# it as `<file>.partial` -- outside every `*.parquet` glob TRITON and QUERY use -- and retried the
# next night. A later complete copy is written once as the normal file and the .partial goes; a
# later copy that is longer but still short replaces the .partial.
#
# COMPLETE = every regular-hours minute has a bar: 09:30-15:59 ET, 390 bars, or 09:30-12:59 ET,
# 210 bars, on an early close. Extended hours are not counted: their bar count varies with
# trading and proves nothing about completeness.
FULL_RTH_BARS = 390
HALF_RTH_BARS = 210
#: The 13:00 ET early closes in the export's range -- the same two days TRITON's registration
#: names (scripts/lab/triton_r.py HALF_DAYS). A later early close must be added here.
EARLY_CLOSES = frozenset({date(2026, 11, 27), date(2026, 12, 24)})
PARTIAL_SUFFIX = ".partial"
#: Polygon keeps two years, so a short Polygon copy could be re-asked forever. Retried while the
#: session is at most this many calendar days old; after that it stays .partial and is listed.
#: (yfinance's own ~30-day window bounds its retries: the export asks for the window every night.)
POLY_RETRY_DAYS = 10


def expected_rth_bars(d: date) -> int:
    return HALF_RTH_BARS if d in EARLY_CLOSES else FULL_RTH_BARS


def rth_bar_count(stamps, d: date) -> int:
    """Distinct regular-hours minutes of session `d` among `stamps` (any tz; naive = UTC)."""
    ix = pd.DatetimeIndex(stamps)
    if ix.tz is None:
        ix = ix.tz_localize("UTC")
    et = ix.tz_convert(_et_zone())
    close_min = 13 * 60 if d in EARLY_CLOSES else 16 * 60
    mins = et.hour * 60 + et.minute
    keep = (pd.Index(et.date) == d) & (mins >= 9 * 60 + 30) & (mins < close_min)
    return int(et[keep].floor("min").nunique())


def _partial_rth(ppath: str, d: date, stamps_of) -> int:
    """RTH bars in an existing .partial, or -1 when there is none (or it cannot be read)."""
    if not os.path.exists(ppath):
        return -1
    try:
        return rth_bar_count(stamps_of(pd.read_parquet(ppath)), d)
    except Exception:                                               # noqa: BLE001
        return -1


def bar_diff(kept: pd.DataFrame, vendor: pd.DataFrame) -> dict:
    """How the vendor's copy differs from the kept file: bars whose price changed, bars added
    or removed, bars whose volume changed, and the largest single price change and where."""
    kept, vendor = _same_clock(kept), _same_clock(vendor)
    common = kept.index.intersection(vendor.index)
    k, v = kept.loc[common], vendor.loc[common]
    changed = pd.Series(False, index=common)
    largest, at = 0.0, ""
    for c in PRICE_COLS:
        if c not in k.columns or c not in v.columns:
            continue
        delta = (k[c].astype(float) - v[c].astype(float)).abs()
        changed |= delta > 1e-9
        if len(delta) and float(delta.max()) > largest:
            largest = float(delta.max())
            at = "%s %s" % (delta.idxmax().isoformat(), c)
    vol = 0
    if "Volume" in k.columns and "Volume" in v.columns:
        vol = int(((k["Volume"].astype(float) - v["Volume"].astype(float)).abs() > 0).sum())
    return {"bars_changed": int(changed.sum()),
            "bars_added": len(vendor.index.difference(kept.index)),
            "bars_removed": len(kept.index.difference(vendor.index)),
            "volume_bars_changed": vol,
            "largest_price_change": round(largest, 6), "largest_at": at}


def append_tsv(path: str, header, row) -> None:
    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        if new:
            w.writerow(header)
        w.writerow(row)


def log_revision(d: date, ticker: str, kept: pd.DataFrame, vendor: pd.DataFrame,
                 path: str = None) -> bool:
    """Log the difference between the kept file and tonight's vendor copy. True if any."""
    diff = bar_diff(kept, vendor)
    if not (diff["bars_changed"] or diff["bars_added"] or diff["bars_removed"]
            or diff["volume_bars_changed"]):
        return False
    append_tsv(path or os.path.join(ROOT, REVISIONS_FILE), REVISIONS_HEADER, (
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), d.isoformat(), ticker,
        diff["bars_changed"], diff["bars_added"], diff["bars_removed"],
        diff["volume_bars_changed"], diff["largest_price_change"], diff["largest_at"],
        frame_fingerprint(kept), frame_fingerprint(vendor)))
    return True


def export_bars1m() -> dict:
    """Every 1-minute bar yfinance still holds, split per session date.

    YFINANCE'S WINDOW IS ABOUT 30 DAYS, measured 2026-10-13: a request starting 2026-09-14
    returned bars and one starting 2026-09-08 returned none. The banked dark-pool sessions
    (08-28 to 09-04) are OUTSIDE it and return zero -- so this archives what still exists and
    cannot recover what has already gone. UW's /ohlc/1m does reach 08-28 and is the only route
    back, at a UW cost.

    Requested in 7-day chunks because that is the per-request cap for 1-minute data.
    """
    today = date.today()
    start = today - timedelta(days=29)
    print("=== bars1m: %s .. %s (yfinance window) ===" % (start, today))
    summary = {"window_start": start.isoformat(), "window_end": today.isoformat(),
               "files_written": 0, "sessions_held": 0, "tickers_empty": [],
               # R-IV.1415(b)1 wants the held RANGE, not just a count, so the dates are kept
               # as a set rather than tallied away. A count alone cannot be checked against
               # the ruling's 09-25..10-15.
               "sessions_written": set(), "held_dates": set(),
               # R-IV.1456(g)1: WRITE-ONCE. Files kept as they were, and the sessions whose
               # vendor copy differed from the kept file tonight (logged, never written over).
               "files_kept": 0, "revisions_logged": 0, "revised_sessions": set(),
               "sessions_open": set(),
               # `sessions_held` counts FILES (session x ticker); this set is the same fact, so
               # the two can be compared without mixing files and dates.
               "held_files": set(),
               # R-IV.1469(e)1: short copies kept as .partial tonight, and .partials replaced
               # by a complete file tonight. "<session> <ticker> <rth bars>/<expected>".
               "partial": set(), "partials_completed": set()}
    now_et = datetime.now(timezone.utc).astimezone(_et_zone())
    for ticker in CENSUS:
        frames = []
        chunk_start = start
        while chunk_start < today:
            chunk_end = min(chunk_start + timedelta(days=7), today + timedelta(days=1))
            try:
                # prepost=True, and it is not a detail. RTH-only returns 390 bars for a
                # session (09:30-15:59 ET); with extended hours it is 675 (04:00-19:59 ET).
                # The dark-pool prints this is meant to be matched against run to 19:59 ET --
                # the UW probe for 2026-08-28 spanned 13:45Z-23:59Z -- so RTH-only bars would
                # leave every after-hours print with no lit price to match. The ruling also
                # says EVERY bar yfinance still holds, and RTH-only is not that.
                df = yf.Ticker(ticker).history(
                    start=chunk_start.isoformat(), end=chunk_end.isoformat(),
                    interval="1m", auto_adjust=False, prepost=True, raise_errors=False)
                if df is not None and len(df):
                    frames.append(df)
            except Exception as exc:
                print("  %-5s %s..%s ERROR %s" % (ticker, chunk_start, chunk_end,
                                                  type(exc).__name__))
            chunk_start = chunk_end
        if not frames:
            print("  %-5s no bars returned" % ticker)
            summary["tickers_empty"].append(ticker)
            continue
        all_df = pd.concat(frames)
        all_df = all_df[~all_df.index.duplicated(keep="first")].sort_index()
        # R-IV.973(c): say WHICH vendor every row came from. yfinance reaches back only ~30
        # days, so older sessions arrive from UW's /ohlc/1m instead -- two vendors with
        # different adjustment conventions, and a row that does not name its source cannot be
        # reconciled against the other. Written here so the README's column list is TRUE of the
        # files rather than a promise about them.
        all_df["source"] = "yfinance"
        by_day = {}
        for ts, row in all_df.iterrows():
            by_day.setdefault(ts.date(), []).append((ts, row))
        written = held = kept = partial = 0
        for d, rows in sorted(by_day.items()):
            # R-IV.1378(c): the request window reaches back 29 days and today that is
            # 2026-09-25 -- the first day of the held range -- so without this the export
            # rewrites every held session on every run. The yfinance window, the paths and the
            # parquet schema are all unchanged (R-IV.1408(b)5); what is skipped is writing OVER
            # a file the hold protects, which is what the hold asks for.
            if session_is_held(d):
                held += 1
                summary["sessions_held"] += 1
                summary["held_dates"].add(d.isoformat())
                summary["held_files"].add((d.isoformat(), ticker))
                continue
            # R-IV.1456(g)1: a session still trading (extended hours end 20:00 ET) is not written
            # at all -- written now, an incomplete file would become the permanent record.
            if not session_closed(d, now_et):
                summary["sessions_open"].add(d.isoformat())
                continue
            sub = all_df.loc[[ts for ts, _ in rows]]
            path = os.path.join(ROOT, "bars1m", d.isoformat(), "%s.parquet" % ticker)
            # R-IV.1456(g)1: WRITE-ONCE. yfinance serves two alternating versions of settled
            # bars (measured 10-29/10-30), so rewriting nightly made F: flip between them under
            # every reader. An existing session file is never overwritten; what the vendor
            # serves tonight is compared with it and any difference is logged instead.
            if os.path.exists(path):
                kept += 1
                if log_revision(d, ticker, pd.read_parquet(path), sub):
                    summary["revisions_logged"] += 1
                    summary["revised_sessions"].add(d.isoformat())
                continue
            # R-IV.1469(e)1: only a COMPLETE session becomes the write-once file.
            expected = expected_rth_bars(d)
            got = rth_bar_count(sub.index, d)
            ppath = path + PARTIAL_SUFFIX
            if got < expected:
                if got > _partial_rth(ppath, d, lambda df: df.index):
                    write_parquet(sub, ppath)
                summary["partial"].add("%s %s %d/%d" % (d.isoformat(), ticker, got, expected))
                partial += 1
                continue
            write_parquet(sub, path)
            written += 1
            summary["sessions_written"].add(d.isoformat())
            if os.path.exists(ppath):
                os.remove(ppath)
                summary["partials_completed"].add("%s %s" % (d.isoformat(), ticker))
        # HELD IS REPORTED, never silent. A run that wrote 9 of 30 sessions and said only "9"
        # is indistinguishable from a vendor that returned a third of the data.
        summary["files_written"] += written
        summary["files_kept"] += kept
        print("  %-5s %6d bars -> %d session files written, %d kept%s%s"
              % (ticker, len(all_df), written, kept,
                 (", %d HELD by R-IV.1378(c)" % held) if held else "",
                 (", %d PARTIAL (short in regular hours; retried next night)" % partial)
                 if partial else ""))
    summary["sessions_written"] = sorted(summary["sessions_written"])
    summary["held_dates"] = sorted(summary["held_dates"])
    summary["revised_sessions"] = sorted(summary["revised_sessions"])
    summary["sessions_open"] = sorted(summary["sessions_open"])
    summary["held_files"] = sorted(summary["held_files"])
    summary["partial"] = sorted(summary["partial"])
    summary["partials_completed"] = sorted(summary["partials_completed"])
    return summary


# ── BTC / ETH daily, 7 days a week, from 2017 ───────────────────────────

def export_bars1d() -> None:
    """R-IV.964(e). Explicit tickers, so a reader never has to infer which series this is."""
    print("=== bars1d: BTC-USD / ETH-USD daily from %s ===" % CRYPTO_START)
    for ticker in CRYPTO:
        try:
            df = yf.Ticker(ticker).history(start=CRYPTO_START, interval="1d",
                                           auto_adjust=False, raise_errors=False)
        except Exception as exc:
            print("  %-8s ERROR %s" % (ticker, type(exc).__name__))
            continue
        if df is None or not len(df):
            print("  %-8s no bars returned" % ticker)
            continue
        df = df.copy()
        df["ticker"] = ticker          # EXPLICIT, as ruled
        path = os.path.join(ROOT, "bars1d", "%s.parquet" % ticker)
        gap = _assert_daily_continuity(df, ticker)
        if gap:
            # Recorded on the manifest row, so the archive carries its own defect rather than
            # leaving it to whoever reads the file next.
            row = write_parquet(df, path)
            row["MISMATCH"] = gap
        else:
            row = write_parquet(df, path)
        days = len({ts.date() for ts in df.index})
        print("  %-8s %5d daily bars (%s .. %s), %d distinct dates, %d bytes"
              % (ticker, len(df), df.index.min().date(), df.index.max().date(), days,
                 row["bytes"]))


# ── R-IV.1456(g)2 / R-IV.1461(e): a Polygon reference copy of the same 1-minute bars ────
#
# THE SHAPE IS THE INSTRUMENT'S (R-IV.1461(e)3): <T>_adjusted_false.parquet, built by
# polygon_1m_export.to_frame -- the same function that wrote bars1m_polygon/ and the reserve, so
# the columns are identical (timestamp_utc, timestamp_et, session_et, OHLCV, vwap, transactions,
# ticker, source, adjusted=False) and triton_census.load_polygon reads it unchanged.
#
# ONE FOLDER PER SESSION: bars1m_polygon_daily/<YYYY-MM-DD>/<T>_adjusted_false.parquet. That is
# what makes it write-once (a session's file is never rewritten), and it keeps the sealed
# TRITON-R reserve window (09-25..10-15, its own folder under R-IV.1126) addressable by date:
# a reader picks sessions by their folder and never gets the reserve mixed in by one glob.

POLY_DAILY_DIR = "bars1m_polygon_daily"
#: The columns of bars1m_polygon/ and both reserve folders, in their order.
POLY_COLUMNS = ("volume", "vwap", "open", "close", "high", "low", "transactions", "timestamp_utc",
                "timestamp_et", "session_et", "ticker", "source", "adjusted")
POLY_VS_YF_FILE = "bars1m_polygon_vs_yfinance.tsv"
POLY_VS_YF_HEADER = ("logged_utc", "session", "ticker", "yf_bars", "polygon_bars",
                     "common_bars", "bars_price_differ", "largest_price_diff", "largest_at",
                     "only_yfinance", "only_polygon", "volume_bars_differ")
#: The back-fill reaches to here (R-IV.1456(g)2: "Back-fill it from 09-25").
POLYGON_FROM = date(2026, 9, 25)
POLYGON_AGGS = "https://api.polygon.io/v2/aggs/ticker/%s/range/1/minute/%s/%s"
#: Starter allows 5 requests a minute: 13 s apart (measured: flat out drew eleven 429s).
POLYGON_PACE_S = 13
#: One call carries up to 50,000 rows; ~900 bars a session, so ten sessions sit well inside.
POLYGON_SESSIONS_PER_CALL = 10
#: Half a cent: two vendors' prints are "the same price" within this.
VENDOR_PRICE_TOLERANCE = 0.005


def poly_path(root: str, d: date, ticker: str) -> str:
    return os.path.join(root, POLY_DAILY_DIR, d.isoformat(), "%s_adjusted_false.parquet" % ticker)


def polygon_key() -> str:
    """POLYGON_API_KEY from the environment, else from the user's registry environment (a
    scheduled task started before the variable was set does not inherit it). Never printed."""
    k = os.getenv("POLYGON_API_KEY") or ""
    if k:
        return k
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as h:
            return str(winreg.QueryValueEx(h, "POLYGON_API_KEY")[0] or "")
    except Exception:                                               # noqa: BLE001
        return ""


def polygon_frame(results, ticker: str) -> pd.DataFrame:
    """Polygon /v2/aggs results -> the instrument's columns, via polygon_1m_export.to_frame."""
    if HERE_DIR not in sys.path:
        sys.path.insert(0, HERE_DIR)
    from polygon_1m_export import to_frame
    df = to_frame(list(results or []), ticker, False)
    if df.empty:
        return df
    # The column ORDER of bars1m_polygon/ and the reserve, whatever order the response used.
    df = df[[c for c in POLY_COLUMNS if c in df.columns]]
    return df.drop_duplicates("timestamp_utc").sort_values("timestamp_utc").reset_index(drop=True)


def _as_bars(pdf: pd.DataFrame) -> pd.DataFrame:
    """The Polygon columns as the yfinance file's (ET index, capitalised OHLCV) for comparing."""
    out = pd.DataFrame({"Open": pdf["open"].astype(float).values,
                        "High": pdf["high"].astype(float).values,
                        "Low": pdf["low"].astype(float).values,
                        "Close": pdf["close"].astype(float).values,
                        "Volume": pdf["volume"].astype(float).values},
                       index=pd.DatetimeIndex(pd.to_datetime(pdf["timestamp_utc"], utc=True)))
    return out


def compare_vendors(yfd: pd.DataFrame, pod: pd.DataFrame) -> dict:
    """How the Polygon copy of one session differs from the yfinance file on F:."""
    yfd, pod = _same_clock(yfd), _same_clock(pod)
    common = yfd.index.intersection(pod.index)
    y, p = yfd.loc[common], pod.loc[common]
    differ = pd.Series(False, index=common)
    largest, at = 0.0, ""
    for c in PRICE_COLS:
        delta = (y[c].astype(float) - p[c].astype(float)).abs()
        differ |= delta > VENDOR_PRICE_TOLERANCE
        if len(delta) and float(delta.max()) > largest:
            largest = float(delta.max())
            at = "%s %s" % (delta.idxmax().isoformat(), c)
    vol = int(((y["Volume"].astype(float) - p["Volume"].astype(float)).abs() > 0).sum())
    return {"yf_bars": len(yfd), "polygon_bars": len(pod), "common_bars": len(common),
            "bars_price_differ": int(differ.sum()), "largest_price_diff": round(largest, 6),
            "largest_at": at, "only_yfinance": len(yfd.index.difference(pod.index)),
            "only_polygon": len(pod.index.difference(yfd.index)), "volume_bars_differ": vol}


def _polygon_get(url: str, key: str, params: dict, sleep, get):
    """One request, with up to three waits on a 429. Returns (status, json-or-None). The key
    goes in the query string Polygon requires and is NEVER printed: errors name the status."""
    for attempt in range(4):
        resp = get(url, params=dict(params, apiKey=key), timeout=30)
        if resp.status_code == 429 and attempt < 3:
            sleep(60)
            continue
        try:
            body = resp.json()
        except Exception:                                           # noqa: BLE001
            body = None
        return resp.status_code, body
    return 429, None


def export_polygon_bars1m(key: str = None, now_et: datetime = None, sleep=None, get=None,
                          root: str = None) -> dict:
    """Write Polygon's unadjusted 1-minute bars for every census name and every session from
    POLYGON_FROM that F: has a yfinance file for and no Polygon file yet, WRITE-ONCE, and log
    how each differs from the yfinance file (bars1m_polygon_vs_yfinance.tsv).

    Polygon Starter withholds the CURRENT session (measured 2026-10-15: a 403 seven hours
    after the close), so a session's copy lands the night after it. A 403 on a past session
    means the plan does not serve these bars after all: the run STOPS and says so
    (R-IV.1456(g)2: "If Polygon's plan doesn't serve these bars at no extra cost, stop").
    What TRITON reads is unchanged until SPINE rules (R-IV.1456(g)3).
    """
    import time as _time
    key = key if key is not None else polygon_key()
    root = root or ROOT
    out = {"status": "ok", "calls": 0, "files_written": 0, "sessions_written": set(),
           "per_ticker": {}, "compared": 0, "no_bars": [], "reason": None,
           # R-IV.1469(e)1, as for the yfinance files.
           "partial": [], "partials_completed": []}
    if not key:
        out.update(status="skipped", reason="no POLYGON_API_KEY in this environment")
        return _poly_done(out)
    if get is None:
        import requests
        get = requests.get
    sleep = sleep or _time.sleep
    now_et = now_et or datetime.now(timezone.utc).astimezone(_et_zone())
    today = now_et.date()
    yroot = os.path.join(root, "bars1m")
    sessions = []
    for name in (sorted(os.listdir(yroot)) if os.path.isdir(yroot) else []):
        try:
            d = date.fromisoformat(name)
        except ValueError:
            continue
        if POLYGON_FROM <= d < today:
            sessions.append(d)
    def yf_file(d, ticker):
        """The session's yfinance file: the complete one, else its .partial, else None."""
        p = os.path.join(yroot, d.isoformat(), "%s.parquet" % ticker)
        if os.path.exists(p):
            return p
        return p + PARTIAL_SUFFIX if os.path.exists(p + PARTIAL_SUFFIX) else None

    def poly_due(d, ticker):
        """No complete Polygon file yet, and either never asked or a .partial still in its
        retry window (R-IV.1469(e)1)."""
        pp = poly_path(root, d, ticker)
        if os.path.exists(pp):
            return False
        return (not os.path.exists(pp + PARTIAL_SUFFIX)) or (today - d).days <= POLY_RETRY_DAYS

    first_call = True
    for ticker in CENSUS:
        missing = [d for d in sessions if yf_file(d, ticker) and poly_due(d, ticker)]
        for i in range(0, len(missing), POLYGON_SESSIONS_PER_CALL):
            group = missing[i:i + POLYGON_SESSIONS_PER_CALL]
            if not first_call:
                sleep(POLYGON_PACE_S)
            first_call = False
            url = POLYGON_AGGS % (ticker, group[0].isoformat(), group[-1].isoformat())
            status, body = _polygon_get(url, key, {"adjusted": "false", "sort": "asc",
                                                   "limit": 50000}, sleep, get)
            out["calls"] += 1
            if status == 403:
                out.update(status="stopped", reason=(
                    "Polygon refused %s %s..%s (403): the plan does not serve these bars; "
                    "stopped" % (ticker, group[0], group[-1])))
                return _poly_done(out)
            if status != 200 or not isinstance(body, dict):
                out.update(status="partial", reason="Polygon answered %s for %s %s..%s"
                           % (status, ticker, group[0], group[-1]))
                continue
            if body.get("next_url"):
                out.update(status="partial", reason="Polygon paginated %s %s..%s; the rest "
                           "is left for the next night" % (ticker, group[0], group[-1]))
            frame = polygon_frame(body.get("results"), ticker)
            for d in group:
                ppath = poly_path(root, d, ticker)
                pod = frame[frame["session_et"] == d.isoformat()] if len(frame) else frame
                if not len(pod):
                    out["no_bars"].append("%s %s" % (d, ticker))
                    continue
                if os.path.exists(ppath):        # write-once, like the yfinance files
                    continue
                # R-IV.1469(e)1: only a COMPLETE session becomes the write-once file.
                expected = expected_rth_bars(d)
                got = rth_bar_count(pd.to_datetime(pod["timestamp_utc"], utc=True), d)
                if got < expected:
                    if got > _partial_rth(ppath + PARTIAL_SUFFIX, d,
                                          lambda df: pd.to_datetime(df["timestamp_utc"], utc=True)):
                        write_parquet(pod.reset_index(drop=True), ppath + PARTIAL_SUFFIX)
                    out["partial"].append("%s %s %d/%d" % (d, ticker, got, expected))
                    continue
                write_parquet(pod.reset_index(drop=True), ppath)
                if os.path.exists(ppath + PARTIAL_SUFFIX):
                    os.remove(ppath + PARTIAL_SUFFIX)
                    out["partials_completed"].append("%s %s" % (d, ticker))
                out["files_written"] += 1
                out["sessions_written"].add(d.isoformat())
                out["per_ticker"][ticker] = out["per_ticker"].get(ticker, 0) + 1
                yfd = pd.read_parquet(yf_file(d, ticker))
                c = compare_vendors(yfd, _as_bars(pod))
                append_tsv(os.path.join(root, POLY_VS_YF_FILE), POLY_VS_YF_HEADER, (
                    datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    d.isoformat(), ticker, c["yf_bars"], c["polygon_bars"], c["common_bars"],
                    c["bars_price_differ"], c["largest_price_diff"], c["largest_at"],
                    c["only_yfinance"], c["only_polygon"], c["volume_bars_differ"]))
                out["compared"] += 1
    return _poly_done(out)


def _poly_done(out: dict) -> dict:
    out["sessions_written"] = sorted(out["sessions_written"])
    per = ",".join("%s:%d" % (t, n) for t, n in sorted(out.get("per_ticker", {}).items()))
    part = out.get("partial") or []
    done = out.get("partials_completed") or []
    print("=== bars1m_polygon_daily: %s | %d calls | wrote %d files across %d sessions: %s%s%s%s%s ==="
          % (out["status"].upper(), out["calls"], out["files_written"],
             len(out["sessions_written"]), ",".join(out["sessions_written"]) or "NONE",
             (" | per ticker " + per) if per else "",
             (" | PARTIAL %d (retried next night): %s" % (len(part), "; ".join(part))) if part else "",
             (" | partials completed: " + "; ".join(done)) if done else "",
             (" | " + out["reason"]) if out["reason"] else ""))
    return out


# ── the dark-pool README LAB needs ──────────────────────────────────────

README = r"""# Dark-pool export — field reference and condition-code map

Written by `scripts/f_export.py`. **Generated, not hand-maintained** — if it disagrees with the
data, the data is right and this file is stale.

## Where the data is

```
F:\pandora-data\darkpool\<TICKER>\<YYYYMM>.parquet
```

One row per PRINT. The hub also keeps the raw vendor pages in Postgres
(`darkpool_backfill_pages`), where one row is one vendor RESPONSE of up to 500 prints — not one
print. The Parquet here is the flattened per-print form.

## Parquet field names

Every field is the vendor's own. Nothing here is derived, computed or renamed.

| field | meaning |
|---|---|
| `ticker` | the symbol the print is for |
| `executed_at` | execution timestamp (the ordering key; the feed is newest-first) |
| `trf_executed_at` | the TRF's own timestamp, which can differ from `executed_at` |
| `price` | print price |
| `size` | shares |
| `premium` | notional (price x size, as the vendor reports it) |
| `volume` | the symbol's cumulative session volume at the print |
| `market_center` | reporting venue code |
| `nbbo_bid` / `nbbo_ask` | the national best bid/offer AT the print |
| `nbbo_bid_quantity` / `nbbo_ask_quantity` | size at each side of the NBBO |
| `sale_cond_codes` | sale-condition codes — **the D1 cleaning field** |
| `trade_code` | trade code |
| `ext_hour_sold_codes` | extended-hours sold codes |
| `trade_settlement` | settlement type |
| `canceled` | whether the print was cancelled |
| `tracking_id` | the vendor's per-print id, so dedup needs no heuristic |

### Two columns that are NOT the vendor's

These come from the hub's own collection record, not from the feed. They are written onto every
row because a print cannot be read safely without them.

| field | meaning |
|---|---|
| `session_date` | **the session the walk was QUERIED for** — which is NOT the same partition as `executed_at`'s date. A walk for one session returns prints that executed on the session before it, so grouping by `session_date` and grouping by `executed_at::date` give different answers and only one of them answers "what executed that day". A 2,053-row disagreement on 2026-09-21 was exactly this. **For "what executed on date D", filter `executed_at`; `session_date` tells you which walk collected the row.** |
| `quarantined` | the row is collected and kept but **must never be joined to `triton_flow_shadow`** (R-IV.921(b)4). Marks 2026-08-28 and 2026-08-31. |

## Reading it safely

**A session is complete only when `exhausted = TRUE` AND `reached_floor = TRUE` AND
`prints_received > 0`.** This file previously named only `exhausted` and `prints_received`, and
that was wrong: `exhausted` means *the vendor stopped returning pages*, which a walk also
satisfies when it is cut short. `reached_floor` means *the walk actually reached prints executed
before its session's 04:00 ET start* — that it ran out of session, not out of budget. The export
query has required all three since R-IV.1005(d); only this paragraph was stale.

**The two completeness proofs, b1 and b2** (R-IV.1005(d), tightened by R-IV.1010(c)):

| proof | what it establishes |
|---|---|
| **b1** | a print executed **before 04:00 ET** on the session was received — so collection demonstrably ran back past the session's start |
| **b2** | an unbroken prefix ending in exhaustion: the final page came back **below the page cap**, and the earliest print received is at or before **04:15 ET**. The cap is measured as `MAX(row_count)` actually observed, **never the configured `PAGE_LIMIT`** — a configured number that the vendor silently caps lower would make every final page look short and prove completeness for nothing |

**`SUSPECT` is a THIRD state, not a shade of either.** A session that is neither provably
complete nor provably partial is SUSPECT, and it is reported as SUSPECT. Collapsing it into
"complete" overstates coverage and collapsing it into "partial" invites a re-walk that spends
quota for nothing; both are worse than naming the uncertainty.

**`COMPLETENESS_UNKNOWN` in `MANIFEST.tsv` is not `PARTIAL`.** It means the hub could not be
asked, so no completeness claim exists for that date — a different fact from a date known to be
incomplete.

- The census universe is the 8 core names only (R-IV.958(f)): SPY, QQQ, IWM, SMH, NVDA, AAPL,
  MSFT, TSLA.

## D1 condition-code map

**These are the vendor's codes as they arrive. The hub does not translate them, and this table
is the CTA/UTP meaning rather than anything the hub asserts** — treat it as a reading aid and
confirm against the vendor's own documentation before a published figure rests on it.

`sale_cond_codes` is a multi-code string; a print can carry several.

| code | CTA/UTP meaning | why D1 cares |
|---|---|---|
| `@` | regular sale | the ordinary case |
| `F` | intermarket sweep | not a single resting block |
| `T` / `U` | extended-hours trade (pre / post) | outside the lit session |
| `I` | odd lot | too small to be a block |
| `4` | derivatively priced | the price is not an independent print |
| `6` | corrected consolidated close | a correction, not a trade |
| `7` | qualified contingent trade | tied to another leg |
| `9` | corrected last | a correction |
| `B` | average price trade | an average, not a traded price |
| `C` | cash trade | non-standard settlement |
| `L` | sold last | reported late |
| `N` | next day | non-standard settlement |
| `O` | opening print | auction, not continuous |
| `M` | closing print | auction, not continuous |
| `R` | seller | non-standard settlement |
| `Z` | sold out of sequence | the timestamp is not the sequence |

**The two that matter most for a lit-price match:** `B` (average price) is not a price anyone
traded at, and `Z` / `L` mean the timestamp cannot be trusted as the sequence — so a
minute-bar join on `executed_at` will put them in the wrong minute.

## `bars1m/` — 1-minute bar Parquet columns (R-IV.978(e))

```
F:\pandora-data\bars1m\<YYYY-MM-DD>\<TICKER>.parquet
```

One row per MINUTE. The **index** is a timezone-aware timestamp in **US/Eastern** (not UTC, and
not naive) — the bar's OPENING minute. Columns, exactly as the source provides them:

| column | meaning |
|---|---|
| *(index)* | tz-aware ET timestamp, the minute the bar opens |
| `Open` / `High` / `Low` / `Close` | the minute's OHLC |
| `Adj Close` | split/dividend-adjusted close |
| `Volume` | shares in the minute |
| `Dividends` | dividend on that bar, usually 0.0 |
| `Stock Splits` | split factor on that bar, usually 0.0 |
| `Capital Gains` | fund capital gains, usually 0.0 (present for ETFs) |
| `source` | **`yfinance`** or **`uw`** — which vendor the bar came from |

**EXTENDED HOURS ARE INCLUDED: 04:00–19:59 ET**, not just the regular session. A session is
about 675 rows (≈275 pre-market, 390 regular, ≈10 after-hours), not 390. That matters because
the dark-pool prints these are matched against run to 19:59 ET, so an RTH-only archive would
leave every after-hours print with no lit price.

**`source` is why this column exists.** yfinance reaches back only ~30 days, so older sessions
come from UW's `/ohlc/1m` instead (R-IV.973(c)). The two are different vendors with different
adjustment conventions, and a row that does not say which it came from cannot be reconciled
against the other.

## `bars1d/` — daily bar Parquet columns

```
F:\pandora-data\bars1d\<TICKER>.parquet
```

One row per CALENDAR DAY, seven days a week for crypto. Same OHLC columns as above, plus an
explicit **`ticker`** column so a reader never has to infer which series a file holds.

- `BTC-USD`: from **2017-01-01**
- `ETH-USD`: from **2017-11-09** — yfinance holds nothing earlier, so this is not the same start
  date as BTC and should not be assumed to be.

## 1-minute lit prices — READ THIS BEFORE PLANNING D5

Measured 2026-10-13:

- **yfinance's 1-minute window is about 30 days.** A request starting 2026-09-14 returned bars;
  2026-09-08 returned none.
- **Every banked dark-pool session (08-28 to 09-04) returns ZERO 1-minute bars from yfinance.**
  Those lit prices are already gone from that source.
- **UW's `/ohlc/1m` DOES reach 2026-08-28** — a probe for that date returned 500 bars spanning
  13:45Z-23:59Z with `market_time`, so RTH can be separated. It is the only route back, and it
  costs UW calls (~2 per ticker-session at the 500-row cap).

So `bars1m/` here covers roughly the last 30 days only. Anything older has to come from UW, and
that is a budget decision rather than a free one.
"""


def export_readme() -> None:
    print("=== darkpool README + LAB copy ===")
    r1 = write_text(os.path.join(ROOT, "darkpool", "README.md"), README)
    print("  F: copy  %d bytes  sha256 %s" % (r1["bytes"], r1["sha256"][:16]))
    # R-IV.968(c): LAB may not read F: (its rule 13), so it gets a copy where it can.
    r2 = write_text(LAB_COPY, README)
    print("  LAB copy %d bytes  sha256 %s" % (r2["bytes"], r2["sha256"][:16]))
    print("  identical: %s" % (r1["sha256"] == r2["sha256"]))


# ── the dark-pool rows ──────────────────────────────────────────────────

#: COMPLETE SESSIONS ONLY (R-IV.955). `exhausted` alone is not enough: a session the vendor
#: served empty is also "exhausted", and an empty Parquet on the permanent archive reads as a
#: session with no prints rather than one never collected.
COMPLETE_SESSIONS_SQL = """
    SELECT ticker, session_date, prints_received, pages_fetched, quarantined
      FROM darkpool_backfill_sessions
     WHERE exhausted = TRUE AND reached_floor = TRUE AND prints_received > 0
     ORDER BY session_date, ticker
"""

PAGES_SQL = """
    SELECT page_no, payload, quarantined
      FROM darkpool_backfill_pages
     WHERE ticker = $1 AND session_date = $2
     ORDER BY page_no
"""


def _pg_dsn() -> str:
    """The write URL from the gitignored .mcp.json. NEVER printed."""
    raw = open(os.environ.get("PANDORA_MCP_JSON") or r"C:\trading-hub\.mcp.json", encoding="utf-8").read()
    for m in re.finditer(r"postgres(?:ql)?://[^\"\s]+", raw):
        if "railway.internal" not in m.group(0):
            return m.group(0)
    raise RuntimeError("no usable postgres URL in .mcp.json")


async def export_darkpool() -> None:
    """One Parquet per (TICKER, YYYYMM), one ROW PER PRINT, vendor fields only.

    Grouped by ticker-month rather than per session because that is the house layout, and
    written per ticker-month rather than all at once because a single SPY session is ~55,000
    prints and the whole archive is over a million.
    """
    import asyncpg

    print("=== darkpool rows: complete sessions only ===")
    conn = await asyncpg.connect(_pg_dsn())
    try:
        sessions = [dict(r) for r in await conn.fetch(COMPLETE_SESSIONS_SQL)]
        if not sessions:
            print("  no COMPLETE ticker-sessions yet; nothing exported")
            return
        # group by (ticker, YYYYMM)
        groups: dict = {}
        for s in sessions:
            key = (s["ticker"], s["session_date"].strftime("%Y%m"))
            groups.setdefault(key, []).append(s)
        print("  %d complete ticker-sessions -> %d ticker-month files"
              % (len(sessions), len(groups)))

        for (ticker, ym), rows in sorted(groups.items()):
            prints = []
            for s in rows:
                pages = await conn.fetch(PAGES_SQL, ticker, s["session_date"])
                for pg in pages:
                    payload = pg["payload"]
                    if isinstance(payload, str):
                        try:
                            payload = json.loads(payload)
                        except ValueError:
                            continue
                    data = (payload or {}).get("data")
                    if not isinstance(data, list):
                        continue
                    for rec in data:
                        if not isinstance(rec, dict):
                            continue
                        rec = dict(rec)
                        # provenance the vendor does not supply, kept explicit
                        rec["session_date"] = s["session_date"].isoformat()
                        rec["quarantined"] = bool(pg["quarantined"])
                        prints.append(rec)
            if not prints:
                print("  %-5s %s  no prints flattened" % (ticker, ym))
                continue
            df = pd.DataFrame(prints)
            path = os.path.join(ROOT, "darkpool", ticker, "%s.parquet" % ym)
            row = write_parquet(df, path)
            q = df["quarantined"].any() if "quarantined" in df.columns else False
            print("  %-5s %s  %7d prints  %9d bytes%s"
                  % (ticker, ym, len(df), row["bytes"], "  [QUARANTINED]" if q else ""))
    finally:
        await conn.close()


def _archive_rows() -> list:
    """Every file on F: that THIS run did not write, hashed — R-IV.1001(b).

    Without this the manifest described the RUN rather than the archive, so a file written by
    another process (the Polygon pull, which runs under `railway run` because the key is not
    on this machine) would be dropped from MANIFEST.tsv by the next nightly export while
    still sitting on the drive. An archive whose manifest omits part of it is worse than no
    manifest: it reads as a complete inventory.

    R-IV.1064(c): `rows_written` IS NOW FILLED for a carried parquet, from the file itself --
    and from a DIFFERENT MECHANISM than `rows_read_back`, which is the only way filling it
    stays worth anything.

      rows_written    the parquet FOOTER's `num_rows` (metadata, no data pages touched)
      rows_read_back  the row count obtained by actually READING the data

    Taking both from the same read would have made the two columns tautologically equal for
    every carried file and quietly retired the mismatch detector. Sourced separately they still
    disagree when a file is corrupt -- a footer that claims rows the body cannot produce -- which
    is convention #34's "two routes verify a read-back" applied to a file instead of a route.

    A non-parquet file (the READMEs) has no row concept, so both stay EMPTY. Never -1: a count
    column holding a magic number is a lie told in the column's own type, and that one cost
    QUERY 56 failures (R-IV.1017(c)).
    """
    written = {os.path.normcase(r["path"]) for r in _manifest_rows}
    out = []
    for dirpath, _dirs, files in os.walk(ROOT):
        for name in sorted(files):
            path = os.path.join(dirpath, name)
            if os.path.normcase(path) == os.path.normcase(MANIFEST):
                continue                       # the manifest does not list itself
            if os.path.normcase(path) in written:
                continue
            try:
                rows_back = -1
                rows_declared = None
                note = "not written this run; hash verified"
                is_partial = name.endswith(".parquet" + PARTIAL_SUFFIX)
                if name.endswith(".parquet") or is_partial:
                    # R-IV.1064(c): the FOOTER first, which is metadata and cheap...
                    import pyarrow.parquet as _pq
                    rows_declared = int(_pq.ParquetFile(path).metadata.num_rows)
                    # ...then the DATA, independently.
                    rows_back = len(pd.read_parquet(path))
                    if rows_declared != rows_back:
                        out.append({"path": path, "rows_written": rows_declared,
                                    "rows_read_back": rows_back,
                                    "bytes": os.path.getsize(path), "sha256": sha256_of(path),
                                    "MISMATCH": ("parquet footer declares %d rows, the data "
                                                 "reads %d -- the file is corrupt"
                                                 % (rows_declared, rows_back))})
                        continue
                    note = ("not written this run; hash verified; rows from the parquet footer "
                            "and confirmed by reading the data")
                    if is_partial:
                        note = ("PARTIAL session copy, short in regular hours (R-IV.1469(e)1): "
                                "NOT a session file; retried nightly; " + note)
                out.append({"path": path, "rows_written": rows_declared,
                            "rows_read_back": rows_back,
                            "bytes": os.path.getsize(path), "sha256": sha256_of(path),
                            "note": note})
            except Exception as exc:                                # noqa: BLE001
                out.append({"path": path, "rows_written": None, "rows_read_back": -1,
                            "bytes": os.path.getsize(path) if os.path.exists(path) else -1,
                            "sha256": "", "MISMATCH": "unreadable: %s" % type(exc).__name__})
    return out


#: MANIFEST.tsv v2 — R-IV.1017(b)/(c). THE HEADER CHANGED; readers must key on it.
#:
#: `kind` discriminates FILE rows from DATE rows, because R-IV.1017(b) requires every exported
#: DATE to carry its completeness status and a date is not a file.
#: `rows_written` is EMPTY when this process did not write the file. It is NEVER -1: a count
#: column holding a magic number is a lie told in the column's own type, and it cost QUERY 56
#: round-trip failures across 57 rows.
#: `status` carries what the sentinel used to smuggle.
# ── the forward option bid/ask capture (R-IV.1082(b)) ────────────────

#: ONE FILE PER SESSION DATE, not per ticker-month. The intraday series is read a session at a
#: time -- "what did the spread do across 2026-10-16" -- and a session is ~2,600 rows, small
#: enough that splitting it further would only make a reader stitch it back together.
#:
#: ONLY WHOLE SESSIONS ARE EXPORTED. A session still being captured would be written with the
#: slots it had so far, and a later run would overwrite it with more -- so the hash in the
#: manifest would describe a file that no longer exists while reading as verified. Today's
#: session is therefore held back until tomorrow, the same rule the dark-pool export follows.
OPTION_QUOTE_SESSIONS_SQL = """
    SELECT session_date, COUNT(*) AS rows,
           COUNT(DISTINCT slot_et) AS slots,
           COUNT(DISTINCT ticker)  AS tickers
      FROM option_quote_capture
     WHERE session_date < (NOW() AT TIME ZONE 'America/New_York')::date
     GROUP BY session_date
     ORDER BY session_date
"""

OPTION_QUOTE_ROWS_SQL = """
    SELECT session_date, slot_et, captured_at, ticker, expiry, dte,
           contract_type, strike, bid, ask, mid, iv, delta,
           volume, open_interest, atm_strike, atm_method,
           raw_contract_count, truncated
      FROM option_quote_capture
     WHERE session_date = $1
     ORDER BY slot_et, ticker, expiry, contract_type, strike
"""


#: The first session the capture ran its 13th slot (R-IV.1398(b)1). Measured from
#: option_quote_capture: 10-16..10-23 hold twelve slots and every session from 10-26 holds 15:59.
OQ_CLOSE_SLOT = "15:59"
OQ_CLOSE_SLOT_FIRST_SESSION = date(2026, 10, 26)


def _capture_slot_list() -> list:
    """The capture's own SLOT_TIMES_ET as "HH:MM" (R-IV.1515(d)5).

    Loaded from its file: this script runs on the local machine, outside the backend's import
    path, and that module imports only the standard library at the top level.
    """
    path = os.path.join(os.path.dirname(HERE_DIR), "backend", "jobs", "option_quote_capture.py")
    spec = importlib.util.spec_from_file_location("_oqc_slot_list", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return [t.strftime("%H:%M") for t in mod.SLOT_TIMES_ET]


def _market_calendar():
    """backend/stable_engine/market_calendar.py, loaded from its file (R-IV.1559(b)3: the holiday
    and early-close dates come from the one calendar, not a second list). It imports only the
    standard library, so it loads outside the backend's import path, as the slot list does."""
    path = os.path.join(os.path.dirname(HERE_DIR), "backend", "stable_engine", "market_calendar.py")
    spec = importlib.util.spec_from_file_location("_f_export_market_calendar", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


#: R-IV.1559(b)3: holes a ruling has acknowledged. Printed every night, and they do not fail.
#: (date, dataset, what is missing, ruling). A hole NOT on this list still fails.
ACKNOWLEDGED_HOLES = (
    (date(2026, 11, 20), "option_quotes", ("12:30",), "R-IV.1558"),
)


def acknowledged_missing(d: date, dataset: str) -> set:
    out = set()
    for hd, ds, what, _ruling in ACKNOWLEDGED_HOLES:
        if hd == d and ds == dataset:
            out.update(what)
    return out


def print_acknowledged_holes() -> None:
    print("  ACKNOWLEDGED HOLES (printed every night; reported, not failed):")
    for hd, ds, what, ruling in ACKNOWLEDGED_HOLES:
        print("    %s  %s  missing %s  (%s)" % (hd.isoformat(), ds, ",".join(what), ruling))


def _close_hhmm(d: date, cal) -> str:
    close = cal.early_close_time(d) if cal is not None else None
    return close.strftime("%H:%M") if close else None


def expected_capture_slots(d: date, slots: list, cal=None) -> list:
    """The slots session `d` should hold: none before its era's first, none after an early close.

    The early close comes from the market calendar (R-IV.1559(b)3), loaded when not passed in.
    """
    want = [s for s in slots if s != OQ_CLOSE_SLOT or d >= OQ_CLOSE_SLOT_FIRST_SESSION]
    close = _close_hhmm(d, cal if cal is not None else _market_calendar())
    if close:
        want = [s for s in want if s < close]
    return want


def capture_slot_check(d: date, stored, slots: list, cal=None) -> tuple:
    """(want, missing, unexpected), SLOT BY SLOT.

    The old check was `count == 12`. It called every 13-slot session incomplete, and it passed
    11-20, which holds twelve slots because its 12:30 was lost. A count cannot see which slot.
    """
    have = set(stored)
    want = expected_capture_slots(d, slots, cal)
    return want, [s for s in want if s not in have], sorted(have - set(want))


def readback_slot_verdict(d: date, stored, rows: int, db_slots: int, tickers: int,
                          slots: list, cal) -> tuple:
    """(whole, note) for one stored option-quote session -- R-IV.1559(b)3.

    * a MARKET HOLIDAY: "NOT A SESSION: N rows kept, not checked"; never fails.
    * an EARLY CLOSE: slots at or after the close are "after close: N slots, not checked" and do
      not fail; a slot missing BEFORE the close still fails.
    * an ACKNOWLEDGED HOLE is named with its ruling and does not fail; any other missing slot
      fails, as every slot not wanted (and not after an early close) does.
    """
    if cal.is_market_holiday(d):
        return True, "NOT A SESSION: %d rows kept, not checked" % rows
    want, missing, unexpected = capture_slot_check(d, stored, slots, cal)
    close = _close_hhmm(d, cal)
    after = [x for x in unexpected if close and x >= close]
    unexpected = [x for x in unexpected if x not in after]
    acked = acknowledged_missing(d, "option_quotes")
    held_back = [x for x in missing if x in acked]
    missing = [x for x in missing if x not in acked]
    whole = not missing and not unexpected and db_slots == len(stored)
    note = "%d/%d slots, %d tickers" % (len(want) - len(missing) - len(held_back), len(want),
                                        tickers)
    if held_back:
        note += "; missing %s (ACKNOWLEDGED HOLE, %s)" % (
            ",".join(held_back), ", ".join(sorted({r for hd, ds, _w, r in ACKNOWLEDGED_HOLES
                                                  if hd == d and ds == "option_quotes"})))
    if missing:
        note += "; missing " + ",".join(missing)
    if unexpected:
        note += "; unexpected " + ",".join(unexpected)
    if after:
        note += "; after close: %d slots, not checked" % len(after)
    return whole, note


async def export_option_quotes() -> None:
    """One Parquet per session date, one row per (slot, contract).

    THE SLOT COVERAGE IS PRINTED AND CARRIED, because this is a forward collection under the
    collector law: a session missing a slot is usable but weaker, and a reader who cannot see
    that treats it as complete. Only a session holding exactly its expected slots is clean.
    """
    import asyncpg

    print("=== option_quote_capture: whole sessions only ===")
    print_acknowledged_holes()
    conn = await asyncpg.connect(_pg_dsn())
    try:
        sessions = [dict(r) for r in await conn.fetch(OPTION_QUOTE_SESSIONS_SQL)]
        if not sessions:
            print("  no completed capture sessions yet; nothing exported")
            return
        print("  %d session(s) to export" % len(sessions))
        # FAILS CLOSED: without the slot list no session can be called whole.
        try:
            slot_list = _capture_slot_list()
        except Exception as exc:                                    # noqa: BLE001
            slot_list = None
            print("  capture slot list UNREADABLE: %s" % type(exc).__name__)
        # FAILS CLOSED the same way: without the calendar no holiday or early close is known.
        try:
            cal = _market_calendar()
        except Exception as exc:                                    # noqa: BLE001
            cal = None
            print("  market calendar UNREADABLE: %s" % type(exc).__name__)
        for s in sessions:
            d = s["session_date"]
            rows = await conn.fetch(OPTION_QUOTE_ROWS_SQL, d)
            if not rows:
                continue
            df = pd.DataFrame([dict(r) for r in rows])
            path = os.path.join(ROOT, "option_quotes", "%s.parquet" % d.isoformat())
            row = write_parquet(df, path)
            stored = list(df["slot_et"].unique())
            if slot_list is None:
                full = False
                note = "%d slots, %d tickers; the capture's slot list could not be read" % (
                    len(stored), s["tickers"])
            elif cal is None:
                full = False
                note = "%d slots, %d tickers; the market calendar could not be read" % (
                    len(stored), s["tickers"])
            else:
                full, note = readback_slot_verdict(d, stored, len(df), s["slots"],
                                                   s["tickers"], slot_list, cal)
            if not full:
                # On the manifest row, so the archive carries its own incompleteness rather
                # than leaving the next reader to count slots and discover it.
                row["MISMATCH"] = "INCOMPLETE SESSION: %s" % note
            print("  %s %6d rows, %s, %d bytes%s"
                  % (d.isoformat(), len(df), note, row["bytes"],
                     "" if full else "   <- INCOMPLETE"))
    finally:
        await conn.close()


MANIFEST_COLUMNS = ("kind", "path", "rows_written", "rows_read_back", "bytes", "sha256",
                    "status", "note")

ST_WRITTEN = "WRITTEN"            # written and read back by this run, counts agree
ST_CARRIED = "CARRIED"            # present on F:, not written this run, hash verified
ST_MISMATCH = "MISMATCH"          # wrote N, read back M
ST_UNREADABLE = "UNREADABLE"      # on disk but could not be opened
ST_PARTIAL = "PARTIAL"            # a DATE whose own ticker-session is NOT complete
#: DISTINCT FROM PARTIAL, deliberately. "I could not reach the hub to ask" is not "this date
#: is partial"; collapsing them would let an expired CLI token relabel a whole archive as
#: broken. Same reason the export gate separates GATE_ERROR from RUN_IN_PROGRESS.
ST_UNKNOWN = "COMPLETENESS_UNKNOWN"


def run_day(now_local: datetime = None) -> date:
    """The day this run belongs to, in local time: before 06:00 it is still the previous day.

    The same boundary as the gate's session_date_for: a night's runs straddle midnight.
    """
    now_local = now_local or datetime.now().astimezone()
    d = now_local.date()
    return d - timedelta(days=1) if now_local.hour < 6 else d


def _assert_daily_continuity(df, label: str, today: date = None) -> str:
    """Crypto trades every calendar day, so bars1d must have NO interior gap — R-IV.1016.

    WHY THIS EXISTS: the LAB ferry copies taken 2026-10-14T03:4xZ were missing 2026-10-13 while
    HAVING 2026-10-14 -- a hole in the middle, which happens when yfinance's daily crypto
    series is mid-roll. Every check this script had looked at the row COUNT and the LAST date,
    and an interior gap passes both. A count that matches and a tail that looks current is
    exactly the fake-healthy reading this register keeps finding.

    Returns a note for the manifest: "" when continuous, otherwise the missing dates.

    R-IV.1559(b)3: A GAP ON THE RUN'S OWN UNFINISHED DAY is reported and does not fail. Every
    night from 12-01 the series came back missing the run's own date while already holding the
    next UTC day (yfinance's crypto daily mid-roll), and the whole file was marked defective for
    it. A missing date on or after `run_day()` is printed and kept off the manifest note. The
    file is rewritten every night, so a date still missing the next night is then BEFORE that
    run's day, and fails as it always did.
    """
    import datetime as _dt
    dates = sorted(set(pd.to_datetime(df.index).date))
    if len(dates) < 2:
        return ""
    want = {dates[0] + _dt.timedelta(days=i) for i in range((dates[-1] - dates[0]).days + 1)}
    missing = sorted(want - set(dates))
    today = today or run_day()
    unfinished = [d for d in missing if d >= today]
    missing = [d for d in missing if d < today]
    if unfinished:
        print("  %s: GAP on the run's own unfinished day (%s): %s -- reported, not checked"
              % (label, today, ", ".join(str(d) for d in unfinished)))
    if not missing:
        return ""
    shown = ", ".join(str(d) for d in missing[:8])
    print("  %s: GAP -- %d missing calendar date(s): %s%s"
          % (label, len(missing), shown, " ..." if len(missing) > 8 else ""))
    return "GAP: %d missing date(s): %s" % (len(missing), shown)


def _completeness_map() -> dict:
    """{(ticker, executed_date): route} from the hub's OWN reached_floor — R-IV.1017(e).

    BUILD's `reached_floor` is the source of record, so the export asks the hub rather than
    recomputing: a second author of "complete" is the fault R-IV.993(d) closed. Keyed by the
    session date, which is what the hub decides about; `_date_rows` looks each EXECUTED date up
    in it and labels anything unmatched PARTIAL.
    """
    import subprocess
    import urllib.request
    # PIVOT_API_KEY is not in .mcp.json and not in the local environment; it lives only on
    # Railway, so it comes from the CLI (whose token expires -- a known fragility). Captured
    # into a variable and never printed, and the header is built apart from any output.
    key = os.environ.get("PIVOT_API_KEY")
    if not key:
        cli = os.path.join(os.environ.get("APPDATA", ""), "npm", "railway.cmd")
        # R-IV.1620(b)1: the CLI finds its project from the folder it runs in, and only the
        # clone is linked -- from C:\th-nightly it found none and the map came back empty. Run
        # it in the folder of PANDORA_MCP_JSON (the clone, set by the .cmd); unset or empty
        # keeps today's working folder.
        mcp = os.environ.get("PANDORA_MCP_JSON")
        linked = os.path.dirname(os.path.abspath(mcp)) if mcp else None
        if os.path.isfile(cli):
            try:
                out = subprocess.run([cli, "variables", "--service", "pandoras-box", "--kv"],
                                     capture_output=True, text=True, timeout=120, cwd=linked)
                for line in (out.stdout or "").splitlines():
                    if line.startswith("PIVOT_API_KEY="):
                        key = line.split("=", 1)[1].strip()
                        break
            except Exception:                                       # noqa: BLE001
                key = None
    if not key:
        print("  completeness map: PIVOT_API_KEY unavailable (Railway CLI token may have "
              "expired; `railway login` is interactive). DATE rows will read "
              "COMPLETENESS_UNKNOWN -- NOT 'partial'.")
        return {}
    url = ("https://pandoras-box-production.up.railway.app"
           "/api/darkpool-backfill/completeness")
    req = urllib.request.Request(url)
    req.add_header("X-API-Key", key)            # built apart from anything printed
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            d = json.loads(r.read().decode("utf-8"))
    except Exception as exc:                                        # noqa: BLE001
        print("  completeness map FAILED (%s); DATE rows will read COMPLETENESS_UNKNOWN "
              "-- not 'partial'" % type(exc).__name__)
        return {}
    out = {}
    for sd, routes in (d.get("by_session_date") or {}).items():
        for route, tickers in routes.items():
            for t in tickers:
                out[(t, sd)] = route
    print("  completeness map: %d ticker-sessions from the hub's reached_floor" % len(out))
    return out


def _date_rows(status_by: dict) -> list:
    """One manifest row per (TICKER, EXECUTED DATE) on F:, carrying its completeness status.

    BY EXECUTED DATE, which is the whole point. The export is PARTITIONED by queried session,
    and a backward walk puts prints from earlier dates into a later session's file -- so an
    executed date can be present in the archive without its own session ever having been
    exported. That is exactly how export #1 wrote a 2,053-row 2026-09-21 starting 15:20:57 ET
    while the 09-21 pages held 76,656. A reader asking "is this date whole" must get an answer
    about the date, not about the file it happens to sit in.
    """
    out = []
    for path in sorted(glob.glob(os.path.join(ROOT, "darkpool", "*", "*.parquet"))):
        ticker = os.path.basename(os.path.dirname(path))
        try:
            df = pd.read_parquet(path, columns=["executed_at"])
        except Exception:                                           # noqa: BLE001
            continue
        et = pd.to_datetime(df["executed_at"], format="mixed", utc=True) \
               .dt.tz_convert("America/New_York")
        for d, n in et.dt.date.astype(str).value_counts().items():
            if not status_by:
                status, route = ST_UNKNOWN, None
            else:
                route = status_by.get((ticker, d))
                # No status WHEN THE MAP IS POPULATED means this date's own session was never
                # completed for this ticker -- the rows present came from another session's
                # overrun. That is PARTIAL, and it is exactly export #1's 2026-09-21.
                status = (ST_PARTIAL
                          if route in (None, "incomplete", "SUSPECT", "broken_chain")
                          else route)
            note = ("completeness of (%s, executed %s) at export time: %s"
                    % (ticker, d,
                       route if route else ("not asked" if status == ST_UNKNOWN
                                            else "its own session is not complete")))
            out.append({"kind": "DATE", "path": "darkpool/%s/%s" % (ticker, d),
                        "rows_written": int(n), "rows_read_back": int(n),
                        "bytes": -1, "sha256": "", "status": status, "note": note})
    return out


def write_manifest(status_by: dict = None) -> None:
    os.makedirs(ROOT, exist_ok=True)
    rows = []
    for r in _manifest_rows:
        rows.append({"kind": "FILE", "path": r["path"], "rows_written": r["rows_written"],
                     "rows_read_back": r["rows_read_back"], "bytes": r["bytes"],
                     "sha256": r["sha256"],
                     "status": ST_MISMATCH if "MISMATCH" in r else ST_WRITTEN,
                     "note": r.get("MISMATCH", "")})
    for r in _archive_rows():
        rows.append({"kind": "FILE", "path": r["path"],
                     # R-IV.1064(c): the carried file's own declared row count, from its parquet
                     # footer. Still EMPTY (never -1) for a non-parquet file, which has no rows.
                     "rows_written": r.get("rows_written"),
                     "rows_read_back": r["rows_read_back"], "bytes": r["bytes"],
                     "sha256": r["sha256"],
                     "status": ST_UNREADABLE if "MISMATCH" in r else ST_CARRIED,
                     "note": r.get("MISMATCH", r.get("note", ""))})
    try:
        rows.extend(_date_rows(status_by or {}))
    except Exception as exc:                                        # noqa: BLE001
        print("  date-status rows FAILED: %s: %s" % (type(exc).__name__, exc))

    rows.sort(key=lambda r: (r["kind"], os.path.normcase(r["path"])))
    lines = ["\t".join(MANIFEST_COLUMNS)]
    for r in rows:
        lines.append("\t".join([
            r["kind"], r["path"],
            "" if r["rows_written"] is None else str(r["rows_written"]),
            "" if r["rows_read_back"] is None or r["rows_read_back"] < 0
            else str(r["rows_read_back"]),
            "" if r["bytes"] is None or r["bytes"] < 0 else str(r["bytes"]),
            r["sha256"], r["status"], r["note"]]))
    with open(MANIFEST, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")

    files = [r for r in rows if r["kind"] == "FILE"]
    dates = [r for r in rows if r["kind"] == "DATE"]
    bad = [r for r in files if r["status"] in (ST_MISMATCH, ST_UNREADABLE)]
    carried = [r for r in files if r["status"] == ST_CARRIED]
    partial = [r for r in dates if r["status"] == ST_PARTIAL]
    print()
    print("=== MANIFEST: %s  (schema v2: %s) ===" % (MANIFEST, ", ".join(MANIFEST_COLUMNS)))
    print("  FILE rows: %d (%d written this run, %d carried and hash-verified)  bytes: %s"
          % (len(files), len(files) - len(carried), len(carried),
             f"{sum(r['bytes'] for r in files if r['bytes'] and r['bytes'] > 0):,}"))
    print("  rows_written is EMPTY for carried files -- never -1 (R-IV.1017(c))")
    print("  DATE rows: %d, by status: %s"
          % (len(dates), dict(sorted(
              __import__("collections").Counter(r["status"] for r in dates).items()))))
    print("  read-back mismatches: %s" % (len(bad) if bad else "NONE"))
    for r in bad:
        print("    %s -> %s" % (r["path"], r["note"]))
    unknown = [r for r in dates if r["status"] == ST_UNKNOWN]
    if unknown:
        print("  COMPLETENESS_UNKNOWN dates: %d -- the hub was not asked, so NOTHING is "
              "claimed about these" % len(unknown))
    if partial:
        print("  PARTIAL dates (present in the archive, own session NOT complete): %d"
              % len(partial))
        for r in partial:
            print("    %-28s %7s rows  %s" % (r["path"], r["rows_written"], r["note"]))


# -- the match report (R-IV.993(d)) -------------------------------------

#: QUERY's A0 input. Produced by QUERY, not by this script, and read-only here.
QUERY_COMPLETE_CSV = r"C:\temp\cc-query-handoff\triton-a0\complete.csv"


def _read_query_complete():
    """{session_date: set(tickers marked complete)} from QUERY's file, or {} if absent.

    Absent is reported, never treated as "nothing is complete": the two mean different
    things, and a missing input that reads as an empty one is how a gap becomes a pass.
    """
    if not os.path.isfile(QUERY_COMPLETE_CSV):
        return None
    out = {}
    with open(QUERY_COMPLETE_CSV, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if (row.get("complete") or "").strip().lower() == "true":
                out.setdefault(row["session"], set()).add(row["ticker"])
    return out


def _on_f_by_session():
    """{session_date: set(tickers)} actually present on F:, by the QUERIED session_date."""
    out = {}
    for path in glob.glob(os.path.join(ROOT, "darkpool", "*", "*.parquet")):
        ticker = os.path.basename(os.path.dirname(path))
        try:
            col = pd.read_parquet(path, columns=["session_date"])["session_date"]
        except Exception:                                           # noqa: BLE001
            continue
        for sd in col.astype(str).unique():
            out.setdefault(sd, set()).add(ticker)
    return out


def match_report() -> int:
    """Print DB-complete vs on-F:. Returns the number of MISMATCHED dates in the overlap."""
    print()
    print("=== R-IV.993(d) MATCH REPORT: dates complete in DB vs dates on F: ===")
    census = set(CENSUS)
    q = _read_query_complete()
    on_f = _on_f_by_session()
    f_dates = sorted(d for d, t in on_f.items() if census <= t)
    f_partial = sorted((d, sorted(census - t)) for d, t in on_f.items() if t and not census <= t)

    if q is None:
        print("  QUERY's complete.csv is ABSENT at %s" % QUERY_COMPLETE_CSV)
        print("  -> cannot compute the match. This is NOT the same as 'nothing is complete'.")
        print("  on F:, all %d names: %d dates: %s"
              % (len(census), len(f_dates), ", ".join(f_dates) or "none"))
        return -1

    q_dates = sorted(d for d, t in q.items() if census <= t)
    q_partial = sorted((d, sorted(census - t)) for d, t in q.items() if t and not census <= t)

    # The verdict is computed on the OVERLAP of the two windows, for the reason in the
    # module docstring: different windows guarantee a mismatch that means nothing.
    lo, hi = (min(q.keys()), max(q.keys())) if q else (None, None)
    in_window = [d for d in f_dates if lo <= d <= hi]
    missing = [d for d in q_dates if d not in f_dates]
    extra = [d for d in in_window if d not in q_dates]
    outside = [d for d in f_dates if not (lo <= d <= hi)]

    print("  complete.csv window        : %s .. %s" % (lo, hi))
    print("  NOTE: the left-hand side is QUERY's complete.csv, NOT this hub's DB. F: is")
    print("        written from the DB's `reached_floor`, which since R-IV.1005(d) accepts")
    print("        the b2 exhaustion route. A disagreement therefore means complete.csv has")
    print("        not been regenerated under b2 yet -- not that F: is wrong.")
    print("  per QUERY complete.csv, all %d names: %d dates: %s"
          % (len(census), len(q_dates), ", ".join(q_dates) or "none"))
    print("  on F:,       all %d names   : %d dates in window: %s"
          % (len(census), len(in_window), ", ".join(in_window) or "none"))
    if outside:
        print("  on F: but OUTSIDE the window: %s  (not a mismatch)" % ", ".join(outside))
    for d, miss in q_partial:
        print("  DB partial  %s: missing %s" % (d, ", ".join(miss)))
    for d, miss in f_partial:
        print("  F: partial  %s: missing %s" % (d, ", ".join(miss)))

    if missing:
        print("  >>> MISMATCH: complete per complete.csv but NOT all-%d on F:: %s"
              % (len(census), ", ".join(missing)))
        print("      This direction IS a problem: the archive is missing something QUERY "
              "considers whole.")
    if extra:
        print("  >>> on F: all-%d but NOT marked complete in complete.csv: %s"
              % (len(census), ", ".join(extra)))
        print("      Expected while QUERY's file predates the b2 route (R-IV.1005(d)): these "
              "are b2-proved sessions. Regenerate complete.csv under b2 to clear it.")
    if not missing and not extra:
        print("  >>> MATCH: every in-window date agrees. QUERY's A0 may run.")
    return len(missing) + len(extra)


def main() -> int:
    started = datetime.now(timezone.utc)
    print("F: export starting %s UTC" % started.strftime("%Y-%m-%d %H:%M:%S"))
    if not os.path.isdir("F:\\"):
        print("F: is not available; nothing written")
        return 1
    os.makedirs(ROOT, exist_ok=True)
    export_readme()
    print()
    export_bars1d()
    print()
    export_bars1m()
    print()
    try:
        asyncio.run(export_darkpool())
    except Exception as exc:                                        # noqa: BLE001
        # The bars and the README are already on disk and verified; a database failure must not
        # discard them or skip the manifest that proves they are there.
        print("  darkpool export FAILED: %s: %s" % (type(exc).__name__, exc))
    print()
    try:
        asyncio.run(export_option_quotes())
    except Exception as exc:                                        # noqa: BLE001
        # Its own try for the same reason as the dark-pool export above: one dataset failing
        # must not discard the others or skip the manifest.
        print("  option-quote export FAILED: %s: %s" % (type(exc).__name__, exc))
    write_manifest(_completeness_map())
    try:
        mismatches = match_report()
    except Exception as exc:                                        # noqa: BLE001
        print("  match report FAILED: %s: %s" % (type(exc).__name__, exc))
        mismatches = -1
    print()
    print("done in %.1fs" % (datetime.now(timezone.utc) - started).total_seconds())
    # A non-zero exit means the archive and the DB disagree, so a scheduler run that nobody
    # reads still leaves a signal. 0 only when they MATCH.
    return 0 if mismatches == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
