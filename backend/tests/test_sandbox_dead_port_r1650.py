"""R-IV.1650: the sandbox answers for its dead port at once, and for nothing else.

On Windows a closed port on this machine takes about two seconds per address to say no. The full
run asks more than 500 times, which is most of an hour. These pin the quick answer and its limits.
"""
import asyncio
import errno
import socket
import time

import pytest

from tests import _sandbox

QUICK = 0.5


def _timed(call, *expected):
    started = time.monotonic()
    with pytest.raises(expected) as caught:
        call()
    assert time.monotonic() - started < QUICK
    return caught.value


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_a_plain_connection_to_the_dead_port_is_refused_at_once(host):
    err = _timed(lambda: socket.create_connection((host, 9), timeout=5), ConnectionRefusedError)
    assert err.errno == errno.ECONNREFUSED


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_an_asyncio_connection_is_refused_at_once_with_the_usual_error(host):
    async def go():
        await asyncio.wait_for(asyncio.open_connection(host, 9), 5)

    err = _timed(lambda: asyncio.run(go()), OSError)
    assert "Connect call failed" in str(err)


def test_psycopg2_is_refused_at_once_with_its_own_error():
    psycopg2 = pytest.importorskip("psycopg2")
    err = _timed(lambda: psycopg2.connect("postgresql://dead:dead@localhost:9/dead"),  # secret-scan: allow dead placeholder
                 psycopg2.OperationalError)
    assert "Connection refused" in str(err)


def test_a_port_that_listens_on_this_machine_still_answers():
    server = socket.create_server(("127.0.0.1", 0))
    try:
        with socket.create_connection(server.getsockname(), timeout=5) as s:
            assert s.getpeername() == server.getsockname()
    finally:
        server.close()


def test_a_closed_port_other_than_the_dead_one_is_left_to_the_system():
    _sandbox.answer_for_the_dead_port(("127.0.0.1", 90))
    _sandbox.answer_for_the_dead_port(("testserver", 80))


def test_another_machine_is_still_refused_as_before():
    before = len(_sandbox.REFUSED)
    try:
        # 192.0.2.0/24 is reserved for documentation; the sandbox stops it before a packet leaves.
        with pytest.raises(_sandbox.SandboxRefusal):
            socket.create_connection(("192.0.2.1", 9), timeout=1)
        assert len(_sandbox.REFUSED) == before + 1
    finally:
        del _sandbox.REFUSED[before:]
