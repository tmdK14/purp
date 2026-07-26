"""Shared ``Cache-Control`` dependency for every public (unauthenticated) GET.

Applied once, at ``public_router`` construction in ``app/v1/public_routes.py``
(``APIRouter(..., dependencies=[Depends(public_cache_headers())])``), so
every current *and future* route added to that router picks up the header
automatically -- a route can't accidentally opt out by forgetting to wire a
per-endpoint dependency. See ``app/tests/test_v1_public_cache.py`` for the
enumeration test that walks ``public_router.routes`` to prove this.

Task A7 scope note -- error responses: this is a FastAPI dependency, which
runs (and can mutate the shared per-request ``Response`` object) *before*
the endpoint body executes. When an endpoint raises (e.g. ``V1Error`` for a
404), FastAPI's registered exception handler
(``app/v1/errors.py::error_response``) builds a brand-new ``JSONResponse``
from scratch -- it never sees or copies headers from the ``Response``
object this dependency wrote to. That means error responses from public
routes are, structurally, never cached by this mechanism: there is no
"set the header conditionally" branch to write, and reaching for ASGI
middleware just to force a `Cache-Control` onto exception responses would
add real complexity for a case (404 storms) that CDNs/edges typically
handle with their own negative-caching config instead. Decision: leave
error responses uncached here and document why, rather than build that
middleware.
"""
from __future__ import annotations

from fastapi import Response


def public_cache_headers(max_age: int = 30, swr: int = 60):
    """Build a dependency that stamps the standard public-read cache headers.

    ``Cache-Control: public, max-age=<max_age>, stale-while-revalidate=<swr>``
    plus ``Vary: Accept-Encoding`` (responses never vary on auth/cookies here
    -- these are unauthenticated routes -- but they do vary on whether the
    client/edge negotiated compression).
    """

    def _public_cache_headers_dependency(response: Response) -> None:
        response.headers["Cache-Control"] = (
            f"public, max-age={max_age}, stale-while-revalidate={swr}"
        )
        response.headers["Vary"] = "Accept-Encoding"

    return _public_cache_headers_dependency
