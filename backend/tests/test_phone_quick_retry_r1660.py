"""R-IV.1660(e): a source that has nothing yet is asked again soon, and PREMIUM's long first read is
left to finish.

On 2026-12-24 both restarts left PREMIUM, VIX and the VIX curve on "no reading" for five minutes:
the read ran past the 8 s limit, was stopped there, and waited FAIL_RETRY_S. Made-up answers only.
"""
import asyncio
import datetime as dt
import time
import types

import pytest

from stable_engine import phone_home as ph


@pytest.fixture(autouse=True)
def _clean():
    ph.reset_for_tests()
    yield
    ph.reset_for_tests()


@pytest.fixture
def clock(monkeypatch):
    """The module's own clock, set by hand. `time.monotonic` itself stays real: asyncio's loop
    reads it, and with it stopped no timeout in these tests would ever end."""
    c = {"t": 1000.0}
    monkeypatch.setattr(ph, "time", types.SimpleNamespace(monotonic=lambda: c["t"],
                                                          perf_counter=time.perf_counter))
    return c


async def _strip():
    return {"market_session": "after_hours", "indices": []}


def _tries(clock, name, fn, seconds):
    """The seconds at which `name` was really asked, with a build every 15 s."""
    asked, t0 = [], clock["t"]

    async def counted():
        asked.append(int(clock["t"] - t0))
        return await fn()

    async def run():
        while clock["t"] - t0 <= seconds:
            await ph.build(sources={"index_strip": _strip, name: counted})
            clock["t"] += 15
    asyncio.run(run())
    return asked


# ── with nothing held ────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["premium", "macro", "trend"])
def test_with_nothing_held_it_is_asked_at_20_40_80_160_then_every_five_minutes(clock, name):
    async def refused():
        raise RuntimeError("refused")
    # Builds are 15 s apart, so each wait ends at the first build at or after it.
    assert _tries(clock, name, refused, 1000) == [0, 30, 75, 165, 330, 630, 930]


def test_a_source_with_a_short_ttl_keeps_its_ttl_as_the_longest_wait(clock):
    async def refused():
        raise RuntimeError("refused")
    assert _tries(clock, "breadth", refused, 300) == [0, 30, 75, 135, 195, 255]


def test_a_success_starts_the_count_again(clock):
    answers = [RuntimeError("x"), RuntimeError("x"), {"headline": "FAIR", "gaps": []}]

    async def fn():
        a = answers.pop(0) if answers else RuntimeError("x")
        if isinstance(a, Exception):
            raise a
        return a
    assert _tries(clock, "premium", fn, 200) == [0, 30, 75]          # then held for its TTL
    assert "premium" not in ph._failed


# ── with a reading held ──────────────────────────────────────────────────────────────────────

def test_with_a_reading_held_the_wait_is_five_minutes_and_the_reading_stays():
    assert ph._retry_after(True, 1) == ph._retry_after(True, 9) == ph.FAIL_RETRY_S
    assert [ph._retry_after(False, n) for n in (1, 2, 3, 4, 5, 6)] == [20, 40, 80, 160, 300, 300]


# ── the long first read ──────────────────────────────────────────────────────────────────────

def _slow(monkeypatch, clock, builds, seconds_each=15):
    """Run `builds` builds while one PREMIUM read is still going; let it end before the last."""
    monkeypatch.setattr(ph, "SOURCE_TIMEOUT_S", 0.02)
    calls, seen = {"n": 0}, []

    async def run():
        end = asyncio.Event()

        async def premium():
            calls["n"] += 1
            await end.wait()
            return {"headline": "FAIR", "gaps": [], "curve": {}}
        src = {"index_strip": _strip, "premium": premium}
        for i in range(builds):
            if i == builds - 1:
                end.set()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            out = await ph.build(sources=src)
            seen.append(out["calls"]["premium"]["state"])
            clock["t"] += seconds_each
    asyncio.run(run())
    return calls["n"], seen


