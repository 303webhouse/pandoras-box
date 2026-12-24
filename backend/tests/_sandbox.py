"""The test sandbox (R-IV.1545(e)): a test process must not be able to reach anything live.

Every conftest.py imports this FIRST, before any application module. There is no opt-out.

It does six things:
  1. REFUSES to start if the shell already points a database, cache or hub address somewhere
     that is not this machine (names are printed, never values).
  2. SETS every such address to localhost port 9, where nothing listens. A cleared variable can
     be filled again from a .env file; a set one cannot.
  3. Turns `load_dotenv` into a no-op and refuses to open a real `.env`, `.mcp.json` or the push
     topic file.
  4. Refuses name lookups and connections to anything but this machine, including the Windows
     proactor loop, psycopg2 and curl_cffi, which Python's audit events do not cover.
  5. Puts a stand-in `railway` first on PATH and refuses to launch railway, psql, redis-cli
     or ssh.
  6. Answers "connection refused" for that dead port itself, at once (R-IV.1650). Windows asks a
     closed port again for about two seconds per address before it says so; the full run tries it
     more than 500 times. The error a test sees is the one the system would have given.

WHAT IT CANNOT DO. It lives inside one Python process. A child process (a script run with
subprocess, node, git, a browser) gets the dead environment and nothing else from this file, and
C libraries that open their own sockets are covered only where named above. The block that
cannot be walked around has to sit outside Python (a firewall rule on a test interpreter).
"""

from __future__ import annotations

import errno
import os
import sys
import tempfile
from urllib.parse import urlsplit

DEAD_HOST = "localhost"
DEAD_PORT = "9"
LOCAL_NAMES = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "testserver", ""}

HOST_VARS = ("DB_HOST", "REDIS_HOST", "PGHOST", "PGHOSTADDR")
URL_VARS = {
    "DATABASE_URL": "postgresql://dead:dead@localhost:9/dead",  # secret-scan: allow dead placeholder
    "DATABASE_PUBLIC_URL": "postgresql://dead:dead@localhost:9/dead",  # secret-scan: allow dead placeholder
    "STABLE_DB_URL": "postgresql://dead:dead@localhost:9/dead",  # secret-scan: allow dead placeholder
    "REGIME_DB_URL": "postgresql://dead:dead@localhost:9/dead",  # secret-scan: allow dead placeholder
    "REDIS_URL": "redis://localhost:9/0",
    "PANDORA_API_URL": "http://localhost:9",
    "PIVOT_API_URL": "http://localhost:9",
    "HUB_BASE_URL": "http://localhost:9",
    "IBKR_GATEWAY_URL": "http://localhost:9",
}
OTHER_VARS = {
    "DB_HOST": DEAD_HOST, "DB_PORT": DEAD_PORT, "DB_NAME": "dead", "DB_USER": "dead", "DB_PASSWORD": "dead",
    "REDIS_HOST": DEAD_HOST, "REDIS_PORT": DEAD_PORT, "REDIS_PASSWORD": "dead", "REDIS_DB": "0",
    "PGHOST": DEAD_HOST, "PGHOSTADDR": "127.0.0.1", "PGPORT": DEAD_PORT, "PGDATABASE": "dead",
    "PGUSER": "dead", "PGPASSWORD": "dead", "PGCONNECT_TIMEOUT": "2",
}
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
SECRET_NAME_PARTS = ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "WEBHOOK_URL", "DISCORD_WEBHOOK")
FORBIDDEN_FILES = (".mcp.json", "ntfy-topic.txt")
FORBIDDEN_PROGRAMS = {"railway", "psql", "pg_dump", "pg_restore", "redis-cli", "ssh", "scp", "sftp"}
STAND_IN_BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sandbox_bin")

#: kinds of refusal seen in this process; a swallowed exception still shows up here
REFUSED: list = []


class SandboxRefusal(PermissionError):
    pass


