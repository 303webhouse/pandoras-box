"""db_archive.py -- build 29 (R-IV.1614(d)7): the database archive, one Parquet per table per day.

  F:\\pandora-db-archive\\<table>\\<yyyy>\\<yyyy-mm-dd>.parquet   the rows of that day
  F:\\pandora-db-archive\\<table>\\<yyyy>\\<yyyy-mm-dd>.asof-<yyyy-mm-dd>.parquet
                                                         the same day again, as Postgres had it then
  F:\\pandora-db-archive\\ledger.tsv                           one line per file written or refused
  F:\\pandora-db-archive\\rechecks.tsv                         one line per re-check (>= 7 days later)
  F:\\pandora-db-archive\\plan.json                            the tables, in the order they are archived

The mirror (pandora_mirror.py) carries the folder to D:\\pandora\\db-archive.

WHAT IT MAY DO TO PRODUCTION: READ, on ONE connection, in a read-only session
(default_transaction_read_only, and the session itself set readonly). NO ROW IS DELETED FROM
RAILWAY (R-IV.1614(d)8) -- this script has no statement that could. It never runs between 09:30
and 16:00 ET, on any day: it refuses to start inside that window and stops before the next chunk
if the window opens while it runs.

THE DOUBLE HASH. Every value is archived as Postgres's own text form of it (`col::text`), so the
file holds exactly what the database holds, and the database can hash the same thing:
    row text = the column values in table order, NULL as \\x1d, joined by \\x1f
    row hash = md5(row text)
    day hash = md5(the row hashes, in primary-key order, concatenated)
Postgres computes the day hash in SQL; this script computes it again FROM THE FILE, read back off
the disk after the write. A day is VERIFIED only when the two agree and the row counts agree. The
column types are kept in the file's metadata, so the values can be read back as their types.
Hash of hashes rather than one md5 over the whole day: a day of dark-pool pages is hundreds of
megabytes of text, and one string that size is past what Postgres will build.

THE RE-CHECK (--recheck), at least 7 days after a day was written: the file's SHA-256 against the
ledger (the file is unchanged), its day hash read again, Postgres's day hash again (the rows are
unchanged), and the copy on D: against the same SHA-256. A row Postgres has changed since is
DB_CHANGED; a day Postgres no longer holds at all is DB_GONE (flow_events' own 90-day delete, which
the app runs at every start, is the known case). The re-check reads at most --minutes and resumes the
next night; a day is re-checked once per archive (R-IV.1628(c)3), and again while its copy on D: has not
been seen: D: was away, or the copy is not there. Those days are the run's last line, and it ends with 7.

A CHANGED DAY AGAIN (--rearchive, R-IV.1658(f)): each day whose latest archive was re-checked
DB_CHANGED is archived once more under a dated name beside the first file, never over it. signals does
this to nearly every day: outcomes are written for weeks after a row. The new file is the day's
latest VERIFIED line, so it is re-checked in its turn 7 days later and may be followed by another.
A DB_GONE day is never taken (the file would be empty), nor a day that now holds fewer rows than its
last archive (the dark-pool collector deletes a session's pages before it writes them again): that
one is named FEWER ROWS and asked for again the next time.

PURGE-READY (--status; R-IV.1628(c)2). A day is ready only when its latest VERIFIED archive was
re-checked MATCH with the D: copy found and equal (drive "ok"). A MATCH with D: not found is not
ready. --status reads only the two TSVs on F:: no database, no lock, any hour. It deletes nothing
and nothing reads it yet; it is the list a ruled purge would start from.

ACCOUNT NUMBERS. Every cell of every row is run through the commit hook's account guard
(C:\\lane-state\\purge-tools\\acct_guard.py) before a file is written. A hit leaves that COLUMN out of
the table's archive from then on, names it in guard_exclusions.json and in the ledger, and never
prints the value. The guard fails closed: if it cannot load, nothing is archived.
position_sync_audit is archived with csv_paths left out by rule (R-IV.1616(c)1); its other text
and jsonb cells pass the guard like every table's.

THE STATES OF A POSITION (R-IV.1634(c)3). position_sync_audit's before_state and after_state are left
out of its own archive, because some of their cells carry an account number. They are kept by a
second archive, `position_sync_audit_state` (VIEWS): the row's id and the two states, with the VALUE of
every key in REDACT_KEYS replaced by "[removed]" at any depth. Postgres does the replacing in the
SELECT, so the day hash is over the redacted text on both sides. A key of REDACT_WHERE_HIT (`notes`,
R-IV.1687(d)) is replaced only in the cells in which the guard finds a number under it: the days are
read once for that, the ids found go into the same SELECT, and every other value of the key stays as
it is. The finished rows then pass the guard once more. The removed keys are named in the
ledger's `excluded` column as `keys:...`. Every written row is parsed again: it must still be JSON,
and no removed key may hold anything else. The guard runs on it like on every table, and a hit there
STOPS the run (it means a key is missing from REDACT_KEYS); --discover names such keys, never a value.

THE ORDER (R-IV.1616(c)3): option_quote_grid, option_quote_grid_band, pythia_events,
darkpool_backfill_pages, option_quote_capture first, in that order; then the rest, fastest-growing
first.

  python scripts/db_archive.py --plan                 measure growth, write plan.json
  python scripts/db_archive.py --run [--minutes 60]   archive pending days, oldest first
  python scripts/db_archive.py --recheck [--minutes 60]  re-check days written >= 7 days ago
  python scripts/db_archive.py --rearchive [--minutes 60]  the changed days again, beside the first copy
  python scripts/db_archive.py --status               per table: verified, due, re-checked, purge-ready
  python scripts/db_archive.py --discover NAME        a VIEWS archive: the keys the guard still trips on
Exit: 0 done, 1 a mismatch, 2 an error, 3 F: not found, 4 guard unavailable,
      5 inside 09:30-16:00 ET, 6 F: write lock held, 7 a re-checked day's copy is not on D:.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ROOT = r"F:\pandora-db-archive"
GUARD_DIR = r"C:\lane-state\purge-tools"
LAST_RUN = r"C:\lane-state\db_archive_last.json"
MCP_JSON = os.environ.get("PANDORA_MCP_JSON") or r"C:\trading-hub\.mcp.json"
ET = ZoneInfo("America/New_York")
UTC = timezone.utc

NULL = "\x1d"
SEP = "\x1f"
#: A day is archived once it is at least this many days old (UTC), so its rows have settled.
SETTLE_DAYS = 2
RECHECK_AFTER_DAYS = 7
#: A chunk is at most this many consecutive days, read in one snapshot.
CHUNK_DAYS = 31
#: A chunk is read again once per column the guard drops (2026-12-12: a second column's hit
#: ended the run when the retry allowed one).
MAX_GUARD_RETRIES = 32
#: Rows asked for by primary key in one statement (a darkpool page is ~200 KB as text).
BATCH_ROWS = 100
#: Postgres's temp files for any one statement of ours stop here, on Railway's own volume: a query
#: that would spill more fails cleanly instead of filling the disk (2026-12-11 21:43Z: a 31-day
#: ORDER BY over darkpool_backfill_pages filled it and failed DiskFull).
TEMP_FILE_LIMIT = "200MB"

EXIT_OK, EXIT_MISMATCH, EXIT_ERROR, EXIT_NO_F, EXIT_GUARD, EXIT_WINDOW, EXIT_LOCKED, EXIT_NOT_ON_DRIVE = range(8)

#: The 15 largest tables (catalog, 2026-12-10), each with the column its days are cut on. Every
#: one is a column the table has an index on, or a table whose heap is small enough to scan.
#: price_history (0 live rows) is replaced by option_quote_grid, the 16th.
TABLES: Dict[str, str] = {
    "stable_metrics": "date",
    "darkpool_backfill_pages": "session_date",
    "signals": "created_at",
    "position_sync_audit": "executed_at",
    "darkpool_pages": "session_date",
    "factor_readings": "timestamp",
    "stable_daily_bars": "date",
    "pythia_events": "timestamp",
    "option_quote_grid_band": "session_date",
    "option_quote_capture": "session_date",
    "bias_composite_history": "created_at",
    "shadow_grades": "anchor_session",
    "flow_events": "captured_at",
    "crypto_cycle_log": "computed_at",
    "option_quote_grid": "session_date",
    "position_sync_audit_state": "executed_at",      # a VIEWS archive of position_sync_audit
}
#: A second archive of a table: name -> (the table it reads, the columns it takes from it).
VIEWS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "position_sync_audit_state": ("position_sync_audit", ("id", "before_state", "after_state")),
}
#: The jsonb keys whose value is replaced, per VIEWS archive. `account` by ruling (R-IV.1634(c)3).
REDACT_KEYS: Dict[str, Tuple[str, ...]] = {
    "position_sync_audit_state": ("account",),
}
#: The keys whose value is replaced only where the guard finds a number under them (R-IV.1687(d)).
REDACT_WHERE_HIT: Dict[str, Tuple[str, ...]] = {
    "position_sync_audit_state": ("notes",),
}
REMOVED = "[removed]"
#: Tables not archived until SPINE says so (none: position_sync_audit released, R-IV.1616(c)1).
HELD: Dict[str, str] = {}
#: Columns left out by rule (the guard adds its own to guard_exclusions.json).
EXCLUDE: Dict[str, Dict[str, str]] = {
    "position_sync_audit": {"csv_paths": "file paths may carry an account number "
                                         "(report 20261210-2042Z; R-IV.1616(c)1)"},
}
#: Archived before every other table, in this order (R-IV.1616(c)3): the grid and band exist only
#: in the table and R2's money gate needs them from 10-27.
FIRST: Tuple[str, ...] = ("option_quote_grid", "option_quote_grid_band", "pythia_events",
                          "darkpool_backfill_pages", "option_quote_capture")


def order_plan(plan: List[dict]) -> List[dict]:
    """FIRST in its own order, then the rest fastest-growing first."""
    def key(r):
        t = r["table"]
        first = FIRST.index(t) if t in FIRST else len(FIRST)
        return (first, -int(r.get("bytes_per_day") or 0), -int(r.get("total_bytes") or 0))
    return sorted(plan, key=key)

LEDGER_COLS = ("archived_utc", "run", "table", "day", "rows", "pg_md5", "file_md5", "sha256",
               "bytes", "columns", "excluded", "status", "path")
RECHECK_COLS = ("checked_utc", "run", "table", "day", "archived_utc", "file", "db", "drive",
                "status", "path")


class WindowOpen(Exception):
    """09:30-16:00 ET: no read of production."""


class GuardHit(Exception):
    def __init__(self, column: str):
        super().__init__(column)
        self.column = column


# ── clock ────────────────────────────────────────────────────────────────────────────────────

def in_market_window(now: Optional[datetime] = None) -> bool:
    et = (now or datetime.now(UTC)).astimezone(ET)
    return time(9, 30) <= et.time() < time(16, 0)


def last_archivable_day(now: Optional[datetime] = None) -> date:
    return (now or datetime.now(UTC)).astimezone(UTC).date() - timedelta(days=SETTLE_DAYS)


def _utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── the canonical form, both sides ────────────────────────────────────────────────────────────

def row_md5(values: Sequence[Optional[str]]) -> str:
    return hashlib.md5(SEP.join(NULL if v is None else v for v in values).encode("utf-8")).hexdigest()


def day_md5(rows: Iterable[Sequence[Optional[str]]]) -> str:
    h = hashlib.md5()
    for r in rows:
        h.update(row_md5(r).encode("ascii"))
    return h.hexdigest()


def _q(name: str) -> str:
    """A quoted identifier. Names come from the catalog, never from input, but quote anyway."""
    return '"' + name.replace('"', '""') + '"'


def _src(table: str) -> str:
    """The table a name reads: itself, or the one behind a VIEWS archive."""
    return VIEWS[table][0] if table in VIEWS else table


def redact_pattern(keys: Sequence[str]) -> str:
    """`"key": value` in Postgres's own text form of a jsonb (one space after the colon), for a value
    that is a string, a number, true, false or null. The same text is a valid pattern for Postgres
    and for Python's re. A key holding an object or a list is not matched; the guard and the parse
    of every written row catch that."""
    if not keys or not all(re.fullmatch(r"[a-z_0-9]+", k) for k in keys):
        raise ValueError("a redacted key must be a plain lower-case name")
    return r'"(%s)": ("([^"\\]|\\.)*"|[^][{},"]+)' % "|".join(keys)


def _val(column: str, table: Optional[str] = None, hide: Optional[Dict[str, Iterable[int]]] = None) -> str:
    """The column's text, with the removed keys' values replaced where the archive is a redacted one.
    `hide` is {column: ids}: in those rows REDACT_WHERE_HIT's keys are replaced in that column too."""
    text = "%s::text" % _q(column)
    if table not in REDACT_KEYS or column == "id":
        return text

    def without(keys) -> str:
        return "regexp_replace(%s, '%s', '\"\\1\": \"%s\"', 'g')" % (text, redact_pattern(keys), REMOVED)

    ids = sorted({int(i) for i in (hide or {}).get(column, ())})
    if not ids:
        return without(REDACT_KEYS[table])
    return "CASE WHEN %s.\"id\" = ANY(ARRAY[%s]::bigint[]) THEN %s ELSE %s END" % (
        _q(_src(table)), ", ".join(map(str, ids)), without(REDACT_KEYS[table] + REDACT_WHERE_HIT[table]),
        without(REDACT_KEYS[table]))