def test_a_read_past_the_limit_is_left_to_finish_and_the_next_build_takes_it(monkeypatch, clock):
    calls, seen = _slow(monkeypatch, clock, 3)
    assert calls == 1                                               # never a second one beside it
    assert seen == [ph.NO_READING, ph.NO_READING, ph.OK]
    assert not ph._running and "premium" not in ph._failed


def test_only_the_first_build_waits_for_it(monkeypatch, clock):
    monkeypatch.setattr(ph, "SOURCE_TIMEOUT_S", 0.3)

    async def run():
        async def premium():
            await asyncio.sleep(30)
        src = {"index_strip": _strip, "premium": premium}
        loop, took = asyncio.get_running_loop(), []
        for _ in range(2):
            a = loop.time()
            out = await ph.build(sources=src)
            took.append(loop.time() - a)
            clock["t"] += 15
        return took, out
    took, out = asyncio.run(run())
    assert took[0] >= 0.25 and took[1] < 0.2
    assert "did not answer" in out["calls"]["premium"]["reason"]


def test_a_read_that_never_ends_is_given_up_and_asked_again(monkeypatch, clock):
    monkeypatch.setattr(ph, "SOURCE_TIMEOUT_S", 0.01)
    begun = []

    async def run():
        async def premium():
            begun.append(int(clock["t"] - 1000))
            await asyncio.sleep(3600)
        src = {"index_strip": _strip, "premium": premium}
        while clock["t"] - 1000 <= 200:
            await ph.build(sources=src)
            clock["t"] += 15
    asyncio.run(run())
    assert begun == [0, 165]                # given up past 120 s (the build at 135), 20 s later again


def test_a_database_read_is_still_stopped_at_the_limit(monkeypatch, clock):
    """It holds a pool connection: running on would keep it from everyone else."""
    monkeypatch.setattr(ph, "SOURCE_TIMEOUT_S", 0.02)
    ended = []

    async def run():
        async def breadth():
            try:
                await asyncio.sleep(30)
            finally:
                ended.append("gave it back")
        await ph.build(sources={"index_strip": _strip, "breadth": breadth})
        assert ended == ["gave it back"]
    asyncio.run(run())
    assert not ph._running
    assert ph.LET_FINISH == ("premium",)


# ── an answer that has nothing in it ─────────────────────────────────────────────────────────

def test_an_empty_fear_price_answer_is_a_failure_and_not_held_for_an_hour(monkeypatch, clock):
    from api import fear_price
    answers = [{"live": True, "error": "NoSeries", "gaps": []},
               {"live": True, "headline": "CHEAP", "gaps": [], "curve": {}}]

    async def get():
        return answers.pop(0)
    monkeypatch.setattr(fear_price, "get_fear_price", get)
    premium = ph._sources()["premium"]
    first = asyncio.run(ph.build(sources={"index_strip": _strip, "premium": premium}))
    assert first["calls"]["premium"] == {"state": ph.NO_READING, "reason": "premium: NoSeries"}
    clock["t"] += 30
    again = asyncio.run(ph.build(sources={"index_strip": _strip, "premium": premium}))
    assert again["calls"]["premium"]["word"] == "CHEAP"


def test_a_download_that_raises_waits_five_minutes_like_an_empty_one(monkeypatch):
    """The quick tries must not reach Yahoo: fear_price holds them off."""
    from api import fear_price as f
    f.reset_hold_for_tests()
    asked = []

    def boom():
        asked.append(1)
        raise RuntimeError("Too Many Requests")
    monkeypatch.setattr(f, "_series", boom)
    t0 = dt.datetime(2026, 12, 24, 20, 38, tzinfo=dt.timezone.utc)

    async def go():
        with pytest.raises(RuntimeError):
            await f.held_series(t0)
        for s in (20, 60, 140, 299):
            assert await f.held_series(t0 + dt.timedelta(seconds=s)) == {}
        assert len(asked) == 1
        with pytest.raises(RuntimeError):
            await f.held_series(t0 + dt.timedelta(seconds=f.FAIL_RETRY_S))
        assert len(asked) == 2
    asyncio.run(go())
    f.reset_hold_for_tests()
