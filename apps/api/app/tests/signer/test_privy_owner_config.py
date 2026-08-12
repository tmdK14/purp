"""Unit tests for the Privy owner-wallet config loader and diagnostic.

No network. Env is manipulated via ``monkeypatch``. The loader must fail closed
on blank input and HARD-REJECT any private-key / seed / mnemonic-shaped value in
``PRIVY_WALLET_ADDRESS``. The diagnostic must return ONLY the five booleans and
never a secret VALUE.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.signer.privy.config import (
    PrivyConfig,
    PrivyOwnerWalletConfig,
    load_privy_config,
    load_privy_owner_wallet_config,
    privy_owner_diagnostic,
)

# 0x + 40 hex.
_VALID_ADDR = "0x" + "a1" * 20

_DIAGNOSTIC_KEYS = {
    "privy_app_configured",
    "server_authorization_configured",
    "wallet_id_configured",
    "public_address_configured",
    "signing_adapter_available",
}


def _clear_env(monkeypatch):
    monkeypatch.delenv("PRIVY_WALLET_ID", raising=False)
    monkeypatch.delenv("PRIVY_WALLET_ADDRESS", raising=False)


def test_valid_owner_wallet_config_loads(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("PRIVY_WALLET_ID", "wallet_123")
    monkeypatch.setenv("PRIVY_WALLET_ADDRESS", _VALID_ADDR)

    cfg = load_privy_owner_wallet_config()

    assert cfg is not None
    assert cfg.wallet_id == "wallet_123"
    assert cfg.public_address == _VALID_ADDR


def test_blank_wallet_id_returns_none(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("PRIVY_WALLET_ADDRESS", _VALID_ADDR)
    assert load_privy_owner_wallet_config() is None

    monkeypatch.setenv("PRIVY_WALLET_ID", "   ")
    assert load_privy_owner_wallet_config() is None


def test_blank_address_returns_none(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("PRIVY_WALLET_ID", "wallet_123")
    assert load_privy_owner_wallet_config() is None

    monkeypatch.setenv("PRIVY_WALLET_ADDRESS", "   ")
    assert load_privy_owner_wallet_config() is None


def test_private_key_shaped_address_is_rejected(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("PRIVY_WALLET_ID", "wallet_123")

    # 64-hex with 0x prefix (private-key shape).
    monkeypatch.setenv("PRIVY_WALLET_ADDRESS", "0x" + "b" * 64)
    assert load_privy_owner_wallet_config() is None

    # 64-hex without prefix (raw key / seed shape).
    monkeypatch.setenv("PRIVY_WALLET_ADDRESS", "c" * 64)
    assert load_privy_owner_wallet_config() is None


def test_mnemonic_shaped_address_is_rejected(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("PRIVY_WALLET_ID", "wallet_123")
    # A BIP-39-style 12-word phrase.
    monkeypatch.setenv("PRIVY_WALLET_ADDRESS", "abandon " * 11 + "about")
    assert load_privy_owner_wallet_config() is None


def test_address_containing_secret_keyword_is_rejected(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("PRIVY_WALLET_ID", "wallet_123")
    for value in ("PRIVATE-material", "my-seed-value", "a MNEMONIC phrase"):
        monkeypatch.setenv("PRIVY_WALLET_ADDRESS", value)
        assert load_privy_owner_wallet_config() is None


def test_non_evm_address_is_rejected(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("PRIVY_WALLET_ID", "wallet_123")
    # Missing 0x / wrong length / non-hex.
    for value in ("a1" * 20, "0x" + "a1" * 19, "0x" + "zz" * 20):
        monkeypatch.setenv("PRIVY_WALLET_ADDRESS", value)
        assert load_privy_owner_wallet_config() is None


def _fake_privy_config() -> PrivyConfig:
    return PrivyConfig(
        app_id="app-id-value",
        app_secret="app-secret-value",
        authorization_private_key="auth-private-key-value",
        authorization_key_id="auth-key-id-value",
    )


def test_diagnostic_returns_only_booleans_and_no_values():
    privy = _fake_privy_config()
    wallet = PrivyOwnerWalletConfig(wallet_id="wallet-id-value", public_address=_VALID_ADDR)

    diag = privy_owner_diagnostic(privy_config=privy, wallet_config=wallet)

    assert set(diag) == _DIAGNOSTIC_KEYS
    assert all(isinstance(v, bool) for v in diag.values())
    assert all(v is True for v in diag.values())

    # No secret / identifying VALUE appears anywhere in the diagnostic.
    rendered = repr(diag)
    for value in (
        "app-id-value",
        "app-secret-value",
        "auth-private-key-value",
        "auth-key-id-value",
        "wallet-id-value",
        _VALID_ADDR,
    ):
        assert value not in rendered


def test_signing_adapter_available_requires_both_configs():
    privy = _fake_privy_config()
    wallet = PrivyOwnerWalletConfig(wallet_id="w", public_address=_VALID_ADDR)

    assert (
        privy_owner_diagnostic(privy_config=None, wallet_config=wallet)[
            "signing_adapter_available"
        ]
        is False
    )
    assert (
        privy_owner_diagnostic(privy_config=privy, wallet_config=None)[
            "signing_adapter_available"
        ]
        is False
    )
    assert (
        privy_owner_diagnostic(privy_config=None, wallet_config=None)[
            "signing_adapter_available"
        ]
        is False
    )
    assert (
        privy_owner_diagnostic(privy_config=privy, wallet_config=wallet)[
            "signing_adapter_available"
        ]
        is True
    )


def test_diagnostic_flags_false_when_configs_missing():
    diag = privy_owner_diagnostic(privy_config=None, wallet_config=None)
    assert diag["privy_app_configured"] is False
    assert diag["server_authorization_configured"] is False
    assert diag["wallet_id_configured"] is False
    assert diag["public_address_configured"] is False


# --------------------------------------------------------------------------- #
# Production-scoped credential loading (fail-closed, no staging cross-use).
# --------------------------------------------------------------------------- #


def _wallet_auth_key() -> str:
    """Return a VALID ``wallet-auth:`` secp256r1 P-256 key string for tests."""
    key = ec.generate_private_key(ec.SECP256R1())
    der = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return "wallet-auth:" + base64.b64encode(der).decode("ascii")


class _FakeSecret:
    """Duck-typed SecretStr: exposes ``get_secret_value`` without echoing."""

    def __init__(self, value: str = "") -> None:
        self._value = value

    def get_secret_value(self) -> str:
        return self._value


@dataclass
class _FakeSettings:
    environment: str = "production"
    prod_privy_app_id: str = ""
    prod_privy_app_secret: Optional[_FakeSecret] = None
    prod_privy_wallet_id: str = ""
    prod_privy_wallet_address: str = ""


def _clear_all_env(monkeypatch):
    for name in (
        "PRIVY_APP_ID",
        "PRIVY_APP_SECRET",
        "PRIVY_AUTHORIZATION_PRIVATE_KEY",
        "PRIVY_AUTHORIZATION_KEY_ID",
        "PRIVY_WEBHOOK_SECRET",
        "PRIVY_WALLET_ID",
        "PRIVY_WALLET_ADDRESS",
        "PURP_PROD_PRIVY_APP_ID",
        "PURP_PROD_PRIVY_APP_SECRET",
        "PURP_PROD_PRIVY_AUTHORIZATION_PRIVATE_KEY",
        "PURP_PROD_PRIVY_AUTHORIZATION_KEY_ID",
        "PURP_PROD_PRIVY_WEBHOOK_SECRET",
        "PURP_PROD_PRIVY_WALLET_ID",
        "PURP_PROD_PRIVY_WALLET_ADDRESS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_production_loads_full_prod_privy_set(monkeypatch):
    _clear_all_env(monkeypatch)
    auth_key = _wallet_auth_key()
    monkeypatch.setenv("PURP_PROD_PRIVY_APP_ID", "prod-app-id")
    monkeypatch.setenv("PURP_PROD_PRIVY_APP_SECRET", "prod-app-secret")
    monkeypatch.setenv("PURP_PROD_PRIVY_AUTHORIZATION_PRIVATE_KEY", auth_key)
    monkeypatch.setenv("PURP_PROD_PRIVY_AUTHORIZATION_KEY_ID", "prod-key-id")
    monkeypatch.setenv("PURP_PROD_PRIVY_WEBHOOK_SECRET", "prod-webhook")

    settings = _FakeSettings()
    cfg = load_privy_config(settings=settings)

    assert cfg is not None
    assert cfg.app_id == "prod-app-id"
    assert cfg.app_secret == "prod-app-secret"
    assert cfg.authorization_private_key == auth_key
    assert cfg.authorization_key_id == "prod-key-id"
    assert cfg.webhook_secret == "prod-webhook"


def test_production_prefers_settings_identifiers_and_secret(monkeypatch):
    _clear_all_env(monkeypatch)
    auth_key = _wallet_auth_key()
    # Env values present but settings should win for id + secret.
    monkeypatch.setenv("PURP_PROD_PRIVY_APP_ID", "env-app-id")
    monkeypatch.setenv("PURP_PROD_PRIVY_APP_SECRET", "env-app-secret")
    monkeypatch.setenv("PURP_PROD_PRIVY_AUTHORIZATION_PRIVATE_KEY", auth_key)
    monkeypatch.setenv("PURP_PROD_PRIVY_AUTHORIZATION_KEY_ID", "prod-key-id")

    settings = _FakeSettings(
        prod_privy_app_id="settings-app-id",
        prod_privy_app_secret=_FakeSecret("settings-app-secret"),
    )
    cfg = load_privy_config(settings=settings)

    assert cfg is not None
    assert cfg.app_id == "settings-app-id"
    assert cfg.app_secret == "settings-app-secret"


def test_production_ignores_unprefixed_privy_vars(monkeypatch):
    """Security invariant: no fallback to staging (unprefixed) credentials."""
    _clear_all_env(monkeypatch)
    auth_key = _wallet_auth_key()
    # A fully-populated unprefixed (staging) credential set.
    monkeypatch.setenv("PRIVY_APP_ID", "staging-app-id")
    monkeypatch.setenv("PRIVY_APP_SECRET", "staging-app-secret")
    monkeypatch.setenv("PRIVY_AUTHORIZATION_PRIVATE_KEY", auth_key)
    monkeypatch.setenv("PRIVY_AUTHORIZATION_KEY_ID", "staging-key-id")

    settings = _FakeSettings()
    assert load_privy_config(settings=settings) is None


def test_production_malformed_authorization_key_returns_none(monkeypatch):
    _clear_all_env(monkeypatch)
    monkeypatch.setenv("PURP_PROD_PRIVY_APP_ID", "prod-app-id")
    monkeypatch.setenv("PURP_PROD_PRIVY_APP_SECRET", "prod-app-secret")
    monkeypatch.setenv(
        "PURP_PROD_PRIVY_AUTHORIZATION_PRIVATE_KEY", "wallet-auth:not-a-valid-key"
    )
    monkeypatch.setenv("PURP_PROD_PRIVY_AUTHORIZATION_KEY_ID", "prod-key-id")

    settings = _FakeSettings()
    assert load_privy_config(settings=settings) is None


def test_production_config_repr_never_echoes_secrets(monkeypatch):
    _clear_all_env(monkeypatch)
    auth_key = _wallet_auth_key()
    monkeypatch.setenv("PURP_PROD_PRIVY_APP_SECRET", "prod-app-secret")
    monkeypatch.setenv("PURP_PROD_PRIVY_AUTHORIZATION_PRIVATE_KEY", auth_key)
    monkeypatch.setenv("PURP_PROD_PRIVY_AUTHORIZATION_KEY_ID", "prod-key-id")
    monkeypatch.setenv("PURP_PROD_PRIVY_WEBHOOK_SECRET", "prod-webhook")

    settings = _FakeSettings(prod_privy_app_id="prod-app-id")
    cfg = load_privy_config(settings=settings)
    assert cfg is not None

    for rendered in (repr(cfg), str(cfg)):
        assert "prod-app-secret" not in rendered
        assert auth_key not in rendered
        assert "prod-webhook" not in rendered


def test_non_production_settings_uses_unprefixed_and_ignores_prod(monkeypatch):
    _clear_all_env(monkeypatch)
    auth_key = _wallet_auth_key()
    monkeypatch.setenv("PRIVY_APP_ID", "dev-app-id")
    monkeypatch.setenv("PRIVY_APP_SECRET", "dev-app-secret")
    monkeypatch.setenv("PRIVY_AUTHORIZATION_PRIVATE_KEY", auth_key)
    monkeypatch.setenv("PRIVY_AUTHORIZATION_KEY_ID", "dev-key-id")
    # Prod vars present but must be ignored outside production.
    monkeypatch.setenv("PURP_PROD_PRIVY_APP_ID", "prod-app-id")
    monkeypatch.setenv("PURP_PROD_PRIVY_APP_SECRET", "prod-app-secret")

    settings = _FakeSettings(environment="staging", prod_privy_app_id="prod-app-id")
    cfg = load_privy_config(settings=settings)

    assert cfg is not None
    assert cfg.app_id == "dev-app-id"
    assert cfg.app_secret == "dev-app-secret"
    assert cfg.authorization_key_id == "dev-key-id"


def test_production_owner_wallet_loads_from_prod_scope(monkeypatch):
    _clear_all_env(monkeypatch)
    settings = _FakeSettings(
        prod_privy_wallet_id="prod-wallet-id",
        prod_privy_wallet_address=_VALID_ADDR,
    )
    cfg = load_privy_owner_wallet_config(settings=settings)

    assert cfg is not None
    assert cfg.wallet_id == "prod-wallet-id"
    assert cfg.public_address == _VALID_ADDR


def test_production_owner_wallet_falls_back_to_prod_env(monkeypatch):
    _clear_all_env(monkeypatch)
    monkeypatch.setenv("PURP_PROD_PRIVY_WALLET_ID", "prod-env-wallet")
    monkeypatch.setenv("PURP_PROD_PRIVY_WALLET_ADDRESS", _VALID_ADDR)

    settings = _FakeSettings()
    cfg = load_privy_owner_wallet_config(settings=settings)

    assert cfg is not None
    assert cfg.wallet_id == "prod-env-wallet"
    assert cfg.public_address == _VALID_ADDR


def test_production_owner_wallet_ignores_unprefixed(monkeypatch):
    _clear_all_env(monkeypatch)
    monkeypatch.setenv("PRIVY_WALLET_ID", "staging-wallet")
    monkeypatch.setenv("PRIVY_WALLET_ADDRESS", _VALID_ADDR)

    settings = _FakeSettings()
    assert load_privy_owner_wallet_config(settings=settings) is None


def test_production_owner_wallet_rejects_secret_material(monkeypatch):
    _clear_all_env(monkeypatch)
    settings = _FakeSettings(
        prod_privy_wallet_id="prod-wallet-id",
        prod_privy_wallet_address="0x" + "b" * 64,
    )
    assert load_privy_owner_wallet_config(settings=settings) is None


def test_production_owner_wallet_rejects_non_evm_address(monkeypatch):
    _clear_all_env(monkeypatch)
    settings = _FakeSettings(
        prod_privy_wallet_id="prod-wallet-id",
        prod_privy_wallet_address="0x" + "a1" * 19,
    )
    assert load_privy_owner_wallet_config(settings=settings) is None
