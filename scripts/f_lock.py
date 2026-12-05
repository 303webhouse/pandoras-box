"""One lock around the writes to F: -- R-IV.1559(b)2.

TWO JOBS WRITE THE SAME FILES. The export gate runs `f_export.py`, which writes bars1m and bars1d
among everything else, and the bars task (`f_export_bars.py`) writes the same bars1m and bars1d.
Both are scheduled tasks that start when the PC wakes, so they can overlap; and on Windows an
`os.replace` onto a file another process is replacing fails with PermissionError. That is the
most likely cause of the two PermissionErrors QUERY traced (11-25, and run 46 on 11-28); it
could not be proven, because nothing recorded who held the file. This lock makes the next
overlap impossible, and if a job ever has to wait, its log line names who it waited for.

WHERE: C:\\lane-state, not F:. Both jobs run on this PC, and a lock file appearing and
disappearing inside the archive would be one more file under F: for the manifest to list and
for QUERY's before-and-after hashes to see.

WHAT IT HOLDS: the holder's name, PID, start time (UTC) and a random token. Taken by an atomic
create (O_CREAT | O_EXCL), so two jobs cannot both believe they hold it. Released only by the
holder whose token is in the file.

A LOCK LEFT BEHIND by a job that was killed does not shut the archive for good: when its PID is
no longer running, or it is older than STALE_AFTER_S, the next job takes it over and says so.
"""
from __future__ import annotations

import json
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Callable, Optional

LOCK_PATH = r"C:\lane-state\f_drive_write.lock"
#: "A wait of a few minutes" (R-IV.1559(b)2). The bars task takes about two.
DEFAULT_WAIT_S = 300
POLL_S = 5.0
#: Say who holds it at the start of a wait and then once a minute, not every poll.
SAY_EVERY_S = 60.0
#: No write pass to F: has ever taken an hour; six is past any honest holder.
STALE_AFTER_S = 6 * 3600
#: A lock file that cannot be read yet may be mid-write by its creator; only an old one is junk.
UNREADABLE_GRACE_S = 60


class LockBusy(Exception):
    """The lock was still held when the wait ran out."""

    def __init__(self, holder: dict, waited_s: float):
        self.holder = holder
        self.waited_s = waited_s
        super().__init__("F: write lock held by %s; waited %.0f s" % (holder_text(holder), waited_s))


def holder_text(h: Optional[dict]) -> str:
    if not h:
        return "an unreadable lock file"
    return "%s (pid %s, since %s)" % (h.get("holder", "?"), h.get("pid", "?"),
                                      h.get("started_utc", "?"))


def pid_alive(pid) -> Optional[bool]:
    """True running, False gone, None when it cannot be told.

    NOT os.kill(pid, 0): on Windows a signal other than the two console events TERMINATES the
    process. This asks the kernel for the process's exit code instead.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return None
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        err = ctypes.get_last_error()
        if err == 87:                                     # ERROR_INVALID_PARAMETER: no such pid
            return False
        if err == 5:                                      # ERROR_ACCESS_DENIED: it exists
            return True
        return None
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None
        return code.value == 259                          # STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


def _read(path: str) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _age_s(path: str, holder: Optional[dict], now: float) -> Optional[float]:
    if holder and holder.get("started_epoch") is not None:
        try:
            return now - float(holder["started_epoch"])
        except (TypeError, ValueError):
            pass
    try:
        return now - os.path.getmtime(path)
    except OSError:
        return None


def stale_reason(path: str, holder: Optional[dict], now: float,
                 alive: Callable = pid_alive) -> Optional[str]:
    """Why the lock in `path` may be taken over, or None while its holder may still be writing."""
    age = _age_s(path, holder, now)
    if holder is None:
        if age is not None and age > UNREADABLE_GRACE_S:
            return "unreadable and %.0f s old" % age
        return None
    if alive(holder.get("pid")) is False:
        return "its pid %s is no longer running" % holder.get("pid")
    if age is not None and age > STALE_AFTER_S:
        return "it is %.1f h old" % (age / 3600.0)
    return None


def acquire(name: str, *, wait_s: Optional[float] = None, say: Callable = print,
            path: Optional[str] = None, clock: Callable = time.time,
            sleep: Callable = time.sleep, alive: Callable = pid_alive) -> dict:
    """Take the lock, waiting up to `wait_s`. Returns the token to release with.

    Raises LockBusy when the holder is still there after the wait, so the caller can record the
    skip and let its next run try again. Any other failure (the folder unwritable) propagates.
    """
    path = path or LOCK_PATH          # read at call time, so a test can point it elsewhere
    wait_s = DEFAULT_WAIT_S if wait_s is None else wait_s
    start = clock()
    deadline = start + wait_s
    last_said = None
    while True:
        now = clock()
        token = {"holder": name, "pid": os.getpid(), "token": secrets.token_hex(8),
                 "started_epoch": now,
                 "started_utc": datetime.fromtimestamp(now, timezone.utc).strftime(
                     "%Y-%m-%d %H:%M:%SZ")}
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = _read(path)
            why = stale_reason(path, holder, now, alive)
            if why:
                say("taking over the F: write lock left by %s: %s" % (holder_text(holder), why))
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
                continue
            if now >= deadline:
                raise LockBusy(holder or {}, now - start)
            if last_said is None or now - last_said >= SAY_EVERY_S:
                say("%s (pid %s) waits for the F: write lock, held by %s"
                    % (name, os.getpid(), holder_text(holder)))
                last_said = now
            sleep(min(POLL_S, max(deadline - now, 0.0)) or POLL_S)
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(token, fh)
        if last_said is not None:
            say("%s took the F: write lock after waiting %.0f s" % (name, clock() - start))
        return token


def release(token: Optional[dict], *, path: Optional[str] = None,
            say: Callable = print) -> None:
    """Remove the lock if, and only if, this holder's token is in it. Never raises."""
    if not token:
        return
    path = path or LOCK_PATH
    try:
        cur = _read(path)
        if cur and cur.get("token") == token.get("token"):
            os.remove(path)
        elif cur:
            say("F: write lock not released: it now belongs to %s" % holder_text(cur))
    except Exception as exc:                                        # noqa: BLE001
        say("F: write lock release failed: %s" % type(exc).__name__)
