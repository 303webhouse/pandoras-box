"""R-IV.1656(b): no route that asks for no sign-in serves what Nick holds, and the list of routes is not published.

The read guard's audit (R-IV.1653(e)3) found four open calendar routes that marked the names he held.
This walks every GET route the app has registered. For each that does not ask for the key or a
session it follows the code the route can reach, functions of this repo, four calls deep, and fails if
any of it names one of the private fields or reads a table of the book. A route that passes private
rows through chronos._rows_for is allowed: that function is what drops them for a stranger.
"""
import ast
import inspect
import os
import re
import sys
import textwrap
from functools import lru_cache

import pytest

BACKEND = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEPTH = 4

TABLES = re.compile(
    r"\b(?:FROM|JOIN|UPDATE|INTO)\s+(unified_positions|open_positions|positions|options_positions|"
    r"closed_positions|position_\w+|account_balances|cash_flows|trades|portfolio_\w+|stop_events|phone_plan|"
    r"close_attempts|book_daily|correlated_risk_daily|b2_cut_verdicts)\b", re.I)
FIELDS = re.compile(r"\b(in_position_book|position_overlap_details|in_watchlist|book_impact)\b")
RAW_CALENDAR = re.compile(r"SELECT\s+\*\s+FROM\s+(earnings_calendar)\b", re.I)

#: Open routes the walk may pass by, each with a reason a reader can check. There are none, and
#: test_auth.py's older walk (R-IV.503(b), three calls deep, tables only) has none either.
#: test_every_exception_is_still_needed takes off any that stops being true.
EXCEPTIONS: dict = {}

#: These routes serve what a background task has built, so the walk from the route does not reach the
#: reads. The whole of each module is held to the same rule (R-IV.1656(f)).
BUILT_IN_THE_BACKGROUND = (
    "stable_engine.phone_home", "stable_engine.phone_screens", "stable_engine.phone_daily",
    "stable_engine.phone_market", "stable_engine.phone_calls_daily", "services.read_only.phone_vol",
    "stable_engine.phone_volume", "stable_engine.rare_moves", "services.read_only.report_moves",
)


def _asks_for_sign_in(dependant) -> bool:
    from utils.pivot_auth import require_api_key
    return dependant.call is require_api_key or any(_asks_for_sign_in(d) for d in dependant.dependencies)


def _get_routes():
    """Call it from a test that takes conftest's `client`: that fixture is what may import main first."""
    from fastapi.routing import APIRoute
    from main import app
    from tests._routes import app_routes, real_route
    return [r for r in app_routes(app) if isinstance(real_route(r), APIRoute) and r.methods & {"GET", "HEAD"}]


@lru_cache(maxsize=None)
def _tree(func):
    try:
        path = inspect.getsourcefile(func) or ""
        if not os.path.normcase(os.path.abspath(path)).startswith(BACKEND):
            return None
        return ast.parse(textwrap.dedent(inspect.getsource(func)))
    except (OSError, SyntaxError, TypeError):
        return None


def _names_in_reach(func, tree) -> dict:
    env = dict(func.__globals__)
    for n in ast.walk(tree):                                # imports inside the function count too
        if isinstance(n, ast.ImportFrom) and n.module:
            mod = n.module if not n.level else func.__module__.rsplit(".", n.level)[0] + "." + n.module
            for a in n.names:
                v = getattr(sys.modules.get(mod), a.name, None) or sys.modules.get(mod + "." + a.name)
                if v is not None:
                    env[a.asname or a.name] = v
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.name in sys.modules:
                    env[a.asname or a.name.split(".")[0]] = sys.modules[a.name if a.asname else a.name.split(".")[0]]
    return env


def _reached(endpoint):
    """[(function, its tree)] from the endpoint down, functions of this repo only."""
    seen, todo, out = set(), [(endpoint, 0)], []
    while todo:
        f, depth = todo.pop()
        f = inspect.unwrap(f) if callable(f) else f
        if not inspect.isfunction(f) or f in seen:
            continue
        seen.add(f)
        tree = _tree(f)
        if tree is None:
            continue
        out.append((f, tree))
        if depth >= DEPTH:
            continue
        env = _names_in_reach(f, tree)
        for n in ast.walk(tree):
            v = None
            if isinstance(n, ast.Name):
                v = env.get(n.id)
            elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in env:
                v = getattr(env[n.value.id], n.attr, None)
            if inspect.isfunction(v):
                todo.append((v, depth + 1))
    return out


