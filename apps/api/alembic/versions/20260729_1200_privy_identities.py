"""privy_identities: bind one Privy DID to one primary EVM wallet (V1 hybrid login)

Additive only. Creates a single new table ``privy_identities``. Does NOT touch
``owner_address``, ``user_sessions``, ``auth_nonces``, or any other table.
Reversible by dropping only ``privy_identities``.

Revision ID: privy0001
Revises: ws2admin0001
Create Date: 2026-07-29 12:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "privy0001"
down_revision: Union[str, None] = "ws2admin0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "privy_identities",
        sa.Column("privy_user_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("primary_wallet_address", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("privy_user_id"),
        # Uniqueness defined INSIDE create_table (no separate create_unique_constraint).
        sa.UniqueConstraint(
            "primary_wallet_address",
            name="uq_privy_identities_primary_wallet_address",
        ),
    )
    # PostgreSQL-only DB backstop: enforce the normalized lowercase EVM address
    # shape. SQLite relies on application-level ``normalize_address`` (older SQLite
    # lacks a robust regex CHECK), so this constraint is added only on PostgreSQL.
    if op.get_context().dialect.name == "postgresql":
        op.create_check_constraint(
            "ck_privy_identities_primary_wallet_format",
            "privy_identities",
            "primary_wallet_address ~ '^0x[0-9a-f]{40}$'",
        )


def downgrade() -> None:
    op.drop_table("privy_identities")
