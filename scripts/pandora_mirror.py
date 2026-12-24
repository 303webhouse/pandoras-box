"""The one-way mirror to the Pandora drive -- R-IV.1614(d)3.

WHAT IT COPIES (the ruling's three destinations):

    F:\\pandora-data                    -> <drive>\\exports      (minus the finished one-off sets)
    F:\\pandora-data\\<one-off set>      -> <drive>\\reserves\\<set>
    C:\\pandora-archive                 -> <drive>\\frozen\\pandora-archive
    C:\\temp\\cc-query-handoff           -> <drive>\\frozen\\cc-query-handoff
    C:\\lane-state\\query-instruments    -> <drive>\\frozen\\query-instruments

`<drive>` is whatever scripts/pandora_drive.py finds by the identity file, never a letter typed here.

F:\\pandora-data STAYS THE WORKING COPY (R-IV.1614(d)1): the nightly export writes it and the tests
read it. This script never writes a source. Every source file is opened "rb" and nothing else.

HOW A FILE IS PROVEN COPIED. SHA-256 of every file on BOTH sides, every run:
  * the drive has no file, or one of another size -> copy it;
  * same size -> hash both; equal is SAME, different means the source changed -> copy it again;
  * a copy is written to a temp name, hashed as its bytes go by, then renamed into place; the
    file on the drive is then read back and hashed again, and the source is hashed again.
    All three equal is COPIED. The drive's read-back differing is MISMATCH (exit 1). The source
    differing from what was copied is SOURCE_CHANGED: not verified, copied again next run.

A FILE MISSING FROM THE SOURCE IS LISTED, NEVER DELETED FROM THE DRIVE (ONLY_ON_DRIVE). The drive
is the second copy; a file vanishing from F: is exactly the case a second copy exists for.

A FILE THAT CHANGED KEEPS ITS OLD COPY (R-IV.1658(f)): before the new one takes its place, the copy on
the drive is moved to mirror\\replaced\\<run>\\<route>\\<path>, a rename on the same drive. Nothing under
replaced\\ is ever deleted, and it lies outside every mirrored tree. `kept_at` in the run's file says
where each one went. The one exception is the database archive's day files (db-archive\\...parquet):
one is written over only when the account guard has just taken a column out of it, and keeping the
old copy would keep what was taken out. A day Postgres changed is kept by the archive itself, as a
new dated file beside the first (db_archive.py --rearchive).

THE F: WRITE LOCK (scripts/f_lock.py) is held for the whole run, so the export and the bars task
cannot replace a file while it is being read. A run that cannot get the lock exits 6, as the gate does.

THE RECORD, all on the drive under mirror\\ (none inside the mirrored trees, so the copies stay exact):
  ledger.tsv           one line per run, appended
  runs\\<run>.tsv       every file: route, path, bytes, both hashes, action, status
  runs\\<run>.json      the totals by route and by top folder
and the same totals in C:\\lane-state\\pandora_mirror_last.json for the PC's own readers.

EXITS, each distinguishable:
    0  VERIFIED          every file on the drive matches its source
    1  MISMATCH          a file read back from the drive did not match what was written
    2  INCOMPLETE        a source root was missing, a file could not be read or written, or a
                         source changed while it was copied; everything else was still mirrored
    3  DRIVE_NOT_FOUND   no drive carries the Pandora identity file; NOTHING is written anywhere
    6  F_LOCKED          the F: write lock was still held after the wait

Run:  python -B scripts/pandora_mirror.py
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from typing import Callable, Dict, Iterable, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import pandora_drive  # noqa: E402

EXIT_VERIFIED, EXIT_MISMATCH, EXIT_INCOMPLETE = 0, 1, 2
EXIT_DRIVE_NOT_FOUND, EXIT_F_LOCKED = 3, 6

F_DATA = r"F:\pandora-data"
#: The finished one-off sets inside F:\pandora-data (the 2134Z map: bars1m_polygon_reserve*,
#: iv_snapshots_reserve*, stable_metrics_archive). They go to reserves\, not exports\.
RESERVE_RE = re.compile(r"^(bars1m_polygon_reserve.*|iv_snapshots_reserve.*|stable_metrics_archive)$")
#: (source root, destination under the drive root, top-level names to leave out)
FROZEN = (
    (r"C:\pandora-archive", r"frozen\pandora-archive"),
    (r"C:\temp\cc-query-handoff", r"frozen\cc-query-handoff"),
    (r"C:\lane-state\query-instruments", r"frozen\query-instruments"),
    # R-IV.1620(b)4 (R-IV.1618(e)): three lane-state roots, copy-and-verify only. First copied by
    # hand on 12-14 (run 20261214T222945Z); QUERY verified 2,424 of 2,424 identical.
    (r"C:\lane-state\triton-r-durable", r"frozen\lane-state\triton-r-durable"),
    (r"C:\lane-state\query-grades", r"frozen\lane-state\query-grades"),
    (r"C:\lane-state\lab-durable", r"frozen\lane-state\lab-durable"),
)
#: Build 29's database archive (R-IV.1614(d)7), carried to db-archive\ once it exists.
DB_ARCHIVE = r"F:\pandora-db-archive"
LAST_RUN = r"C:\lane-state\pandora_mirror_last.json"
TMP_SUFFIX = ".mirror-tmp"
CHUNK = 1 << 20

LEDGER_COLS = ("run", "started_utc", "ended_utc", "exit", "verdict", "files", "bytes", "same",
               "copied", "mismatch", "source_changed", "errors", "only_on_drive", "links_skipped",
               "routes_missing", "kept_files", "kept_bytes")
RUN_COLS = ("route", "path", "bytes", "sha_src", "sha_dst", "action", "status", "kept_at")
#: Where replaced copies go, under the drive root (R-IV.1658(f)).
REPLACED = r"mirror\replaced"


class Route:
    def __init__(self, src: str, dest: str, exclude_top: Optional[re.Pattern] = None):
        self.src, self.dest, self.exclude_top = src, dest, exclude_top

    def __repr__(self):
        return "Route(%r -> %r)" % (self.src, self.dest)


def routes(f_data: str = F_DATA, frozen: Iterable[Tuple[str, str]] = FROZEN,
           db_archive: Optional[str] = DB_ARCHIVE) -> List[Route]:
    """The routes for this run. Reserve sets are discovered by name, so a new one routes itself.
    The database archive is routed once its folder exists (before its first night there is
    nothing to carry, and a missing route would make every run INCOMPLETE)."""
    out = [Route(f_data, "exports", RESERVE_RE)]
    try:
        tops = sorted(os.listdir(f_data))
    except OSError:
        tops = []
    for name in tops:
        if RESERVE_RE.match(name) and os.path.isdir(os.path.join(f_data, name)):
            out.append(Route(os.path.join(f_data, name), "reserves\\" + name))
    out += [Route(s, d) for s, d in frozen]
    if db_archive and os.path.isdir(db_archive):
        out.append(Route(db_archive, "db-archive"))
    return out


def _long(p: str) -> str:
    """Windows' extended-length form, so a deep path never trips the 260-character limit."""
    if os.name == "nt" and not p.startswith("\\\\?\\") and len(p) > 240:
        return "\\\\?\\" + os.path.abspath(p)
    return p


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(_long(path), "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def keeps_old(route: "Route", rel: str) -> bool:
    """False only for the database archive's day files; see the docstring."""
    return not (route.dest == "db-archive" and rel.lower().endswith(".parquet"))


def _free_name(path: str) -> str:
    n, out = 1, path
    while os.path.exists(_long(out)):
        n += 1
        out = "%s.%d" % (path, n)
    return out


def copy_hashed(src: str, dst: str, keep: Optional[str] = None) -> str:
    """Copy src to dst through a temp name; return the SHA-256 of the bytes that were copied. With
    `keep`, the file dst holds now is moved there first, once the new copy is written in full: cut
    off between the two renames, the old copy is safe and the next run copies the new one."""
    os.makedirs(_long(os.path.dirname(dst)), exist_ok=True)
    tmp = dst + TMP_SUFFIX
    h = hashlib.sha256()
    with open(_long(src), "rb") as fi, open(_long(tmp), "wb") as fo:
        for b in iter(lambda: fi.read(CHUNK), b""):
            h.update(b)
            fo.write(b)
        fo.flush()
        os.fsync(fo.fileno())
    if keep:
        os.makedirs(_long(os.path.dirname(keep)), exist_ok=True)
        os.rename(_long(dst), _long(keep))            # refuses to write over anything
    os.replace(_long(tmp), _long(dst))
    try:
        shutil.copystat(_long(src), _long(dst))
    except OSError:
        pass
    return h.hexdigest()


def _is_link(path: str) -> bool:
    if os.path.islink(path):
        return True
    is_junction = getattr(os.path, "isjunction", None)
    return bool(is_junction and is_junction(path))


def walk_files(root: str, exclude_top: Optional[re.Pattern] = None):
    """Yield ('file'|'dir'|'link', relative path) under root; never follows a link or junction."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(dirpath, root)
        rel_dir = "" if rel_dir == "." else rel_dir
        keep = []
        for d in sorted(dirnames):
            rel = os.path.join(rel_dir, d)
            if not rel_dir and exclude_top is not None and exclude_top.match(d):
                continue
            if _is_link(os.path.join(dirpath, d)):
                yield "link", rel
                continue
            keep.append(d)
            yield "dir", rel
        dirnames[:] = keep
        for fn in sorted(filenames):
            if not rel_dir and exclude_top is not None and exclude_top.match(fn):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.join(rel_dir, fn)
            if _is_link(full):
                yield "link", rel
            else:
                yield "file", rel


def mirror_route(route: Route, drive_root: str, rows: List[dict], run: str = "manual") -> dict:
    """Mirror one route; append one row per file to `rows`; return the route's totals. A replaced
    copy goes under mirror\\replaced\\<run>."""
    tot = {"route": route.dest, "source": route.src, "files": 0, "bytes": 0, "same": 0, "copied": 0,
           "mismatch": 0, "source_changed": 0, "errors": 0, "only_on_drive": 0, "links_skipped": 0,
           "kept_files": 0, "kept_bytes": 0, "missing": False, "by_top": {}}
    if not os.path.isdir(route.src):
        tot["missing"] = True
        rows.append({"route": route.dest, "path": "", "bytes": "", "sha_src": "", "sha_dst": "",
                     "action": "none", "status": "SOURCE_MISSING"})
        return tot
    dest_root = os.path.join(drive_root, route.dest)
    seen = set()
    try:
        os.makedirs(_long(dest_root), exist_ok=True)
    except OSError as e:
        tot["errors"] += 1
        rows.append({"route": route.dest, "path": "", "bytes": "", "sha_src": "", "sha_dst": "",
                     "action": "none", "status": "ERROR %s" % type(e).__name__})
        return tot
    for kind, rel in walk_files(route.src, route.exclude_top):
        if kind == "dir":
            try:
                os.makedirs(_long(os.path.join(dest_root, rel)), exist_ok=True)
            except OSError as e:
                tot["errors"] += 1
                rows.append({"route": route.dest, "path": rel, "bytes": "", "sha_src": "",
                             "sha_dst": "", "action": "none", "status": "ERROR %s" % type(e).__name__})
            continue
        if kind == "link":
            tot["links_skipped"] += 1
            rows.append({"route": route.dest, "path": rel, "bytes": "", "sha_src": "", "sha_dst": "",
                         "action": "none", "status": "LINK_SKIPPED"})
            continue
        seen.add(os.path.normcase(rel))
        src = os.path.join(route.src, rel)
        dst = os.path.join(dest_root, rel)
        top = rel.split(os.sep, 1)[0] if os.sep in rel else "(top files)"
        bt = tot["by_top"].setdefault(top, {"files": 0, "bytes": 0, "copied": 0, "mismatch": 0,
                                            "problems": 0})
        row = {"route": route.dest, "path": rel, "bytes": "", "sha_src": "", "sha_dst": "",
               "action": "", "status": ""}
        try:
            size = os.path.getsize(_long(src))
            row["bytes"] = size
            dst_size = os.path.getsize(_long(dst)) if os.path.isfile(_long(dst)) else None
            if dst_size == size:
                s, d = sha256_file(src), sha256_file(dst)
                if s == d:
                    row.update(sha_src=s, sha_dst=d, action="none", status="SAME")
                    tot["same"] += 1
                else:
                    row["action"] = "recopy"
            else:
                row["action"] = "copy" if dst_size is None else "recopy"
            if row["action"] in ("copy", "recopy"):
                keep = None
                if row["action"] == "recopy" and keeps_old(route, rel):
                    keep = _free_name(os.path.join(drive_root, REPLACED, run, route.dest, rel))
                copied = copy_hashed(src, dst, keep)
                if keep:
                    row["kept_at"] = os.path.relpath(keep, drive_root)
                    tot["kept_files"] += 1
                    tot["kept_bytes"] += dst_size
                d = sha256_file(dst)
                s = sha256_file(src)
                row.update(sha_src=s, sha_dst=d)
                if d != copied:
                    row["status"] = "MISMATCH"
                    tot["mismatch"] += 1
                    bt["mismatch"] += 1
                elif s != copied:
                    row["status"] = "SOURCE_CHANGED"
                    tot["source_changed"] += 1
                    bt["problems"] += 1
                else:
                    row["status"] = "COPIED"
                    tot["copied"] += 1
                    bt["copied"] += 1
        except OSError as e:
            row.update(action=row["action"] or "none", status="ERROR %s" % type(e).__name__)
            tot["errors"] += 1
            bt["problems"] += 1
        rows.append(row)
        tot["files"] += 1
        bt["files"] += 1
        if isinstance(row["bytes"], int):
            tot["bytes"] += row["bytes"]
            bt["bytes"] += row["bytes"]
    # What the drive holds that the source no longer does: listed, never deleted.
    for kind, rel in walk_files(dest_root):
        if kind != "file" or rel.endswith(TMP_SUFFIX) or os.path.normcase(rel) in seen:
            continue
        if route.exclude_top is not None and route.exclude_top.match(rel.split(os.sep, 1)[0]):
            continue
        tot["only_on_drive"] += 1
        rows.append({"route": route.dest, "path": rel, "bytes": "", "sha_src": "", "sha_dst": "",
                     "action": "none", "status": "ONLY_ON_DRIVE"})
    return tot


def verdict(totals: List[dict]) -> Tuple[int, str]:
    if any(t["mismatch"] for t in totals):
        return EXIT_MISMATCH, "MISMATCH"
    if any(t["missing"] or t["errors"] or t["source_changed"] for t in totals):
        return EXIT_INCOMPLETE, "INCOMPLETE"
    return EXIT_VERIFIED, "VERIFIED"


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _widen_ledger(path: str) -> None:
    """A ledger from before the kept_* columns gets them in its header, and "" in its old lines."""
    with open(path, encoding="utf-8", newline="") as f:
        lines = f.read().splitlines()
    had = lines[0].split("\t") if lines else []
    if had == list(LEDGER_COLS) or tuple(had) != LEDGER_COLS[:len(had)]:
        return
    pad = "\t" * (len(LEDGER_COLS) - len(had))
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(["\t".join(LEDGER_COLS)] + [ln + pad for ln in lines[1:]]) + "\n")
    os.replace(path + ".tmp", path)


def write_record(drive_root: str, run: str, started: str, code: int, word: str,
                 totals: List[dict], rows: List[dict], last_run: str = LAST_RUN) -> dict:
    ended = _utc()
    rec_dir = os.path.join(drive_root, "mirror")
    runs_dir = os.path.join(rec_dir, "runs")
    os.makedirs(runs_dir, exist_ok=True)
    cols = RUN_COLS
    # Every whole-file write here is temp-then-rename (Convention #45's form), so a run cut off
    # mid-write leaves the old file or none, never half of one.
    run_tsv = os.path.join(runs_dir, run + ".tsv")
    with open(run_tsv + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        f.write("\t".join(cols) + "\n")
        for r in rows:
            f.write("\t".join(str(r.get(c, "")) for c in cols) + "\n")
    os.replace(run_tsv + ".tmp", run_tsv)
    s = lambda k: sum(t[k] for t in totals)  # noqa: E731
    summary = {"run": run, "started_utc": started, "ended_utc": ended, "exit": code, "verdict": word,
               "drive_root": drive_root, "files": s("files"), "bytes": s("bytes"), "same": s("same"),
               "copied": s("copied"), "mismatch": s("mismatch"), "source_changed": s("source_changed"),
               "errors": s("errors"), "only_on_drive": s("only_on_drive"),
               "links_skipped": s("links_skipped"),
               "kept_files": s("kept_files"), "kept_bytes": s("kept_bytes"),
               "routes_missing": [t["route"] for t in totals if t["missing"]], "routes": totals}
    run_json = os.path.join(runs_dir, run + ".json")
    with open(run_json + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        json.dump(summary, f, indent=2)
    os.replace(run_json + ".tmp", run_json)
    ledger = os.path.join(rec_dir, "ledger.tsv")
    new = not os.path.exists(ledger)
    if not new:
        _widen_ledger(ledger)
    with open(ledger, "a", encoding="utf-8", newline="\n") as f:
        if new:
            f.write("\t".join(LEDGER_COLS) + "\n")
        f.write("\t".join(str(summary[c]) if c != "routes_missing" else ",".join(summary[c])
                          for c in LEDGER_COLS) + "\n")
    try:
        tmp = last_run + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump({k: v for k, v in summary.items() if k != "routes"}, f, indent=2)
        os.replace(tmp, last_run)
    except OSError:
        pass
    return summary


def run(*, find_root: Callable[[], str] = pandora_drive.find_root,
        route_list: Optional[List[Route]] = None, lock: bool = True, last_run: str = LAST_RUN,
        say: Callable = print) -> int:
    started = _utc()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    try:
        drive_root = find_root()
    except pandora_drive.DriveNotFound as e:
        say("mirror skipped: %s" % e)
        return EXIT_DRIVE_NOT_FOUND
    token = None
    if lock:
        import f_lock
        try:
            token = f_lock.acquire("pandora_mirror", say=say)
        except f_lock.LockBusy as e:
            say("mirror skipped: F_LOCKED: %s" % e)
            return EXIT_F_LOCKED
    try:
        rs = route_list if route_list is not None else routes()
        rows: List[dict] = []
        totals = []
        for r in rs:
            t = mirror_route(r, drive_root, rows, run_id)
            say("%-32s files %6d  bytes %13d  same %6d  copied %6d  kept %d  mismatch %d  changed %d  "
                "errors %d  only-on-drive %d%s" % (r.dest, t["files"], t["bytes"], t["same"],
                                                   t["copied"], t["kept_files"], t["mismatch"],
                                                   t["source_changed"], t["errors"], t["only_on_drive"],
                                                   "  SOURCE MISSING" if t["missing"] else ""))
            totals.append(t)
        code, word = verdict(totals)
        try:
            summary = write_record(drive_root, run_id, started, code, word, totals, rows, last_run)
        except OSError as e:
            # The drive went away (or filled) after the files: the copy is not on record, so it
            # is not called verified.
            say("INCOMPLETE: the run's record could not be written to %s: %s"
                % (drive_root, type(e).__name__))
            return EXIT_INCOMPLETE
        say("%s: %d files, %d bytes, %d copied, %d same, %d mismatch, %d old copies kept (%d bytes); run %s"
            % (word, summary["files"], summary["bytes"], summary["copied"], summary["same"],
               summary["mismatch"], summary["kept_files"], summary["kept_bytes"], run_id))
        return code
    finally:
        if token is not None:
            import f_lock
            f_lock.release(token, say=say)


if __name__ == "__main__":
    sys.exit(run())
