"""Plan 7 — fail-closed production/mainnet configuration validation.

These exercise ``validate_production_config`` in isolation. They never set real
secrets and never touch the network; a production ``Settings`` is built with
fixture values and the validator is called directly (it is invoked from
app.main at startup, not during ``Settings()`` construction).
"""
from __future__ import annotations

import os

import pytest

from app.config import Settings, validate_production_config


def _clear_confirm_phrases(monkeypatch) -> None:
    """Remove any ambient CONFIRM* env vars so the happy path is deterministic."""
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


# --- no-op for non-production -------------------------------------------------

def test_development_testnet_is_noop(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    # Default dev/testnet must never trip the production validator.
    validate_production_config(Settings(environment="development"))


def test_staging_testnet_is_noop(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    validate_production_config(Settings(environment="staging"))


# --- happy path ---------------------------------------------------------------

def test_valid_production_config_passes(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    validate_production_config(_valid_production_settings())


# --- binding: production <-> mainnet -----------------------------------------

def test_production_requires_mainnet(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match="requires lighter_environment='mainnet'"):
        validate_production_config(
            _valid_production_settings(lighter_environment="testnet")
        )


def test_mainnet_requires_production(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match="only permitted when environment='production'"):
        validate_production_config(
            Settings(environment="staging", lighter_environment="mainnet")
        )


# --- no testnet fallback ------------------------------------------------------

@pytest.mark.parametrize(
    "field, value",
    [
        ("mainnet_api_url", "https://api.rh-testnet.lighter.xyz"),
        ("mainnet_ws_url", "wss://api.rh-testnet.lighter.xyz/stream"),
        ("signer_base_url", "http://signer.testnet.internal"),
    ],
)
def test_testnet_url_markers_rejected(monkeypatch, field, value):
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match="testnet/staging marker"):
        validate_production_config(_valid_production_settings(**{field: value}))


# --- no testnet confirmation phrase ------------------------------------------

def test_testnet_confirmation_phrase_rejected(monkeypatch):
    _clear_confirm_phrases(monkeypatch)
    monkeypatch.setenv("PURP_ONBOARDING_CONFIRM_PHRASE", "CONFIRM-TESTNET-STAGING")
    with pytest.raises(RuntimeError, match="confirmation phrase"):
        validate_production_config(_valid_production_settings())


# --- no reused staging identity ----------------------------------------------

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


# --- required production variables -------------------------------------------

@pytest.mark.parametrize(
    "field, name",
    [
        ("mainnet_api_url", "PURP_MAINNET_API_URL"),
        ("mainnet_ws_url", "PURP_MAINNET_WS_URL"),
        ("prod_privy_app_id", "PURP_PROD_PRIVY_APP_ID"),
    ],
)
def test_required_production_var_missing_rejected(monkeypatch, field, name):
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match=name):
        validate_production_config(_valid_production_settings(**{field: ""}))


# --- submission disabled unless explicitly + completely armed ----------------

def test_submission_enabled_without_confirm_or_indices_rejected(monkeypatch):
    """Enabling submission without the confirm phrase AND resolved indices fails.

    Each missing condition is surfaced as its own fail-closed reason.
    """
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError) as exc:
        validate_production_config(
            _valid_production_settings(live_submission_enabled=True)
        )
    message = str(exc.value)
    assert "PURP_LIVE_SUBMISSION_CONFIRM" in message
    assert "PURP_MAINNET_ACCOUNT_INDEX" in message
    assert "PURP_MAINNET_API_KEY_INDEX" in message


def test_submission_enabled_missing_confirm_phrase_rejected(monkeypatch):
    """Resolved indices but no confirmation phrase still fails closed."""
    _clear_confirm_phrases(monkeypatch)
    with pytest.raises(RuntimeError, match="PURP_LIVE_SUBMISSION_CONFIRM"):
        validate_production_config(
            _valid_production_settings(
                live_submission_enabled=True,
                mainnet_account_index=0,
                mainnet_api_key_index=0,
            )
        )


@pytest.mark.parametrize("field", ["mainnet_account_index", "mainnet_api_key_index"])
def test_submission_enabled_unresolved_index_rejected(monkeypatch, field):
    """The confirmation phrase alone is not enough: an unresolved (-1) index fails."""
    _clear_confirm_phrases(monkeypatch)
    monkeypatch.setenv(
        "PURP_LIVE_SUBMISSION_CONFIRM", "ENABLE-REAL-MONEY-MAINNET-ORDERS"
    )
    resolved = {"mainnet_account_index": 0, "mainnet_api_key_index": 0}
    resolved[field] = -1
    with pytest.raises(RuntimeError, match="resolved"):
        validate_production_config(
            _valid_production_settings(live_submission_enabled=True, **resolved)
        )


def test_submission_enabled_with_confirm_and_indices_accepted(monkeypatch):
    """Submission enables ONLY with the exact confirm phrase AND resolved indices."""
    _clear_confirm_phrases(monkeypatch)
    monkeypatch.setenv(
        "PURP_LIVE_SUBMISSION_CONFIRM", "ENABLE-REAL-MONEY-MAINNET-ORDERS"
    )
    # Must not raise.
    validate_production_config(
        _valid_production_settings(
            live_submission_enabled=True,
            mainnet_account_index=0,
            mainnet_api_key_index=3,
        )
    )
