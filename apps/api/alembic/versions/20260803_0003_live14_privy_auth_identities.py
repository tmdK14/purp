"""live-trading plan 6A: privy_auth_identities (hybrid-login auth identity)

Additive only. Creates a single new table ``privy_auth_identities`` that binds
one Privy user (DID) to one primary EVM wallet, scoped per deployment
``environment``. Does NOT touch ``auth_nonces``, ``user_sessions``,
``agent_privy_wallets`` (agent custody -- a DISTINCT concept), or any other
table. Stores NO tokens, signatures, OTPs, secrets, or private keys. Reversible
by dropping only ``privy_auth_identities``.

Revision ID: live14privyauth01
Revises: live13apikeybind01
Create Date: 2026-08-03 00:03:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = "live14privyauth01"
down_revision = "live13apikeybind01"
branch_labels = None
depends_on = None


def upgrade() -> None:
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
        # Environment-scoped uniqueness: a DID binds one primary wallet per
        # environment, and a wallet binds one DID per environment. No cross-
        # environment reuse and no silent rebinding either direction.
        sa.UniqueConstraint(
            "environment", "privy_user_id", name="uq_privy_auth_identity_env_did"
        ),
        sa.UniqueConstraint(
            "environment", "primary_wallet_address", name="uq_privy_auth_identity_env_wallet"
        ),
    )
    with op.batch_alter_table("privy_auth_identities", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_privy_auth_identities_environment"), ["environment"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_privy_auth_identities_privy_user_id"), ["privy_user_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_privy_auth_identities_primary_wallet_address"),
            ["primary_wallet_address"], unique=False,
        )
    # PostgreSQL-only DB backstop: enforce the normalized lowercase EVM address
    # shape. SQLite relies on application-level ``normalize_address``.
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
