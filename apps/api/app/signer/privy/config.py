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
import re
from dataclasses import dataclass
from typing import Optional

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


def _resolve_settings(settings):
    """Return the injected settings or the app.config singleton (lazy import)."""
    if settings is not None:
        return settings
    from app.config import settings as _settings  # lazy: avoid import cycle

    return _settings


def load_privy_config(*, settings=None) -> PrivyConfig | None:
    """Return a validated ``PrivyConfig`` or ``None`` (fail closed).

    In every environment EXCEPT production this reads the unprefixed backend
    vars: ``PRIVY_APP_ID``, ``PRIVY_APP_SECRET``,
    ``PRIVY_AUTHORIZATION_PRIVATE_KEY``, ``PRIVY_AUTHORIZATION_KEY_ID`` and the
    optional ``PRIVY_WEBHOOK_SECRET``.

    When ``settings.environment == "production"`` this reads ONLY the
    production-scoped names and NEVER falls back to the unprefixed ones, so a
    production deployment can never silently pick up a staging credential:
    ``PURP_PROD_PRIVY_APP_ID`` (or ``settings.prod_privy_app_id`` when non-blank),
    ``PURP_PROD_PRIVY_APP_SECRET`` (or ``settings.prod_privy_app_secret``),
    ``PURP_PROD_PRIVY_AUTHORIZATION_PRIVATE_KEY``,
    ``PURP_PROD_PRIVY_AUTHORIZATION_KEY_ID`` and the optional
    ``PURP_PROD_PRIVY_WEBHOOK_SECRET``. A missing production var fails closed to
    ``None`` — it is never backfilled from an unprefixed value.

    ``settings`` is injectable for tests; it defaults to the ``app.config``
    settings singleton so existing callers are unchanged.
    """
    resolved = _resolve_settings(settings)

    if getattr(resolved, "environment", None) == "production":
        # Identifiers may come from validated settings fields; secret-bearing
        # values are read from os.environ (and settings SecretStr when set). No
        # fallback to the unprefixed PRIVY_* names is permitted here.
        settings_app_id = (getattr(resolved, "prod_privy_app_id", "") or "").strip()
        app_id = settings_app_id or os.environ.get("PURP_PROD_PRIVY_APP_ID", "")

        app_secret = ""
        settings_secret = getattr(resolved, "prod_privy_app_secret", None)
        if settings_secret is not None and hasattr(settings_secret, "get_secret_value"):
            app_secret = settings_secret.get_secret_value() or ""
        if not app_secret:
            app_secret = os.environ.get("PURP_PROD_PRIVY_APP_SECRET", "")

        auth_key = os.environ.get("PURP_PROD_PRIVY_AUTHORIZATION_PRIVATE_KEY", "")
        auth_key_id = os.environ.get("PURP_PROD_PRIVY_AUTHORIZATION_KEY_ID", "")
        webhook_secret = os.environ.get("PURP_PROD_PRIVY_WEBHOOK_SECRET") or None
    else:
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


# --------------------------------------------------------------------------- #
# Owner server-wallet PUBLIC identity + sanitized diagnostic (Plan 6A §5).
#
# The owner wallet's PRIVATE key never enters this process: only a wallet id and
# a public EVM address are configured. Private-key / seed / mnemonic material is
# hard-rejected by the loader and never stored or echoed.
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class PrivyOwnerWalletConfig:
    """The owner server-wallet's PUBLIC identity (wallet id + public address)."""

    wallet_id: str
    public_address: str


# 0x-prefixed 40-hex EVM address.
_EVM_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
# 64-hex private-key / raw-seed shape, with or without a 0x prefix.
_HEX64_RE = re.compile(r"^(?:0x)?[0-9a-fA-F]{64}$")
# Substrings that unambiguously indicate secret material.
_SECRET_SUBSTRINGS = ("private", "seed", "mnemonic")


def _looks_like_secret_material(value: str) -> bool:
    """True when ``value`` resembles a private key, seed, or mnemonic.

    Hard-reject signal for the owner-address loader, checked BEFORE any shape is
    accepted so such a value is never stored or echoed: the words
    PRIVATE/SEED/MNEMONIC (case-insensitive), a 64-hex private-key/seed shape, or
    a multi-word (BIP-39-style) phrase.
    """
    lowered = value.lower()
    if any(token in lowered for token in _SECRET_SUBSTRINGS):
        return True
    if _HEX64_RE.match(value):
        return True
    if len(value.split()) > 1:
        return True
    return False


def load_privy_owner_wallet_config(*, settings=None) -> Optional[PrivyOwnerWalletConfig]:
    """Load the owner server-wallet's PUBLIC identity from the environment.

    In every environment EXCEPT production this reads ``PRIVY_WALLET_ID`` and
    ``PRIVY_WALLET_ADDRESS``.

    When ``settings.environment == "production"`` it reads ONLY the
    production-scoped identity and NEVER falls back to the unprefixed names:
    the wallet id from ``settings.prod_privy_wallet_id`` (or
    ``PURP_PROD_PRIVY_WALLET_ID`` when the setting is blank) and the address
    from ``settings.prod_privy_wallet_address`` (or
    ``PURP_PROD_PRIVY_WALLET_ADDRESS`` when the setting is blank). A missing
    production value fails closed to ``None`` — never backfilled from an
    unprefixed value.

    Fails closed (``None``) when either value is blank. The address must be an
    EVM address (``0x`` + 40 hex); anything resembling private-key/seed/mnemonic
    material is HARD-REJECTED (``None``) and never stored.

    ``settings`` is injectable for tests; it defaults to the ``app.config``
    settings singleton so existing callers are unchanged.
    """
    resolved = _resolve_settings(settings)

    if getattr(resolved, "environment", None) == "production":
        wallet_id = (getattr(resolved, "prod_privy_wallet_id", "") or "").strip()
        if not wallet_id:
            wallet_id = (os.environ.get("PURP_PROD_PRIVY_WALLET_ID") or "").strip()
        public_address = (getattr(resolved, "prod_privy_wallet_address", "") or "").strip()
        if not public_address:
            public_address = (
                os.environ.get("PURP_PROD_PRIVY_WALLET_ADDRESS") or ""
            ).strip()
    else:
        wallet_id = (os.environ.get("PRIVY_WALLET_ID") or "").strip()
        public_address = (os.environ.get("PRIVY_WALLET_ADDRESS") or "").strip()
    if not wallet_id or not public_address:
        return None
    if _looks_like_secret_material(public_address):
        return None
    if not _EVM_ADDRESS_RE.match(public_address):
        return None
    return PrivyOwnerWalletConfig(wallet_id=wallet_id, public_address=public_address)


def privy_owner_diagnostic(
    *,
    privy_config: Optional[PrivyConfig],
    wallet_config: Optional[PrivyOwnerWalletConfig],
) -> dict:
    """Sanitized, VALUES-FREE diagnostic of owner-signing readiness (booleans only)."""
    privy_present = privy_config is not None
    wallet_present = wallet_config is not None
    return {
        "privy_app_configured": privy_present and bool(getattr(privy_config, "app_id", "")),
        "server_authorization_configured": privy_present,
        "wallet_id_configured": wallet_present and bool(getattr(wallet_config, "wallet_id", "")),
        "public_address_configured": wallet_present
        and bool(getattr(wallet_config, "public_address", "")),
        "signing_adapter_available": privy_present and wallet_present,
    }


__all__ = [
    "PrivyConfig",
    "load_privy_config",
    "PrivyOwnerWalletConfig",
    "load_privy_owner_wallet_config",
    "privy_owner_diagnostic",
]
