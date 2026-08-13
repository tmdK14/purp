"""HTTP surface for the emergency gateway.

The ONLY externally reachable emergency surface. It is deliberately tiny: a
single POST that forwards one of the four allowed operations to the private
emergency controller, plus an unauthenticated liveness probe.

Everything substantive lives in :mod:`app.gateway` (operation allowlist, auth,
replay nonce, rate limit) -- this module only adapts HTTP to that core and maps
:class:`~app.gateway.GatewayError` codes onto status codes. It holds no
credential, signs nothing, and never touches the venue.

Error responses carry the sanitized gateway error CODE only; a controller
failure is reported as ``CONTROLLER_UNAVAILABLE`` with no internal detail, so a
caller can never probe the private boundary through error text.
"""
from __future__ import annotations

import time
from typing import Any, Mapping

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.gateway import GatewayError, EmergencyGateway, parse_gateway_request

#: GatewayError.code -> HTTP status. Anything unmapped is a 400 (a malformed or
#: unsupported request), never a 500 that would imply an internal fault.
_STATUS_BY_CODE: dict[str, int] = {
    "UNAUTHENTICATED": 401,
    "REPLAYED": 409,
    "EXPIRED": 400,
    "RATE_LIMITED": 429,
    "UNSUPPORTED_OPERATION": 400,
    "UNKNOWN_FIELD": 400,
    "INVALID_REQUEST": 400,
    "CONTROLLER_UNAVAILABLE": 503,
}


def _error_response(err: GatewayError) -> JSONResponse:
    """Sanitized error body: the stable code only, never internal detail."""
    return JSONResponse(
        status_code=_STATUS_BY_CODE.get(err.code, 400),
        content={"error": err.code},
    )


def build_app(
    *,
    gateway: EmergencyGateway,
    now: Any = None,
) -> FastAPI:
    """Build the gateway's HTTP app around an already-constructed gateway.

    ``gateway`` is injected so the deployment wires the real controller client,
    auth token, and durable nonce store, while tests drive fakes. ``now`` is an
    injectable clock (seconds, float) for deterministic expiry/rate-limit tests.
    """
    clock = now or time.time
    app = FastAPI(
        title="purp-emergency-gateway",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/health")
    def health() -> dict:
        """Unauthenticated liveness only -- reveals no agent or incident state."""
        return {"status": "ok", "service": "purp-emergency-gateway"}

    @app.post("/v1/emergency")
    async def emergency(request: Request) -> Any:
        # Body must be a JSON object; anything else is a malformed request and is
        # refused before it reaches the gateway core.
        try:
            payload: Mapping[str, Any] = await request.json()
        except Exception:  # noqa: BLE001 - malformed body, no detail echoed
            return JSONResponse(status_code=400, content={"error": "INVALID_REQUEST"})
        if not isinstance(payload, dict):
            return JSONResponse(status_code=400, content={"error": "INVALID_REQUEST"})

        try:
            parsed = parse_gateway_request(payload)
            result = gateway.handle(parsed, now=clock())
        except GatewayError as err:
            return _error_response(err)
        except Exception:  # noqa: BLE001 - never leak an unexpected internal error
            return JSONResponse(
                status_code=503, content={"error": "CONTROLLER_UNAVAILABLE"}
            )
        return {"ok": True, "result": result}

    return app


__all__ = ["build_app"]