def row_text_sql(columns: Sequence[str], table: Optional[str] = None, hide=None) -> str:
    items = ", ".join("coalesce(%s, E'\\x1d')" % _val(c, table, hide) for c in columns)
    return "array_to_string(ARRAY[%s], E'\\x1f')" % items


def _order(table: str, pk: Sequence[str]) -> str:
    """The primary key QUALIFIED by the table. A bare name in ORDER BY means the OUTPUT column of
    that name first, and in the old row fetch the output column "id" was `"id"::text` -- so `ORDER BY "id"`
    sorted 1, 10, 11 ... 2, 20 while the hash's string_agg sorted 1, 2, 3. The first proof run's
    double hash caught it on 2026-02-20 (24 rows, every value equal, order not)."""
    return ", ".join("%s.%s" % (_q(_src(table)), _q(c)) for c in pk)


def day_hash_sql(table: str, part: str, columns: Sequence[str], pk: Sequence[str], hide=None) -> str:
    """Each row's md5 is computed in the scan (OFFSET 0 keeps the subquery from being flattened),
    so the sort under string_agg carries a day, a 32-character hash and the key -- never the row.
    The key is ordered as its own type (k0, k1 ...), never as text."""
    keys = ", ".join("%s.%s AS k%d" % (_q(_src(table)), _q(c), i) for i, c in enumerate(pk))
    order = ", ".join("s.k%d" % i for i in range(len(pk)))
    return ("SELECT d, count(*) AS n, md5(string_agg(h, '' ORDER BY %s)) AS h FROM ("
            "SELECT (%s)::date AS d, md5(%s) AS h, %s FROM %s WHERE %s >= %%s AND %s < %%s "
            "OFFSET 0) s GROUP BY 1 ORDER BY 1"
            % (order, _q(part), row_text_sql(columns, table, hide), keys, _q(_src(table)), _q(part), _q(part)))


