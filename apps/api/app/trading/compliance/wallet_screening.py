"""Wallet screening decisioning (Plan 4).

Records append-only :class:`WalletScreeningDecision` rows and maps a screening
result to its contribution to eligibility. A SANCTIONED wallet contributes a
sanctions-class REJECTED eligibility signal; the screening layer never *grants*
eligibility (a CLEAR result contributes nothing positive on its own).

No floats. No network calls.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional

from sqlmodel import Session, select

from app.trading.compliance.eligibility import EligibilityState, ReasonCode
from app.trading.models.compliance import WalletScreeningDecision


class ScreeningResult(str, Enum):
    CLEAR = "CLEAR"
    FLAGGED = "FLAGGED"
    SANCTIONED = "SANCTIONED"
    UNKNOWN = "UNKNOWN"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class EligibilityContribution:
    """A screening result's contribution to the eligibility state machine.

    ``state`` is ``None`` when the result contributes nothing (a CLEAR wallet
    does not by itself make a user eligible).
    """

    state: Optional[EligibilityState]
    reason_code: Optional[str] = None


def screening_to_eligibility(result: str) -> EligibilityContribution:
    """Map a screening result to its eligibility contribution.

    * SANCTIONED -> sanctions-class REJECTED.
    * FLAGGED -> MANUAL_REVIEW.
    * UNKNOWN -> UNKNOWN (fail closed).
    * PROVIDER_UNAVAILABLE -> PROVIDER_UNAVAILABLE (fail closed).
    * CLEAR -> no contribution (never grants eligibility on its own).
    """

    result = ScreeningResult(result).value

    if result == ScreeningResult.SANCTIONED:
        return EligibilityContribution(
            state=EligibilityState.REJECTED, reason_code=ReasonCode.SANCTIONS.value
        )
    if result == ScreeningResult.FLAGGED:
        return EligibilityContribution(state=EligibilityState.MANUAL_REVIEW)
    if result == ScreeningResult.UNKNOWN:
        return EligibilityContribution(state=EligibilityState.UNKNOWN)
    if result == ScreeningResult.PROVIDER_UNAVAILABLE:
        return EligibilityContribution(state=EligibilityState.PROVIDER_UNAVAILABLE)
    # CLEAR
    return EligibilityContribution(state=None)


class WalletScreeningService:
    """Records append-only :class:`WalletScreeningDecision` rows."""

    def record_decision(
        self,
        session: Session,
        *,
        environment: str,
        user_id: int,
        wallet_address: str,
        result: str,
        provider: str,
        provider_event_id: str,
        screening_policy_version: int,
        risk_category: Optional[str] = None,
        provider_evidence_ref: Optional[str] = None,
        expires_at: Optional[datetime] = None,
    ) -> WalletScreeningDecision:
        """Idempotent by ``(provider, provider_event_id)``."""

        existing = session.exec(
            select(WalletScreeningDecision).where(
                WalletScreeningDecision.provider == provider,
                WalletScreeningDecision.provider_event_id == provider_event_id,
            )
        ).first()
        if existing is not None:
            return existing

        row = WalletScreeningDecision(
            environment=environment,
            user_id=user_id,
            wallet_address=wallet_address,
            result=ScreeningResult(result).value,
            risk_category=risk_category,
            screening_policy_version=screening_policy_version,
            provider=provider,
            provider_event_id=provider_event_id,
            provider_evidence_ref=provider_evidence_ref,
            expires_at=expires_at,
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return row

    def latest_decision(
        self, session: Session, *, user_id: int, environment: str, wallet_address: str
    ) -> Optional[WalletScreeningDecision]:
        return session.exec(
            select(WalletScreeningDecision)
            .where(
                WalletScreeningDecision.user_id == user_id,
                WalletScreeningDecision.environment == environment,
                WalletScreeningDecision.wallet_address == wallet_address,
            )
            .order_by(
                WalletScreeningDecision.created_at.desc(),  # type: ignore[attr-defined]
                WalletScreeningDecision.id.desc(),  # type: ignore[attr-defined]
            )
        ).first()


__all__ = [
    "ScreeningResult",
    "EligibilityContribution",
    "screening_to_eligibility",
    "WalletScreeningService",
]
