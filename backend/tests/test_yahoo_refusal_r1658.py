"""R-IV.1658(c): a Yahoo refusal that newer yfinance versions no longer name still starts the back-off,
and /health says which yfinance version runs. Made-up frames; no network."""
import types
from datetime import datetime, timedelta, timezone
from importlib import metadata

import pandas as pd
import pytest

import build_identity
from stable_engine import ext_hours as eh
from stable_engine import futures_quote as fq

NOW = datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)            # a Wednesday, the regular session


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    eh.note_clear()
    fq.reset_for_tests()
    monkeypatch.setattr(eh, "_levels", {})
    monkeypatch.setattr(eh, "_credit", {})
    yield
    eh.note_clear()
    fq.reset_for_tests()


class YF:
    """As from 1.4.0: a refused symbol is an empty column, and shared._ERRORS stays empty."""

    def __init__(self, good, end=NOW - timedelta(minutes=15)):
        self.good, self.end, self.calls = good, end, 0
        self.shared = types.SimpleNamespace(_ERRORS={})

    def download(self, syms, **kw):
        self.calls += 1
        idx = pd.date_range(self.end - timedelta(days=2), self.end, freq="5min")
        out = {}
        for i, s in enumerate(syms):
            c = pd.Series(100.0 if i < self.good else float("nan"), index=idx)
            out[s] = pd.DataFrame({"Close": c, "High": c + 1, "Low": c - 1})
        return pd.concat(out, axis=1)


def test_fewer_than_half_the_symbols_is_a_refusal():
    syms = list("ABCDEFGHIJ")
    for good, limited in ((10, False), (5, False), (4, True), (0, True)):
        frame, got = eh._download(YF(good), syms)
        assert got is limited, good


def test_an_empty_answer_is_one_too_and_a_dead_line_is_not():
    class Empty(YF):
        def download(self, syms, **kw):
            return pd.DataFrame()

    class Down(YF):
        def download(self, syms, **kw):
            raise ConnectionError("no route")
    assert eh._download(Empty(0), ["A", "B"])[1] is True
    assert eh._download(Down(0), ["A", "B"]) == (None, False)


def test_a_reason_that_is_given_is_believed():
    """yfinance before 1.4.0 names it: "no data" is not a refusal, however many symbols it hits."""
    yf = YF(1)
    yf.shared._ERRORS = {"C": "YFPricesMissingError('no data')"}
    assert eh._download(yf, list("ABCDEF"))[1] is False


def test_a_refused_daily_read_does_not_replace_the_held_one(monkeypatch):
    monkeypatch.setattr(eh, "_etf_levels", {})
    monkeypatch.setattr(eh, "_daily_cache", {"session": None, "frame": "held", "fetched_at": None})
    night = datetime(2026, 12, 24, 2, 0, tzinfo=timezone.utc)                         # 9 PM ET, the ETFs are read too

    class Daily(YF):
        def download(self, syms, **kw):
            self.good = 1 if kw["interval"] == "1d" else 99
            return super().download(syms)
    eh.fetch(night, Daily(99, end=night - timedelta(minutes=15)))
    assert eh._daily_cache["frame"] == "held" and eh.backoff_active(night)


def test_one_symbol_alone_is_read_with_or_without_its_name_on_the_columns():
    frame = YF(1).download(["BTC-USD"])
    assert eh._answered(frame, ["BTC-USD"]) == 1 == eh._answered(frame["BTC-USD"], ["BTC-USD"])


def test_the_loop_keeps_what_it_holds_and_waits():
    first = eh.fetch(NOW, YF(99))
    assert first["rows"] and not eh.backoff_active(NOW)
    held = dict(eh._levels)
    yf = YF(3)
    out = eh.fetch(NOW + timedelta(minutes=6), yf)
    assert out["rows"] == [] and out["rate_limited"] is True and yf.calls == 1       # nothing for store() to write over
    assert eh._levels == held and eh.backoff_state()["level"] == 1
    eh.fetch(NOW + timedelta(minutes=12), yf)
    assert yf.calls == 1                                                             # held: not asked again yet
    eh.fetch(NOW + timedelta(minutes=19), YF(99))
    assert eh.backoff_state()["level"] == 0


def test_health_names_the_yfinance_version(client):
    assert client.get("/health").json()["libraries"] == {"yfinance": metadata.version("yfinance")}


def test_only_a_version_is_ever_served(monkeypatch):
    for v, want in (("1.9.0", "1.9.0"), ("0.2.59", "0.2.59"), ("1.9.0rc1", "1.9.0rc1"), ("C:/secret path", "malformed"), ("", "malformed")):
        monkeypatch.setattr(metadata, "version", lambda name, v=v: v)
        assert build_identity.library_versions() == {"yfinance": want}

    def gone(name):
        raise metadata.PackageNotFoundError(name)
    monkeypatch.setattr(metadata, "version", gone)
    assert build_identity.library_versions() == {"yfinance": None}
