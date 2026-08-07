"""Strategy-evaluation run + signal tables (Plan 7, Phase 3B).

A :class:`StrategyRun` is one deterministic evaluation of a live agent's active
strategy version over the latest available market bars. It emits zero or more
:class:`StrategySignal` rows, each of which may become a NON-SUBMITTING Phase 3A
:class:`~app.trading.models.proposals.TradeProposal` (linked by ``proposal_id``).
Both tables are append-only facts (immutability guard): an evaluation is a
historical record, never edited. The run is keyed by a deterministic ``run_id``
so re-evaluating the same (agent, strategy version, spec hash, bar slot) is
idempotent and never produces a duplicate run or a duplicate proposal.

Every monetary/quantity column is a fixed-precision :class:`~decimal.Decimal`;
``float`` inputs are rejected at the domain boundary. No secret material is ever
stored. Nothing here signs or submits.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Optional

from sqlalchemy import CheckConstraint, Column, Index, JSON, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.v1.models import decimal_field, utcnow


class StrategyRunStatus(StrEnum):
    COMPLETED = "COMPLETED"
    NO_DATA = "NO_DATA"
    STALE = "STALE"
    SPEC_INVALID = "SPEC_INVALID"
    SKIPPED = "SKIPPED"


_RUN_STATUS_NAMES = ", ".join(f"'{s.name}'" for s in StrategyRunStatus)


def _reject_floats(model_name: str, fields: tuple[str, ...], data: dict) -> None:
    for name in fields:
        if isinstance(data.get(name), float):
            raise TypeError(
                f"{model_name}.{name} must be a Decimal, not a float; "
                "financial values must never be floats"
            )


class StrategyRun(SQLModel, table=True):
    """One deterministic strategy evaluation (append-only fact)."""

    __tablename__ = "live_strategy_runs"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_strategy_run_run_id"),
        Index("ix_strategy_run_agent", "live_agent_id"),
        Index("ix_strategy_run_created_at", "created_at"),
        CheckConstraint(
            f"status IN ({_RUN_STATUS_NAMES})", name="ck_strategy_run_status"
        ),
        CheckConstraint(
            "environment IN ('testnet','mainnet')", name="ck_strategy_run_environment"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: str
    live_agent_id: int = Field(foreign_key="live_agents.id")
    agent_id: int
    strategy_version_id: int = Field(foreign_key="agent_versions.id")
    spec_hash: str
    compiler_version: str = ""
    environment: str
    status: str = StrategyRunStatus.COMPLETED.value
    evaluated_at: datetime = Field(default_factory=utcnow)
    bar_timestamp: Optional[datetime] = None
    markets_evaluated: int = 0
    signals_emitted: int = 0
    proposals_created: int = 0
    detail: Optional[dict] = Field(default=None, sa_column=Column(JSON, nullable=True))
    correlation_id: str = ""
    created_at: datetime = Field(default_factory=utcnow)


_SIGNAL_DECIMAL_FIELDS: tuple[str, ...] = (
    "confidence",
    "quantity",
    "price",
    "stop_price",
    "take_profit_price",
)


class StrategySignal(SQLModel, table=True):
    """One per-market evaluation outcome (append-only fact)."""

    __tablename__ = "live_strategy_signals"
    __table_args__ = (
        Index("ix_strategy_signal_run", "run_pk"),
        Index("ix_strategy_signal_created_at", "created_at"),
        CheckConstraint("side IN ('buy','sell')", name="ck_strategy_signal_side"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    run_pk: int = Field(foreign_key="live_strategy_runs.id")
    run_id: str
    market: str
    market_id: int
    should_enter: bool = False
    side: str = "buy"
    confidence: Optional[Decimal] = decimal_field(nullable=True)
    rationale: str = ""
    order_type: str = ""
    time_in_force: str = ""
    quantity: Optional[Decimal] = decimal_field(nullable=True)
    price: Optional[Decimal] = decimal_field(nullable=True)
    stop_price: Optional[Decimal] = decimal_field(nullable=True)
    take_profit_price: Optional[Decimal] = decimal_field(nullable=True)
    blocked_by: Optional[dict] = Field(default=None, sa_column=Column(JSON, nullable=True))
    market_snapshot_id: Optional[str] = None
    proposal_id: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        _reject_floats("StrategySignal", _SIGNAL_DECIMAL_FIELDS, data)
        super().__init__(**data)


__all__ = ["StrategyRun", "StrategySignal", "StrategyRunStatus"]
