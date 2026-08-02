"""live-trading plan 6: Lighter API-key bindings (split custody)

Public metadata only — no private key column, no encrypted key blob. The private
Lighter API key lives solely in the isolated signer service's secret store.

Revision ID: live13apikeybind01
Revises: live12privywallet01
Create Date: 2026-08-03 00:02:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = "live13apikeybind01"
down_revision = "live12privywallet01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lighter_api_key_bindings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("environment", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("lighter_account_index", sa.BigInteger(), nullable=False),
        sa.Column("lighter_subaccount_index", sa.Integer(), nullable=False),
        sa.Column("api_key_index", sa.Integer(), nullable=False),
        sa.Column("public_key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("public_key_fingerprint", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("signer_service_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("registration_status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("registered_at", sa.DateTime(), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(), nullable=True),
        sa.Column("rotated_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "status IN ('PENDING_REGISTRATION','ACTIVE','DISABLED','ROTATING','REVOKED','ERROR')",
            name="ck_lighter_apikey_status",
        ),
        sa.CheckConstraint(
            "registration_status IN ('UNREGISTERED','PENDING','REGISTERED','FAILED','REVOKED')",
            name="ck_lighter_apikey_regstatus",
        ),
        sa.CheckConstraint("environment IN ('testnet','mainnet')", name="ck_lighter_apikey_env"),
        sa.CheckConstraint("api_key_index >= 0", name="ck_lighter_apikey_index_nonneg"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("lighter_api_key_bindings", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_lighter_api_key_bindings_user_id"), ["user_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_lighter_api_key_bindings_agent_id"), ["agent_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_lighter_api_key_bindings_environment"), ["environment"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_lighter_api_key_bindings_lighter_account_index"), ["lighter_account_index"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_lighter_api_key_bindings_public_key_fingerprint"), ["public_key_fingerprint"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_lighter_api_key_bindings_signer_service_id"), ["signer_service_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_lighter_api_key_bindings_status"), ["status"], unique=False)
        batch_op.create_index(
            "uq_lighter_apikey_slot",
            ["environment", "lighter_account_index", "lighter_subaccount_index", "api_key_index"],
            unique=True,
        )
        batch_op.create_index(
            "uq_lighter_apikey_active_agent",
            ["agent_id", "environment"],
            unique=True,
            sqlite_where=sa.text("status='ACTIVE'"),
            postgresql_where=sa.text("status='ACTIVE'"),
        )


def downgrade() -> None:
    with op.batch_alter_table("lighter_api_key_bindings", schema=None) as batch_op:
        batch_op.drop_index("uq_lighter_apikey_active_agent")
        batch_op.drop_index("uq_lighter_apikey_slot")
        batch_op.drop_index(batch_op.f("ix_lighter_api_key_bindings_status"))
        batch_op.drop_index(batch_op.f("ix_lighter_api_key_bindings_signer_service_id"))
        batch_op.drop_index(batch_op.f("ix_lighter_api_key_bindings_public_key_fingerprint"))
        batch_op.drop_index(batch_op.f("ix_lighter_api_key_bindings_lighter_account_index"))
        batch_op.drop_index(batch_op.f("ix_lighter_api_key_bindings_environment"))
        batch_op.drop_index(batch_op.f("ix_lighter_api_key_bindings_agent_id"))
        batch_op.drop_index(batch_op.f("ix_lighter_api_key_bindings_user_id"))
    op.drop_table("lighter_api_key_bindings")
