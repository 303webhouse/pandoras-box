"""R-IV.1661(f)1-2: one walk that finds the same routes on the old FastAPI and on the new one.

The live server installs the newest FastAPI, the tests here run 0.109. Until 0.136 an included
router's routes were copied into `app.routes`; since 0.137 the router is one entry there and
fastapi.routing.iter_route_contexts goes into it. The stand-ins below have the new layout's shape.
"""
import re
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.responses import FileResponse
from starlette.routing import Route

from tests._routes import app_routes
from utils import read_guard
from utils.route_walk import all_routes, full_template, real_route


def _small_app():
    app, r = FastAPI(), APIRouter(prefix="/thing")

    @r.get("/{thing_id}")
    def one(thing_id: str):
        return {}

    @r.post("")
    def make():
        return {}

    @app.get("/page", response_class=FileResponse)
    def page():
        return "x"
    app.include_router(r, prefix="/api")
    return app


def test_the_walk_goes_into_an_included_router():
    """True on either FastAPI: this is the check to run on the live server's version."""
    paths = {(r.path, m) for r in all_routes(_small_app()) for m in (getattr(r, "methods", None) or ())}
    assert {("/api/thing/{thing_id}", "GET"), ("/api/thing", "POST"), ("/page", "GET")} <= paths


def test_the_whole_app_has_its_routes_on_either_fastapi(client):
    found = app_routes(client.app)
    paths = {getattr(r, "path", "") for r in found}
    assert len(found) > 300
    assert {"/health", "/api/v2/positions", "/api/phone/home", "/app"} <= paths
    from fastapi.routing import APIRoute
    assert sum(1 for r in found if isinstance(real_route(r), APIRoute) and hasattr(r, "dependant")) > 300


def test_a_walk_that_finds_too_few_fails_instead_of_passing():
    with pytest.raises(AssertionError, match="not seeing the included routers"):
        app_routes(_small_app())


# ── the new layout, by stand-ins ─────────────────────────────────────────────────────────────

class _Included:
    """What 0.137 puts in app.routes for an included router: no path, no methods, no routes."""

    def __init__(self, prefix, routes):
        self.prefix, self.inner = prefix, routes


def _context(route, prefix=""):
    path = prefix + route.path
    return SimpleNamespace(original_route=route, path=path, methods=route.methods, endpoint=route.endpoint,
                           response_class=getattr(route, "response_class", None),
                           path_regex=re.compile("^" + re.escape(path) + "$"))


def _iter(routes):
    for r in routes:
        if isinstance(r, _Included):
            for x in r.inner:
                yield _context(x, r.prefix)
        else:
            yield _context(r)


@pytest.fixture
def new_layout(monkeypatch):
    import fastapi.routing
    monkeypatch.setattr(fastapi.routing, "iter_route_contexts", _iter, raising=False)
    router = APIRouter()
    router.add_api_route("/deep/page", lambda: "x", methods=["GET"], response_class=FileResponse)
    router.add_api_route("/cash-flows", lambda: {}, methods=["GET"])
    plain = Route("/plain", lambda request: None)
    return SimpleNamespace(routes=[plain, _Included("/api/more", list(router.routes))])


def test_on_the_new_layout_the_inner_routes_come_with_their_full_path(new_layout):
    assert [r.path for r in all_routes(new_layout)] == ["/plain", "/api/more/deep/page", "/api/more/cash-flows"]
    assert all(real_route(r) is r.original_route for r in all_routes(new_layout))


def test_the_read_guard_knows_a_page_inside_an_included_router(new_layout):
    shells = read_guard.shell_patterns(new_layout)
    assert [bool(rx.match("/api/more/deep/page")) for rx in shells] == [True]
    assert not any(rx.match("/api/more/cash-flows") for rx in shells)


# ── the label of a counted read ──────────────────────────────────────────────────────────────

def _own(path):
    r = APIRouter()
    r.add_api_route(path, lambda: {}, methods=["GET"])
    return r.routes[0]


@pytest.mark.parametrize("own, path, want", [
    ("/api/v2/positions/{position_id}", "/api/v2/positions/77", "/api/v2/positions/{position_id}"),   # old: whole
    ("/v2/positions/{position_id}", "/api/v2/positions/77", "/api/v2/positions/{position_id}"),       # new: its own part
    ("/cash-flows", "/api/analytics/cash-flows", "/api/analytics/cash-flows"),
    ("/cash-flows", "/api/portfolio/cash-flows", "/api/portfolio/cash-flows"),
    ("/{ticker}", "/api/hydra/SPY", "/api/hydra/{ticker}"),
    ("/health", "/health", "/health"),
    ("/elsewhere", "/api/nothing/like/it", "/elsewhere"),
])
def test_a_label_has_the_whole_template(own, path, want):
    assert full_template(_own(own), path) == want
    assert read_guard.route_label({"route": _own(own), "path": path}, 200) == want


def test_two_routes_with_the_same_own_part_are_two_labels():
    """On the live server both were counted as "/cash-flows"."""
    labels = {read_guard.route_label({"route": _own("/cash-flows"), "path": p}, 401)
              for p in ("/api/analytics/cash-flows", "/api/portfolio/cash-flows")}
    assert len(labels) == 2


def test_a_real_request_is_labelled_with_the_prefix():
    """Through a real app: on either FastAPI the label is the full template."""
    from fastapi.testclient import TestClient
    app, seen = _small_app(), {}

    class Look:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            await self.app(scope, receive, send)
            if scope["type"] == "http":
                seen["label"] = read_guard.route_label(scope, 200)
    app.add_middleware(Look)
    assert TestClient(app).get("/api/thing/12").status_code == 200
    assert seen["label"] == "/api/thing/{thing_id}"


def test_no_test_walks_the_list_itself():
    """A new test that reads `app.routes` directly would pass by finding nothing on a newer FastAPI."""
    import ast
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    bad = []
    for name in sorted(os.listdir(here)):
        if not (name.startswith("test_") and name.endswith(".py")):
            continue
        with open(os.path.join(here, name), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and n.attr == "routes":
                base = n.value
                last = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
                if last == "app":
                    bad.append("%s:%d" % (name, n.lineno))
    assert not bad, "walk with tests/_routes.py instead: %s" % bad
