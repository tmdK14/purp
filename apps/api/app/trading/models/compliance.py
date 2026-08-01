"""Eligibility & wallet-screening persistence (Plan 4).

Append-only decisions using minimal necessary data. No identity documents are
stored — only a provider-evidence reference, a decision, a versioned policy, and
an expiry. ``environment`` CHECK-constrained to ``testnet``/``mainnet``.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Column, String, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.v1.models import utcnow

_ENV_CHECK = "environment IN ('testnet','mainnet')"

_ELIGIBILITY_STATES = (
    "APPROVED", "REJECTED", "UNKNOWN", "MANUAL_REVIEW", "EXPIRED", "PROVIDER_UNAVAILABLE",
)
_ELIGIBILITY_LIST = ", ".join(f"'{s}'" for s in _ELIGIBILITY_STATES)


class EligibilityDecision(SQLModel, table=True):
    __tablename__ = "live_eligibility_decisions"
    __table_args__ = (
        # Each provider event is recorded at most once (idempotent webhook/poll).
        UniqueConstraint("provider", "provider_event_id", name="uq_eligibility_provider_event"),
        CheckConstraint(_ENV_CHECK, name="ck_eligibility_environment"),
        CheckConstraint(f"state IN ({_ELIGIBILITY_LIST})", name="ck_eligibility_state"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    user_id: int = Field(index=True)
    live_agent_id: Optional[int] = Field(default=None, index=True)
    state: str = Field(index=True)
    reason_code: Optional[str] = Field(default=None)  # e.g. SANCTIONS, JURISDICTION, AGE
    eligibility_policy_version: int
    provider: str
    provider_event_id: str
    provider_evidence_ref: Optional[str] = Field(default=None)
    expires_at: Optional[datetime] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)


class WalletScreeningDecision(SQLModel, table=True):
    __tablename__ = "live_wallet_screening_decisions"
    __table_args__ = (
        UniqueConstraint("provider", "provider_event_id", name="uq_screening_provider_event"),
        CheckConstraint(_ENV_CHECK, name="ck_screening_environment"),
        CheckConstraint(
            "result IN ('CLEAR','FLAGGED','SANCTIONED','UNKNOWN','PROVIDER_UNAVAILABLE')",
            name="ck_screening_result",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    user_id: int = Field(index=True)
    wallet_address: str = Field(index=True)
    result: str = Field(index=True)
    risk_category: Optional[str] = Field(default=None)
    screening_policy_version: int
    provider: str
    provider_event_id: str
    provider_evidence_ref: Optional[str] = Field(default=None)
    expires_at: Optional[datetime] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
