"""Stack 1: canonical privy_auth_identities (authentication identity, env-scoped)

Grafts the CANONICAL authentication-identity table directly onto the current
main head ``privy0001`` (a real, linear, reviewed lineage — not the Stack 0
analytical merge). Additive only; does not touch ``privy_identities`` (the
transitional legacy table, backfilled by the next revision). Stores no tokens,
signatures, secrets, or private keys.

Revision ID: s1identcanon01
Revises: privy0001
Create Date: 2026-08-04 00:01:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = "s1identcanon01"
down_revision = "privy0001"
branch_labels = None
depends_on = None

_ENVIRONMENTS = ("development", "staging", "production")


def upgrade() -> None:
    env_in = ", ".join(f"'{e}'" for e in _ENVIRONMENTS)
    op.create_table(
        "privy_auth_identities",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("environment", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("privy_user_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("primary_wallet_address", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("privy_session_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(), nullable=False),
        sa.Column("disabled_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("environment", "privy_user_id", name="uq_privy_auth_identity_env_did"),
        sa.UniqueConstraint("environment", "primary_wallet_address", name="uq_privy_auth_identity_env_wallet"),
        sa.CheckConstraint(f"environment IN ({env_in})", name="ck_privy_auth_identity_environment"),
        sa.CheckConstraint("length(privy_user_id) > 0", name="ck_privy_auth_identity_did_nonempty"),
        sa.CheckConstraint("length(primary_wallet_address) > 0", name="ck_privy_auth_identity_wallet_nonempty"),
    )
    with op.batch_alter_table("privy_auth_identities", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_privy_auth_identities_environment"), ["environment"], unique=False)
        batch_op.create_index(batch_op.f("ix_privy_auth_identities_privy_user_id"), ["privy_user_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_privy_auth_identities_primary_wallet_address"), ["primary_wallet_address"], unique=False
        )
    # PostgreSQL-only DB backstop: normalized lowercase EVM address shape. SQLite
    # relies on application-level normalization + the length checks above.
    if op.get_context().dialect.name == "postgresql":
        op.create_check_constraint(
            "ck_privy_auth_identity_wallet_format",
            "privy_auth_identities",
            "primary_wallet_address ~ '^0x[0-9a-f]{40}$'",
        )


def downgrade() -> None:
    with op.batch_alter_table("privy_auth_identities", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_privy_auth_identities_primary_wallet_address"))
        batch_op.drop_index(batch_op.f("ix_privy_auth_identities_privy_user_id"))
        batch_op.drop_index(batch_op.f("ix_privy_auth_identities_environment"))
    op.drop_table("privy_auth_identities")
