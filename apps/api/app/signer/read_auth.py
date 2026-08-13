"""Authenticated-read tokens for the API, minted by the isolated signer.

``ReadAuthPort`` had no production implementation, so every authenticated venue
read failed and reconciliation could not run: local order state was never
resolved against the venue, fills were never recorded, and the marketplace
surface reported stale counts flagged ``unknown_or_stale``.

Tokens are minted by the signer (it holds the key; the API does not) via
``POST /v1/auth-token``, exactly as the emergency controller does. This adapter
only caches and presents them.

The token is a short-lived READ credential, never key material, but it is still
never logged and never included in an exception message.
"""
from __future__ import annotations

import time
from typing import Any, Callable

import httpx

__all__ = ["SignerReadAuth", "ReadAuthUnavailable", "build_read_auth"]

#: Refresh this far before expiry so a token never expires mid-request.
_REFRESH_MARGIN_S = 60.0
_DEFAULT_DEADLINE_S = 600


class ReadAuthUnavailable(RuntimeError):
    """The signer could not mint a read token.

    Raised so callers fail CLOSED: a reconciliation pass that cannot
    authenticate must not silently proceed and conclude "nothing to reconcile".
    Messages carry only a status code / exception type, never the token.
    """


class SignerReadAuth:
    """``ReadAuthPort`` backed by the isolated signer's auth-token endpoint."""

    def __init__(
        self,
        *,
        base_url: str,
        internal_token: str,
        client: httpx.Client | None = None,
        client_factory: Callable[[], httpx.Client] | None = None,
        deadline_seconds: int = _DEFAULT_DEADLINE_S,
        now: Callable[[], float] | None = None,
    ) -> None:
        self._base_url = (base_url or "").rstrip("/")
        self._token = internal_token or ""
        self._client = client
        self._client_factory = client_factory
        self._deadline = int(deadline_seconds)
        self._now = now or time.time
        # cache key: (account_index, api_key_index) -> (token, expires_at_s)
        self._cache: dict[tuple[int, int], tuple[str, float]] = {}

    def is_available(self) -> bool:
        return bool(self._base_url and self._token)

    def read_token(self, *, account_index: int, api_key_index: int) -> str:
        if not self.is_available():
            raise ReadAuthUnavailable("signer base url / internal token not configured")
        key = (int(account_index), int(api_key_index))
        cached = self._cache.get(key)
        if cached and cached[1] - _REFRESH_MARGIN_S > self._now():
            return cached[0]
        token, expires_at = self._mint(account_index, api_key_index)
        self._cache[key] = (token, expires_at)
        return token

    # ------------------------------------------------------------------ #
    def _mint(self, account_index: int, api_key_index: int) -> tuple[str, float]:
        payload = {
            "account_index": int(account_index),
            "api_key_index": int(api_key_index),
            "deadline_seconds": self._deadline,
        }
        try:
            if self._client is not None:
                resp = self._post(self._client, payload)
            elif self._client_factory is not None:
                client = self._client_factory()
                try:
                    resp = self._post(client, payload)
                finally:
                    client.close()
            else:
                with httpx.Client(timeout=15.0) as client:
                    resp = self._post(client, payload)
        except ReadAuthUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - sanitized; never leaks the token
            raise ReadAuthUnavailable(
                f"signer auth-token request failed ({type(exc).__name__})"
            ) from None
        return resp

    def _post(self, client: httpx.Client, payload: dict[str, Any]) -> tuple[str, float]:
        r = client.post(
            f"{self._base_url}/v1/auth-token",
            json=payload,
            headers={"x-internal-token": self._token},
            timeout=15.0,
        )
        if r.status_code != 200:
            raise ReadAuthUnavailable(
                f"signer rejected auth-token request (status={r.status_code})"
            )
        try:
            body = r.json()
            token = body["auth_token"]
            expires_ms = int(body["expires_at_ms"])
        except Exception:  # noqa: BLE001
            raise ReadAuthUnavailable("signer auth-token response malformed") from None
        if not isinstance(token, str) or not token:
            raise ReadAuthUnavailable("signer returned an empty auth token")
        return token, expires_ms / 1000.0


def build_read_auth(settings: Any = None) -> SignerReadAuth:
    """Build the read-auth adapter from deployment settings."""
    if settings is None:
        from app.config import settings as app_settings

        settings = app_settings
    return SignerReadAuth(
        base_url=settings.signer_base_url,
        internal_token=settings.signer_internal_token.get_secret_value(),
    )
