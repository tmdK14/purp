"""Thin async REST client for Robinhood Chain Lighter reads (Plan 2).

Read-only. It performs GETs, maps transport/HTTP failures to the typed errors
in :mod:`errors`, and returns parsed JSON. It holds no credential: an optional
bearer token (obtained via a ReadAuthPort by the gateway) may be attached per
request for authenticated reads. It never signs or submits anything.

The underlying ``httpx.AsyncClient`` is injected so tests drive it with
``httpx.MockTransport`` over the sanitized fixtures — no network.
"""
from __future__ import annotations

from typing import Any

import httpx

from .errors import (
    LighterMalformedResponse,
    LighterRateLimited,
    LighterTemporaryOutage,
    classify_business_error,
)


class LighterReadClient:
    """GET-only client returning decoded JSON or raising a typed error."""

    def __init__(self, *, base_url: str, http: httpx.AsyncClient) -> None:
        self._base_url = base_url.rstrip("/")
        self._http = http

    async def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        auth_token: str | None = None,
        api_prefix: bool = True,
    ) -> dict:
        # Most reads live under /api/v1/; a few (e.g. /info) do not. api_prefix
        # is opt-out so callers stay explicit and no endpoint is ever guessed.
        if api_prefix:
            url = f"{self._base_url}/api/v1/{path.lstrip('/')}"
        else:
            url = f"{self._base_url}/{path.lstrip('/')}"
        headers = {"Authorization": auth_token} if auth_token else None
        try:
            response = await self._http.get(url, params=params, headers=headers)
        except httpx.TimeoutException as exc:
            raise LighterTemporaryOutage(f"timeout calling {path}") from exc
        except httpx.TransportError as exc:
            raise LighterTemporaryOutage(f"transport error calling {path}: {exc}") from exc

        if response.status_code == 429:
            raise LighterRateLimited(
                "rate limited", retry_after=_retry_after(response)
            )
        if response.status_code >= 500:
            raise LighterTemporaryOutage(
                f"venue returned {response.status_code} for {path}"
            )
        if response.status_code >= 400:
            raise LighterTemporaryOutage(
                f"venue returned {response.status_code} for {path}"
            )

        try:
            body = response.json()
        except (ValueError, TypeError) as exc:
            raise LighterMalformedResponse(f"non-JSON response for {path}") from exc
        if not isinstance(body, dict):
            raise LighterMalformedResponse(f"unexpected JSON shape for {path}")

        # Lighter returns a numeric `code`; 200 is success, anything else is a
        # business (AppErr) rejection even though the HTTP status may be 200.
        code = body.get("code")
        if code is not None and code != 200:
            raise classify_business_error(int(code), str(body.get("message", "")))
        return body


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None
