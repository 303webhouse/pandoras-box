"""R-IV.1554(e), BUILD 3: the read guard, in LOG MODE ONLY.

It refuses nothing. For every read -- GET, HEAD, and the /ws upgrade -- that arrives without the
credential `require_api_key` accepts (the PIVOT key, X-API-Key or Bearer, or a signed session
cookie; a read needs no CSRF header), it counts who made it, so that after three sessions the
audit can say which pages and scripts would need a sign-in or the key before an enforce mode is
even proposed. Enforce needs a later ruling and Nick's word; there is no switch for it here.

SINCE R-IV.1656(f) IT DECIDES BEFORE THE ANSWER IS BUILT, still in log mode. The verdict is taken from
the path and the credential alone, before the request goes on, exactly as an enforce mode would take
it; the refusal itself is written (_refuse) and is reached only when MODE is "enforce", which no
setting can do: it is a line of code, and it needs Nick's word. After the answer the older check, from
the route that really served it, is made too. Where the two disagree nothing is refused, `disagreed`
counts it and the log names the route: the week in log mode is there to see that stay at zero.

EXCEPTED, as ruled (approved list, R-IV.1554(e)):
  * /health and /api/auth/session;
  * the four OAuth discovery routes at the host root (EXEMPT_PATHS);
  * /mcp/v1 and everything under it (FastMCP checks its own bearer), EXCEPT /mcp/v1/health;
  * page shells and static files: a route declared with response_class=FileResponse, and the
    /assets mount;
  * the phone's Home and its seven screens (OPEN_READS, R-IV.1656(f)): market data only, which
    test_open_routes_no_book_r1656 holds them to.
NOT excepted, also as ruled: /docs, /openapi.json, /redoc (404 since R-IV.1656(b)), /mcp/v1/health.

HOW A PAGE SHELL IS KNOWN BEFORE ROUTING. From the app's own routes, read once: the path patterns
of those whose response class is FileResponse. So it is still what the route IS, not a hand-kept list
of file names that would go stale the day a page is added. The count is written after the answer, so
it carries the status the route itself gave: the audit separates a read a route already refuses on
its own (401) from one served openly (200).

WHAT IS KEPT, per UTC day: one row per caller and route -- method, route TEMPLATE (so ten signal
ids are one row, n = 10), one example path, the credential that was missing or wrong, the status,
the source address as Railway's edge recorded it (write_guard.source_address), the user agent,
the Origin, the PATH of the Referer, and the count, first and last time. Never a query string
(it can carry a secret), never a credential's value, never a response body.

HOW IT IS WRITTEN. The request only adds to counts in memory (a dict and a lock: no connection,
no await). A writer started with the app (main.py lifespan) upserts them every DRAIN_EVERY_S in
one transaction, and once more at shutdown before the pool closes -- build 8's shape (the spend
ledger), so the same rules hold: a failed write gives its counts back and is counted; a
cancellation gives them back; past the commit nothing is given back, so nothing counts twice;
shutdown is the only place counts can be dropped, and that is counted and logged as an ERROR.
A flood is bounded: past MAX_KEYS_PER_DAY distinct rows in a day, further NEW callers are only
counted (`overflow`), never stored.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import threading
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

MODE = "log"          # "enforce" refuses. A line of code, on purpose: turning it needs Nick's word

READ_METHODS = frozenset({"GET", "HEAD"})

#: Exact paths, as ruled. A trailing-slash variant is NOT covered unless listed.
EXEMPT_PATHS: Dict[str, str] = {
    "/health": "the health check; trimmed separately",
    "/api/auth/session": "says whether the caller is signed in; the sign-in box needs it first",
    "/.well-known/oauth-authorization-server": "OAuth discovery, read before any credential",
    "/.well-known/oauth-authorization-server/mcp/v1": "OAuth discovery for the MCP path",
    "/.well-known/oauth-protected-resource": "OAuth discovery, read before any credential",
    "/.well-known/oauth-protected-resource/mcp/v1": "OAuth discovery for the MCP path",
}
MCP_PREFIX = "/mcp/v1"
MCP_NOT_EXEMPT = frozenset({"/mcp/v1/health"})
STATIC_MOUNT_PREFIX = "/assets/"
#: R-IV.1656(f): open to anyone, whole paths. The phone's Home and its seven screens.
OPEN_READS = (re.compile(r"/api/phone/home"),
              re.compile(r"/api/phone/screen/(?:futures|flow|sectors|rates|vol|levels|next)"))

NO_ROUTE = "(no route)"

DRAIN_EVERY_S = 30.0
MAX_KEYS_PER_DAY = 5000
UNWRITTEN_ALARM_S = 600
RETENTION_DAYS = 30

DDL = (
    "CREATE TABLE IF NOT EXISTS read_guard_tally ("
    "  day DATE NOT NULL,"
    "  key TEXT NOT NULL,"
    "  method TEXT NOT NULL,"
    "  route TEXT NOT NULL,"
    "  path_sample TEXT,"
    "  credential TEXT NOT NULL,"
    "  status INTEGER,"
    "  source TEXT,"
    "  user_agent TEXT,"
    "  origin TEXT,"
    "  referer TEXT,"
    "  n BIGINT NOT NULL DEFAULT 0,"
    "  first_at TIMESTAMPTZ NOT NULL,"
    "  last_at TIMESTAMPTZ NOT NULL,"
    "  build TEXT,"
    "  PRIMARY KEY (day, key))"
)

UPSERT = (
    "INSERT INTO read_guard_tally (day, key, method, route, path_sample, credential, status,"
    " source, user_agent, origin, referer, n, first_at, last_at, build)"
    " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)"
    " ON CONFLICT (day, key) DO UPDATE SET n = read_guard_tally.n + EXCLUDED.n,"
    " first_at = LEAST(read_guard_tally.first_at, EXCLUDED.first_at),"
    " last_at = GREATEST(read_guard_tally.last_at, EXCLUDED.last_at),"
    " build = EXCLUDED.build"
)

PRUNE = "DELETE FROM read_guard_tally WHERE day < CURRENT_DATE - $1::int"


# ── what is excepted ──────────────────────────────────────────────────────────────────────

def exempt_by_path(path: str) -> bool:
    if path in EXEMPT_PATHS:
        return True
    if path.startswith(STATIC_MOUNT_PREFIX):
        return True
    if any(rx.fullmatch(path) for rx in OPEN_READS):
        return True
    if path == MCP_PREFIX or path.startswith(MCP_PREFIX + "/"):
        return path not in MCP_NOT_EXEMPT
    return False


def is_page_shell(route) -> bool:
    """A route declared with response_class=FileResponse: an HTML page, a script, a stylesheet,
    an icon. Read off the route itself, so a page added tomorrow is covered."""
    if route is None:
        return False
    from fastapi.responses import FileResponse
    rc = getattr(route, "response_class", None)
    return isinstance(rc, type) and issubclass(rc, FileResponse)


def shell_patterns(app) -> Tuple[Any, ...]:
    """The path patterns of the app's page shells, from its registered routes. The verdict is taken
    before the router runs, so the route the request will match is not known yet; `_after` compares
    the two."""
    from utils.route_walk import all_routes
    return tuple(r.path_regex for r in all_routes(app)
                 if is_page_shell(r) and getattr(r, "path_regex", None) is not None)


def route_label(scope, status: Optional[int]) -> str:
    """The route's full template when the router matched one; else the path itself (a plain
    Starlette route such as /docs sets no route), or NO_ROUTE for a 404 -- a scanner's probes
    must not become one row per made-up path. Rows written before 2026-12-28 lack the prefix the
    router was included with (utils/route_walk.py says why)."""
    from utils.route_walk import full_template
    route = scope.get("route")
    p = full_template(route, str(scope.get("path", ""))) if route is not None else None
    if p:
        return str(p)[:200]
    if status == 404:
        return NO_ROUTE
    return str(scope.get("path", ""))[:200]


# ── counting ──────────────────────────────────────────────────────────────────────────────

_lock = threading.Lock()
#: (day, key) -> row dict with "n", "first_at", "last_at"
_pending: Dict[Tuple[date, str], Dict[str, Any]] = {}
_pending_since: Optional[datetime] = None
_keys_today: set = set()
_keys_day: Optional[date] = None
_pruned_day: Optional[date] = None
_stats: Dict[str, Any] = {"recorded": 0, "written": 0, "overflow": 0, "failed_writes": 0,
                          "dropped": 0, "last_error": None, "last_failure": None,
                          "last_write": None, "disagreed": 0, "last_disagreed": None}
_drainer_loop: Optional[asyncio.AbstractEventLoop] = None


def _records_off() -> bool:
    # Off only in the test suite (tests/conftest.py), as for the write guard; production never
    # sets it. Counting still happens; only the database write is skipped.
    return (os.getenv("WRITE_GUARD_RECORD") or "").strip().lower() == "off"


def _clip(v: Optional[str], n: int) -> Optional[str]:
    if v is None:
        return None
    return str(v)[:n]


def _referer_path(v: Optional[str]) -> Optional[str]:
    """The Referer's PATH only: no scheme, host, query or fragment."""
    if not v:
        return None
    try:
        return (urlsplit(v).path or "/")[:120]
    except ValueError:
        return None


