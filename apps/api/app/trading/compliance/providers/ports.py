"""Provider ports for eligibility & wallet screening (Plan 4).

These are the *interfaces* the compliance services depend on. No real vendor is
bound here. The production defaults deliberately **fail closed**: they return
``PROVIDER_UNAVAILABLE`` and never ``APPROVED``/``CLEAR``, so an unwired or
degraded provider can only ever withhold eligibility — never grant it. Real
adapters and test fixtures are supplied out of band; only explicit test
fixtures (see :mod:`app.trading.compliance.providers.fixtures`) may return a
positive decision.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Protocol, runtime_checkable

from app.trading.compliance.eligibility import EligibilityState
from app.trading.compliance.wallet_screening import ScreeningResult


@dataclass(frozen=True, slots=True)
class ProviderEligibilityResult:
    """A provider's eligibility verdict — minimal, no identity documents."""

    state: EligibilityState
    provider: str
    provider_event_id: str
    reason_code: Optional[str] = None
    provider_evidence_ref: Optional[str] = None
    expires_at: Optional[datetime] = None


@dataclass(frozen=True, slots=True)
class ProviderScreeningResult:
    """A provider's wallet-screening verdict."""

    result: ScreeningResult
    provider: str
    provider_event_id: str
    risk_category: Optional[str] = None
    provider_evidence_ref: Optional[str] = None
    expires_at: Optional[datetime] = None


@runtime_checkable
class EligibilityProviderPort(Protocol):
    def check_eligibility(
        self, *, user_id: int, environment: str
    ) -> ProviderEligibilityResult: ...


@runtime_checkable
class WalletScreeningProviderPort(Protocol):
    def screen_wallet(
        self, *, user_id: int, environment: str, wallet_address: str
    ) -> ProviderScreeningResult: ...


class UnavailableEligibilityProvider:
    """Production default: fail closed with ``PROVIDER_UNAVAILABLE``.

    Never returns ``APPROVED``. Until a real adapter is wired, eligibility is
    withheld rather than granted.
    """

    provider: str = "unavailable"

    def check_eligibility(
        self, *, user_id: int, environment: str
    ) -> ProviderEligibilityResult:
        return ProviderEligibilityResult(
            state=EligibilityState.PROVIDER_UNAVAILABLE,
            provider=self.provider,
            provider_event_id=f"unavailable:{environment}:{user_id}",
        )


class UnavailableWalletScreeningProvider:
    """Production default: fail closed with ``PROVIDER_UNAVAILABLE``.

    Never returns ``CLEAR``.
    """

    provider: str = "unavailable"

    def screen_wallet(
        self, *, user_id: int, environment: str, wallet_address: str
    ) -> ProviderScreeningResult:
        return ProviderScreeningResult(
            result=ScreeningResult.PROVIDER_UNAVAILABLE,
            provider=self.provider,
            provider_event_id=f"unavailable:{environment}:{wallet_address}",
        )


# Production wiring MUST use the fail-closed defaults.
PRODUCTION_ELIGIBILITY_PROVIDER: EligibilityProviderPort = UnavailableEligibilityProvider()
PRODUCTION_WALLET_SCREENING_PROVIDER: WalletScreeningProviderPort = (
    UnavailableWalletScreeningProvider()
)


__all__ = [
    "ProviderEligibilityResult",
    "ProviderScreeningResult",
    "EligibilityProviderPort",
    "WalletScreeningProviderPort",
    "UnavailableEligibilityProvider",
    "UnavailableWalletScreeningProvider",
    "PRODUCTION_ELIGIBILITY_PROVIDER",
    "PRODUCTION_WALLET_SCREENING_PROVIDER",
]