def is_local(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    h = str(host).strip().strip("[]").lower()
    return h in LOCAL_NAMES or h.startswith("127.")


def _looks_dead_or_local(value: str, is_url: bool) -> bool:
    if not value:
        return True
    if is_url:
        try:
            host = urlsplit(value).hostname
        except ValueError:
            return False
    else:
        host = value.split(",")[0]
        if "," in value:
            return all(_looks_dead_or_local(v, False) for v in value.split(","))
    # `.invalid` is reserved and never resolves; one lane's launcher uses it on purpose.
    return is_local(host) or str(host).lower().endswith(".invalid")


def live_looking(environ) -> list:
    """Names (never values) of settings that point somewhere other than this machine."""
    bad = [n for n in HOST_VARS if not _looks_dead_or_local(environ.get(n, ""), False)]
    bad += [n for n in URL_VARS if not _looks_dead_or_local(environ.get(n, ""), True)]
    bad += sorted(n for n in environ if n.startswith("RAILWAY_") and n in ("RAILWAY_ENVIRONMENT", "RAILWAY_PROJECT_ID", "RAILWAY_SERVICE_ID"))
    return sorted(bad)


def force_dead(environ) -> None:
    environ.update(OTHER_VARS)
    environ.update(URL_VARS)
    for name in list(environ):
        if name in OTHER_VARS or name in URL_VARS:
            continue
        upper = name.upper()
        # A webhook is known by its VALUE too: DISCORD_SIGNALS_WEBHOOK carries none of the name parts.
        if "WEBHOOK" in upper and environ[name].lower().startswith("http"):
            environ[name] = "http://localhost:9/hook"
        elif upper.startswith("NTFY_") or any(part in upper for part in SECRET_NAME_PARTS):
            environ[name] = "made-up-by-the-test-sandbox"
    for name in PROXY_VARS:  # libcurl, requests and child processes honour these
        environ[name] = "http://127.0.0.1:9"
    environ["NO_PROXY"] = environ["no_proxy"] = "localhost,127.0.0.1,::1,testserver"
    environ["PGPASSFILE"] = os.path.join(STAND_IN_BIN, "no-pgpass")
    environ["PATH"] = STAND_IN_BIN + os.pathsep + environ.get("PATH", "")


def _refuse(kind: str):
    REFUSED.append(kind)
    raise SandboxRefusal("test sandbox refused: " + kind)


def check_address(address) -> None:
    if isinstance(address, tuple) and address and not is_local(address[0]):
        _refuse("a connection to another machine")


def is_dead(host, port) -> bool:
    """The address this file points everything at: this machine, port 9."""
    return is_local(host) and str(port) == DEAD_PORT


def answer_for_the_dead_port(address) -> None:
    """R-IV.1650: refuse at once, in asyncio's own words, so one try costs nothing on Windows."""
    if isinstance(address, tuple) and len(address) > 1 and is_dead(address[0], address[1]):
        raise ConnectionRefusedError(errno.ECONNREFUSED, f"Connect call failed {address}")


def check_open(path, temp_root: str) -> None:
    if not isinstance(path, (str, bytes, os.PathLike)):
        return
    full = os.fsdecode(path)
    name = os.path.basename(full).lower()
    real_env = name == ".env" or (name.startswith(".env.") and not name.endswith(".example"))
    if not (real_env or name in FORBIDDEN_FILES):
        return
    if os.path.normcase(os.path.abspath(full)).startswith(temp_root):
        return  # a file a test wrote for itself
    if os.path.exists(full):
        _refuse("opening " + name)


def _program_name(token) -> str:
    name = os.path.basename(os.fsdecode(token).strip().strip('"')).lower()
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name


def check_launch(executable, args) -> None:
    tokens = []
    if executable:
        tokens.append(executable)
    if isinstance(args, (str, bytes)):
        tokens += os.fsdecode(args).split()[:1]
    elif args:
        tokens.append(list(args)[0])
    for t in tokens:
        if _program_name(t) in FORBIDDEN_PROGRAMS:
            _refuse("launching " + _program_name(t))


def _install_audit_hook() -> None:
    temp_root = os.path.normcase(os.path.abspath(tempfile.gettempdir())) + os.sep

    def hook(event, args):
        if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
            if args and not is_local(args[0]):
                _refuse("a name lookup of another machine")
        elif event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
            if len(args) > 1:
                check_address(args[1])
                if event == "socket.connect":
                    answer_for_the_dead_port(args[1])
        elif event == "open":
            check_open(args[0], temp_root)
        elif event == "subprocess.Popen":
            check_launch(args[0], args[1])
        elif event == "os.system":
            check_launch(None, args[0])

    sys.addaudithook(hook)


def _wrap_what_the_audit_hook_cannot_see() -> None:
    try:
        import dotenv
        import dotenv.main

        def _no_dotenv(*_a, **_k):
            return False

        dotenv.load_dotenv = dotenv.main.load_dotenv = _no_dotenv
    except ImportError:
        pass

    if sys.platform == "win32":
        from asyncio import windows_events

        real_connect = windows_events.IocpProactor.connect

        def connect(self, conn, address):
            check_address(address)
            answer_for_the_dead_port(address)
            return real_connect(self, conn, address)

        windows_events.IocpProactor.connect = connect

    try:
        import psycopg2
        from psycopg2.extensions import parse_dsn

        real_pg = psycopg2.connect

        def pg_connect(dsn=None, *args, **kwargs):
            parts = dict(parse_dsn(dsn)) if dsn else {}
            parts.update(kwargs)
            for key in ("host", "hostaddr"):
                for host in str(parts.get(key) or "").split(","):
                    if host and not host.startswith("/") and not is_local(host):
                        _refuse("a psycopg2 connection to another machine")
            port = parts.get("port") or os.environ.get("PGPORT")
            if str(port) == DEAD_PORT and not str(parts.get("host") or "").startswith("/"):
                raise psycopg2.OperationalError(
                    'connection to server at "%s", port %s failed: Connection refused\n'
                    "\tIs the server running on that host and accepting TCP/IP connections?\n"
                    % (parts.get("host") or DEAD_HOST, DEAD_PORT))
            return real_pg(dsn, *args, **kwargs)

        psycopg2.connect = pg_connect
    except ImportError:
        pass

    try:
        from curl_cffi import requests as curl_requests

        for cls_name in ("Session", "AsyncSession"):
            cls = getattr(curl_requests, cls_name)
            real_request = cls.request

            def request(self, method, url, *args, _real=real_request, **kwargs):
                if not is_local(urlsplit(str(url)).hostname):
                    _refuse("a curl_cffi request to another machine")
                return _real(self, method, url, *args, **kwargs)

            cls.request = request
    except ImportError:
        pass


_installed = False


def pytest_collection_finish(session):
    """Every conftest imports this hook: stop if anything resolved to a live target."""
    bad = verify_after_collection()
    if bad:
        import pytest

        pytest.exit("TEST SANDBOX: after collection, something points at a live target (%s). "
                    "No test was run." % ", ".join(sorted(set(bad))), returncode=4)


def pytest_terminal_summary(terminalreporter):
    if REFUSED:
        counts = {kind: REFUSED.count(kind) for kind in sorted(set(REFUSED))}
        terminalreporter.write_line("test sandbox refused: %s" % "; ".join(
            "%s x%d" % (k, n) for k, n in counts.items()))


def install() -> None:
    global _installed
    if _installed:
        return
    bad = live_looking(os.environ)
    if bad:
        import pytest

        pytest.exit("TEST SANDBOX: this shell points at something live (%s). Nothing was run. "
                    "Open a clean shell." % ", ".join(bad), returncode=4)
    force_dead(os.environ)
    _wrap_what_the_audit_hook_cannot_see()
    _install_audit_hook()
    _installed = True


def verify_after_collection() -> list:
    """Names of anything that resolved to a live target despite the above. Connects to nothing."""
    bad = live_looking(os.environ)
    pc = sys.modules.get("database.postgres_client")
    if pc is not None and not (is_local(pc.DB_HOST) and str(pc.DB_PORT) == DEAD_PORT):
        bad.append("database.postgres_client")
    rc = sys.modules.get("database.redis_client")
    if rc is not None:
        if rc.REDIS_URL and not is_local(urlsplit(rc.REDIS_URL).hostname):
            bad.append("database.redis_client REDIS_URL")
        if not is_local(rc.REDIS_HOST):
            bad.append("database.redis_client REDIS_HOST")
    sd = sys.modules.get("stable_engine.db")
    if sd is not None and not is_local(urlsplit(sd._dsn()).hostname):
        bad.append("stable_engine.db")
    return bad