def build_row(scope, headers, credential: str, status: Optional[int],
              now: Optional[datetime] = None) -> Dict[str, Any]:
    from utils.write_guard import source_address
    now = now or datetime.now(timezone.utc)
    method = "WS" if scope.get("type") == "websocket" else scope.get("method", "")
    return {
        "day": now.date(),
        "method": method,
        "route": route_label(scope, status),
        "path_sample": _clip(scope.get("path", ""), 200),
        "credential": credential,
        "status": status,
        "source": _clip(source_address(headers), 64) or None,
        "user_agent": _clip(headers.get("user-agent"), 200),
        "origin": _clip(headers.get("origin"), 200),
        "referer": _referer_path(headers.get("referer")),
        "at": now,
        "build": _clip(os.getenv("RAILWAY_GIT_COMMIT_SHA") or "", 12),
    }


def row_key(row: Dict[str, Any]) -> str:
    parts = [row["method"], row["route"], row["credential"], str(row["status"]),
             row["source"] or "", row["user_agent"] or "", row["origin"] or "",
             row["referer"] or ""]
    return hashlib.sha1("\x1f".join(parts).encode("utf-8", "replace")).hexdigest()


def _add(day: date, key: str, row: Dict[str, Any], n: int, first: datetime, last: datetime) -> None:
    """Caller holds _lock."""
    global _pending_since
    if not _pending:
        _pending_since = datetime.now(timezone.utc)
    cur = _pending.get((day, key))
    if cur is None:
        cur = dict(row)
        cur["n"], cur["first_at"], cur["last_at"] = 0, first, last
        _pending[(day, key)] = cur
    cur["n"] += n
    if first < cur["first_at"]:
        cur["first_at"] = first
    if last > cur["last_at"]:
        cur["last_at"] = last


