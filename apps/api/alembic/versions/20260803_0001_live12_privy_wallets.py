"""live-trading plan 6: agent Privy wallet bindings

Revision ID: live12privywallet01
Revises: live11walletbind01
Create Date: 2026-08-03 00:01:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = "live12privywallet01"
down_revision = "live11walletbind01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_privy_wallets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("privy_user_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("privy_wallet_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("wallet_address", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("chain_type", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("environment", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("policy_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("authorization_model", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("disabled_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('ACTIVE','DISABLED')", name="ck_agent_privy_wallet_status"),
        sa.CheckConstraint("environment IN ('testnet','mainnet')", name="ck_agent_privy_wallet_env"),
        sa.CheckConstraint(
            "authorization_model IN ('application-controlled','user-delegated')",
            name="ck_agent_privy_wallet_authmodel",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("agent_privy_wallets", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_agent_privy_wallets_user_id"), ["user_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_agent_privy_wallets_agent_id"), ["agent_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_agent_privy_wallets_privy_user_id"), ["privy_user_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_agent_privy_wallets_privy_wallet_id"), ["privy_wallet_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_agent_privy_wallets_wallet_address"), ["wallet_address"], unique=False)
        batch_op.create_index(batch_op.f("ix_agent_privy_wallets_environment"), ["environment"], unique=False)
        batch_op.create_index(batch_op.f("ix_agent_privy_wallets_status"), ["status"], unique=False)
        # At most one ACTIVE binding per agent per environment.
        batch_op.create_index(
            "uq_agent_privy_wallet_active",
            ["agent_id", "environment"],
            unique=True,
            sqlite_where=sa.text("status='ACTIVE'"),
            postgresql_where=sa.text("status='ACTIVE'"),
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_privy_wallets", schema=None) as batch_op:
        batch_op.drop_index("uq_agent_privy_wallet_active")
        batch_op.drop_index(batch_op.f("ix_agent_privy_wallets_status"))
        batch_op.drop_index(batch_op.f("ix_agent_privy_wallets_environment"))
        batch_op.drop_index(batch_op.f("ix_agent_privy_wallets_wallet_address"))
        batch_op.drop_index(batch_op.f("ix_agent_privy_wallets_privy_wallet_id"))
        batch_op.drop_index(batch_op.f("ix_agent_privy_wallets_privy_user_id"))
        batch_op.drop_index(batch_op.f("ix_agent_privy_wallets_agent_id"))
        batch_op.drop_index(batch_op.f("ix_agent_privy_wallets_user_id"))
    op.drop_table("agent_privy_wallets")
