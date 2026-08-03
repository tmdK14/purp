"""Authoritative Robinhood-Chain Lighter endpoint profiles (Plan 6A).

These values are transcribed VERBATIM from the official ``lighter-sdk==1.1.2``
module ``lighter/endpoint_profiles.py`` (``ROBINHOOD_TESTNET`` / ``ROBINHOOD``),
cross-checked against the live public REST endpoints. They pin the venue
**signing-domain chain id** that the isolated signer passes to the SDK signer's
``chain_id`` parameter, so it never relies on the SDK-1.1.1 URL-substring
heuristic (which mis-selects 304 for any URL containing "api", including
``api.rh-testnet.lighter.xyz``). This module holds URLs + a numeric chain id
only; it never constructs a venue signer (that lives in the isolated service).

Evidence: ``docs/live-trading/plan6a-phase3-verified-facts.md``.
Holds URLs + a numeric chain id only — never a credential.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LighterEndpointProfile:
    name: str
    api_url: str
    ws_url: str
    chain_id: int  # signing-domain chain id passed to the SDK SignerClient


# Verbatim from official lighter-sdk 1.1.2 lighter/endpoint_profiles.py.
ROBINHOOD_TESTNET = LighterEndpointProfile(
    name="robinhood_testnet",
    api_url="https://api.rh-testnet.lighter.xyz",
    ws_url="wss://api.rh-testnet.lighter.xyz/stream",
    chain_id=300,
)

ROBINHOOD_MAINNET = LighterEndpointProfile(
    name="robinhood",
    api_url="https://api.rh.lighter.xyz",
    ws_url="wss://api.rh.lighter.xyz/stream",
    chain_id=466324,
)

# Only testnet is selectable in this deployment; mainnet is present for
# contrast/guarding and is intentionally NOT wired into any live path.
_PROFILES = {
    "testnet": ROBINHOOD_TESTNET,
    "mainnet": ROBINHOOD_MAINNET,
}


def endpoint_profile(environment: str) -> LighterEndpointProfile:
    """Return the RH Lighter endpoint profile for ``environment``.

    Fails closed (``ValueError``) for anything other than testnet/mainnet so a
    misconfiguration never defaults to a live venue or an unverified chain id.
    """
    try:
        return _PROFILES[environment]
    except KeyError:
        raise ValueError(
            f"unknown lighter environment {environment!r}; expected 'testnet' or 'mainnet'"
        ) from None


def signing_domain_chain_id(environment: str) -> int:
    """Verified signing-domain chain id for order/API-key signing."""
    return endpoint_profile(environment).chain_id
