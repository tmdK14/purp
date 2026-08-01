"""live-trading plan 2: immutable execution ledger tables

Revision ID: live02exec01
Revises: live01agent01
Create Date: 2026-08-01 12:00:00.000000

Adds the append-only execution ledger for live trading (Plan 2, Task 5):

- ``live_order_intents``: the fully immutable record of an order the policy
  engine decided to place. ``idempotency_key`` is UNIQUE and
  ``(venue_account_index, client_order_index)`` is UNIQUE, making placement
  exactly-once. A composite UNIQUE ``(id, live_agent_id)`` exists so the venue
  order can reference *its own agent's* intent. CHECK constraints bound
  ``environment``, ``side``, ``order_type`` and require positive qty/price.
- ``live_venue_orders``: the one operational row per intent (1:1). Its ``state``
  CHECK enumerates every ``OrderState`` name so it cannot drift from the state
  machine. A composite FK ``(order_intent_id, live_agent_id)`` ->
  ``live_order_intents(id, live_agent_id)`` prevents cross-agent linkage; a
  plain unique index on ``venue_order_index`` allows multiple NULLs; a composite
  UNIQUE ``(id, live_agent_id)`` is referenced by the fill FK.
- ``live_venue_fills``: immutable, idempotently-ingested fills. ``trade_id`` is
  UNIQUE; a composite FK ``(venue_order_id, live_agent_id)`` ->
  ``live_venue_orders(id, live_agent_id)`` prevents cross-agent linkage.
- ``live_position_snapshots`` / ``live_balance_snapshots``: immutable
  point-in-time observations.
- ``live_reconciliation_incidents``: a detected divergence, immutable except for
  its resolution. CHECK constraints bound ``reason`` and ``severity``.

Every monetary/quantity column is exact ``NUMERIC(38, 18)`` (TEXT affinity on
SQLite, matching the ORM's ``PreciseNumeric``). The composite foreign keys are
added through ``batch_alter_table`` so the migration runs unchanged on SQLite
(table rebuild) and PostgreSQL (in-place), mirroring the ``live01agent01``
circular-reference pattern.

Reversible: ``downgrade()`` drops the six tables in reverse dependency order.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

from app.trading.domain.states import OrderState


revision: str = "live02exec01"
down_revision: Union[str, None] = "live01agent01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# NUMERIC(38, 18) with a TEXT variant on SQLite -- the only exact SQLite
# storage, matching the ORM's PreciseNumeric.
NUMERIC = sa.Numeric(38, 18).with_variant(sa.String(), "sqlite")


def _money(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        NUMERIC,
        nullable=nullable,
        server_default=None if nullable else sa.text("0"),
    )


# Built from the enum so the CHECK matches the order state machine exactly.
_ORDER_STATE_NAMES = ", ".join(f"'{state.name}'" for state in OrderState)


def upgrade() -> None:
    op.create_table(
        "live_order_intents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "live_agent_id",
            sa.Integer(),
            sa.ForeignKey("live_agents.id"),
            nullable=False,
        ),
        sa.Column("venue_account_index", sa.Integer(), nullable=False),
        sa.Column(
            "strategy_version_id",
            sa.Integer(),
            sa.ForeignKey("agent_versions.id"),
            nullable=False,
        ),
        sa.Column(
            "mandate_version_id",
            sa.Integer(),
            sa.ForeignKey("risk_mandate_versions.id"),
            nullable=False,
        ),
        sa.Column(
            "effective_risk_authorization_id",
            sa.Integer(),
            sa.ForeignKey("effective_risk_authorizations.id"),
            nullable=False,
        ),
        sa.Column("market", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("market_id", sa.Integer(), nullable=False),
        sa.Column("side", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "order_type",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="marketable_limit",
        ),
        sa.Column("reduce_only", sa.Boolean(), nullable=False),
        _money("quantity"),
        _money("limit_price"),
        _money("slippage_bps"),
        _money("expected_pre_position"),
        _money("max_post_position"),
        sa.Column("client_order_index", sa.Integer(), nullable=False),
        sa.Column("order_expiry_ms", sa.Integer(), nullable=False),
        sa.Column(
            "idempotency_key", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column(
            "correlation_id",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        sa.Column("environment", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("id", "live_agent_id", name="uq_order_intent_id_agent"),
        sa.CheckConstraint(
            "environment IN ('testnet','mainnet')",
            name="ck_order_intent_environment",
        ),
        sa.CheckConstraint("side IN ('buy','sell')", name="ck_order_intent_side"),
        sa.CheckConstraint(
            "order_type IN ('marketable_limit')",
            name="ck_order_intent_order_type",
        ),
        sa.CheckConstraint(
            "quantity > 0 AND limit_price > 0",
            name="ck_order_intent_positive_qty_price",
        ),
    )
    with op.batch_alter_table("live_order_intents", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_live_order_intents_live_agent_id"),
            ["live_agent_id"],
            unique=False,
        )
        batch_op.create_index(
            "uq_order_intent_idempotency", ["idempotency_key"], unique=True
        )
        batch_op.create_index(
            "uq_order_intent_subaccount_coid",
            ["venue_account_index", "client_order_index"],
            unique=True,
        )

    op.create_table(
        "live_venue_orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "order_intent_id",
            sa.Integer(),
            sa.ForeignKey("live_order_intents.id"),
            nullable=False,
        ),
        sa.Column("live_agent_id", sa.Integer(), nullable=False),
        sa.Column("venue_account_index", sa.Integer(), nullable=False),
        sa.Column("client_order_index", sa.Integer(), nullable=False),
        sa.Column("venue_order_index", sa.Integer(), nullable=True),
        sa.Column(
            "state",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="INTENT_CREATED",
        ),
        sa.Column(
            "payload_hash",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        _money("cumulative_filled_qty"),
        _money("remaining_cancelled_qty"),
        _money("average_fill_price", nullable=True),
        sa.Column("final_venue_status", sa.Integer(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("order_intent_id", name="uq_venue_order_intent"),
        sa.UniqueConstraint("id", "live_agent_id", name="uq_venue_order_id_agent"),
        sa.CheckConstraint(
            f"state IN ({_ORDER_STATE_NAMES})",
            name="ck_venue_order_state",
        ),
    )
    with op.batch_alter_table("live_venue_orders", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_live_venue_orders_state"), ["state"], unique=False
        )
        # Plain unique index: multiple NULLs are allowed on both SQLite and PG.
        batch_op.create_index(
            "uq_venue_order_venue_index", ["venue_order_index"], unique=True
        )
        # Composite FK to the intent's (id, live_agent_id): no cross-agent link.
        batch_op.create_foreign_key(
            "fk_venue_order_intent_agent",
            "live_order_intents",
            ["order_intent_id", "live_agent_id"],
            ["id", "live_agent_id"],
        )

    op.create_table(
        "live_venue_fills",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "venue_order_id",
            sa.Integer(),
            sa.ForeignKey("live_venue_orders.id"),
            nullable=False,
        ),
        sa.Column("live_agent_id", sa.Integer(), nullable=False),
        sa.Column("trade_id", sa.Integer(), nullable=False),
        _money("size"),
        _money("price"),
        _money("fee"),
        sa.Column("is_maker", sa.Boolean(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("filled_at", sa.DateTime(), nullable=False),
        sa.Column(
            "payload_hash",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("trade_id", name="uq_venue_fill_trade"),
    )
    with op.batch_alter_table("live_venue_fills", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_live_venue_fills_venue_order_id"),
            ["venue_order_id"],
            unique=False,
        )
        # Composite FK to the order's (id, live_agent_id): no cross-agent link.
        batch_op.create_foreign_key(
            "fk_venue_fill_order_agent",
            "live_venue_orders",
            ["venue_order_id", "live_agent_id"],
            ["id", "live_agent_id"],
        )

    op.create_table(
        "live_position_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "live_agent_id",
            sa.Integer(),
            sa.ForeignKey("live_agents.id"),
            nullable=False,
        ),
        sa.Column("venue_account_index", sa.Integer(), nullable=False),
        sa.Column("market", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("market_id", sa.Integer(), nullable=False),
        _money("signed_size"),
        _money("avg_entry_price"),
        _money("position_value"),
        _money("unrealized_pnl"),
        _money("liquidation_price", nullable=True),
        sa.Column(
            "source",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="reconciliation",
        ),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    with op.batch_alter_table("live_position_snapshots", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_live_position_snapshots_live_agent_id"),
            ["live_agent_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_live_position_snapshots_observed_at"),
            ["observed_at"],
            unique=False,
        )

    op.create_table(
        "live_balance_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "live_agent_id",
            sa.Integer(),
            sa.ForeignKey("live_agents.id"),
            nullable=False,
        ),
        sa.Column("venue_account_index", sa.Integer(), nullable=False),
        _money("collateral"),
        _money("available_balance"),
        _money("total_asset_value"),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    with op.batch_alter_table("live_balance_snapshots", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_live_balance_snapshots_live_agent_id"),
            ["live_agent_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_live_balance_snapshots_observed_at"),
            ["observed_at"],
            unique=False,
        )

    op.create_table(
        "live_reconciliation_incidents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "live_agent_id",
            sa.Integer(),
            sa.ForeignKey("live_agents.id"),
            nullable=False,
        ),
        sa.Column("venue_account_index", sa.Integer(), nullable=False),
        sa.Column("reason", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("severity", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "order_intent_id",
            sa.Integer(),
            sa.ForeignKey("live_order_intents.id"),
            nullable=True,
        ),
        sa.Column(
            "venue_order_id",
            sa.Integer(),
            sa.ForeignKey("live_venue_orders.id"),
            nullable=True,
        ),
        sa.Column("expected_json", sa.JSON(), nullable=False),
        sa.Column("observed_json", sa.JSON(), nullable=False),
        sa.Column(
            "exposure_impact",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "corrective_action",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "resolved", sa.Boolean(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "resolution",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        sa.Column("detected_at", sa.DateTime(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "reason IN ('POSITION_MISMATCH','ORDER_MISMATCH','UNKNOWN_ORDER',"
            "'BALANCE_MISMATCH','STALE_DATA','NONCE_MISMATCH')",
            name="ck_recon_incident_reason",
        ),
        sa.CheckConstraint(
            "severity IN ('info','warning','critical')",
            name="ck_recon_incident_severity",
        ),
    )
    with op.batch_alter_table(
        "live_reconciliation_incidents", schema=None
    ) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_live_reconciliation_incidents_live_agent_id"),
            ["live_agent_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table(
        "live_reconciliation_incidents", schema=None
    ) as batch_op:
        batch_op.drop_index(
            batch_op.f("ix_live_reconciliation_incidents_live_agent_id")
        )
    op.drop_table("live_reconciliation_incidents")

    with op.batch_alter_table("live_balance_snapshots", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_live_balance_snapshots_observed_at"))
        batch_op.drop_index(batch_op.f("ix_live_balance_snapshots_live_agent_id"))
    op.drop_table("live_balance_snapshots")

    with op.batch_alter_table("live_position_snapshots", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_live_position_snapshots_observed_at"))
        batch_op.drop_index(
            batch_op.f("ix_live_position_snapshots_live_agent_id")
        )
    op.drop_table("live_position_snapshots")

    with op.batch_alter_table("live_venue_fills", schema=None) as batch_op:
        batch_op.drop_constraint("fk_venue_fill_order_agent", type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_live_venue_fills_venue_order_id"))
    op.drop_table("live_venue_fills")

    with op.batch_alter_table("live_venue_orders", schema=None) as batch_op:
        batch_op.drop_constraint(
            "fk_venue_order_intent_agent", type_="foreignkey"
        )
        batch_op.drop_index("uq_venue_order_venue_index")
        batch_op.drop_index(batch_op.f("ix_live_venue_orders_state"))
    op.drop_table("live_venue_orders")

    with op.batch_alter_table("live_order_intents", schema=None) as batch_op:
        batch_op.drop_index("uq_order_intent_subaccount_coid")
        batch_op.drop_index("uq_order_intent_idempotency")
        batch_op.drop_index(batch_op.f("ix_live_order_intents_live_agent_id"))
    op.drop_table("live_order_intents")
