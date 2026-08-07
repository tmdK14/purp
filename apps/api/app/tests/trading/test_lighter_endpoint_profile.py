"""Executable proof of the verified RH-Lighter endpoint facts (Plan 6A).

Asserts our transcribed profile matches (a) the live-verified REST base URL used
by ``lighter_base_url`` and (b) — when ``lighter-sdk>=1.1.2`` is installed — the
official SDK ``ROBINHOOD_TESTNET`` endpoint profile verbatim. This converts the
former "signing-domain unverified" blocker into a regression-guarded fact.
"""
from __future__ import annotations

import pytest

from app.venues.lighter.config import lighter_base_url
from app.venues.lighter.endpoint_profile import (
    ROBINHOOD_MAINNET,
    ROBINHOOD_TESTNET,
    endpoint_profile,
    signing_domain_chain_id,
)


def test_testnet_signing_domain_is_300():
    assert ROBINHOOD_TESTNET.chain_id == 300
    assert signing_domain_chain_id("testnet") == 300


def test_testnet_api_url_matches_live_verified_base_url():
    assert ROBINHOOD_TESTNET.api_url == "https://api.rh-testnet.lighter.xyz"
    assert lighter_base_url("testnet") == ROBINHOOD_TESTNET.api_url


def test_mainnet_profile_distinct_and_not_304():
    # RH mainnet is 466324 (NOT the elliott 304); guards the 1.1.1 heuristic bug.
    assert ROBINHOOD_MAINNET.chain_id == 466324
    assert signing_domain_chain_id("mainnet") == 466324


def test_unknown_environment_fails_closed():
    for bad in ("paper", "prod", "", "TESTNET"):
        with pytest.raises(ValueError):
            endpoint_profile(bad)


def test_matches_official_sdk_profile_when_installed():
    """If the official SDK 1.1.2 endpoint profiles are importable, our transcribed
    values must equal them verbatim. Skips cleanly on SDK 1.1.1 (no profiles)."""
    try:
        from lighter.endpoint_profiles import (  # type: ignore
            ROBINHOOD as SDK_RH,
            ROBINHOOD_TESTNET as SDK_RH_TESTNET,
        )
    except Exception:  # SDK <1.1.2 has no endpoint_profiles module
        pytest.skip("lighter-sdk endpoint_profiles not available (need >=1.1.2)")

    assert (SDK_RH_TESTNET.name, SDK_RH_TESTNET.api_url, SDK_RH_TESTNET.chain_id) == (
        ROBINHOOD_TESTNET.name,
        ROBINHOOD_TESTNET.api_url,
        ROBINHOOD_TESTNET.chain_id,
    )
    assert (SDK_RH.api_url, SDK_RH.chain_id) == (
        ROBINHOOD_MAINNET.api_url,
        ROBINHOOD_MAINNET.chain_id,
    )
