"""Append-only risk-decision records (Plan 7, Phase 3C).

Every authoritative risk evaluation (ALLOW / DENY / HALT) is persisted as an
immutable :class:`RiskDecision` with its machine-readable reason codes, human
summary, the exact checks (limits + observed values), and the snapshot ids it
was derived from. ``risk_decision_id`` is wired into the proposal approval seam
so an approved proposal is bound to the exact ALLOW that authorized it. No secret
material is stored.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Column, Index, JSON, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.v1.models import utcnow


class RiskDecision(SQLModel, table=True):
    __tablename__ = "live_risk_decisions"
    __table_args__ = (
        UniqueConstraint("risk_decision_id", name="uq_risk_decision_id"),
        Index("ix_risk_decision_agent", "live_agent_id"),
        Index("ix_risk_decision_proposal", "proposal_id"),
        Index("ix_risk_decision_created_at", "created_at"),
        CheckConstraint(
            "decision IN ('ALLOW','DENY','HALT')", name="ck_risk_decision_decision"
        ),
        CheckConstraint("scope IN ('AGENT','GLOBAL')", name="ck_risk_decision_scope"),
        CheckConstraint(
            "environment IN ('testnet','mainnet')", name="ck_risk_decision_environment"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    risk_decision_id: str
    scope: str = "AGENT"
    decision: str
    proposal_id: Optional[str] = None
    live_agent_id: Optional[int] = None
    agent_id: Optional[int] = None
    environment: str
    reason_codes: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    summary: str = ""
    checks: Optional[list] = Field(default=None, sa_column=Column(JSON, nullable=True))
    market_snapshot_id: Optional[str] = None
    reconciliation_run_id: Optional[str] = None
    correlation_id: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: Optional[datetime] = None


__all__ = ["RiskDecision"]
