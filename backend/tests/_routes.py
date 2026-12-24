"""The one way a test walks the app's routes (R-IV.1661(f)2).

`app.routes` lists the routes of an included router one by one only up to FastAPI 0.136. On a newer
one a walk over it finds about 30 of 300, and a test that looks for something wrong among them finds
nothing and passes. `app_routes` goes into included routers too, and fails when it finds too few.
"""
from utils.route_walk import all_routes, real_route    # noqa: F401 -- real_route: for isinstance checks

AT_LEAST = 100


def app_routes(app):
    """Every route of the whole application. For a small app made inside a test: all_routes(app)."""
    found = all_routes(app)
    assert len(found) >= AT_LEAST, (
        "the walk found only %d routes: it is not seeing the included routers" % len(found))
    return found