def _texts(tree, env):
    """String constants that are not docstrings, and module-level strings used by name (SQL constants)."""
    doc = {id(n.body[0].value) for n in ast.walk(tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)) and n.body
           and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc:
            yield n.value
        elif isinstance(n, ast.Name) and isinstance(env.get(n.id), str):
            yield env[n.id]


def _book_in(text):
    text = re.sub(r"--[^\n]*", "", text)
    return {m.group(1).lower() for rx in (TABLES, FIELDS, RAW_CALENDAR) for m in rx.finditer(text)}


def _book_reached(endpoint):
    from api import chronos
    reached = _reached(endpoint)
    found = {}
    for f, tree in reached:
        for t in _texts(tree, f.__globals__):
            for hit in _book_in(t):
                found.setdefault(hit, "%s.%s" % (f.__module__, f.__name__))
    if any(f is chronos._rows_for for f, _ in reached):
        found = {k: v for k, v in found.items() if not v.startswith("api.chronos.")}
    return found


def test_the_walk_sees_the_book_where_it_is(client):
    """Without this the test below could pass by finding nothing at all."""
    gated = {r.path: _book_reached(r.endpoint) for r in _get_routes() if _asks_for_sign_in(r.dependant)}
    assert len(gated) > 30
    assert "unified_positions" in gated["/api/v2/positions"]
    assert "in_position_book" in str(inspect.getsource(sys.modules["api.chronos"].get_book_impact))
    assert sum(1 for hits in gated.values() if hits) > 10


def test_no_open_route_reaches_the_book(client):
    opened = [r for r in _get_routes() if not _asks_for_sign_in(r.dependant)]
    assert len(opened) > 100, "the walk found too few open routes to mean anything"
    bad = {r.path: hits for r in opened if r.path not in EXCEPTIONS
           for hits in [_book_reached(r.endpoint)] if hits}
    assert not bad, "open routes that can say what Nick holds:\n" + "\n".join(
        "  %s: %s" % (p, h) for p, h in sorted(bad.items()))


def test_every_exception_is_still_needed(client):
    opened = {r.path: r for r in _get_routes() if not _asks_for_sign_in(r.dependant)}
    for path in EXCEPTIONS:
        assert path in opened, path + " is gone or asks for sign-in now: take it off the list"
        assert _book_reached(opened[path].endpoint), path + " no longer reaches the book: take it off the list"


def test_with_tiered_routing_off_the_open_feed_is_empty_and_says_so(monkeypatch):
    """It used to go through the signed-in feed, which adds the position each name touches."""
    import asyncio

    import config
    from api import trade_ideas

    async def pool():
        return None

    monkeypatch.setattr(config, "ZEUS_TIERED_ROUTING_ENABLED", False)
    monkeypatch.setattr(trade_ideas, "get_postgres_client", pool)
    assert asyncio.run(trade_ideas.get_main_feed()) == {
        "feed_source": "pre_zeus", "banner": None, "groups": [], "total_groups": 0}


@pytest.mark.parametrize("name", BUILT_IN_THE_BACKGROUND)
def test_the_phones_open_screens_are_built_without_the_book(name):
    import importlib
    module = importlib.import_module(name)
    tree = ast.parse(inspect.getsource(module))
    hits = {h for t in _texts(tree, vars(module)) for h in _book_in(t)}
    assert not hits, "%s: %s" % (name, hits)


@pytest.mark.parametrize("path", ["/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect"])
def test_the_list_of_routes_is_not_published(client, path):
    assert client.get(path).status_code == 404


def test_the_list_still_exists_for_our_own_code(client):
    from main import app
    assert "/api/phone/home" in app.openapi()["paths"] and "/health" in {r.path for r in _get_routes()}