def note(row: Dict[str, Any]) -> None:
    """Count one unsigned read. Touches no database and NEVER RAISES."""
    global _keys_today, _keys_day
    try:
        key = row_key(row)
        day = row["day"]
        with _lock:
            _stats["recorded"] += 1
            if day != _keys_day:
                _keys_day, _keys_today = day, set()
            if key not in _keys_today:
                if len(_keys_today) >= MAX_KEYS_PER_DAY:
                    _stats["overflow"] += 1
                    return
                _keys_today.add(key)
            _add(day, key, row, 1, row["at"], row["at"])
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[read_guard] not counted: %s", type(exc).__name__)


def drainer_running() -> bool:
    loop = _drainer_loop
    return loop is not None and not loop.is_closed()


def _pending_reads() -> int:
    return sum(v["n"] for v in _pending.values())


async def flush(pool=None) -> int:
    """Write everything pending, in ONE transaction on ONE connection. Returns the reads written.
    On failure every count goes back and the failure is counted; a cancellation gives the counts
    back and re-raises; past the commit nothing is given back."""
    global _pending_since, _pruned_day
    with _lock:
        if not _pending:
            return 0
        batch = dict(_pending)
        since = _pending_since
        _pending.clear()
        _pending_since = None
    total = sum(v["n"] for v in batch.values())
    committed = False
    try:
        if pool is None:
            from database.postgres_client import get_postgres_client
            pool = await get_postgres_client()
        async with pool.acquire() as conn:
            await conn.execute(DDL)
            async with conn.transaction():
                for (day, key), r in sorted(batch.items(), key=lambda kv: (kv[0][0], kv[0][1])):
                    await conn.execute(UPSERT, day, key, r["method"], r["route"],
                                       r["path_sample"], r["credential"], r["status"],
                                       r["source"], r["user_agent"], r["origin"], r["referer"],
                                       r["n"], r["first_at"], r["last_at"], r["build"])
            committed = True        # past here the rows are in: giving them back would count them twice
            today = datetime.now(timezone.utc).date()
            if _pruned_day != today:
                _pruned_day = today
                try:
                    await conn.execute(PRUNE, RETENTION_DAYS)
                except Exception as exc:                            # noqa: BLE001
                    logger.warning("[read_guard] prune failed: %s", type(exc).__name__)
    except BaseException as exc:                                    # noqa: BLE001
        if committed:
            with _lock:
                _stats["written"] += total
                _stats["last_write"] = datetime.now(timezone.utc).isoformat()
            if not isinstance(exc, Exception):
                raise
            return total
        with _lock:
            for (day, key), r in batch.items():
                _add(day, key, r, r["n"], r["first_at"], r["last_at"])
            if since is not None and (_pending_since is None or since < _pending_since):
                _pending_since = since
            if isinstance(exc, Exception):
                _stats["failed_writes"] += 1
                _stats["last_error"] = type(exc).__name__
                _stats["last_failure"] = datetime.now(timezone.utc).isoformat()
        if not isinstance(exc, Exception):
            raise                                                   # cancelled: counts kept
        logger.warning("[read_guard] write of %d reads failed, kept for the next pass: %s",
                       total, type(exc).__name__)
        return 0
    with _lock:
        _stats["written"] += total
        _stats["last_write"] = datetime.now(timezone.utc).isoformat()
    return total


