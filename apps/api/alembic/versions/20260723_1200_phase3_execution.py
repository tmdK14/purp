"""phase3 trade intents, risk engine and paper execution

Revision ID: a1c4f7e93b20
Revises: 74ac0c85427e
Create Date: 2026-07-23 12:00:00.000000

Adds the mutable risk-state row, per-position funding accruals, and the order,
fill, position and risk-decision columns that realistic paper execution needs.

CHECK constraints are altered through ``batch_alter_table`` because SQLite
cannot ALTER a constraint in place; the same path is correct on PostgreSQL.

Phase 2 spelled a direction ``buy``/``sell``; Phase 3 splits that into
``action`` x ``side``. The two vocabularies are not inter-translatable --
``buy`` is ambiguous between opening a long and reducing a short -- so this
migration refuses to run against rows that still use the old spelling rather
than guessing. Setting ``PURP_PHASE3_PURGE_LEGACY_INTENTS=1`` opts in to
deleting them (and the rows referencing them) instead.

The downgrade is deliberately **lossy**: the widened statuses only exist from
this revision onward, so ``status='expired'`` is rewritten to ``'cancelled'``
on both ``orders`` and ``trade_intents`` before the narrow constraints come
back. An expired row that is downgraded and upgraded again reads as cancelled.
"""
from __future__ import annotations

import os
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = "a1c4f7e93b20"
down_revision: Union[str, None] = "74ac0c85427e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


NUMERIC = sa.Numeric(38, 18)

PURGE_FLAG = "PURP_PHASE3_PURGE_LEGACY_INTENTS"
LEGACY_SIDES = "('buy','sell')"


def _money(name: str, *, nullable: bool = False, default: str = "0") -> sa.Column:
    return sa.Column(
        name,
        NUMERIC,
        nullable=nullable,
        server_default=None if nullable else sa.text(default),
    )


def _legacy_side_count(table: str) -> int:
    bind = op.get_bind()
    return int(
        bind.execute(
            sa.text(f"SELECT COUNT(*) FROM {table} WHERE side IN {LEGACY_SIDES}")
        ).scalar()
        or 0
    )


def _refuse_legacy_sides(table: str, count: int) -> None:
    raise RuntimeError(
        f"{count} row(s) in {table} still use the Phase 2 side vocabulary "
        f"('buy'/'sell'). Phase 3 replaces it with action x side, and the two "
        f"are not inter-translatable: 'buy' is ambiguous between opening a long "
        f"and reducing a short, so this migration will not guess. Either "
        f"rewrite those rows yourself, or re-run this migration with "
        f"{PURGE_FLAG}=1 to delete them -- and, for trade_intents, the orders, "
        f"fills and risk_decisions rows that reference them, detaching any "
        f"v1_agent_decisions rows from them -- as part of the upgrade. "
        f"Nothing has been changed."
    )


def _purge_legacy_trade_intents() -> None:
    legacy = f"SELECT id FROM trade_intents WHERE side IN {LEGACY_SIDES}"
    op.execute(
        "DELETE FROM fills WHERE order_id IN "
        f"(SELECT id FROM orders WHERE trade_intent_id IN ({legacy}))"
    )
    op.execute(f"DELETE FROM orders WHERE trade_intent_id IN ({legacy})")
    op.execute(f"DELETE FROM risk_decisions WHERE trade_intent_id IN ({legacy})")
    # ``v1_agent_decisions.trade_intent_id`` is a nullable FK to this table.
    # Detaching rather than deleting keeps the agent's reasoning record, which
    # is audit evidence in its own right; leaving it attached would abort the
    # whole purge on PostgreSQL and silently dangle on SQLite.
    op.execute(
        "UPDATE v1_agent_decisions SET trade_intent_id = NULL "
        f"WHERE trade_intent_id IN ({legacy})"
    )
    op.execute(f"DELETE FROM trade_intents WHERE side IN {LEGACY_SIDES}")


def _handle_legacy_sides() -> None:
    """Fail loudly, or purge on explicit opt-in, before any DDL runs.

    Running first means the default path leaves the database untouched rather
    than raising part-way through a batch table rebuild.
    """
    if op.get_context().as_sql:
        # Offline (--sql) rendering has no database to inspect.
        return
    opted_in = os.environ.get(PURGE_FLAG) == "1"
    for table in ("trade_intents", "positions"):
        count = _legacy_side_count(table)
        if not count:
            continue
        if not opted_in:
            _refuse_legacy_sides(table, count)
        if table == "trade_intents":
            _purge_legacy_trade_intents()
        else:
            op.execute(f"DELETE FROM positions WHERE side IN {LEGACY_SIDES}")


