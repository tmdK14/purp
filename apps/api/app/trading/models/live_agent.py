"""Live-trading domain tables: the operational agent and its immutable governance.

These SQLModel tables model an agent's transition from a paper/backtest V1
``StrategyAgent`` into a venue-connected live agent, plus the append-only
governance records that authorize it to trade with real capital:

* :class:`LiveAgent` -- the mutable operational row (one-to-one with a V1
  ``strategy_agents`` row). Holds the current lifecycle ``state`` and the
  provisioned Lighter sub-account/API-key indices.
* :class:`RiskMandateVersion` -- an immutable, append-only versioned risk
  mandate. A correction is a *new* version, never an edit.
* :class:`EffectiveRiskAuthorization` -- which mandate version is currently in
  force for an agent. Immutable except for ``status`` (active ->
  superseded/revoked).
* :class:`UserApproval` -- a fully immutable record that a user approved a
  specific, content-hashed subject (a strategy version, a mandate, mainnet
  activation, a fee schedule, ...).

Every monetary or quantity column is a fixed-precision ``Decimal`` via the V1
``decimal_field`` helper (``PreciseNumeric`` / ``NUMERIC(38, 18)``). No
floating-point value is ever stored: :class:`RiskMandateVersion` additionally
rejects float inputs to its decimal fields at construction, so a float can
never reach the storage layer through the domain boundary.

Immutability is enforced at the ORM ``Session`` level -- see
:mod:`app.trading.models.immutability`, which is activated on import of this
package.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import CheckConstraint, Column, Index, JSON
from sqlmodel import Field, SQLModel

from app.trading.domain.states import AgentState
from app.v1.models import decimal_field, utcnow


# Built from the enum so the database CHECK can never silently drift from the
# state machine: every :class:`AgentState` name, and only those, is permitted.
_AGENT_STATE_NAMES = ", ".join(f"'{state.name}'" for state in AgentState)


# Exact-decimal fields of :class:`RiskMandateVersion`. Kept at module scope (not
# a class attribute) so it is not swept up as a Pydantic private attribute, and
# so ``__init__`` can consult it before ``super().__init__`` has run. It exists
# so a float input can be rejected at the domain boundary rather than reaching
# the storage layer.
_MANDATE_DECIMAL_FIELDS: tuple[str, ...] = (
    "max_leverage",
    "max_position_notional_per_market",
    "max_total_deployed_margin",
    "max_single_order_notional",
    "daily_loss_halt",
    "max_drawdown",
    "normal_slippage_bps",
    "max_emergency_slippage_bps",
)


class LiveAgent(SQLModel, table=True):
    """The mutable operational row for one live agent (spec: live-trading).

    One-to-one with a V1 ``strategy_agents`` row (``agent_id`` is UNIQUE). The
    venue sub-account/API-key indices are null until the agent is provisioned
    on Lighter; the composite unique index treats those NULLs as distinct so
    many not-yet-provisioned agents can coexist in the same environment.
    """

    __tablename__ = "live_agents"
    __table_args__ = (
        CheckConstraint(
            "environment IN ('testnet','mainnet')",
            name="ck_live_agent_environment",
        ),
        CheckConstraint(
            f"state IN ({_AGENT_STATE_NAMES})",
            name="ck_live_agent_state",
        ),
        # NULL venue_account_index rows are distinct on both PostgreSQL and
        # SQLite, so pre-provisioning rows never collide on this index.
        Index(
            "uq_live_agent_env_subaccount",
            "environment",
            "venue_account_index",
            unique=True,
        ),
        # One live agent per strategy agent. Declared as a unique *index* so
        # the ORM metadata matches the live01agent01 migration exactly and
        # `alembic check` stays clean.
        Index("uq_live_agent_agent_id", "agent_id", unique=True),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id")
    environment: str
    state: str = Field(default=AgentState.DRAFT.value, index=True)
    # Dedicated Lighter sub-account / API-key indices. Null until provisioned.
    venue_account_index: Optional[int] = None
    venue_api_key_index: Optional[int] = None
    active_strategy_version_id: Optional[int] = Field(
        default=None, foreign_key="agent_versions.id"
    )
    active_mandate_version_id: Optional[int] = Field(
        default=None, foreign_key="risk_mandate_versions.id"
    )
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class RiskMandateVersion(SQLModel, table=True):
    """An immutable, append-only versioned risk mandate (spec: live-trading).

    Once inserted a mandate version is never edited or deleted: a change is a
    new ``version_number`` for the same ``live_agent_id``. The immutability
    guard enforces this at the ORM layer; ``content_hash`` binds the row to the
    exact canonical mandate content a user approved.

    All monetary/quantity fields are exact ``Decimal`` and reject float inputs
    at construction (see :meth:`__init__`).
    """

    __tablename__ = "risk_mandate_versions"
    __table_args__ = (
        Index(
            "uq_mandate_agent_version",
            "live_agent_id",
            "version_number",
            unique=True,
        ),
        CheckConstraint("version_number > 0", name="ck_mandate_version_positive"),
        CheckConstraint(
            "recovery_mode IN ('manual','automatic')",
            name="ck_mandate_recovery_mode",
        ),
        CheckConstraint(
            "max_emergency_slippage_bps >= normal_slippage_bps",
            name="ck_mandate_emergency_ge_normal",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    version_number: int
    permitted_markets: list[str] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    max_leverage: Decimal = decimal_field("0")
    max_position_notional_per_market: Decimal = decimal_field("0")
    max_total_deployed_margin: Decimal = decimal_field("0")
    max_single_order_notional: Decimal = decimal_field("0")
    daily_loss_halt: Decimal = decimal_field("0")
    max_drawdown: Decimal = decimal_field("0")
    normal_slippage_bps: Decimal = decimal_field("0")
    max_emergency_slippage_bps: Decimal = decimal_field("0")
    max_open_positions: int = 0
    recovery_mode: str = "manual"
    content_hash: str = ""
    approved_by: Optional[int] = Field(default=None, foreign_key="users.id")
    approved_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        # Reject floats at the domain boundary. SQLModel table models skip
        # Pydantic validation, so this guard -- not a field_validator -- is what
        # keeps a lossy 64-bit float out of an exact-decimal mandate.
        for name in _MANDATE_DECIMAL_FIELDS:
            if isinstance(data.get(name), float):
                raise TypeError(
                    f"RiskMandateVersion.{name} must be a Decimal, not a float; "
                    "financial values must never be floats"
                )
        super().__init__(**data)


class EffectiveRiskAuthorization(SQLModel, table=True):
    """Which mandate version is currently in force for an agent.

    Immutable except for ``status``: the authorization moves from ``active`` to
    ``superseded`` (a newer authorization took over) or ``revoked``. The
    ``idempotency_key`` makes issuing an authorization exactly-once at the
    database level.
    """

    __tablename__ = "effective_risk_authorizations"
    __table_args__ = (
        Index(
            "ix_effective_risk_idempotency_key",
            "idempotency_key",
            unique=True,
        ),
        CheckConstraint(
            "status IN ('active','superseded','revoked')",
            name="ck_effective_risk_status",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    mandate_version_id: int = Field(foreign_key="risk_mandate_versions.id")
    authorized_by: Optional[int] = Field(default=None, foreign_key="users.id")
    authorized_at: datetime
    status: str = "active"
    idempotency_key: str
    created_at: datetime = Field(default_factory=utcnow)


class UserApproval(SQLModel, table=True):
    """A fully immutable record that a user approved a content-hashed subject.

    Never edited or deleted. ``idempotency_key`` makes recording an approval
    exactly-once at the database level; ``content_hash`` binds the approval to
    the exact bytes that were approved.
    """

    __tablename__ = "user_approvals"
    __table_args__ = (
        Index(
            "ix_user_approval_idempotency_key",
            "idempotency_key",
            unique=True,
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    live_agent_id: Optional[int] = Field(
        default=None, foreign_key="live_agents.id", index=True
    )
    # e.g. strategy_version, risk_mandate_version, mainnet_activation,
    # creation_fee, performance_fee_terms, autonomy_authority.
    approval_type: str
    subject_type: str
    subject_id: str
    subject_version: str
    content_hash: str
    approved_at: datetime
    correlation_id: str = ""
    idempotency_key: str
    created_at: datetime = Field(default_factory=utcnow)
