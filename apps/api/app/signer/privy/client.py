"""Privy API client port (Plan 6).

The port abstracts Privy so the signer is unit-testable with a fake. The
production HTTP client requires backend secrets (PRIVY_APP_ID, PRIVY_APP_SECRET,
PRIVY_AUTHORIZATION_PRIVATE_KEY). When they are absent the factory returns the
fail-closed ``UnavailablePrivyClient`` — signing cannot proceed (Plan 2 default
preserved). No key material is ever returned to Purp; there is no export method.
"""
from __future__ import annotations

import os
from typing import Protocol, runtime_checkable


class PrivyUnavailable(Exception):
    """Privy is not configured/reachable; signing must not proceed (fail closed)."""


@runtime_checkable
class PrivyClientPort(Protocol):
    def is_available(self) -> bool: ...

    def sign_hash(self, *, wallet_id: str, hash_hex: str, environment: str) -> str:
        """Return the wallet's secp256k1 signature over ``hash_hex`` (hex).

        Implementations MUST attach the backend authorization signature and MUST
        be bound to the wallet's Privy policy. There is deliberately no
        ``export_key`` / ``transfer`` / ``withdraw`` method on this port."""
        ...


class UnavailablePrivyClient:
    """Fail-closed default: refuses every operation."""

    def is_available(self) -> bool:
        return False

    def sign_hash(self, *, wallet_id: str, hash_hex: str, environment: str) -> str:
        raise PrivyUnavailable("Privy is not configured; cannot sign (fail closed)")


class PrivyHttpClient:
    """Production Privy client. Constructed only from backend secrets; the actual
    HTTPS calls to Privy are the real integration point that requires credentials
    (BLOCKED until PRIVY_* secrets exist). Never logs or returns key material."""

    def __init__(self, *, app_id: str, app_secret: str, authorization_private_key: str,
                 authorization_key_id: str) -> None:
        if not (app_id and app_secret and authorization_private_key and authorization_key_id):
            raise PrivyUnavailable("incomplete Privy configuration")
        self._app_id = app_id
        self._auth_key_id = authorization_key_id
        # NOTE: app_secret + authorization_private_key are held only in memory for
        # request signing; never logged, never returned, never persisted.
        self.__secret = app_secret
        self.__auth_key = authorization_private_key

    def is_available(self) -> bool:
        return True

    def sign_hash(self, *, wallet_id: str, hash_hex: str, environment: str) -> str:  # pragma: no cover - needs live creds
        # Real path (Plan 6C): POST Privy walletApi rawSign for `wallet_id` with a
        # backend authorization signature over the request; return the signature.
        # Requires PRIVY_* secrets + a reachable Privy app → BLOCKED here.
        raise PrivyUnavailable(
            "PrivyHttpClient.sign_hash requires live PRIVY_* credentials (blocked)"
        )


def client_from_env() -> PrivyClientPort:
    """Return a live client if PRIVY_* secrets are present, else fail-closed."""
    app_id = os.environ.get("PRIVY_APP_ID", "")
    app_secret = os.environ.get("PRIVY_APP_SECRET", "")
    auth_key = os.environ.get("PRIVY_AUTHORIZATION_PRIVATE_KEY", "")
    auth_key_id = os.environ.get("PRIVY_AUTHORIZATION_KEY_ID", "")
    if not (app_id and app_secret and auth_key and auth_key_id):
        return UnavailablePrivyClient()
    try:
        return PrivyHttpClient(
            app_id=app_id, app_secret=app_secret,
            authorization_private_key=auth_key, authorization_key_id=auth_key_id,
        )
    except PrivyUnavailable:
        return UnavailablePrivyClient()
