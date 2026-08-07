"""Reconciliation run records + worker heartbeat (Plan 7, Phase 3E).

:class:`ReconciliationRun` is an append-only fact: one read-only reconciliation
cycle over an agent's (or the global) proposals/orders, with its source
freshness, detected mismatches, unresolved items, and resulting health
(HEALTHY / DEGRADED / STALE / HALTED). :class:`WorkerHeartbeat` is a single
mutable operational row per worker/environment (like the workflow lock) that the
risk engine consumes to detect a dead reconciliation worker. Nothing here writes
to a venue; no secret material is stored.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Column, Index, JSON, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.v1.models import utcnow


class ReconciliationRun(SQLModel, table=True):
    __tablename__ = "live_reconciliation_runs"
    __table_args__ = (
        UniqueConstraint("recon_run_id", name="uq_recon_run_id"),
        Index("ix_recon_run_agent", "live_agent_id"),
        Index("ix_recon_run_created_at", "created_at"),
        CheckConstraint("scope IN ('AGENT','GLOBAL')", name="ck_recon_run_scope"),
        CheckConstraint(
            "health IN ('HEALTHY','DEGRADED','STALE','HALTED')",
            name="ck_recon_run_health",
        ),
        CheckConstraint(
            "environment IN ('testnet','mainnet')", name="ck_recon_run_environment"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    recon_run_id: str
    scope: str = "AGENT"
    live_agent_id: Optional[int] = None
    account_index: Optional[int] = None
    environment: str
    health: str = "HEALTHY"
    started_at: datetime = Field(default_factory=utcnow)
    completed_at: Optional[datetime] = None
    orders_checked: int = 0
    mismatches_count: int = 0
    unknown_count: int = 0
    source_freshness: Optional[dict] = Field(default=None, sa_column=Column(JSON, nullable=True))
    mismatches: Optional[list] = Field(default=None, sa_column=Column(JSON, nullable=True))
    unresolved: Optional[list] = Field(default=None, sa_column=Column(JSON, nullable=True))
    correlation_id: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class WorkerHeartbeat(SQLModel, table=True):
    """A mutable single-row-per-worker heartbeat (NOT append-only)."""

    __tablename__ = "live_worker_heartbeats"
    __table_args__ = (
        UniqueConstraint("worker", "environment", name="uq_worker_heartbeat"),
        CheckConstraint(
            "environment IN ('testnet','mainnet')", name="ck_worker_heartbeat_environment"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    worker: str
    environment: str
    status: str = "IDLE"
    last_beat_at: datetime = Field(default_factory=utcnow)
    cycles: int = 0
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


__all__ = ["ReconciliationRun", "WorkerHeartbeat"]
