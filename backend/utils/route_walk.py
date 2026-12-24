"""Every route the app answers, with its full path, on the old FastAPI and on the new one (R-IV.1661(f)).

Up to 0.136 `app.include_router` copied each route into `app.routes`, so that list was the whole
table. Since 0.137 an included router is ONE entry there, and its routes are reached through
fastapi.routing.iter_route_contexts (0.137.2). Railway installs the newest release, our test setup
has 0.109: a walk over `app.routes` alone finds about 30 routes on the one and about 300 on the
other, and a check that finds nothing passes. Anything that walks the routes comes through here.
"""
from typing import Any, List, Optional


def all_routes(app) -> List[Any]:
    """The app's routes, those of included routers too. On the new FastAPI each is a RouteContext:
    `.path`, `.methods`, `.endpoint`, and by delegation `.dependant`, `.path_regex` and
    `.response_class` are the effective ones, prefix and include-level dependencies counted in."""
    routes = list(getattr(app, "routes", None) or ())
    try:
        from fastapi.routing import iter_route_contexts
    except ImportError:
        return routes
    return list(iter_route_contexts(routes))


def real_route(route) -> Any:
    """The route object itself, for an isinstance check: a RouteContext only stands in for it."""
    return getattr(route, "original_route", None) or route


def full_template(route, path: str) -> Optional[str]:
    """The template of the route that served `path`, prefix included.

    Since 0.137 the route a request matched is the router's own and knows only its own part:
    "/cash-flows" for /api/analytics/cash-flows and for /api/portfolio/cash-flows alike. What the
    request's path has in front of that part is put back."""
    own = getattr(route, "path", None)
    if not own:
        return None
    rx = getattr(route, "path_regex", None)
    if rx is None or rx.match(path):
        return own
    for i, ch in enumerate(path):
        if i and ch == "/" and rx.match(path[i:]):
            return path[:i] + own
    return own
