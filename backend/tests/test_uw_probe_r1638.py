"""R-IV.1638(j) -- the one-shot vendor probe. The vendor call is mocked everywhere: nothing here
touches a network, a key, or a database."""
import asyncio
import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from jobs import uw_probe_r1638 as pr
from jobs import job_runs as jr

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 28, 10, 0, tzinfo=ET)


class FakeJobRuns:
    """In-memory stand-in for job_runs: start_run / finish_run / the guard."""
    def __init__(self, existing=None):
        self.rows = list(existing or [])
        self.finished = None

    async def start(self, name, session_date):
        self.rows.append({"name": name, "status": "running"})
        return len(self.rows)

    async def finish(self, run_id, status, rows_touched=None, skip_reason=None, error=None,
                     detail=None):
        self.rows[run_id - 1]["status"] = status
        self.finished = {"status": status, "rows": rows_touched, "skip": skip_reason,
                         "error": error, "detail": detail}

    async def guard(self):
        return any(r["status"] != "skipped" for r in self.rows)


@pytest.fixture
def env(monkeypatch):
    fake = FakeJobRuns()
    monkeypatch.setattr(jr, "start_run", fake.start)
    monkeypatch.setattr(jr, "finish_run", fake.finish)
    monkeypatch.setattr(pr, "_already_ran", fake.guard)
    monkeypatch.setattr(pr, "PAUSE_BETWEEN_CALLS_S", 0)
    calls = []
    answers = {}

    async def fake_request(path, params=None, caller="untagged", status_out=None):
        calls.append({"path": path, "params": params, "caller": caller})
        a = answers.get(path, (200, {"data": [1, 2, 3]}))
        if status_out is not None and a[0] is not None:
            status_out["status"] = a[0]
        return a[1]

    from integrations import uw_api
    monkeypatch.setattr(uw_api, "_uw_request", fake_request)
    return fake, calls, answers


def run(coro):
    return asyncio.run(coro)


def test_seven_calls_all_tagged_and_within_the_cap(env):
    fake, calls, _ = env
    res = run(pr.run_probe(NOW))
    assert res["ran"] and res["status"] == "ok"
    assert len(calls) == 7 <= pr.MAX_CALLS == 8
    assert {c["caller"] for c in calls} == {"uw_probe_r1638"}
    paths = [c["path"] for c in calls]
    assert paths == ["/api/market/top-net-impact", "/api/market/oi-change",
                     "/api/market/Technology/sector-tide", "/api/net-flow/expiry",
                     "/api/stock/SPY/historical-risk-reversal-skew",
                     "/api/stock/SPY/greek-flow", "/api/stock/SPY/spot-exposures/strike"]
    skew = calls[4]["params"]
    assert skew["delta"] == "25" and date.fromisoformat(skew["expiry"]) > NOW.date()


def test_only_status_and_row_count_are_recorded(env):
    fake, _, answers = env
    answers["/api/market/oi-change"] = (403, None)
    answers["/api/net-flow/expiry"] = (200, {"data": {"a": 1}, "secret_body": "SHOULD-NOT-APPEAR"})
    answers["/api/stock/SPY/greek-flow"] = (200, [{"x": 1}] * 5)
    run(pr.run_probe(NOW))
    d = fake.finished["detail"]
    assert set(d) == {"top_net_impact", "oi_change", "sector_tide", "net_flow_expiry",
                      "historical_risk_reversal_skew", "greek_flow", "spot_exposures_strike"}
    for v in d.values():
        assert set(v) == {"status", "rows"}
    assert d["oi_change"] == {"status": 403, "rows": None}
    assert d["net_flow_expiry"] == {"status": 200, "rows": 1}
    assert d["greek_flow"] == {"status": 200, "rows": 5}
    assert "SHOULD-NOT-APPEAR" not in json.dumps(fake.finished)


def test_runs_once_ever(env):
    fake, calls, _ = env
    assert run(pr.run_probe(NOW))["ran"]
    n = len(calls)
    again = run(pr.run_probe(NOW))
    assert again == {"ran": False, "reason": "already ran"}
    assert len(calls) == n


def test_a_crashed_run_still_blocks_a_second_and_an_unreadable_guard_does_not_run(env, monkeypatch):
    fake, calls, _ = env
    fake.rows.append({"name": pr.JOB_NAME, "status": "running"})   # a run that never finished
    assert run(pr.run_probe(NOW))["reason"] == "already ran"

    async def unreadable():
        return None
    monkeypatch.setattr(pr, "_already_ran", unreadable)
    assert run(pr.run_probe(NOW))["reason"] == "job_runs unreadable"
    assert calls == []


def test_a_pass_that_reached_no_vendor_is_skipped_and_does_not_block(env):
    fake, calls, answers = env
    for _n, path, _p in pr.ENDPOINTS:
        answers[path] = (None, None)              # governor / no key: no HTTP, no status
    res = run(pr.run_probe(NOW))
    assert res["status"] == "skipped"
    assert all(v == {"status": None, "rows": None} for v in fake.finished["detail"].values())
    assert run(pr.run_probe(NOW))["ran"] is True   # nothing was spent, so it may try again


