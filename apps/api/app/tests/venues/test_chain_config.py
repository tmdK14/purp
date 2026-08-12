"""Robinhood Chain L1 config (Plan 6 testnet / Plan 7 mainnet arming)."""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.venues.chain_config import ROBINHOOD_CHAIN_TESTNET, robinhood_chain


@dataclass
class _FakeSettings:
    """Minimal stand-in for the app settings singleton (no real config)."""

    mainnet_l1_rpc_url: str = ""


def test_testnet_values_are_the_official_robinhood_chain():
    cfg = robinhood_chain("testnet")
    assert cfg is ROBINHOOD_CHAIN_TESTNET
    assert cfg.chain_id == 46630
    assert cfg.rpc_url == "https://rpc.testnet.chain.robinhood.com"


def test_testnet_ignores_supplied_settings():
    # testnet never consults settings; an operator RPC URL does not change it.
    cfg = robinhood_chain(
        "testnet", settings=_FakeSettings(mainnet_l1_rpc_url="https://rpc.example")
    )
    assert cfg is ROBINHOOD_CHAIN_TESTNET


@pytest.mark.parametrize("env", ["prod", "", "TESTNET", "development", "staging"])
def test_fails_closed_for_unknown_environment(env):
    with pytest.raises(ValueError):
        robinhood_chain(env)


def test_mainnet_blank_rpc_url_fails_closed():
    # Default app settings have a blank mainnet_l1_rpc_url, so mainnet is unavailable.
    with pytest.raises(ValueError):
        robinhood_chain("mainnet")
    # Explicit blank via injected settings also fails closed.
    with pytest.raises(ValueError):
        robinhood_chain("mainnet", settings=_FakeSettings(mainnet_l1_rpc_url=""))
    # Whitespace-only is treated as blank.
    with pytest.raises(ValueError):
        robinhood_chain("mainnet", settings=_FakeSettings(mainnet_l1_rpc_url="   "))


def test_mainnet_with_operator_rpc_url_returns_4663():
    cfg = robinhood_chain(
        "mainnet",
        settings=_FakeSettings(mainnet_l1_rpc_url="https://rpc.mainnet.example/l1"),
    )
    assert cfg.name == "robinhood-chain-mainnet"
    assert cfg.chain_id == 4663
    assert cfg.rpc_url == "https://rpc.mainnet.example/l1"
