"""Fail-closed Privy configuration validation (Plan 6).

``load_privy_config`` reads the backend Privy secrets from the environment and
validates them. It NEVER raises at import time and NEVER logs secret values: if
any required variable is missing/empty, or the authorization key does not parse
as a secp256r1 EC private key, it returns ``None`` (fail closed) and the factory
falls back to the unavailable client.

``PrivyConfig.__repr__`` / ``__str__`` redact all secret material.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .authsig import _load_auth_private_key


@dataclass(frozen=True)
class PrivyConfig:
    """Validated Privy backend configuration.

    ``app_id`` and ``authorization_key_id`` are identifiers (the app id is sent
    as the public ``privy-app-id`` header). ``app_secret``,
    ``authorization_private_key`` and ``webhook_secret`` are secrets and are
    redacted from ``repr``/``str``.
    """

    app_id: str
    app_secret: str
    authorization_private_key: str
    authorization_key_id: str
    webhook_secret: str | None = None

    def __repr__(self) -> str:  # never expose secret values
        return (
            "PrivyConfig("
            f"app_id={self.app_id!r}, "
            "app_secret=***, "
            f"authorization_private_key=***(len={len(self.authorization_private_key)}), "
            f"authorization_key_id={self.authorization_key_id!r}, "
            f"webhook_secret={'***' if self.webhook_secret else None})"
        )

    __str__ = __repr__


def load_privy_config() -> PrivyConfig | None:
    """Return a validated ``PrivyConfig`` or ``None`` (fail closed).

    Required env: ``PRIVY_APP_ID``, ``PRIVY_APP_SECRET``,
    ``PRIVY_AUTHORIZATION_PRIVATE_KEY``, ``PRIVY_AUTHORIZATION_KEY_ID``.
    Optional: ``PRIVY_WEBHOOK_SECRET``.
    """
    app_id = os.environ.get("PRIVY_APP_ID", "")
    app_secret = os.environ.get("PRIVY_APP_SECRET", "")
    auth_key = os.environ.get("PRIVY_AUTHORIZATION_PRIVATE_KEY", "")
    auth_key_id = os.environ.get("PRIVY_AUTHORIZATION_KEY_ID", "")
    webhook_secret = os.environ.get("PRIVY_WEBHOOK_SECRET") or None

    if not (app_id and app_secret and auth_key and auth_key_id):
        return None

    # The authorization key must parse as a secp256r1 EC private key. A malformed
    # key means we cannot produce authorization signatures -> treat as invalid.
    try:
        _load_auth_private_key(auth_key)
    except ValueError:
        return None

    return PrivyConfig(
        app_id=app_id,
        app_secret=app_secret,
        authorization_private_key=auth_key,
        authorization_key_id=auth_key_id,
        webhook_secret=webhook_secret,
    )


__all__ = ["PrivyConfig", "load_privy_config"]