def keys_sql(table: str, part: str, pk: Sequence[str]) -> str:
    """One day's primary keys in Postgres's order. Only the keys are sorted."""
    keys = ", ".join("%s.%s" % (_q(_src(table)), _q(c)) for c in pk)
    return ("/* keys */ SELECT %s FROM %s WHERE %s >= %%s AND %s < %%s ORDER BY %s"
            % (keys, _q(_src(table)), _q(part), _q(part), _order(table, pk)))


def batch_sql(table: str, columns: Sequence[str], pk: Sequence[str], n: int, hide=None) -> str:
    """n rows by primary key, with NO ORDER BY: Postgres sorts nothing; the caller puts the rows
    back in the keys' order. The key comes back first, as its own type, to match on."""
    keys = ", ".join("%s.%s" % (_q(_src(table)), _q(c)) for c in pk)
    cols = ", ".join(_val(c, table, hide) for c in columns)
    one = "(" + ", ".join(["%s"] * len(pk)) + ")"
    return ("/* rows */ SELECT %s, %s FROM %s WHERE (%s) IN (%s)"
            % (keys, cols, _q(_src(table)), keys, ", ".join([one] * n)))


# ── days ──────────────────────────────────────────────────────────────────────────────────────

def chunks(days: Iterable[date], max_days: int = CHUNK_DAYS) -> List[Tuple[date, date]]:
    """Consecutive runs of the given days as [start, end) ranges, each at most max_days long."""
    out: List[Tuple[date, date]] = []
    for d in sorted(set(days)):
        if out and out[-1][1] == d and (d - out[-1][0]).days < max_days:
            out[-1] = (out[-1][0], d + timedelta(days=1))
        else:
            out.append((d, d + timedelta(days=1)))
    return out


def pending_days(first: Optional[date], last: date, done: Iterable[date]) -> List[date]:
    if first is None or first > last:
        return []
    have = set(done)
    n = (last - first).days + 1
    return [first + timedelta(days=i) for i in range(n) if first + timedelta(days=i) not in have]


def file_path(root: str, table: str, day: date) -> str:
    return os.path.join(root, table, "%04d" % day.year, day.isoformat() + ".parquet")


def version_path(root: str, table: str, day: date, asof: date) -> str:
    """A later archive of the same day: a name of its own, never one that is taken."""
    base = file_path(root, table, day)[:-len(".parquet")] + ".asof-" + asof.isoformat()
    n, path = 1, base + ".parquet"
    while os.path.exists(path):
        n += 1
        path = "%s-%d.parquet" % (base, n)
    return path


# ── ledger ────────────────────────────────────────────────────────────────────────────────────

def _append(path: str, cols: Sequence[str], row: dict) -> None:
    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        if new:
            f.write("\t".join(cols) + "\n")
        f.write("\t".join(str(row.get(c, "")) for c in cols) + "\n")
        f.flush()
        os.fsync(f.fileno())


def read_tsv(path: str) -> List[dict]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    if not lines:
        return []
    cols = lines[0].split("\t")
    return [dict(zip(cols, ln.split("\t"))) for ln in lines[1:] if ln]


def verified(root: str, table: str) -> Dict[date, dict]:
    """The latest VERIFIED ledger line per day, for one table."""
    out: Dict[date, dict] = {}
    for r in read_tsv(os.path.join(root, "ledger.tsv")):
        if r.get("table") == table and r.get("status") == "VERIFIED":
            out[date.fromisoformat(r["day"])] = r
    return out


def current_days(root: str, table: str) -> Dict[date, dict]:
    """The VERIFIED days whose file left out every column now excluded for the table. A day
    written before the guard (or a ruling) dropped a column still carries it, so it is archived
    again without it, over the same path (2026-12-12: 13 position_sync_audit days)."""
    excl = set(excluded_for(root, table))
    out = {}
    for d, r in verified(root, table).items():
        had = {x for x in (r.get("excluded") or "").split(",") if x and x != "-"}
        if r.get("path") == "-" or excl <= had:
            out[d] = r
    return out


def _write_json(path: str, obj) -> None:
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=2, default=str)
    os.replace(path + ".tmp", path)


def guard_exclusions(root: str) -> Dict[str, Dict[str, str]]:
    p = os.path.join(root, "guard_exclusions.json")
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def add_guard_exclusion(root: str, table: str, column: str) -> None:
    g = guard_exclusions(root)
    g.setdefault(table, {})[column] = "account guard matched a full account number on %s" % _utc()
    _write_json(os.path.join(root, "guard_exclusions.json"), g)


def excluded_for(root: str, table: str) -> Dict[str, str]:
    out = dict(EXCLUDE.get(table, {}))
    out.update(guard_exclusions(root).get(table, {}))
    return out


def left_out(table: str, excluded: Dict[str, str]) -> str:
    """The ledger's `excluded` cell: the columns left out, or the keys whose values were removed."""
    if table in REDACT_KEYS:
        return "keys:" + "+".join(REDACT_KEYS[table] + tuple(
            k + "-with-a-number" for k in REDACT_WHERE_HIT.get(table, ())))
    return ",".join(sorted(excluded)) or "-"