async def run_drainer(every_s: float = DRAIN_EVERY_S) -> None:
    """Started with the app (main.py lifespan). Writes the pending counts every `every_s`.
    Returns at once when records are off (the test suite): nothing is ever written there."""
    global _drainer_loop
    if _records_off():
        return
    _drainer_loop = asyncio.get_running_loop()
    try:
        while True:
            await asyncio.sleep(every_s)
            await flush()
    finally:
        _drainer_loop = None


async def flush_at_shutdown(timeout_s: float = 3.0) -> None:
    """The last write, after the drainer is cancelled and before the pool closes. Whatever it
    cannot write is the ONE place counts are dropped: counted, and logged as an ERROR."""
    if not _records_off():
        try:
            await asyncio.wait_for(flush(), timeout_s)
        except BaseException as exc:                                # noqa: BLE001
            logger.error("[read_guard] shutdown flush failed: %s", type(exc).__name__)
    with _lock:
        lost = _pending_reads()
        if lost:
            _stats["dropped"] += lost
            _pending.clear()
    if lost and not _records_off():
        logger.error("[read_guard] %d reads not written at shutdown: dropped", lost)


def health_block(now: Optional[datetime] = None) -> Dict[str, Any]:
    """For /health. recorded == written + pending_reads + dropped + overflow (this process)."""
    now = now or datetime.now(timezone.utc)
    with _lock:
        out = dict(_stats)
        out["pending_reads"] = _pending_reads()
        out["pending_rows"] = len(_pending)
        out["keys_today"] = len(_keys_today)
        since = _pending_since
    out["mode"] = MODE
    out["decides"] = "before the answer"
    out["writer"] = "running" if drainer_running() else "stopped"
    out["oldest_pending_s"] = round((now - since).total_seconds()) if since else None
    out["unwritten_alarm"] = bool(since and (now - since).total_seconds() > UNWRITTEN_ALARM_S)
    return out


