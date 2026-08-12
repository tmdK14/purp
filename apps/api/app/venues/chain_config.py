"""Robinhood Chain L1 RPC configuration (Plan 6 / Plan 7).

This module holds the **layer-1 chain** RPC endpoint and chain id for the
Robinhood Chain. It is deliberately SEPARATE from Lighter venue signing/API:

- Setting these values resolves ONLY the generic Robinhood-Chain RPC blocker.
- It does NOT resolve, and MUST NOT be read as resolving: Lighter signing
  (domain/preimage/encoding), the Lighter API endpoint, Lighter credentials,
  the account/API-key index, or the USDG deposit contracts. Those stay blocked
  (see docs/live-trading/plan6-privy-capability-report.md and plan6a1-venue-facts.md).

Testnet values are the official Robinhood Chain testnet (contract §1, [LIVE]).

Mainnet (Plan 7) is available ONLY when the operator supplies the Robinhood
Chain mainnet L1 RPC endpoint via ``settings.mainnet_l1_rpc_url``. There is NO
verified in-repo default for that URL: a blank value (or any environment other
than ``testnet``/``mainnet``) fails closed with :class:`ValueError`, so a
misconfiguration can never silently point at a mainnet/real-money chain.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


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

# Verified Robinhood Chain MAINNET L1 chain id (mainnet_facts.L1_DEPOSIT_CHAIN_ID,
# reported by /api/v1/deposit/networks as "Robinhood Mainnet"). The RPC URL has no
# verified in-repo default and is supplied by the operator via settings.
ROBINHOOD_CHAIN_MAINNET_CHAIN_ID = 4663

# What this module explicitly does NOT provide (kept blocked on purpose).
STILL_BLOCKED = (
    "lighter_signing",       # domain / canonical preimage / hash / encoding
    "lighter_api_endpoint",  # Lighter REST base URL (assumed, unverified)
    "lighter_credentials",   # account index / API-key index / subaccount
    "usdg_deposit_contracts",
)


def _default_settings() -> Any:
    """The app config singleton (injectable override for tests)."""
    from app.config import settings

    return settings


def robinhood_chain(
    environment: str = "testnet", *, settings: Optional[Any] = None
) -> ChainConfig:
    """Return the Robinhood Chain L1 config for ``environment``.

    * ``"testnet"`` → the official Robinhood Chain testnet (chain id 46630); the
      RPC URL is the verified in-repo default. ``settings`` is ignored.
    * ``"mainnet"`` → the Robinhood Chain mainnet (chain id 4663), but ONLY when
      ``settings.mainnet_l1_rpc_url`` is non-blank (the operator-supplied L1 RPC
      endpoint). A blank URL fails closed (:class:`ValueError`).

    Anything else fails closed so a misconfiguration can never silently point at
    a mainnet/real-money chain. ``settings`` defaults to the app config singleton
    and is injectable for tests.
    """
    if environment == "testnet":
        return ROBINHOOD_CHAIN_TESTNET
    if environment == "mainnet":
        cfg = settings if settings is not None else _default_settings()
        rpc_url = (getattr(cfg, "mainnet_l1_rpc_url", "") or "").strip()
        if not rpc_url:
            raise ValueError(
                "Robinhood Chain mainnet L1 config is unavailable: "
                "mainnet_l1_rpc_url is blank (set PURP_MAINNET_L1_RPC_URL to the "
                "operator-supplied mainnet L1 RPC endpoint). Fail closed."
            )
        return ChainConfig(
            name="robinhood-chain-mainnet",
            chain_id=ROBINHOOD_CHAIN_MAINNET_CHAIN_ID,
            rpc_url=rpc_url,
        )
    raise ValueError(
        f"unknown/unsupported chain environment {environment!r}; "
        "expected 'testnet' or 'mainnet'"
    )
