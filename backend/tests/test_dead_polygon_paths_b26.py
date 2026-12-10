"""R-IV.1614(c)2 -- build 26: the dead Polygon paths.

1. The watchlist price-alert loop is no longer started (or cancelled) by main.py's lifespan.
2. The hermes lightning card makes no Polygon read: no api.polygon.io URL and no POLYGON_API_KEY
   in hermes.py, and the card's price is None when it is inserted.
3. The two stale docstrings name the reader they really use (integrations.uw_api).
4. /health's build block carries `local_tz`: the process's zone names and its offset now.

Read by the parsed source (ast), so comments and prose cannot make a check pass or fail.
"""
from __future__ import annotations

import ast
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def _tree(rel: str) -> ast.AST:
    return ast.parse((BACKEND / rel).read_text(encoding="utf-8"))


def _names(tree):
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}


def _funcs(tree):
    return {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _strings(tree):
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def test_main_no_longer_starts_the_watchlist_price_alert_loop():
    t = _tree("main.py")
    assert "watchlist_price_alert_loop" not in _funcs(t)
    assert "watchlist_alert_task" not in _names(t)
    imported = {a.name for n in ast.walk(t) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert "check_watchlist_price_alerts" not in imported


def test_hermes_makes_no_polygon_read():
    t = _tree("webhooks/hermes.py")
    joined = "\n".join(_strings(t))
    assert "api.polygon.io" not in joined
    assert "POLYGON_API_KEY" not in joined


def test_the_lightning_card_price_is_empty_when_inserted():
    t = _tree("webhooks/hermes.py")
    assigns = [n for n in ast.walk(t) if isinstance(n, ast.Assign)
               and any(isinstance(x, ast.Name) and x.id == "current_price" for x in n.targets)]
    assert assigns, "current_price is no longer assigned"
    assert all(isinstance(a.value, ast.Constant) and a.value.value is None for a in assigns)
    inserts = [n for n in ast.walk(t) if isinstance(n, ast.Call) and any(
        isinstance(a, ast.Constant) and isinstance(a.value, str) and "INSERT INTO lightning_cards" in a.value
        for a in n.args)]
    assert inserts and any(isinstance(a, ast.Name) and a.id == "current_price" for a in inserts[0].args)


def test_the_two_docstrings_name_the_reader_they_use():
    rvol = ast.get_docstring(_funcs(_tree("bias_engine/composite.py"))["_fetch_rvol"])
    corr = ast.get_docstring(_funcs(_tree("analysis/correlation_monitor.py"))["fetch_close_series"])
    for doc in (rvol, corr):
        assert "uw_api" in doc
        assert "Uses Polygon" not in doc and "from Polygon." not in doc


def test_health_build_block_carries_local_tz():
    import build_identity
    b = build_identity.build_identity()
    tz = b["local_tz"]
    assert isinstance(tz["tzname"], list) and len(tz["tzname"]) == 2
    assert isinstance(tz["utc_offset_seconds"], int) and -14 * 3600 <= tz["utc_offset_seconds"] <= 14 * 3600


def test_local_tz_never_raises(monkeypatch):
    import build_identity

    class Boom:
        @property
        def tzname(self):
            raise RuntimeError("no zone")
    monkeypatch.setattr(build_identity, "time", Boom())
    tz = build_identity._local_tz()
    assert tz["tzname"] is None and tz["error"] == "RuntimeError"
