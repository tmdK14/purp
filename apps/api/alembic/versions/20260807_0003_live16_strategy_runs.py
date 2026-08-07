"""live-trading Plan 7 Phase 3B: strategy runs + signals (append-only)

Revision ID: live16strategyruns01
Revises: live15proposals01
Create Date: 2026-08-07 00:03:00.000000

Adds the deterministic, non-submitting strategy-evaluation record:

- ``live_strategy_runs``: one evaluation of a live agent's active strategy
  version over the latest bars. ``run_id`` is UNIQUE (idempotent per bar slot).
  ``status`` and ``environment`` are bounded closed sets.
- ``live_strategy_signals``: per-market evaluation outcomes; each may link to a
  non-submitting Phase 3A proposal via ``proposal_id``. ``side`` is a closed set.

Booleans use ``sa.false()`` (dialect-correct on PostgreSQL and SQLite). Money
columns are exact ``NUMERIC(38,18)``. The status name list is snapshotted as
literals (never imported from the app enum). Reversible.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "live16strategyruns01"
down_revision: Union[str, None] = "live15proposals01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NUMERIC = sa.Numeric(38, 18).with_variant(sa.String(), "sqlite")

_RUN_STATUS = ("COMPLETED", "NO_DATA", "STALE", "SPEC_INVALID", "SKIPPED")


def _in_list(names: tuple[str, ...]) -> str:
    return ", ".join(f"'{n}'" for n in names)


def _money(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name, NUMERIC, nullable=nullable,
        server_default=None if nullable else sa.text("0"),
    )


def upgrade() -> None:
    op.create_table(
        "live_strategy_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("live_agent_id", sa.Integer(), sa.ForeignKey("live_agents.id"), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("strategy_version_id", sa.Integer(), sa.ForeignKey("agent_versions.id"), nullable=False),
        sa.Column("spec_hash", sa.String(), nullable=False),
        sa.Column("compiler_version", sa.String(), nullable=False, server_default=""),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="COMPLETED"),
        sa.Column("evaluated_at", sa.DateTime(), nullable=False),
        sa.Column("bar_timestamp", sa.DateTime(), nullable=True),
        sa.Column("markets_evaluated", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("signals_emitted", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("proposals_created", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.Column("correlation_id", sa.String(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("run_id", name="uq_strategy_run_run_id"),
        sa.CheckConstraint(f"status IN ({_in_list(_RUN_STATUS)})", name="ck_strategy_run_status"),
        sa.CheckConstraint("environment IN ('testnet','mainnet')", name="ck_strategy_run_environment"),
    )
    op.create_index("ix_strategy_run_agent", "live_strategy_runs", ["live_agent_id"])
    op.create_index("ix_strategy_run_created_at", "live_strategy_runs", ["created_at"])

    op.create_table(
        "live_strategy_signals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_pk", sa.Integer(), sa.ForeignKey("live_strategy_runs.id"), nullable=False),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("market", sa.String(), nullable=False),
        sa.Column("market_id", sa.Integer(), nullable=False),
        sa.Column("should_enter", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("side", sa.String(), nullable=False, server_default="buy"),
        _money("confidence", nullable=True),
        sa.Column("rationale", sa.String(), nullable=False, server_default=""),
        sa.Column("order_type", sa.String(), nullable=False, server_default=""),
        sa.Column("time_in_force", sa.String(), nullable=False, server_default=""),
        _money("quantity", nullable=True),
        _money("price", nullable=True),
        _money("stop_price", nullable=True),
        _money("take_profit_price", nullable=True),
        sa.Column("blocked_by", sa.JSON(), nullable=True),
        sa.Column("market_snapshot_id", sa.String(), nullable=True),
        sa.Column("proposal_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("side IN ('buy','sell')", name="ck_strategy_signal_side"),
    )
    op.create_index("ix_strategy_signal_run", "live_strategy_signals", ["run_pk"])
    op.create_index("ix_strategy_signal_created_at", "live_strategy_signals", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_strategy_signal_created_at", table_name="live_strategy_signals")
    op.drop_index("ix_strategy_signal_run", table_name="live_strategy_signals")
    op.drop_table("live_strategy_signals")
    op.drop_index("ix_strategy_run_created_at", table_name="live_strategy_runs")
    op.drop_index("ix_strategy_run_agent", table_name="live_strategy_runs")
    op.drop_table("live_strategy_runs")
