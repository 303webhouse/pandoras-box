"""Find the Pandora drive by its identity file -- R-IV.1614(d)3.

THE DRIVE IS USB, SO ITS LETTER IS NOT AN ADDRESS. "My Passport" is D: today; replugged, or with
another stick in first, it can come back as E: or G:. A writer that trusted "D:" could one night
write into a different disk, or create D:\\pandora on a card reader. So a writer asks this module,
and this module answers only with a folder that holds THE identity file:

    <letter>:\\pandora\\PANDORA_DRIVE.json      {"drive_id": DRIVE_ID, ...}

THREE THINGS IT NEVER DOES (the ruling's words):
  * it never CREATES the root. A missing root is DRIVE_NOT_FOUND, never an empty folder made fresh;
  * it never tries ANOTHER drive. No fallback to C: or F:; a letter without the file is not a candidate;
  * it never guesses between two. Two drives carrying the same id (a clone of the disk) is refused.

EXIT 3, DRIVE_NOT_FOUND, is the one answer for "not here" -- unplugged, asleep past the wait,
renamed, or a disk without the file. It is the same number f_export_gate uses for F_NOT_MOUNTED,
so a person reading either log reads 3 as "plug something in".

A SLEEPING USB DISK can take seconds to spin up on first touch. Each letter is probed on its own
thread with a deadline (WAIT_S), so one slow or dead letter cannot hang the caller for ever.

`init_drive` is the ONE writer of the identity file, run once by hand (R-IV.1614(d)3: "write
PANDORA_DRIVE.json and the folders on D:"). It refuses a letter that already carries a file with
another id, and refuses to run if the id is already on some other drive.

Run:  python -B scripts/pandora_drive.py            prints the root, exit 0; or exit 3
      python -B scripts/pandora_drive.py --init D   writes the identity file and folders (once)
"""
from __future__ import annotations

import json
import os
import string
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Iterable, List, Optional

#: The drive's fixed identity, written once into PANDORA_DRIVE.json (2026-12-10). Not a secret:
#: it says which disk is the Pandora drive, nothing more.
DRIVE_ID = "pandora-drive-7c1e4b2a-5f0d-4e8b-9a36-d21c0f8e6b54"
ROOT_DIR = "pandora"
ID_FILE = "PANDORA_DRIVE.json"
#: The folders of R-IV.1614(d)2 / the 2134Z layout. Created by `init_drive` only.
FOLDERS = ("exports", "reserves", "frozen", "db-archive", "backtests")
#: Letters never probed: floppies, and C:, which is the PC's own disk and never the archive drive.
SKIP_LETTERS = ("A", "B", "C")
WAIT_S = 60.0

EXIT_OK = 0
EXIT_DRIVE_NOT_FOUND = 3
EXIT_USAGE = 4


class DriveNotFound(Exception):
    """No drive carries the identity file (or more than one does)."""


def _id_path(letter: str) -> str:
    return "%s:\\%s\\%s" % (letter, ROOT_DIR, ID_FILE)


def read_identity(path: str) -> Optional[dict]:
    """The identity file's JSON, or None if absent, unreadable or not a dict."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _probe(letter: str, out: dict) -> None:
    out[letter] = read_identity(_id_path(letter))


def candidate_letters() -> List[str]:
    return [c for c in string.ascii_uppercase if c not in SKIP_LETTERS]


def find_root(*, letters: Optional[Iterable[str]] = None, wait_s: float = WAIT_S,
              probe: Callable[[str, dict], None] = _probe, drive_id: str = DRIVE_ID) -> str:
    """The folder `<letter>:\\pandora` whose identity file carries `drive_id`.

    Raises DriveNotFound when no letter has it, or when more than one does. Never creates
    anything. A letter whose probe has not answered by the deadline counts as absent.
    """
    letters = list(letters) if letters is not None else candidate_letters()
    found: dict = {}
    threads = []
    for L in letters:
        t = threading.Thread(target=probe, args=(L, found), daemon=True)
        t.start()
        threads.append(t)
    deadline = _now() + wait_s
    for t in threads:
        t.join(max(0.0, deadline - _now()))
    hits = sorted(L for L, d in list(found.items()) if d and d.get("drive_id") == drive_id)
    if not hits:
        raise DriveNotFound("DRIVE_NOT_FOUND: no drive carries %s\\%s with the Pandora id"
                            % (ROOT_DIR, ID_FILE))
    if len(hits) > 1:
        raise DriveNotFound("DRIVE_NOT_FOUND: the Pandora id is on %d drives (%s); refusing to guess"
                            % (len(hits), ", ".join(hits)))
    return "%s:\\%s" % (hits[0], ROOT_DIR)


def _now() -> float:
    return time.monotonic()


def init_drive(letter: str, *, drive_id: str = DRIVE_ID, wait_s: float = WAIT_S,
               letters: Optional[Iterable[str]] = None) -> str:
    """Write the identity file and the folders on `letter` -- once, by hand.

    Refuses a letter that does not exist, a letter whose identity file holds another id, and an id
    that some OTHER letter already carries. Re-running on the same drive is a no-op for the file
    and only adds missing folders.
    """
    letter = letter.strip().rstrip(":\\").upper()
    if len(letter) != 1 or letter not in string.ascii_uppercase or letter in SKIP_LETTERS:
        raise ValueError("not an archive drive letter: %r" % letter)
    if not os.path.isdir("%s:\\" % letter):
        raise DriveNotFound("DRIVE_NOT_FOUND: %s:\\ is not mounted" % letter)
    try:
        where = find_root(letters=letters, wait_s=wait_s, drive_id=drive_id)
    except DriveNotFound:
        where = None
    root = "%s:\\%s" % (letter, ROOT_DIR)
    if where is not None and where.upper() != root.upper():
        raise ValueError("the Pandora id is already on %s; not writing it on %s too" % (where, root))
    idp = _id_path(letter)
    existing = read_identity(idp)
    if existing is None and os.path.exists(idp):
        raise ValueError("%s exists but cannot be read; not overwriting it" % idp)
    if existing is not None and existing.get("drive_id") != drive_id:
        raise ValueError("%s carries another id (%r); not overwriting it" % (idp, existing.get("drive_id")))
    os.makedirs(root, exist_ok=True)
    if existing is None:
        body = {
            "drive_id": drive_id,
            "written_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "purpose": "Pandora's Box: the verified second copy of F:\\pandora-data and the frozen "
                       "inputs, and the home of what is new and large (R-IV.1614(d)2). Writers find "
                       "this drive by this file, never by its letter.",
            "folders": list(FOLDERS),
        }
        tmp = idp + ".tmp"
        with open(tmp, "x", encoding="utf-8", newline="\n") as f:
            json.dump(body, f, indent=2)
            f.write("\n")
        os.replace(tmp, idp)
    for name in FOLDERS:
        os.makedirs(os.path.join(root, name), exist_ok=True)
    return root


def main(argv: List[str]) -> int:
    if len(argv) >= 2 and argv[0] == "--init":
        try:
            root = init_drive(argv[1])
        except (DriveNotFound, ValueError, OSError) as e:
            print("REFUSED: %s" % e)
            return EXIT_DRIVE_NOT_FOUND if isinstance(e, DriveNotFound) else EXIT_USAGE
        print("initialised %s" % root)
        return EXIT_OK
    if argv:
        print(__doc__.strip().splitlines()[-2].strip())
        return EXIT_USAGE
    try:
        print(find_root())
    except DriveNotFound as e:
        print(str(e))
        return EXIT_DRIVE_NOT_FOUND
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
