"""Robinhood Chain Lighter endpoint selection (Plan 2).

Selects the venue REST base URL from the environment name. This module holds
URLs only and never a credential (contract §1). The original elliot.ai Lighter
deployment is intentionally not reachable from here.
"""
from __future__ import annotations

# Verified live on 2026-08-01 (contract §1).
_BASE_URLS = {
    "mainnet": "https://api.rh.lighter.xyz",
    "testnet": "https://api.rh-testnet.lighter.xyz",
}

VALID_ENVIRONMENTS = frozenset(_BASE_URLS)


def lighter_base_url(environment: str) -> str:
    """Return the Robinhood Chain Lighter REST base URL for ``environment``.

    Raises ``ValueError`` for anything other than ``testnet``/``mainnet`` so a
    misconfiguration fails closed rather than defaulting to a live venue.
    """
    try:
        return _BASE_URLS[environment]
    except KeyError:
        raise ValueError(
            f"unknown lighter environment {environment!r}; "
            f"expected one of {sorted(VALID_ENVIRONMENTS)}"
        ) from None
