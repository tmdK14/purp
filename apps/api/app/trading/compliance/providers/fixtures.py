"""TEST-ONLY deterministic provider fixtures (Plan 4).

WARNING: these adapters return *configured* decisions and MUST NEVER be wired
into production. They exist solely for unit/integration tests (and an isolated
testnet config). Production wiring must use the fail-closed defaults in
:mod:`app.trading.compliance.providers.ports`.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.trading.compliance.providers.ports import (
    ProviderEligibilityResult,
    ProviderScreeningResult,
)


@dataclass(frozen=True, slots=True)
class FixtureEligibilityProvider:
    """TEST-ONLY: returns a fixed eligibility result for every call."""

    result: ProviderEligibilityResult

    def check_eligibility(
        self, *, user_id: int, environment: str
    ) -> ProviderEligibilityResult:
        return self.result


@dataclass(frozen=True, slots=True)
class FixtureWalletScreeningProvider:
    """TEST-ONLY: returns a fixed screening result for every call."""

    result: ProviderScreeningResult

    def screen_wallet(
        self, *, user_id: int, environment: str, wallet_address: str
    ) -> ProviderScreeningResult:
        return self.result


__all__ = [
    "FixtureEligibilityProvider",
    "FixtureWalletScreeningProvider",
]
