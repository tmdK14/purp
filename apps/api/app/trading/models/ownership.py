"""Explicit live-agent ownership & subaccount bindings (Plan 5, Decision P3).

Authorization for every agent-scoped route resolves through these explicit,
authoritative bindings — never by ad-hoc traversal of ``StrategyAgent.owner``
inside a router. Ownership is backfilled once from the currently authoritative
``strategy_agents.owner_user_id`` via a reviewed migration; it is never silently
changed thereafter (an ownership transfer is a separate explicit workflow,
outside ordinary Plan 5 routes).

- ``LiveAgentOwnershipBinding`` — one ACTIVE binding per live agent, append-only
  (only ``transfer_state`` moves, ACTIVE → SUPERSEDED, during an explicit
  transfer).
- ``LiveAgentSubaccountBinding`` — the dedicated Lighter subaccount for an agent
  in an environment; unique among ACTIVE bindings so a subaccount can never be
  reused across agents. The browser never supplies a subaccount index; the
  backend resolves it here.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlalchemy import text as sa_text
from sqlmodel import Field, SQLModel

from app.v1.models import utcnow

_ENV_CHECK = "environment IN ('testnet','mainnet')"


class LiveAgentOwnershipBinding(SQLModel, table=True):
    __tablename__ = "live_agent_ownership_bindings"
    __table_args__ = (
        UniqueConstraint(
            "live_agent_id", "binding_version", name="uq_ownership_binding_version"
        ),
        # Exactly one ACTIVE ownership binding per live agent.
        Index(
            "uq_ownership_active",
            "live_agent_id",
            unique=True,
            sqlite_where=sa_text("transfer_state='ACTIVE'"),
            postgresql_where=sa_text("transfer_state='ACTIVE'"),
        ),
        CheckConstraint(
            "transfer_state IN ('ACTIVE','TRANSFER_PENDING','SUPERSEDED')",
            name="ck_ownership_transfer_state",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(index=True)
    owner_user_id: int = Field(index=True)
    binding_version: int = Field(default=1)
    creation_evidence: str = Field(default="backfill:strategy_agents.owner_user_id")
    transfer_state: str = Field(default="ACTIVE", index=True)  # mutable whitelist
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)


class LiveAgentSubaccountBinding(SQLModel, table=True):
    __tablename__ = "live_agent_subaccount_bindings"
    __table_args__ = (
        UniqueConstraint(
            "live_agent_id", "environment", "binding_version",
            name="uq_subaccount_binding_version",
        ),
        # One ACTIVE subaccount per (agent, environment).
        Index(
            "uq_subaccount_active_per_agent",
            "live_agent_id", "environment",
            unique=True,
            sqlite_where=sa_text("status='ACTIVE'"),
            postgresql_where=sa_text("status='ACTIVE'"),
        ),
        # A subaccount index is never reused across agents while ACTIVE.
        Index(
            "uq_subaccount_active_per_index",
            "environment", "subaccount_index",
            unique=True,
            sqlite_where=sa_text("status='ACTIVE'"),
            postgresql_where=sa_text("status='ACTIVE'"),
        ),
        CheckConstraint(_ENV_CHECK, name="ck_subaccount_environment"),
        CheckConstraint(
            "status IN ('PENDING','ACTIVE','RELEASED')", name="ck_subaccount_status"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(index=True)
    environment: str = Field(index=True)
    subaccount_index: int
    binding_version: int = Field(default=1)
    status: str = Field(default="PENDING", index=True)  # mutable whitelist
    provisioning_evidence: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)
