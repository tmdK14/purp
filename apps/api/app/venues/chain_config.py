"""Robinhood Chain L1 RPC configuration (Plan 6, testnet-only).

This module holds the **layer-1 chain** RPC endpoint and chain id for the
Robinhood Chain. It is deliberately SEPARATE from Lighter venue signing/API:

- Setting these values resolves ONLY the generic Robinhood-Chain RPC blocker.
- It does NOT resolve, and MUST NOT be read as resolving: Lighter signing
  (domain/preimage/encoding), the Lighter API endpoint, Lighter credentials,
  the account/API-key index, or the USDG deposit contracts. Those stay blocked
  (see docs/live-trading/plan6-privy-capability-report.md and plan6a1-venue-facts.md).

Testnet values are the official Robinhood Chain testnet (contract §1, [LIVE]).
Mainnet is intentionally absent here: this program is testnet-only until Plan 7.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ChainConfig:
    name: str
    chain_id: int
    rpc_url: str


# Official Robinhood Chain testnet (chain id 46630 / 0xb626), verified via
# `eth_chainId` on rpc.testnet.chain.robinhood.com (contract §1).
ROBINHOOD_CHAIN_TESTNET = ChainConfig(
    name="robinhood-chain-testnet",
    chain_id=46630,
    rpc_url="https://rpc.testnet.chain.robinhood.com",
)

_CHAINS = {"testnet": ROBINHOOD_CHAIN_TESTNET}

# What this module explicitly does NOT provide (kept blocked on purpose).
STILL_BLOCKED = (
    "lighter_signing",       # domain / canonical preimage / hash / encoding
    "lighter_api_endpoint",  # Lighter REST base URL (assumed, unverified)
    "lighter_credentials",   # account index / API-key index / subaccount
    "usdg_deposit_contracts",
)


def robinhood_chain(environment: str = "testnet") -> ChainConfig:
    """Return the Robinhood Chain L1 config for ``environment`` (testnet only).

    Fails closed for anything other than ``testnet`` so a misconfiguration can
    never silently point at a mainnet/real-money chain.
    """
    try:
        return _CHAINS[environment]
    except KeyError:
        raise ValueError(
            f"unknown/unsupported chain environment {environment!r}; "
            "only 'testnet' is available (testnet-only until Plan 7)"
        ) from None