# ── the guard ─────────────────────────────────────────────────────────────────────────────────

def load_guard(guard_dir: str = GUARD_DIR):
    """The account guard's matcher. Raises when it cannot load (the caller refuses)."""
    if guard_dir not in sys.path:
        sys.path.insert(0, guard_dir)
    from acct_guard import Matcher  # noqa: E402
    return Matcher()


def guard_rows(matcher, columns: Sequence[str], rows: Sequence[Sequence[Optional[str]]]) -> None:
    """Raise GuardHit(column) on the first cell holding a full account number. Prints nothing.

    A row is scanned whole first (one pass of the guard's digit-run scan); only a row that hits is
    scanned cell by cell, to name the column. A digit run cannot cross the \\x1f separator."""
    for r in rows:
        text = SEP.join("" if v is None else v for v in r)
        if not matcher.find(text):
            continue
        for c, v in zip(columns, r):
            if v is not None and matcher.find(v):
                raise GuardHit(c)
        raise GuardHit(columns[0])          # unreachable in practice: fail closed on the table


class NotRedacted(Exception):
    """A redacted row that is not JSON any more, or still holds a removed key's value."""


def check_redacted(table: str, columns: Sequence[str], rows: Sequence[Sequence[Optional[str]]], hide=None) -> None:
    """Every state of a redacted archive parses, and its removed keys hold REMOVED and nothing else, the
    keys of `hide` in the cells it names. Raises NotRedacted(column); prints nothing."""
    if table not in REDACT_KEYS:
        return
    ids = {c: {int(i) for i in v} for c, v in (hide or {}).items()}

    def clean(node, keys=()) -> bool:
        if isinstance(node, dict):
            return all((v == REMOVED if k in keys else clean(v, keys)) for k, v in node.items())
        return all(clean(v, keys) for v in node) if isinstance(node, list) else True

    for r in rows:
        for c, v in zip(columns, r):
            if c == "id" or v is None:
                continue
            keys = set(REDACT_KEYS[table])
            if ids.get(c) and int(r[list(columns).index("id")]) in ids[c]:
                keys |= set(REDACT_WHERE_HIT[table])
            try:
                ok = clean(json.loads(v), keys)
            except ValueError:
                ok = False
            if not ok:
                raise NotRedacted(c)


def tripping_keys(matcher, value: Optional[str]) -> set:
    """The names of the keys under which the guard finds a number, never the value. "(outside a key)"
    when the whole text trips it and no single value does."""
    if value is None or not matcher.find(value):
        return set()
    out = set()

    def walk(node, key):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, list):
            for v in node:
                walk(v, key)
        elif node is not None and matcher.find(str(node)):
            out.add(str(key))

    walk(json.loads(value), "(top)")
    return out or {"(outside a key)"}


# ── parquet ───────────────────────────────────────────────────────────────────────────────────

