"""The immutable execution ledger for live trading (Plan 2, Task 5).

These SQLModel tables record the full lifecycle of a live order as an
append-only ledger, so the exact sequence of what an agent intended, what was
sent to the venue, what filled, and how the account looked can be reconstructed
and audited after the fact:

* :class:`OrderIntent` -- the fully immutable record of a single order the
  policy engine decided to place. It snapshots the agent's dedicated venue
  sub-account (``venue_account_index``), the exact strategy/mandate/authorization
  versions in force, and the order parameters. ``idempotency_key`` and the
  per-subaccount ``client_order_index`` make placement exactly-once at the
  database level.
* :class:`VenueOrder` -- the one operational row per intent (1:1). Its ``state``
  and fill/timestamp fields move as the order progresses; everything else is
  frozen. A composite foreign key ties it to *its own agent's* intent so a
  venue order can never be linked across agents.
* :class:`VenueFill` -- an immutable, idempotently-ingested fill. ``trade_id`` is
  UNIQUE so the same venue trade is only ever recorded once.
* :class:`PositionSnapshot` / :class:`BalanceSnapshot` -- immutable observations
  of the agent's positions and balances at a point in time (reconciliation or
  stream).
* :class:`ReconciliationIncident` -- a divergence detected between our ledger
  and the venue. Immutable except for its resolution.

Every monetary or quantity column is a fixed-precision ``Decimal`` via the V1
``decimal_field`` helper (``PreciseNumeric`` / ``NUMERIC(38, 18)``); no
floating-point value is ever stored. Models that carry money reject ``float``
inputs to their decimal fields at construction (see each ``__init__``), so a
lossy 64-bit float can never reach the storage layer through the domain
boundary. Immutability is enforced at the ORM ``Session`` level -- see
:mod:`app.trading.models.immutability`.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    ForeignKeyConstraint,
    Index,
    JSON,
    UniqueConstraint,
)
from sqlmodel import Field, SQLModel

from app.trading.domain.states import OrderState
from app.v1.models import decimal_field, utcnow


# Built from the enum so the database CHECK can never silently drift from the
# order state machine: every :class:`OrderState` name, and only those, is
# permitted.
_ORDER_STATE_NAMES = ", ".join(f"'{state.name}'" for state in OrderState)


def _reject_floats(model_name: str, fields: tuple[str, ...], data: dict) -> None:
    """Reject ``float`` inputs to exact-decimal fields at the domain boundary.

    SQLModel table models skip Pydantic validation, so this guard -- not a
    field_validator -- is what keeps a lossy 64-bit float out of an
    exact-decimal ledger column before it can reach the storage layer.
    """
    for name in fields:
        if isinstance(data.get(name), float):
            raise TypeError(
                f"{model_name}.{name} must be a Decimal, not a float; "
                "financial values must never be floats"
            )


# --------------------------------------------------------------------------- #
# OrderIntent
# --------------------------------------------------------------------------- #
_ORDER_INTENT_DECIMAL_FIELDS: tuple[str, ...] = (
    "quantity",
    "limit_price",
    "slippage_bps",
    "expected_pre_position",
    "max_post_position",
)


class OrderIntent(SQLModel, table=True):
    """The fully immutable record of one order the policy engine decided to place.

    Snapshots the dedicated venue sub-account and the exact governance versions
    (strategy/mandate/authorization) in force at decision time, so the authority
    to place this order is auditable forever. ``idempotency_key`` is UNIQUE and
    ``(venue_account_index, client_order_index)`` is UNIQUE, making placement
    exactly-once at the database level.
    """

    __tablename__ = "live_order_intents"
    __table_args__ = (
        Index("uq_order_intent_idempotency", "idempotency_key", unique=True),
        Index(
            "uq_order_intent_subaccount_coid",
            "venue_account_index",
            "client_order_index",
            unique=True,
        ),
        # Referenced by the VenueOrder composite FK so an order can only ever be
        # tied to its own agent's intent.
        UniqueConstraint("id", "live_agent_id", name="uq_order_intent_id_agent"),
        CheckConstraint(
            "environment IN ('testnet','mainnet')",
            name="ck_order_intent_environment",
        ),
        CheckConstraint("side IN ('buy','sell')", name="ck_order_intent_side"),
        CheckConstraint(
            "order_type IN ('marketable_limit')",
            name="ck_order_intent_order_type",
        ),
        CheckConstraint(
            "quantity > 0 AND limit_price > 0",
            name="ck_order_intent_positive_qty_price",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    # The dedicated Lighter sub-account, snapshotted from the live agent so the
    # intent is self-describing even if the agent row later changes.
    venue_account_index: int
    strategy_version_id: int = Field(foreign_key="agent_versions.id")
    mandate_version_id: int = Field(foreign_key="risk_mandate_versions.id")
    effective_risk_authorization_id: int = Field(
        foreign_key="effective_risk_authorizations.id"
    )
    market: str
    market_id: int
    side: str
    order_type: str = "marketable_limit"
    reduce_only: bool = False
    quantity: Decimal = decimal_field("0")
    limit_price: Decimal = decimal_field("0")
    slippage_bps: Decimal = decimal_field("0")
    expected_pre_position: Decimal = decimal_field("0")
    max_post_position: Decimal = decimal_field("0")
    client_order_index: int
    # Epoch MILLISECONDS -- exceeds PostgreSQL's 32-bit `integer` (max ~2.1e9)
    # by three orders of magnitude, so it must be BIGINT. Declared explicitly
    # because SQLModel maps a bare `int` to INTEGER, which silently worked in
    # SQLite tests and then rejected every real order with
    # `NumericValueOutOfRange` against PostgreSQL.
    order_expiry_ms: int = Field(sa_column=Column(BigInteger, nullable=False))
    idempotency_key: str
    correlation_id: str = ""
    environment: str
    created_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        _reject_floats("OrderIntent", _ORDER_INTENT_DECIMAL_FIELDS, data)
        super().__init__(**data)


# --------------------------------------------------------------------------- #
# VenueOrder
# --------------------------------------------------------------------------- #
_VENUE_ORDER_DECIMAL_FIELDS: tuple[str, ...] = (
    "cumulative_filled_qty",
    "remaining_cancelled_qty",
    "average_fill_price",
)


class VenueOrder(SQLModel, table=True):
    """The one operational row per intent (1:1); its state and fills move.

    Everything except the whitelisted lifecycle/fill fields is frozen. The
    composite foreign key ``(order_intent_id, live_agent_id)`` references the
    intent's ``(id, live_agent_id)`` so a venue order can never be linked to a
    different agent's intent than its own.
    """

    __tablename__ = "live_venue_orders"
    __table_args__ = (
        UniqueConstraint("order_intent_id", name="uq_venue_order_intent"),
        # A plain unique index: multiple NULLs are permitted on both SQLite and
        # PostgreSQL, so an order not yet assigned a venue index never collides.
        Index(
            "uq_venue_order_venue_index",
            "venue_order_index",
            unique=True,
        ),
        # Referenced by the VenueFill composite FK.
        UniqueConstraint("id", "live_agent_id", name="uq_venue_order_id_agent"),
        ForeignKeyConstraint(
            ["order_intent_id", "live_agent_id"],
            ["live_order_intents.id", "live_order_intents.live_agent_id"],
            name="fk_venue_order_intent_agent",
        ),
        CheckConstraint(
            f"state IN ({_ORDER_STATE_NAMES})",
            name="ck_venue_order_state",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    order_intent_id: int = Field(foreign_key="live_order_intents.id")
    live_agent_id: int
    venue_account_index: int
    client_order_index: int
    venue_order_index: Optional[int] = None
    state: str = Field(default=OrderState.INTENT_CREATED.value, index=True)
    payload_hash: str = ""
    cumulative_filled_qty: Decimal = decimal_field("0")
    remaining_cancelled_qty: Decimal = decimal_field("0")
    average_fill_price: Optional[Decimal] = decimal_field(nullable=True)
    final_venue_status: Optional[int] = None
    submitted_at: Optional[datetime] = None
    acknowledged_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        _reject_floats("VenueOrder", _VENUE_ORDER_DECIMAL_FIELDS, data)
        super().__init__(**data)


# --------------------------------------------------------------------------- #
# VenueFill
# --------------------------------------------------------------------------- #
_VENUE_FILL_DECIMAL_FIELDS: tuple[str, ...] = ("size", "price", "fee")


class VenueFill(SQLModel, table=True):
    """An immutable, idempotently-ingested fill against a venue order.

    ``trade_id`` is UNIQUE so the same venue trade is recorded exactly once no
    matter how many times it is streamed or replayed. The composite foreign key
    ``(venue_order_id, live_agent_id)`` ties the fill to its own agent's order.
    """

    __tablename__ = "live_venue_fills"
    __table_args__ = (
        UniqueConstraint("trade_id", name="uq_venue_fill_trade"),
        ForeignKeyConstraint(
            ["venue_order_id", "live_agent_id"],
            ["live_venue_orders.id", "live_venue_orders.live_agent_id"],
            name="fk_venue_fill_order_agent",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    venue_order_id: int = Field(foreign_key="live_venue_orders.id", index=True)
    live_agent_id: int
    trade_id: int
    size: Decimal = decimal_field("0")
    price: Decimal = decimal_field("0")
    fee: Decimal = decimal_field("0")
    is_maker: bool = False
    sequence: int = 0
    filled_at: datetime
    payload_hash: str = ""
    created_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        _reject_floats("VenueFill", _VENUE_FILL_DECIMAL_FIELDS, data)
        super().__init__(**data)


# --------------------------------------------------------------------------- #
# PositionSnapshot
# --------------------------------------------------------------------------- #
_POSITION_SNAPSHOT_DECIMAL_FIELDS: tuple[str, ...] = (
    "signed_size",
    "avg_entry_price",
    "position_value",
    "unrealized_pnl",
    "liquidation_price",
)


class PositionSnapshot(SQLModel, table=True):
    """An immutable observation of an agent's position at a point in time."""

    __tablename__ = "live_position_snapshots"

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    venue_account_index: int
    market: str
    market_id: int
    signed_size: Decimal = decimal_field("0")
    avg_entry_price: Decimal = decimal_field("0")
    position_value: Decimal = decimal_field("0")
    unrealized_pnl: Decimal = decimal_field("0")
    liquidation_price: Optional[Decimal] = decimal_field(nullable=True)
    source: str = "reconciliation"
    observed_at: datetime = Field(index=True)
    created_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        _reject_floats(
            "PositionSnapshot", _POSITION_SNAPSHOT_DECIMAL_FIELDS, data
        )
        super().__init__(**data)


