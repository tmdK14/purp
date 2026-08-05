"""Unit tests for the Privy owner-wallet config loader and diagnostic.

No network. Env is manipulated via ``monkeypatch``. The loader must fail closed
on blank input and HARD-REJECT any private-key / seed / mnemonic-shaped value in
``PRIVY_WALLET_ADDRESS``. The diagnostic must return ONLY the five booleans and
never a secret VALUE.
"""
from __future__ import annotations

from app.signer.privy.config import (
    PrivyConfig,
    PrivyOwnerWalletConfig,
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