def upgrade() -> None:
    _handle_legacy_sides()

    op.create_table(
        "vault_risk_state",
        sa.Column("vault_id", sa.Integer(), nullable=False),
        sa.Column("close_only", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("close_only_reason", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=""),
        sa.Column("close_only_since", sa.DateTime(), nullable=True),
        sa.Column("requires_manual_reset", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("day_boundary_date", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=""),
        _money("day_start_nav"),
        _money("peak_nav"),
        sa.Column("last_intent_at", sa.DateTime(), nullable=True),
        sa.Column("state_version", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["vault_id"], ["vaults.id"]),
        sa.PrimaryKeyConstraint("vault_id"),
        sa.CheckConstraint(
            "close_only_reason IN ('','daily_loss','drawdown','disconnected','paused','manual')",
            name="ck_vault_risk_state_reason",
        ),
        # A close-only row with no reason, or a reason with close-only off, is a
        # risk posture nobody can explain after the fact. Neither may be stored.
        sa.CheckConstraint(
            "(close_only = false AND close_only_reason = '')"
            " OR (close_only = true AND close_only_reason <> '')",
            name="ck_vault_risk_state_close_only_coherent",
        ),
    )

    op.create_table(
        "position_funding_accruals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("position_id", sa.Integer(), nullable=False),
        sa.Column("vault_id", sa.Integer(), nullable=False),
        sa.Column("period_key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        _money("funding_rate"),
        _money("position_notional"),
        _money("amount"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["position_id"], ["positions.id"]),
        sa.ForeignKeyConstraint(["vault_id"], ["vaults.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_funding_position_period",
        "position_funding_accruals",
        ["position_id", "period_key"],
        unique=True,
    )
    op.create_index(
        "ix_position_funding_accruals_position_id", "position_funding_accruals", ["position_id"]
    )
    op.create_index(
        "ix_position_funding_accruals_vault_id", "position_funding_accruals", ["vault_id"]
    )

    op.add_column("vaults", _money("cash_balance"))

    with op.batch_alter_table("trade_intents") as batch:
        batch.add_column(
            sa.Column("action", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="open")
        )
        batch.drop_constraint("ck_trade_intent_status", type_="check")
        batch.create_check_constraint(
            "ck_trade_intent_status",
            "status IN ('received','validating','approved','rejected','ordered',"
            "'completed','cancelled','failed','expired')",
        )
        batch.create_check_constraint(
            "ck_trade_intent_action", "action IN ('open','increase','reduce','close')"
        )
        batch.create_check_constraint("ck_trade_intent_side", "side IN ('long','short')")

    with op.batch_alter_table("orders") as batch:
        batch.add_column(
            sa.Column("client_order_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("action", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="open")
        )
        batch.add_column(
            sa.Column("time_in_force", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="gtc")
        )
        batch.add_column(
            sa.Column("reduce_only", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.add_column(_money("filled_quantity"))
        batch.add_column(_money("remaining_quantity"))
        batch.add_column(_money("fees_paid"))
        batch.add_column(
            sa.Column("rejection_code", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="")
        )
        batch.add_column(sa.Column("sequence", sa.Integer(), nullable=False, server_default=sa.text("0")))
        batch.add_column(sa.Column("expires_at", sa.DateTime(), nullable=True))
        # How the order executed, split from which book priced it. Widening
        # this constraint is the act of deleting the "no real order" gate, and
        # the name says so; `venue` is deliberately left unconstrained so that
        # adding a market never touches the safety constraint by accident.
        batch.add_column(
            sa.Column(
                "execution_mode",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="paper",
            )
        )
        batch.alter_column("venue", server_default="")
        batch.drop_constraint("ck_order_status", type_="check")
        batch.create_check_constraint(
            "ck_order_status",
            "status IN ('pending','submitted','partially_filled','filled',"
            "'cancelled','rejected','failed','expired')",
        )
        batch.create_check_constraint(
            "ck_order_execution_mode_simulated", "execution_mode IN ('paper','shadow')"
        )
        batch.create_check_constraint(
            "ck_order_shadow_names_its_venue",
            "execution_mode <> 'shadow' OR venue <> ''",
        )
        batch.create_check_constraint("ck_order_side", "side IN ('long','short')")
        batch.create_check_constraint(
            "ck_order_action", "action IN ('open','increase','reduce','close')"
        )
        batch.create_check_constraint(
            "ck_order_time_in_force", "time_in_force IN ('gtc','ioc','fok')"
        )
    op.create_index("ix_order_pending_expiry", "orders", ["status", "expires_at"])

    with op.batch_alter_table("fills") as batch:
        batch.add_column(sa.Column("is_maker", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("sequence", sa.Integer(), nullable=False, server_default=sa.text("0")))

    with op.batch_alter_table("positions") as batch:
        batch.add_column(_money("fees_paid"))
        batch.add_column(_money("funding_paid"))
        batch.add_column(_money("average_exit_price", nullable=True))
        batch.add_column(_money("exited_quantity"))
        batch.add_column(_money("total_bought"))
        batch.add_column(_money("total_sold"))
        batch.create_check_constraint("ck_position_side", "side IN ('long','short')")

    with op.batch_alter_table("risk_decisions") as batch:
        batch.add_column(
            sa.Column("rejected_rule", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="")
        )
        batch.add_column(_money("limit_value", nullable=True))
        batch.add_column(_money("requested_value", nullable=True))
        batch.add_column(_money("evaluation_ms"))


def downgrade() -> None:
    with op.batch_alter_table("risk_decisions") as batch:
        for name in ("evaluation_ms", "requested_value", "limit_value", "rejected_rule"):
            batch.drop_column(name)

    with op.batch_alter_table("positions") as batch:
        batch.drop_constraint("ck_position_side", type_="check")
        for name in (
            "total_sold", "total_bought", "exited_quantity", "average_exit_price",
            "funding_paid", "fees_paid",
        ):
            batch.drop_column(name)

    with op.batch_alter_table("fills") as batch:
        batch.drop_column("sequence")
        batch.drop_column("is_maker")

    op.drop_index("ix_order_pending_expiry", table_name="orders")
    # Lossy by necessity: 'expired' does not exist below this revision.
    op.execute("UPDATE orders SET status = 'cancelled' WHERE status = 'expired'")
    with op.batch_alter_table("orders") as batch:
        batch.drop_constraint("ck_order_time_in_force", type_="check")
        batch.drop_constraint("ck_order_action", type_="check")
        batch.drop_constraint("ck_order_side", type_="check")
        batch.drop_constraint("ck_order_shadow_names_its_venue", type_="check")
        batch.drop_constraint("ck_order_execution_mode_simulated", type_="check")
        batch.drop_constraint("ck_order_status", type_="check")
        batch.create_check_constraint(
            "ck_order_status",
            "status IN ('pending','submitted','partially_filled','filled',"
            "'cancelled','rejected','failed')",
        )
        batch.alter_column("venue", server_default=None)
        for name in (
            "execution_mode", "expires_at", "sequence", "rejection_code", "fees_paid",
            "remaining_quantity", "filled_quantity", "reduce_only",
            "time_in_force", "action", "client_order_id",
        ):
            batch.drop_column(name)

    op.execute(
        "UPDATE trade_intents SET status = 'cancelled' WHERE status = 'expired'"
    )
    with op.batch_alter_table("trade_intents") as batch:
        batch.drop_constraint("ck_trade_intent_side", type_="check")
        batch.drop_constraint("ck_trade_intent_action", type_="check")
        batch.drop_constraint("ck_trade_intent_status", type_="check")
        batch.create_check_constraint(
            "ck_trade_intent_status",
            "status IN ('received','validating','approved','rejected','ordered',"
            "'completed','cancelled','failed')",
        )
        batch.drop_column("action")

    op.drop_column("vaults", "cash_balance")

    op.drop_index("ix_position_funding_accruals_vault_id", table_name="position_funding_accruals")
    op.drop_index("ix_position_funding_accruals_position_id", table_name="position_funding_accruals")
    op.drop_index("uq_funding_position_period", table_name="position_funding_accruals")
    op.drop_table("position_funding_accruals")
    op.drop_table("vault_risk_state")
