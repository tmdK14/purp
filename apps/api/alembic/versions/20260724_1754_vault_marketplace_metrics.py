"""vault marketplace metrics

Revision ID: 14ba17f09785
Revises: c3f1b8d67e22
Create Date: 2026-07-24 17:54:43.630339

Adds ``vault_marketplace_metrics``, the precomputed one-row-per-eligible-vault
snapshot that public marketplace endpoints (later tasks) read instead of
computing NAV or the price series on the request path. Every decimal column
is nullable: an unavailable NAV or an unscoreable vault (too young, no
history) must leave the metric NULL, never a fabricated zero.

Reversible: the table is dropped whole on downgrade since nothing else
depends on it yet -- there is no data-preservation concern the way the
Phase 4 exact-decimal conversion had, because this table is a derived cache
the next accounting-job cycle rebuilds from scratch.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = "14ba17f09785"
down_revision: Union[str, None] = "c3f1b8d67e22"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Money columns: native NUMERIC(38, 18) everywhere except SQLite, whose
# NUMERIC affinity coerces decimal text to 64-bit floats. TEXT affinity is
# the only exact SQLite storage, matching the ORM's PreciseNumeric.
NUMERIC = sa.Numeric(38, 18).with_variant(sa.String(), "sqlite")


def _money(name: str) -> sa.Column:
    return sa.Column(name, NUMERIC, nullable=True)


def upgrade() -> None:
    op.create_table(
        "vault_marketplace_metrics",
        sa.Column("vault_id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("strategy_agents.id"), nullable=False),
        sa.Column("mode", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("runtime_status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        _money("share_price"),
        _money("aum"),
        _money("return_7d"),
        _money("return_30d"),
        _money("return_all_time"),
        _money("max_drawdown"),
        _money("current_drawdown"),
        _money("volatility_30d"),
        sa.Column("investor_count", sa.Integer(), nullable=False),
        sa.Column("trade_count", sa.Integer(), nullable=False),
        sa.Column("vault_age_seconds", sa.Integer(), nullable=False),
        sa.Column("deposits_open", sa.Boolean(), nullable=False),
        sa.Column("strategy_category", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("markets", sa.JSON(), nullable=False),
        sa.Column("nav_status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        _money("risk_adjusted_score"),
        _money("trending_score"),
        sa.Column("computed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["vault_id"], ["vaults.id"]),
        sa.CheckConstraint(
            "runtime_status IN ('online','stale','offline','none')",
            name="ck_marketplace_metrics_runtime_status",
        ),
        sa.CheckConstraint(
            "nav_status IN ('complete','unavailable')",
            name="ck_marketplace_metrics_nav_status",
        ),
    )
    with op.batch_alter_table("vault_marketplace_metrics", schema=None) as batch_op:
        batch_op.create_index(
            "ix_marketplace_metrics_agent", ["agent_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("vault_marketplace_metrics", schema=None) as batch_op:
        batch_op.drop_index("ix_marketplace_metrics_agent")
    op.drop_table("vault_marketplace_metrics")
