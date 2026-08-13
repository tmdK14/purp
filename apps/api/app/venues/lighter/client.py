"""Thin async REST client for Robinhood Chain Lighter reads (Plan 2).

Read-only. It performs GETs, maps transport/HTTP failures to the typed errors
in :mod:`errors`, and returns parsed JSON. It holds no credential: an optional
bearer token (obtained via a ReadAuthPort by the gateway) may be attached per
request for authenticated reads. It never signs or submits anything.

The underlying ``httpx.AsyncClient`` is injected so tests drive it with
``httpx.MockTransport`` over the sanitized fixtures — no network.
"""
from __future__ import annotations

import asyncio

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

    def __init__(
        self,
        *,
        base_url: str,
        http: httpx.AsyncClient,
        rate_limit_retries: int = 0,
        sleep: Any = None,
    ) -> None:
        """``rate_limit_retries`` bounds how many times a rate-limited READ is
        retried before giving up.

        Defaults to 0 (raise immediately), preserving the behaviour every hot
        path and existing test relies on. One-shot operator flows -- onboarding
        and registration, which issue several reads in quick succession and are
        painful to restart -- opt in to a small number of retries. Only GETs are
        retried, so this can never re-send a state-changing request.
        """
        self._base_url = base_url.rstrip("/")
        self._http = http
        self._rate_limit_retries = max(0, int(rate_limit_retries))
        self._sleep = sleep or asyncio.sleep

    async def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        auth_token: str | None = None,
        api_prefix: bool = True,
    ) -> dict:
        """Read ``path``, retrying a rate-limited response up to
        ``rate_limit_retries`` times (honouring ``Retry-After`` when the venue
        supplies it, else exponential backoff)."""
        attempt = 0
        while True:
            try:
                return await self._get_once(
                    path, params=params, auth_token=auth_token, api_prefix=api_prefix
                )
            except LighterRateLimited as exc:
                if attempt >= self._rate_limit_retries:
                    raise
                delay = exc.retry_after if getattr(exc, "retry_after", None) else None
                await self._sleep(float(delay) if delay else min(30.0, 2.0 * (2**attempt)))
                attempt += 1

    async def _get_once(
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