def test_partial_when_some_calls_never_left(env):
    fake, _, answers = env
    answers["/api/market/oi-change"] = (None, None)
    res = run(pr.run_probe(NOW))
    assert res["status"] == "partial" and fake.finished["rows"] == 6


def test_an_exception_in_one_call_does_not_stop_the_rest(env, monkeypatch):
    fake, calls, _ = env
    from integrations import uw_api
    real = uw_api._uw_request

    async def boom(path, params=None, caller="untagged", status_out=None):
        if path.endswith("oi-change"):
            raise RuntimeError("secret-looking text")
        return await real(path, params, caller, status_out)
    monkeypatch.setattr(uw_api, "_uw_request", boom)
    res = run(pr.run_probe(NOW))
    assert fake.finished["detail"]["oi_change"] == {"status": None, "rows": None}
    assert fake.finished["detail"]["greek_flow"]["status"] == 200
    assert "secret-looking" not in json.dumps(fake.finished)


def test_row_count_shapes():
    assert pr.row_count([1, 2]) == 2
    assert pr.row_count({"data": [1, 2, 3]}) == 3
    assert pr.row_count({"data": {"k": 1}}) == 1
    assert pr.row_count({"data": []}) == 0
    assert pr.row_count(None) is None and pr.row_count("x") is None and pr.row_count({}) is None


def test_expiry_is_a_trading_friday_a_week_out():
    d = pr.probe_expiry(date(2026, 12, 23))      # +7 -> Wed 12-30 -> Fri 01-01 is a holiday -> Thu
    assert d == date(2026, 12, 31)
    assert pr.probe_expiry(date(2026, 12, 28)) == date(2027, 1, 8)


def test_governor_registration_is_a_reserve_background_tag_with_off_hours_quota():
    from integrations import uw_governor as g
    assert g.FOREIGN_RESERVE_QUOTAS[pr.CALLER_TAG] == (8, g.TIER_BACKGROUND)
    assert pr.CALLER_TAG not in g.QUOTAS
    assert g.OFF_HOURS_FACTOR_BY_CALLER[pr.CALLER_TAG] == 1.0
    sunday = datetime(2026, 12, 27, 3, 0, tzinfo=ET)
    assert g.effective_quota(pr.CALLER_TAG, sunday) == (8, g.TIER_BACKGROUND)
    assert jr.JOB_UW_PROBE == pr.JOB_NAME


def test_no_body_or_key_can_reach_a_log_line():
    import inspect
    src = inspect.getsource(pr)
    assert "UW_API_KEY" not in src and "Authorization" not in src
    assert ".text" not in src and ".json()" not in src


# ── the real _uw_request, httpx mocked: status_out records the code and means one attempt ──
class _Resp:
    def __init__(self, code, body=None):
        self.status_code, self._b, self.text, self.headers = code, body, "BODY", {}

    def json(self):
        return self._b


def _patch_transport(monkeypatch, codes):
    from integrations import uw_api
    seen = []

    class Client:
        def __init__(self, *a, **k): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url, headers=None, params=None):
            seen.append(url)
            c = codes.pop(0)
            if isinstance(c, Exception):
                raise c
            return _Resp(c, {"data": [1]})

    async def noop(*a, **k): return None
    monkeypatch.setattr(uw_api, "UW_API_KEY", "test-key-not-real")
    monkeypatch.setattr(uw_api.httpx, "AsyncClient", Client)
    for n in ("_governor_precheck", "_consume_token", "increment_daily_counter",
              "_capture_quota_headers"):
        monkeypatch.setattr(uw_api, n, noop)
    monkeypatch.setattr(uw_api, "_circuit_breaker_open", lambda: False)
    monkeypatch.setattr(uw_api, "_record_success", lambda: None)
    monkeypatch.setattr(uw_api, "_record_failure", lambda: None)
    return uw_api, seen


@pytest.mark.parametrize("code", [200, 403, 404, 500])
def test_uw_request_status_out_records_the_code(monkeypatch, code):
    uw_api, seen = _patch_transport(monkeypatch, [code])
    out = {}
    res = run(uw_api._uw_request("/api/x", caller="uw_probe_r1638", status_out=out))
    assert out == {"status": code} and len(seen) == 1
    assert (res is not None) == (code == 200)


def test_uw_request_status_out_never_retries(monkeypatch):
    uw_api, seen = _patch_transport(monkeypatch, [RuntimeError("down"), 200, 200])
    out = {}
    assert run(uw_api._uw_request("/api/x", status_out=out)) is None
    assert out == {} and len(seen) == 1
    # without status_out the old retry behaviour is unchanged
    uw_api, seen = _patch_transport(monkeypatch, [RuntimeError("down"), 200])
    _real_sleep = asyncio.sleep

    async def _fast(_s):
        await _real_sleep(0)
    monkeypatch.setattr(uw_api.asyncio, "sleep", _fast)
    assert run(uw_api._uw_request("/api/x")) == {"data": [1]} and len(seen) == 2
