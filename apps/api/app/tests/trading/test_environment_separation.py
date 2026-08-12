"""Plan 7 — fail-closed production/mainnet configuration separation.

``validate_production_config`` accepts a correctly-configured production+mainnet
deployment and rejects every testnet/staging leak, reused staging identity, and
any attempt to enable submission. The verified mainnet L2 signing-domain chain id
is pinned at 466324 (never a transposed/near value).
"""
from __future__ import annotations

import os

import pytest

from app.config import Settings, validate_production_config
from app.venues.lighter.mainnet_facts import SIGNING_DOMAIN_CHAIN_ID


def _clear_confirm_phrases(monkeypatch) -> None:
    for key in list(os.environ):
        if "CONFIRM" in key.upper():
            monkeypatch.delenv(key, raising=False)


def _valid_production_settings(**overrides) -> Settings:
    base = dict(
        environment="production",
        lighter_environment="mainnet",
        mainnet_api_url="https://api.rh.lighter.xyz",
        mainnet_ws_url="wss://api.rh.lighter.xyz/stream",
        prod_privy_app_id="prod-privy-app-id",
        prod_privy_wallet_id="prod-wallet-id",
        prod_privy_wallet_address="0x1111111111111111111111111111111111111111",
        live_submission_enabled=False,
    )
    base.update(overrides)
    return Settings(**base)


def test_valid_production_mainnet_accepted(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    # Must not raise.
    validate_production_config(_valid_production_settings())


def test_production_without_mainnet_rejected(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match="requires lighter_environment='mainnet'"):
        validate_production_config(
            _valid_production_settings(lighter_environment="testnet")
        )


@pytest.mark.parametrize(
    "field, value",
    [
        ("mainnet_api_url", "https://api.rh-testnet.lighter.xyz"),
        ("mainnet_ws_url", "wss://api.rh-testnet.lighter.xyz/stream"),
        ("signer_base_url", "http://signer.staging.internal"),
    ],
)
def test_testnet_and_staging_url_markers_rejected(monkeypatch, field, value):
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match="testnet/staging marker"):
        validate_production_config(_valid_production_settings(**{field: value}))


def test_reused_staging_wallet_id_rejected(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match="STAGING server wallet id"):
        validate_production_config(
            _valid_production_settings(prod_privy_wallet_id="vbiny9l26yv62moct73vsxe6")
        )


def test_reused_staging_wallet_address_rejected(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match="STAGING wallet address"):
        validate_production_config(
            _valid_production_settings(
                prod_privy_wallet_address="0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35"
            )
        )


def test_submission_enabled_without_arming_rejected(monkeypatch):
    # Enabling submission without the confirm phrase + resolved indices fails closed.
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match="PURP_LIVE_SUBMISSION_CONFIRM"):
        validate_production_config(
            _valid_production_settings(live_submission_enabled=True)
        )


def test_submission_enabled_with_confirm_and_indices_accepted(monkeypatch):
    # ...and enables ONLY with the exact confirm phrase AND resolved indices.
    _clear_confirm_phrases(monkeypatch)
    monkeypatch.setenv(
        "PURP_LIVE_SUBMISSION_CONFIRM", "ENABLE-REAL-MONEY-MAINNET-ORDERS"
    )
    validate_production_config(
        _valid_production_settings(
            live_submission_enabled=True,
            mainnet_account_index=0,
            mainnet_api_key_index=0,
        )
    )


def test_signing_domain_chain_id_is_pinned():
    assert SIGNING_DOMAIN_CHAIN_ID == 466324
    assert SIGNING_DOMAIN_CHAIN_ID != 46630
