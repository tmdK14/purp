"""live-trading Plan 7 Phase 4: allocation + notification preferences (config-only)

Revision ID: live18allocprefs01
Revises: live17riskrecon01
Create Date: 2026-08-07 00:05:00.000000

- ``live_allocation_preferences`` (mutable config): a user's NON-executing
  allocation to a vault/agent (percentage + optional caps). Always inactive;
  moves no funds, submits no trades.
- ``live_notification_preferences`` (mutable config): per-category notification
  opt-in.

Closed sets are snapshotted as literals. Money columns exact NUMERIC(38,18).
Booleans use sa.false(). Reversible.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "live18allocprefs01"
down_revision: Union[str, None] = "live17riskrecon01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NUMERIC = sa.Numeric(38, 18).with_variant(sa.String(), "sqlite")


def _money(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name, NUMERIC, nullable=nullable,
        server_default=None if nullable else sa.text("0"),
    )


def upgrade() -> None:
    op.create_table(
        "live_allocation_preferences",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        _money("allocation_pct"),
        _money("max_notional_usd", nullable=True),
        _money("max_leverage", nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "user_id", "environment", "target_type", "target_id",
            name="uq_allocation_pref_target",
        ),
        sa.CheckConstraint("environment IN ('testnet','mainnet')", name="ck_allocation_pref_environment"),
        sa.CheckConstraint("target_type IN ('VAULT','AGENT')", name="ck_allocation_pref_target_type"),
        # 0..100 enforced server-side (routes_account._parse_pct); a NUMERIC range
        # CHECK is not SQLite/PostgreSQL-portable (PreciseNumeric TEXT affinity).
    )
    op.create_index("ix_allocation_pref_user", "live_allocation_preferences", ["user_id"])

    op.create_table(
        "live_notification_preferences",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("category", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "environment", "category", name="uq_notification_pref"),
        sa.CheckConstraint("environment IN ('testnet','mainnet')", name="ck_notification_pref_environment"),
        sa.CheckConstraint(
            "category IN ('SYSTEM','RISK','STRATEGY','RECONCILIATION','ACCOUNT_FUNDING')",
            name="ck_notification_pref_category",
        ),
    )
    op.create_index("ix_notification_pref_user", "live_notification_preferences", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_notification_pref_user", table_name="live_notification_preferences")
    op.drop_table("live_notification_preferences")
    op.drop_index("ix_allocation_pref_user", table_name="live_allocation_preferences")
    op.drop_table("live_allocation_preferences")
