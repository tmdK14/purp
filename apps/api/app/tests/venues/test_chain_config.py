"""Robinhood Chain L1 config (Plan 6, testnet-only)."""
from __future__ import annotations

import pytest

from app.venues.chain_config import ROBINHOOD_CHAIN_TESTNET, robinhood_chain


def test_testnet_values_are_the_official_robinhood_chain():
    cfg = robinhood_chain("testnet")
    assert cfg is ROBINHOOD_CHAIN_TESTNET
    assert cfg.chain_id == 46630
    assert cfg.rpc_url == "https://rpc.testnet.chain.robinhood.com"


@pytest.mark.parametrize("env", ["mainnet", "prod", "", "TESTNET"])
def test_fails_closed_for_non_testnet(env):
    with pytest.raises(ValueError):
        robinhood_chain(env)