# --------------------------------------------------------------------------- #
# BalanceSnapshot
# --------------------------------------------------------------------------- #
_BALANCE_SNAPSHOT_DECIMAL_FIELDS: tuple[str, ...] = (
    "collateral",
    "available_balance",
    "total_asset_value",
)


class BalanceSnapshot(SQLModel, table=True):
    """An immutable observation of an agent's balances at a point in time."""

    __tablename__ = "live_balance_snapshots"

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    venue_account_index: int
    collateral: Decimal = decimal_field("0")
    available_balance: Decimal = decimal_field("0")
    total_asset_value: Decimal = decimal_field("0")
    observed_at: datetime = Field(index=True)
    created_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        _reject_floats(
            "BalanceSnapshot", _BALANCE_SNAPSHOT_DECIMAL_FIELDS, data
        )
        super().__init__(**data)


# --------------------------------------------------------------------------- #
# ReconciliationIncident
# --------------------------------------------------------------------------- #
class ReconciliationIncident(SQLModel, table=True):
    """A detected divergence between our ledger and the venue.

    Immutable except for its resolution fields (``resolved``, ``resolution``,
    ``resolved_at``): the facts of what diverged are frozen; only the record of
    how it was addressed moves after insert.
    """

    __tablename__ = "live_reconciliation_incidents"
    __table_args__ = (
        CheckConstraint(
            "reason IN ('POSITION_MISMATCH','ORDER_MISMATCH','UNKNOWN_ORDER',"
            "'BALANCE_MISMATCH','STALE_DATA','NONCE_MISMATCH')",
            name="ck_recon_incident_reason",
        ),
        CheckConstraint(
            "severity IN ('info','warning','critical')",
            name="ck_recon_incident_severity",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    venue_account_index: int
    reason: str
    severity: str
    order_intent_id: Optional[int] = Field(
        default=None, foreign_key="live_order_intents.id"
    )
    venue_order_id: Optional[int] = Field(
        default=None, foreign_key="live_venue_orders.id"
    )
    expected_json: dict = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    observed_json: dict = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    exposure_impact: str = ""
    corrective_action: str = ""
    resolved: bool = False
    resolution: str = ""
    detected_at: datetime = Field(default_factory=utcnow)
    resolved_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)
