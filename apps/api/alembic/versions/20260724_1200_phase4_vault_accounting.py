"""phase4 paper vaults, investor shares, NAV and performance fees

Revision ID: b7e2a9c45d10
Revises: a1c4f7e93b20
Create Date: 2026-07-24 12:00:00.000000

Adds the ledger-backed paper USDC store, the NAV snapshot components and
trigger/period metadata, fee-accrual settlement lineage, and the
reconciliation-alert table the invariant checker writes to.

CHECK constraints are altered through ``batch_alter_table`` because SQLite
cannot ALTER a constraint in place; the same path is correct on PostgreSQL.

The partial unique indexes (``period_key`` present) are what make the
snapshot and fee-settlement jobs safe to run twice: the second write of the
same period collides instead of duplicating.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = "b7e2a9c45d10"
down_revision: Union[str, None] = "a1c4f7e93b20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Money columns: native NUMERIC(38, 18) everywhere except SQLite, whose
# NUMERIC affinity coerces decimal text to 64-bit floats. TEXT affinity is
# the only exact SQLite storage, matching the ORM's PreciseNumeric.
NUMERIC = sa.Numeric(38, 18).with_variant(sa.String(), "sqlite")


def _money(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        NUMERIC,
        nullable=nullable,
        server_default=None if nullable else sa.text("0"),
    )


NAV_COMPONENT_COLUMNS = (
    "receivables",
    "liabilities",
    "accrued_trading_fees",
    "accrued_funding",
    "accrued_performance_fees",
    "gross_exposure",
)


def upgrade() -> None:
    op.create_table(
        "paper_balances",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        _money("balance"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("balance >= 0", name="ck_paper_balance_nonnegative"),
    )
    op.create_index("uq_paper_balance_user", "paper_balances", ["user_id"], unique=True)

    op.create_table(
        "paper_balance_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("entry_type", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        _money("amount"),
        _money("balance_after"),
        sa.Column(
            "reference_type",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        sa.Column("reference_id", sa.Integer(), nullable=True),
        sa.Column("idempotency_key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "note", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=""
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "entry_type IN ('initial_grant','admin_grant','deposit_debit',"
            "'withdrawal_credit','adjustment')",
            name="ck_paper_balance_entry_type",
        ),
    )
    with op.batch_alter_table("paper_balance_entries", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_paper_balance_entries_user_id"), ["user_id"], unique=False
        )
        batch_op.create_index(
            "ix_paper_balance_entry_user_created", ["user_id", "created_at"], unique=False
        )
        batch_op.create_index(
            "uq_paper_balance_entry_idempotency",
            ["user_id", "entry_type", "idempotency_key"],
            unique=True,
        )

    op.create_table(
        "reconciliation_alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("vault_id", sa.Integer(), sa.ForeignKey("vaults.id"), nullable=True),
        sa.Column("check_name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "severity",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="critical",
        ),
        sa.Column("message", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
    )
    with op.batch_alter_table("reconciliation_alerts", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_reconciliation_alerts_vault_id"), ["vault_id"], unique=False
        )
        batch_op.create_index(
            "ix_reconciliation_alert_created", ["created_at"], unique=False
        )

    with op.batch_alter_table("nav_snapshots", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "trigger",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="manual",
            )
        )
        batch_op.add_column(
            sa.Column("period_key", sqlmodel.sql.sqltypes.AutoString(), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "status",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="complete",
            )
        )
        batch_op.add_column(
            sa.Column(
                "calculation_version",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        for name in NAV_COMPONENT_COLUMNS:
            batch_op.add_column(_money(name))
        batch_op.add_column(
            sa.Column(
                "reconciliation", sa.JSON(), nullable=False, server_default=sa.text("'{}'")
            )
        )
        batch_op.create_check_constraint(
            "ck_nav_snapshot_status", "status IN ('complete','unavailable')"
        )
        batch_op.create_index(
            "uq_nav_snapshot_period",
            ["vault_id", "trigger", "period_key"],
            unique=True,
            postgresql_where=sa.text("period_key IS NOT NULL"),
            sqlite_where=sa.text("period_key IS NOT NULL"),
        )

    with op.batch_alter_table("fee_accruals", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "period_key",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(_money("total_shares"))
        batch_op.add_column(_money("new_high_water_mark", nullable=True))
        batch_op.add_column(sa.Column("reversal_of_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("settlement_transaction_id", sa.Integer(), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_fee_accrual_reversal_of", "fee_accruals", ["reversal_of_id"], ["id"]
        )
        batch_op.create_foreign_key(
            "fk_fee_accrual_settlement_transaction",
            "vault_transactions",
            ["settlement_transaction_id"],
            ["id"],
        )
        batch_op.drop_constraint("ck_fee_accrual_status", type_="check")
        batch_op.create_check_constraint(
            "ck_fee_accrual_status",
            "status IN ('pending','settled','cancelled','reversal')",
        )
        batch_op.create_index(
            "uq_fee_accrual_period",
            ["vault_id", "period_key"],
            unique=True,
            postgresql_where=sa.text("period_key != ''"),
            sqlite_where=sa.text("period_key != ''"),
        )


def downgrade() -> None:
    with op.batch_alter_table("fee_accruals", schema=None) as batch_op:
        batch_op.drop_index("uq_fee_accrual_period")
        batch_op.drop_constraint("fk_fee_accrual_settlement_transaction", type_="foreignkey")
        batch_op.drop_constraint("fk_fee_accrual_reversal_of", type_="foreignkey")
        batch_op.drop_constraint("ck_fee_accrual_status", type_="check")
        batch_op.create_check_constraint(
            "ck_fee_accrual_status", "status IN ('pending','settled','cancelled')"
        )
        batch_op.drop_column("settlement_transaction_id")
        batch_op.drop_column("reversal_of_id")
        batch_op.drop_column("new_high_water_mark")
        batch_op.drop_column("total_shares")
        batch_op.drop_column("period_key")

    with op.batch_alter_table("nav_snapshots", schema=None) as batch_op:
        batch_op.drop_index("uq_nav_snapshot_period")
        batch_op.drop_constraint("ck_nav_snapshot_status", type_="check")
        batch_op.drop_column("reconciliation")
        for name in reversed(NAV_COMPONENT_COLUMNS):
            batch_op.drop_column(name)
        batch_op.drop_column("calculation_version")
        batch_op.drop_column("status")
        batch_op.drop_column("period_key")
        batch_op.drop_column("trigger")

    with op.batch_alter_table("reconciliation_alerts", schema=None) as batch_op:
        batch_op.drop_index("ix_reconciliation_alert_created")
        batch_op.drop_index(batch_op.f("ix_reconciliation_alerts_vault_id"))
    op.drop_table("reconciliation_alerts")

    with op.batch_alter_table("paper_balance_entries", schema=None) as batch_op:
        batch_op.drop_index("uq_paper_balance_entry_idempotency")
        batch_op.drop_index("ix_paper_balance_entry_user_created")
        batch_op.drop_index(batch_op.f("ix_paper_balance_entries_user_id"))
    op.drop_table("paper_balance_entries")

    op.drop_index("uq_paper_balance_user", table_name="paper_balances")
    op.drop_table("paper_balances")
