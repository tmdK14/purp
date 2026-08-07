"""Trade-proposal tables (Plan 7, Phase 3A).

The authoritative, deterministic *pre-submission* decision object and its
append-only transition log. A :class:`TradeProposal` is derived deterministically
from (agent, strategy version, strategy run, market snapshot, normalized order
intent) via :mod:`app.trading.execution.proposal_identity`, so the same logical
proposal always yields the same ``proposal_id``/``client_order_id`` and
``idempotency_key`` makes creation exactly-once at the database level.

A proposal sits *above* the immutable execution ledger
(:mod:`app.trading.models.execution`): its ``state`` follows the proposal
lifecycle (:class:`~app.trading.domain.proposal_states.ProposalState`), while the
ledger records what actually reached a venue. In Phase 3A nothing is ever
submitted — an ``APPROVED`` proposal's terminal runtime output is the sanitized
``PreparedOrderPreview`` stored on ``prepared_preview_json`` — and the runtime
can never move a proposal into ``SUBMITTING`` while global submission is disabled.

Every monetary/quantity column is a fixed-precision :class:`~decimal.Decimal`
(``PreciseNumeric`` / ``NUMERIC(38, 18)``); ``float`` inputs are rejected at the
domain boundary in ``__init__``. Immutability is enforced at the ORM
``Session`` level: :class:`TradeProposal` exposes only a narrow lifecycle
whitelist and :class:`ProposalTransition` is fully append-only (see
:mod:`app.trading.models.immutability`). No plaintext secret, key, token, or
signature is ever stored on either table.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import CheckConstraint, Column, Index, JSON, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.trading.domain.proposal_states import ProposalState
from app.v1.models import decimal_field, utcnow

# Built from the enum so the model-level CHECK cannot silently drift from the
# proposal state machine. The Alembic migration snapshots these literals
# separately (a migration must never import an app enum).
_PROPOSAL_STATE_NAMES = ", ".join(f"'{s.name}'" for s in ProposalState)


def _reject_floats(model_name: str, fields: tuple[str, ...], data: dict) -> None:
    """Reject ``float`` inputs to exact-decimal fields at the domain boundary."""
    for name in fields:
        if isinstance(data.get(name), float):
            raise TypeError(
                f"{model_name}.{name} must be a Decimal, not a float; "
                "financial values must never be floats"
            )


_PROPOSAL_DECIMAL_FIELDS: tuple[str, ...] = (
    "quantity",
    "price",
    "stop_price",
    "take_profit_price",
    "confidence",
    "cumulative_filled_qty",
    "remaining_qty",
)


class TradeProposal(SQLModel, table=True):
    """One authoritative trade proposal (deterministic, approval-gated).

    Content is frozen at creation; only the lifecycle whitelist
    (:mod:`app.trading.models.immutability`) moves as the proposal is approved,
    rejected, cancelled, expired, or reconciled.
    """

    __tablename__ = "live_trade_proposals"
    __table_args__ = (
        UniqueConstraint("proposal_id", name="uq_trade_proposal_proposal_id"),
        UniqueConstraint("idempotency_key", name="uq_trade_proposal_idempotency"),
        UniqueConstraint("client_order_id", name="uq_trade_proposal_client_order_id"),
        Index("ix_trade_proposal_agent_state", "live_agent_id", "state"),
        Index("ix_trade_proposal_state", "state"),
        Index("ix_trade_proposal_created_at", "created_at"),
        Index("ix_trade_proposal_expires_at", "expires_at"),
        CheckConstraint(
            "environment IN ('testnet','mainnet')",
            name="ck_trade_proposal_environment",
        ),
        CheckConstraint("side IN ('buy','sell')", name="ck_trade_proposal_side"),
        CheckConstraint(
            "approval_mode IN ('MANUAL','AUTONOMOUS')",
            name="ck_trade_proposal_approval_mode",
        ),
        CheckConstraint(
            f"state IN ({_PROPOSAL_STATE_NAMES})",
            name="ck_trade_proposal_state",
        ),
        CheckConstraint("quantity > 0", name="ck_trade_proposal_quantity_positive"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # Deterministic business id (never invented by a client). Uniqueness +
    # lookups are served by uq_trade_proposal_proposal_id.
    proposal_id: str

    # Bindings / provenance.
    live_agent_id: int = Field(foreign_key="live_agents.id")
    agent_id: int
    strategy_version_id: int = Field(foreign_key="agent_versions.id")
    environment: str
    # Opaque references (populated by Phase 3B/3C; nullable in 3A).
    strategy_run_id: Optional[str] = None
    market_snapshot_id: Optional[str] = None
    risk_decision_id: Optional[str] = None

    # Normalized order intent.
    market: str
    market_id: int
    side: str
    order_type: str
    time_in_force: str
    reduce_only: bool = False
    quantity: Decimal = decimal_field("0")
    price: Optional[Decimal] = decimal_field(nullable=True)
    stop_price: Optional[Decimal] = decimal_field(nullable=True)
    take_profit_price: Optional[Decimal] = decimal_field(nullable=True)

    # Decision metadata.
    rationale: str = ""
    confidence: Optional[Decimal] = decimal_field(nullable=True)

    # Identity / idempotency.
    client_order_id: str
    idempotency_key: str
    canonical_payload_hash: str = ""
    correlation_id: str = ""

    # Lifecycle (mutable whitelist). Lookups served by ix_trade_proposal_state
    # and ix_trade_proposal_agent_state.
    state: str = Field(default=ProposalState.PROPOSED.value)
    approval_mode: str = "MANUAL"
    approved_by: Optional[str] = None
    last_reason_code: Optional[str] = None
    venue_order_id: Optional[str] = None
    cumulative_filled_qty: Decimal = decimal_field("0")
    remaining_qty: Optional[Decimal] = decimal_field(nullable=True)

    # The sanitized PreparedOrderPreview (submission_disabled=True), stored once
    # at creation because it is fully deterministic from the intent.
    prepared_preview_json: Optional[dict] = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )

    # Timestamps.
    generated_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
    approved_at: Optional[datetime] = None
    rejected_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    expired_at: Optional[datetime] = None
    submitted_at: Optional[datetime] = None
    reconciled_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        _reject_floats("TradeProposal", _PROPOSAL_DECIMAL_FIELDS, data)
        super().__init__(**data)


class ProposalTransition(SQLModel, table=True):
    """An append-only record of one proposal lifecycle transition.

    Records exactly what the audit trail (Plan 7, Phase 3A §10) requires:
    proposal id, previous/new state, actor type, reason code, timestamp, the
    idempotency-key *fingerprint* (never the raw key), and the correlation/run
    id. No secret material is ever recorded.
    """

    __tablename__ = "live_proposal_transitions"
    __table_args__ = (
        Index("ix_proposal_transition_proposal", "proposal_pk"),
        Index("ix_proposal_transition_created_at", "created_at"),
        CheckConstraint(
            f"new_state IN ({_PROPOSAL_STATE_NAMES})",
            name="ck_proposal_transition_new_state",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    proposal_pk: int = Field(foreign_key="live_trade_proposals.id")
    proposal_id: str
    prev_state: Optional[str] = None
    new_state: str
    actor_type: str
    actor_id: Optional[str] = None
    reason_code: str
    idempotency_key_fingerprint: Optional[str] = None
    correlation_id: str = ""
    via_reconciliation: bool = False
    created_at: datetime = Field(default_factory=utcnow)


__all__ = ["TradeProposal", "ProposalTransition"]