# ── the middleware ────────────────────────────────────────────────────────────────────────

class ReadGuardMiddleware:
    """Pure ASGI. Decides on every read before it goes on; in log mode passes it through untouched
    and counts, after the answer, the ones it would have refused."""

    def __init__(self, app):
        self.app = app
        self._shells: Optional[Tuple[Any, ...]] = None

    def _is_shell(self, scope) -> bool:
        if self._shells is None:
            self._shells = shell_patterns(scope.get("app"))
        path = scope.get("path", "")
        return any(rx.match(path) for rx in self._shells)

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind == "http":
            if scope.get("method", "GET") not in READ_METHODS:
                return await self.app(scope, receive, send)
        elif kind != "websocket":
            return await self.app(scope, receive, send)
        if exempt_by_path(scope.get("path", "")):
            return await self.app(scope, receive, send)

        cred = _credential(scope)
        if cred in ("key", "session"):
            return await self.app(scope, receive, send)

        refuse = not self._is_shell(scope)                 # the verdict, before anything is built
        if refuse and MODE == "enforce":
            await _refuse(scope, receive, send)
            _after(scope, cred, 401, refuse)
            return

        status_box: List[Optional[int]] = [None]

        async def send_and_see(message):
            if message.get("type") == "http.response.start":
                status_box[0] = message.get("status")
            await send(message)

        try:
            await self.app(scope, receive, send_and_see if kind == "http" else send)
        finally:
            _after(scope, cred, status_box[0], refuse)


async def _refuse(scope, receive, send) -> None:
    """The enforce mode's answer: 401 before any handler runs; a /ws upgrade is closed unopened."""
    if scope.get("type") == "websocket":
        await receive()                                    # websocket.connect
        await send({"type": "websocket.close", "code": 4401, "reason": "sign in first"})
        return
    from starlette.responses import JSONResponse
    await JSONResponse({"detail": "Sign in first"}, status_code=401)(scope, receive, send)


def _credential(scope) -> str:
    try:
        from starlette.requests import HTTPConnection
        from utils.write_guard import classify_credential
        conn = HTTPConnection(scope)
        # A read: classify as GET, which never asks for the CSRF header.
        return classify_credential("GET", conn.headers, conn.cookies)
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[read_guard] credential check failed: %s", type(exc).__name__)
        return "check_failed"


def _after(scope, cred: str, status: Optional[int], refused: bool) -> None:
    """Never raises: supervision must never break the request it supervises."""
    try:
        shell = is_page_shell(scope.get("route"))
        if shell == refused and scope.get("route") is not None:
            # The path said one thing and the route that served it another.
            where = "%s %s" % (scope.get("method", "WS"), route_label(scope, status))
            with _lock:
                _stats["disagreed"] += 1
                _stats["last_disagreed"] = where
            logger.warning("[read_guard] verdict before the answer (%s) and the route after it disagree: %s",
                           "refuse" if refused else "page", where)
        if shell or not refused:
            return
        from starlette.requests import HTTPConnection
        note(build_row(scope, HTTPConnection(scope).headers, cred, status))
    except Exception as exc:                                        # noqa: BLE001
        logger.warning("[read_guard] not counted: %s", type(exc).__name__)