def write_day(path: str, columns: Sequence[str], types: Dict[str, str],
              rows: Sequence[Sequence[Optional[str]]], meta: dict,
              expect: Optional[Tuple[int, Optional[str]]] = None) -> Tuple[str, str, int]:
    """mkstemp -> write -> READ BACK -> day hash from the file -> os.replace.
    Returns (file day hash, sha256, bytes). With `expect` (Postgres's row count and day hash) the
    file takes its name only when both agree; otherwise it is set aside as <name>.mismatch and a
    good file already under that name stays (R-IV.1658(f))."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    os.makedirs(os.path.dirname(path), exist_ok=True)
    cols = {c: [r[i] for r in rows] for i, c in enumerate(columns)}
    schema = pa.schema([pa.field(c, pa.string()) for c in columns],
                       metadata={b"pandora": json.dumps(dict(meta, pg_types=types)).encode()})
    table = pa.table(cols, schema=schema)
    fd, tmp = tempfile.mkstemp(suffix=".parquet.tmp", dir=os.path.dirname(path))
    os.close(fd)
    try:
        pq.write_table(table, tmp, compression="zstd")
        back = pq.read_table(tmp)
        got = list(zip(*[back.column(c).to_pylist() for c in columns])) if columns else []
        fmd5 = day_md5(got)
        sha, size = sha256_file(tmp), os.path.getsize(tmp)
        good = expect is None or (len(rows), fmd5) == tuple(expect)
        os.replace(tmp, path if good else path + ".mismatch")
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return fmd5, sha, size


def read_day(path: str) -> Tuple[List[str], List[tuple]]:
    import pyarrow.parquet as pq
    t = pq.read_table(path)
    cols = list(t.column_names)
    return cols, list(zip(*[t.column(c).to_pylist() for c in cols])) if cols else []


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ── database ──────────────────────────────────────────────────────────────────────────────────

def _pg_dsn(path: str = MCP_JSON) -> str:
    """The URL from the gitignored .mcp.json. NEVER printed."""
    raw = open(path, encoding="utf-8").read()
    for m in re.finditer(r"postgres(?:ql)?://[^\"\s]+", raw):
        if "railway.internal" not in m.group(0):
            return m.group(0)
    raise RuntimeError("no usable postgres URL in the MCP config")


def scrub(exc) -> str:
    """The first line of an error, with anything that could be a URL, a password or a host taken
    out, so a failed night says why without the log ever holding a credential."""
    m = (str(exc).splitlines() or [""])[0]
    m = re.sub(r"postgres(?:ql)?://\S+", "<url>", m)
    m = re.sub(r"(?i)password\S*", "<password>", m)
    m = re.sub(r'"[^"]*"', "<quoted>", m)
    return m[:200]


SESSION_OPTIONS = ("-c default_transaction_read_only=on -c TimeZone=UTC "
                   "-c statement_timeout=900000 -c idle_in_transaction_session_timeout=1200000 "
                   "-c temp_file_limit=" + TEMP_FILE_LIMIT)


def connect(dsn: Optional[str] = None):
    """ONE read-only connection. Every transaction on it is REPEATABLE READ and READ ONLY."""
    import psycopg2
    conn = psycopg2.connect(dsn or _pg_dsn(), options=SESSION_OPTIONS,
                            application_name="db_archive", connect_timeout=30)
    conn.set_session(isolation_level="REPEATABLE READ", readonly=True)
    return conn


CATALOG_COLS_SQL = ("SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
                    "WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped "
                    "ORDER BY a.attnum")
CATALOG_PK_SQL = ("SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid "
                  "AND a.attnum = ANY(i.indkey) WHERE i.indrelid = %s::regclass AND i.indisprimary "
                  "ORDER BY array_position(i.indkey, a.attnum)")


def _batches(cur, table: str, part: str, cols, pk, start: date, end: date, hide=None):
    """The rows of [start, end) in batches, by key, as they would be written."""
    cur.execute(keys_sql(table, part, pk), (start.isoformat(), end.isoformat()))
    keys = [tuple(r) for r in cur.fetchall()]
    for i in range(0, len(keys), BATCH_ROWS):
        batch = keys[i:i + BATCH_ROWS]
        cur.execute(batch_sql(table, cols, pk, len(batch), hide), [v for key in batch for v in key])
        yield [tuple(r[len(pk):]) for r in cur.fetchall()]


def cells_to_hide(cur, table: str, part: str, cols, pk, start: date, end: date, matcher,
                  now=None) -> Dict[str, List[int]]:
    """{column: ids} of the cells in which the guard finds a number under one of REDACT_WHERE_HIT's keys.
    A number under any other key is not looked for here: the guard on the finished rows stops the run."""
    out: Dict[str, List[int]] = {}
    keys = set(REDACT_WHERE_HIT.get(table, ()))
    if not keys:
        return out
    at = cols.index("id")
    d = start
    while d < end:
        if in_market_window(now() if now else None):
            raise WindowOpen()
        for rows in _batches(cur, table, part, cols, pk, d, d + timedelta(days=1)):
            for r in rows:
                for c, v in zip(cols, r):
                    if c != "id" and tripping_keys(matcher, v) & keys:
                        out.setdefault(c, []).append(int(r[at]))
        d += timedelta(days=1)
    return out


def hidden_cells(table: str, cols: Sequence[str], rows: Sequence[Sequence[Optional[str]]]) -> Dict[str, List[int]]:
    """The same, read back from a written file: it says itself where a value was replaced."""
    out: Dict[str, List[int]] = {}
    keys = REDACT_WHERE_HIT.get(table, ())

    def has(node) -> bool:
        if isinstance(node, dict):
            return any((k in keys and v == REMOVED) or has(v) for k, v in node.items())
        return any(has(v) for v in node) if isinstance(node, list) else False

    if keys:
        at = list(cols).index("id")
        for r in rows:
            for c, v in zip(cols, r):
                if c != "id" and v is not None and REMOVED in v and has(json.loads(v)):
                    out.setdefault(c, []).append(int(r[at]))
    return out


def table_shape(cur, table: str, excluded: Dict[str, str]):
    cur.execute(CATALOG_COLS_SQL, ("public." + _src(table),))
    all_cols = [(r[0], r[1]) for r in cur.fetchall()]
    if table in VIEWS:
        all_cols = [ct for ct in all_cols if ct[0] in VIEWS[table][1]]
    cur.execute(CATALOG_PK_SQL, ("public." + _src(table),))
    pk = [r[0] for r in cur.fetchall()]
    cols = [c for c, _t in all_cols if c not in excluded]
    types = {c: t for c, t in all_cols if c not in excluded}
    if not pk:
        pk = cols                       # no primary key: order by every archived column
    return cols, types, pk


def archive_chunk(conn, root: str, table: str, part: str, start: date, end: date,
                  matcher, run: str, say=print, now=None, at_least: Optional[int] = None) -> Dict[str, int]:
    """One snapshot: Postgres's day hashes, then the rows, day by day, each file verified.
    `at_least` is --rearchive's: the files get dated names of their own, and with fewer rows than
    that in Postgres nothing is written (FEWER_ROWS)."""
    if in_market_window(now() if now else None):
        raise WindowOpen()
    excluded = excluded_for(root, table)
    tally = {"VERIFIED": 0, "MISMATCH": 0, "EMPTY": 0}
    with conn:                                    # one transaction, one snapshot
        cur = conn.cursor()
        cols, types, pk = table_shape(cur, table, excluded)
        hide = cells_to_hide(cur, table, part, cols, pk, start, end, matcher, now)
        cur.execute(day_hash_sql(table, part, cols, pk, hide), (start.isoformat(), end.isoformat()))
        want = {r[0]: (int(r[1]), r[2]) for r in cur.fetchall()}
        if at_least is not None and sum(n for n, _h in want.values()) < max(at_least, 1):
            return dict(tally, FEWER_ROWS=1)

        def flush(d, rows):
            if in_market_window(now() if now else None):
                raise WindowOpen()          # the days already written stay VERIFIED
            n_pg, h_pg = want.get(d, (0, None))
            guard_rows(matcher, cols, rows)
            check_redacted(table, cols, rows, hide)
            path = (file_path(root, table, d) if at_least is None else
                    version_path(root, table, d, (now() if now else datetime.now(UTC)).date()))
            meta = {"table": table, "day": d.isoformat(), "partition": part, "pk": pk,
                    "excluded": excluded, "run": run}
            fmd5, sha, size = write_day(path, cols, types, rows, meta, expect=(n_pg, h_pg))
            ok = (fmd5 == h_pg and len(rows) == n_pg)
            status = "VERIFIED" if ok else "MISMATCH"
            _append(os.path.join(root, "ledger.tsv"), LEDGER_COLS, {
                "archived_utc": _utc(), "run": run, "table": table, "day": d.isoformat(),
                "rows": len(rows), "pg_md5": h_pg, "file_md5": fmd5, "sha256": sha, "bytes": size,
                "columns": len(cols), "excluded": left_out(table, excluded),
                "status": status, "path": os.path.relpath(path, root)})
            tally[status] += 1
            if not ok:
                say("  MISMATCH %s %s: pg %d rows %s, file %d rows %s"
                    % (table, d, n_pg, h_pg, len(rows), fmd5))

        k = len(pk)
        for d in sorted(want):              # one day at a time, rows asked for by key
            cur.execute(keys_sql(table, part, pk),
                        (d.isoformat(), (d + timedelta(days=1)).isoformat()))
            keys = [tuple(r) for r in cur.fetchall()]
            rows = []
            for i in range(0, len(keys), BATCH_ROWS):
                batch = keys[i:i + BATCH_ROWS]
                cur.execute(batch_sql(table, cols, pk, len(batch), hide), [v for key in batch for v in key])
                got = {tuple(r[:k]): tuple(r[k:]) for r in cur.fetchall()}
                rows.extend(got[key] for key in batch if key in got)   # a gap is a MISMATCH
            flush(d, rows)
        # Days with no rows at all: recorded once, so they are not asked for again.
        d = start
        while d < end:
            if d not in want:
                _append(os.path.join(root, "ledger.tsv"), LEDGER_COLS, {
                    "archived_utc": _utc(), "run": run, "table": table, "day": d.isoformat(),
                    "rows": 0, "pg_md5": "-", "file_md5": "-", "sha256": "-", "bytes": 0,
                    "columns": len(cols), "excluded": left_out(table, excluded),
                    "status": "VERIFIED", "path": "-"})
                tally["EMPTY"] += 1
            d += timedelta(days=1)
    return tally


def first_day(cur, table: str, part: str) -> Optional[date]:
    cur.execute("SELECT min(%s)::date FROM %s" % (_q(part), _q(_src(table))))
    r = cur.fetchone()
    return r[0] if r else None


def measure(conn, now=None) -> List[dict]:
    """Rows and bytes per day over the last 7 settled days, per table; fastest-growing first."""
    last = last_archivable_day(now)
    lo = last - timedelta(days=6)
    out = []
    with conn:
        cur = conn.cursor()
        for table, part in TABLES.items():
            cur.execute("SELECT pg_total_relation_size(%s::regclass), "
                        "greatest(c.reltuples, 1)::bigint FROM pg_class c "
                        "WHERE c.oid = %s::regclass", ("public." + _src(table), "public." + _src(table)))
            size, tuples = cur.fetchone()
            cur.execute("SELECT count(*) FROM %s WHERE %s >= %%s AND %s < %%s"
                        % (_q(_src(table)), _q(part), _q(part)),
                        (lo.isoformat(), (last + timedelta(days=1)).isoformat()))
            n7 = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM %s WHERE %s IS NULL" % (_q(_src(table)), _q(part)))
            nulls = int(cur.fetchone()[0])
            per_day = n7 / 7.0
            out.append({"table": table, "partition": part, "rows_per_day": round(per_day, 1),
                        "bytes_per_day": int(per_day * size / max(tuples, 1)),
                        "total_bytes": int(size), "rows_without_a_day": nulls,
                        "first_day": first_day(cur, table, part),
                        "held": HELD.get(table)})
    return order_plan(out)


# ── runs ──────────────────────────────────────────────────────────────────────────────────────

def run_archive(conn, root: str, plan: List[dict], matcher, minutes: float, run: str,
                say=print, now=None, clock=_time.monotonic) -> Tuple[int, dict]:
    t0 = clock()
    totals = {"VERIFIED": 0, "MISMATCH": 0, "EMPTY": 0, "guard_columns": [], "held": [],
              "stopped": None}
    last = last_archivable_day(now() if now else None)
    for p in plan:
        table, part = p["table"], p["partition"]
        if table in HELD:
            totals["held"].append(table)
            continue
        first = p.get("first_day")
        first = date.fromisoformat(first) if isinstance(first, str) else first
        stop = min(last, date.fromisoformat(p["_last"])) if p.get("_last") else last
        todo = pending_days(first, stop, current_days(root, table))
        for start, end in chunks(todo):
            if clock() - t0 > minutes * 60:
                totals["stopped"] = "time budget"
                return _verdict(totals), totals
            t = _guarded_chunk(conn, root, table, part, start, end, matcher, run, totals, say, now)
            for k in ("VERIFIED", "MISMATCH", "EMPTY"):
                totals[k] += t[k]
            say("  %s %s..%s done" % (table, start, end - timedelta(days=1)))
    return _verdict(totals), totals


def _guarded_chunk(conn, root, table, part, start, end, matcher, run, totals, say, now,
                   at_least: Optional[int] = None) -> Dict[str, int]:
    """archive_chunk, read again without a column each time the account guard names one."""
    for attempt in range(1, MAX_GUARD_RETRIES + 1):
        try:
            return archive_chunk(conn, root, table, part, start, end, matcher, run,
                                 say=say, now=now, at_least=at_least)
        except GuardHit as hit:
            if table in VIEWS:
                # Leaving the column out would leave the archive empty: a key is missing
                # from REDACT_KEYS. Nothing of this chunk's day was written.
                say("  GUARD: %s.%s still trips it; name its keys with --discover %s"
                    % (table, hit.column, table))
                raise
            # The column is left out from now on; the chunk is read again without it.
            add_guard_exclusion(root, table, hit.column)
            totals["guard_columns"].append("%s.%s" % (table, hit.column))
            say("  GUARD: %s.%s holds a full account number; the column is left out"
                % (table, hit.column))
            if attempt == MAX_GUARD_RETRIES:
                raise


def changed_days(root: str) -> List[Tuple[str, date, dict]]:
    """(table, day, its latest VERIFIED line) for every day whose LATEST archive was re-checked
    DB_CHANGED. A day archived again since is not one until its own re-check says so."""
    said = {(c["table"], c["day"], c["archived_utc"]): c.get("status")
            for c in read_tsv(os.path.join(root, "rechecks.tsv"))}
    return [(t, date.fromisoformat(d), r) for (t, d), r in sorted(_latest_verified(root).items())
            if said.get((t, d, r["archived_utc"])) == "DB_CHANGED" and t in TABLES and t not in HELD]


def rearchive(conn, root: str, matcher, minutes: float, run: str,
              say=print, now=None, clock=_time.monotonic) -> Tuple[int, dict]:
    """Every changed day once more, each in its own snapshot, beside the copy that is there."""
    t0 = clock()
    totals = {"VERIFIED": 0, "MISMATCH": 0, "EMPTY": 0, "guard_columns": [], "fewer_rows": [],
              "left": 0, "stopped": None}
    todo = changed_days(root)
    for i, (table, day, last) in enumerate(todo):
        if clock() - t0 > minutes * 60:
            totals.update(stopped="time budget", left=len(todo) - i)
            break
        t = _guarded_chunk(conn, root, table, TABLES[table], day, day + timedelta(days=1), matcher,
                           run, totals, say, now, at_least=int(last["rows"]))
        for k in ("VERIFIED", "MISMATCH"):
            totals[k] += t[k]
        if t.get("FEWER_ROWS"):
            totals["fewer_rows"].append("%s %s" % (table, day))
            say("  FEWER ROWS %s %s: Postgres holds fewer than the last file; nothing written" % (table, day))
        else:
            say("  %s %s again" % (table, day))
    return _verdict(totals), totals


def discover(conn, table: str, matcher, minutes: float, say=print, now=None,
             clock=_time.monotonic) -> Dict[str, int]:
    """Read a VIEWS archive's rows with REDACT_KEYS replaced, and count the KEYS under which the guard
    still finds an account number: those of REDACT_WHERE_HIT apart, which a run replaces in those very
    cells. Returns the others, which would stop it. Writes nothing anywhere; prints key names and
    counts only."""
    t0, found, replaced = clock(), {}, {}
    part = TABLES[table]
    with conn:
        cur = conn.cursor()
        cols, _types, pk = table_shape(cur, table, {})
        first, last = first_day(cur, table, part), last_archivable_day(now() if now else None)
        rows_read = 0
        d = first
        while d is not None and d <= last:
            if in_market_window(now() if now else None):
                raise WindowOpen()
            if clock() - t0 > minutes * 60:
                say("  time budget spent at %s: run it again with more --minutes" % d)
                break
            for rows in _batches(cur, table, part, cols, pk, d, d + timedelta(days=1)):
                for r in rows:
                    rows_read += 1
                    for c, v in zip(cols, r):
                        for k in (tripping_keys(matcher, v) if c != "id" else ()):
                            into = replaced if k in REDACT_WHERE_HIT.get(table, ()) else found
                            into["%s.%s" % (c, k)] = into.get("%s.%s" % (c, k), 0) + 1
            d += timedelta(days=1)

    def named(d) -> str:
        return ", ".join("%s x%d" % kv for kv in sorted(d.items())) or "none"

    say("  %d rows read from %s; keys still tripping the guard: %s; replaced where it finds a number: %s"
        % (rows_read, first, named(found), named(replaced)))
    return found


def _verdict(totals: dict) -> int:
    return EXIT_MISMATCH if totals["MISMATCH"] else EXIT_OK


RECHECK_STATUSES = ("MATCH", "FILE_CHANGED", "DB_CHANGED", "DB_GONE", "DRIVE_MISSING",
                    "DRIVE_DIFFERS")


def _latest_verified(root: str) -> Dict[Tuple[str, str], dict]:
    """The latest VERIFIED ledger line with a file, per (table, day)."""
    latest: Dict[Tuple[str, str], dict] = {}
    for r in read_tsv(os.path.join(root, "ledger.tsv")):
        if r.get("status") == "VERIFIED" and r.get("path") not in ("-", None):
            latest[(r["table"], r["day"])] = r
    return latest


def _stamp(r: dict) -> datetime:
    return datetime.strptime(r["archived_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def recheck(conn, root: str, run: str, drive_root: Optional[str], now=None,
            say=print, minutes: Optional[float] = None,
            clock=_time.monotonic) -> Tuple[int, dict]:
    """Re-check every VERIFIED day written at least RECHECK_AFTER_DAYS ago and not yet re-checked
    since it was written. With `minutes`, stops before the next day once the budget is spent;
    `due_left` counts the due days not reached (the next night starts with them).

    A day re-checked while D: was away is due again once D: is back: its second copy has not been
    looked at. On 2026-12-24 the drive was unplugged and 979 days were checked without it; counted
    as done, none of them could ever have become purge-ready.

    So is a day whose copy is not on D: although the drive is there (R-IV.1683(b)2): the mirror has not
    run since, or not to its end. `not_on_drive` names those days, and the run does not end with exit 0."""
    t0 = clock()
    cutoff = (now() if now else datetime.now(UTC)) - timedelta(days=RECHECK_AFTER_DAYS)
    done = {(r["table"], r["day"], r["archived_utc"])
            for r in read_tsv(os.path.join(root, "rechecks.tsv"))
            if r.get("drive") not in ("-", "missing") or not drive_root}
    tally = dict.fromkeys(RECHECK_STATUSES, 0)
    tally["due_left"] = 0
    absent: List[Tuple[str, str]] = []
    due = [(k, r) for k, r in sorted(_latest_verified(root).items())
           if _stamp(r) <= cutoff and (k[0], k[1], r["archived_utc"]) not in done]
    with conn:
        cur = conn.cursor()
        for i, ((table, day), r) in enumerate(due):
            if minutes is not None and clock() - t0 > minutes * 60:
                tally["due_left"] = len(due) - i
                say("  re-check: time budget spent, %d due days left" % tally["due_left"])
                break
            if in_market_window(now() if now else None):
                raise WindowOpen()
            path = os.path.join(root, r["path"])
            res = {"file": "ok", "db": "ok", "drive": "-"}
            if not os.path.exists(path) or sha256_file(path) != r["sha256"]:
                res["file"] = "changed"
            else:
                cols, rows = read_day(path)
                if day_md5(rows) != r["file_md5"]:
                    res["file"] = "changed"
                excl = excluded_for(root, table)
                _c, _t, pk = table_shape(cur, table, excl)
                d = date.fromisoformat(day)
                cur.execute(day_hash_sql(table, TABLES[table], cols, pk, hidden_cells(table, cols, rows)),
                            (d.isoformat(), (d + timedelta(days=1)).isoformat()))
                got = {x[0]: (int(x[1]), x[2]) for x in cur.fetchall()}.get(d, (0, None))
                if got[0] == 0 and int(r["rows"]) > 0:
                    res["db"] = "gone"
                elif got != (int(r["rows"]), r["pg_md5"]):
                    res["db"] = "changed"
            if drive_root:
                dp = os.path.join(drive_root, "db-archive", r["path"])
                res["drive"] = ("missing" if not os.path.exists(dp) else
                                "ok" if sha256_file(dp) == r["sha256"] else "differs")
            status = ("FILE_CHANGED" if res["file"] != "ok" else
                      "DB_GONE" if res["db"] == "gone" else
                      "DB_CHANGED" if res["db"] != "ok" else
                      "DRIVE_MISSING" if res["drive"] == "missing" else
                      "DRIVE_DIFFERS" if res["drive"] == "differs" else "MATCH")
            tally[status] += 1
            if res["drive"] == "missing":
                absent.append((table, day))
            _append(os.path.join(root, "rechecks.tsv"), RECHECK_COLS, {
                "checked_utc": _utc(), "run": run, "table": table, "day": day,
                "archived_utc": r["archived_utc"], "file": res["file"], "db": res["db"],
                "drive": res["drive"], "status": status, "path": r["path"]})
    if absent:
        tally["not_on_drive"] = day_ranges(absent)
    bad = tally["FILE_CHANGED"] + tally["DRIVE_DIFFERS"]
    return (EXIT_MISMATCH if bad else EXIT_NOT_ON_DRIVE if absent else EXIT_OK), tally


def day_ranges(days: Sequence[Tuple[str, str]]) -> str:
    """"flow_events 2026-12-20, 2026-12-22..2026-12-24; signals 2026-12-21": every (table, day), neighbours joined."""
    out: Dict[str, List[List[date]]] = {}
    for table, day in sorted(set(days)):
        d, runs = date.fromisoformat(day), out.setdefault(table, [])
        if runs and d - runs[-1][-1] == timedelta(days=1):
            runs[-1].append(d)
        else:
            runs.append([d])
    return "; ".join("%s %s" % (t, ", ".join(r[0].isoformat() + ("..%s" % r[-1].isoformat() if len(r) > 1 else "") for r in runs))
                     for t, runs in out.items())


def purge_status(root: str, now=None) -> Dict[str, dict]:
    """Per table, from the ledger and rechecks.tsv only: how many days are VERIFIED, waiting for
    their 7 days, due, and what their re-check of the LATEST archive said. `ready` lists the days
    a ruled purge could start from (MATCH and D: ok). Reads F: only."""
    cutoff = (now() if now else datetime.now(UTC)) - timedelta(days=RECHECK_AFTER_DAYS)
    checks: Dict[Tuple[str, str, str], dict] = {}
    for c in read_tsv(os.path.join(root, "rechecks.tsv")):
        checks[(c["table"], c["day"], c["archived_utc"])] = c
    out: Dict[str, dict] = {}
    for (table, day), r in sorted(_latest_verified(root).items()):
        t = out.setdefault(table, dict({"verified": 0, "waiting": 0, "due": 0,
                                        "MATCH_NO_DRIVE": 0, "ready": []},
                                       **dict.fromkeys(RECHECK_STATUSES, 0)))
        t["verified"] += 1
        # R-IV.1632(b): a day archived WITHOUT some of its columns (by rule or by the account
        # guard) is ready for a purge of its rows, not of those columns' values -- they are on
        # no drive. Every distinct excluded set is listed, so "ready" is never read as "whole".
        ex = (r.get("excluded") or "-").strip()
        if ex and ex != "-":
            t.setdefault("partial", set()).add(ex)
        c = checks.get((table, day, r["archived_utc"]))
        if c is None:
            t["waiting" if _stamp(r) > cutoff else "due"] += 1
            continue
        st = c.get("status")
        if st == "MATCH" and c.get("drive") != "ok":
            t["MATCH_NO_DRIVE"] += 1
            continue
        if st in t:
            t[st] += 1
        if st == "MATCH":
            t["ready"].append(day)
    return out


def print_status(root: str, say=print, now=None) -> Dict[str, dict]:
    st = purge_status(root, now=now)
    say("  %-26s %8s %7s %5s %6s %6s %7s %7s %6s %6s" % (
        "table", "verified", "waiting", "due", "ready", "nodrv", "changed", "gone", "file", "drive"))
    for table, t in st.items():
        r = t["ready"]
        say("  %-26s %8d %7d %5d %6d %6d %7d %7d %6d %6d%s" % (
            table, t["verified"], t["waiting"], t["due"], len(r), t["MATCH_NO_DRIVE"],
            t["DB_CHANGED"], t["DB_GONE"], t["FILE_CHANGED"],
            t["DRIVE_MISSING"] + t["DRIVE_DIFFERS"],
            "   ready %s..%s" % (r[0], r[-1]) if r else ""))
    for table, t in st.items():
        for ex in sorted(t.get("partial") or ()):
            say("  %-26s PARTIAL: archived without %s -- those values are on no drive"
                % (table, ex.replace(",", ", ")))
    return st


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--plan", action="store_true")
    g.add_argument("--run", action="store_true")
    g.add_argument("--recheck", action="store_true")
    g.add_argument("--rearchive", action="store_true", help="the changed days again, beside the first file")
    g.add_argument("--status", action="store_true")
    g.add_argument("--discover", choices=sorted(VIEWS), help="a VIEWS archive: name the keys still tripping the guard")
    ap.add_argument("--minutes", type=float, default=60.0)
    ap.add_argument("--only", help="one table (a proof run)")
    ap.add_argument("--max-days", type=int, default=0, help="at most this many days per table")
    a = ap.parse_args(argv)

    run = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if a.status:
        # F: only: no database, no lock, no window (it reads two TSVs).
        if not os.path.isdir(ROOT):
            print("F_NOT_FOUND: %s is not there" % ROOT)
            return EXIT_NO_F
        print_status(ROOT)
        return EXIT_OK
    if in_market_window():
        print("REFUSED: 09:30-16:00 ET -- no read of production now")
        return EXIT_WINDOW
    if not os.path.isdir(os.path.dirname(ROOT.rstrip("\\")) + os.sep):
        print("F_NOT_FOUND: F: is not mounted")
        return EXIT_NO_F
    os.makedirs(ROOT, exist_ok=True)
    try:
        matcher = load_guard()
    except Exception as exc:                                        # noqa: BLE001
        print("GUARD_UNAVAILABLE: %s -- nothing archived (fail closed)" % type(exc).__name__)
        return EXIT_GUARD
    import f_lock
    try:
        token = f_lock.acquire("db_archive", wait_s=60, say=print)
    except f_lock.LockBusy:
        print("F_LOCKED: another F: writer holds the lock")
        return EXIT_LOCKED
    code, info = EXIT_ERROR, {}
    try:
        conn = connect()
        try:
            plan_path = os.path.join(ROOT, "plan.json")
            if a.discover:
                found = discover(conn, a.discover, matcher, a.minutes)
                code, info = EXIT_OK, {"discover": a.discover, "keys": found}
            elif a.plan or not os.path.exists(plan_path):
                plan = measure(conn)
                _write_json(plan_path, {"measured_utc": _utc(), "tables": plan})
                for p in plan:
                    print("  %-26s %10.1f rows/day %12d B/day  first %s%s"
                          % (p["table"], p["rows_per_day"], p["bytes_per_day"], p["first_day"],
                             "  HELD" if p["held"] else ""))
                if a.plan:
                    code, info = EXIT_OK, {"plan": plan}
            if a.run:
                with open(plan_path, encoding="utf-8") as f:
                    plan = order_plan(json.load(f)["tables"])
                if a.only:
                    plan = [p for p in plan if p["table"] == a.only]
                if a.max_days:
                    for p in plan:
                        fd = p.get("first_day")
                        if fd:
                            lim = date.fromisoformat(str(fd)) + timedelta(days=a.max_days - 1)
                            p["_last"] = lim.isoformat()
                code, info = run_archive(conn, ROOT, plan, matcher, a.minutes, run)
            if a.rearchive:
                code, info = rearchive(conn, ROOT, matcher, a.minutes, run)
            if a.recheck:
                drive = None
                try:
                    import pandora_drive
                    drive = pandora_drive.find_root()
                except Exception:                                   # noqa: BLE001
                    drive = None
                if drive is None:
                    print("  D: not found: re-checked days stay MATCH_NO_DRIVE, never purge-ready")
                code, info = recheck(conn, ROOT, run, drive, minutes=a.minutes)
        finally:
            conn.close()
    except WindowOpen:
        code, info = EXIT_WINDOW, {"stopped": "09:30 ET reached"}
        print("STOPPED: 09:30 ET reached")
    except Exception as exc:                                        # noqa: BLE001
        code, info = EXIT_ERROR, {"error": type(exc).__name__, "why": scrub(exc)}
        print("ERROR: %s: %s" % (type(exc).__name__, scrub(exc)))
    finally:
        f_lock.release(token, say=print)
    try:
        _write_json(LAST_RUN, {"run": run, "exit": code, "info": info, "ended_utc": _utc()})
    except OSError:
        pass
    absent = info.pop("not_on_drive", None) if isinstance(info, dict) else None
    print("exit %d %s" % (code, json.dumps(info, default=str)[:400]))
    if absent:
        print("NOT ON D: (run pandora_mirror.py, then --recheck again): %s" % absent)
    return code


if __name__ == "__main__":
    sys.exit(main())
