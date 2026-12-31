"""R-IV.1658(c): a Yahoo refusal that newer yfinance versions no longer name still starts the back-off,
and /health says which yfinance version runs. Made-up frames; no network."""
import types
from datetime import datetime, timedelta, timezone
from importlib import metadata

import pandas as pd
import pytest

import build_identity
from stable_engine import ext_hours as eh

NOW = datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)            # a Wednesday, the regular session


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    eh.note_clear()
    monkeypatch.setattr(eh, "_levels", {})
    monkeypatch.setattr(eh, "_credit", {})
    monkeypatch.setattr(eh, "_held", {"session": None, "read_at": None, "bars": {}})
    monkeypatch.setattr(eh, "night_reads", lambda session, now: {})
    yield
    eh.note_clear()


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


def test_nothing_the_hub_asks_yahoo_for_is_a_cme_future():
    """Yahoo closed those on 2026-12-29 (R-IV.1690): an answer without them would hold everything else back
    as a refusal, as on the night of 12-31. Copper is one more that has no fund here."""
    import re
    from pathlib import Path
    root, found = Path(eh.__file__).resolve().parents[1], []
    for p in root.rglob("*.py"):
        if "tests" not in p.relative_to(root).parts:
            code = "\n".join(line.split("#")[0] for line in p.read_text(encoding="utf-8-sig").splitlines())
            found += [(p.name, m) for m in re.findall(r"""["']([A-Z0-9]{1,4}=F)["']""", code)]
    assert found == []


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


def test_every_read_behind_the_rule_asks_for_at_least_five_days():
    """The rule rests on it. Yahoo's one-day range is empty while a symbol's day turns, and that is no
    refusal; dollar-yen's read (R-IV.1674) asked for one day until R-IV.1680."""
    import ast
    from pathlib import Path
    root, short, seen = Path(eh.__file__).resolve().parents[1], {"1d", "2d", "3d", "4d"}, []
    for p in root.rglob("*.py"):
        if "tests" in p.relative_to(root).parts or "_download(" not in (text := p.read_text(encoding="utf-8-sig")):
            continue
        for n in ast.walk(ast.parse(text)):
            if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", None)) == "_download":
                kw = {k.arg: getattr(k.value, "value", "?") for k in n.keywords}
                seen.append((p.name, n.lineno, "start" in kw or (kw.get("period") or "1d") not in short))
    assert len(seen) >= 7 and all(ok for _, _, ok in seen), seen


def test_a_quiet_sunday_evening_for_the_yen_does_not_hold_the_futures_back():
    from stable_engine import rare_moves as ra
    sunday, friday = datetime(2027, 1, 3, 22, 5, tzinfo=timezone.utc), datetime(2027, 1, 1, 21, 55, tzinfo=timezone.utc)

    class Turning(YF):
        def download(self, syms, **kw):                             # Yahoo's day has turned, no bar of the new one yet
            return pd.DataFrame() if kw["period"] == "1d" else super().download(syms)
    ra.reset_for_tests()
    try:
        assert ra.fetch_yen(sunday, Turning(1, end=friday)) and ra._yen["now"]["bar_ts"] == friday
        assert not eh.backoff_active(sunday + timedelta(minutes=1))
    finally:
        ra.reset_for_tests()


def test_a_refused_daily_read_does_not_replace_the_held_one(monkeypatch):
    monkeypatch.setattr(eh, "_daily_cache", {"session": None, "frame": "held", "fetched_at": None})
    night = datetime(2026, 12, 24, 0, 0, tzinfo=timezone.utc)                         # 7 PM ET

    class Daily(YF):
        def download(self, syms, **kw):
            self.good = 1 if kw["interval"] == "1d" else 99
            return super().download(syms)
    monkeypatch.setattr(eh, "_daily_close", lambda frame, sym, session: None)        # "held" is no frame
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
