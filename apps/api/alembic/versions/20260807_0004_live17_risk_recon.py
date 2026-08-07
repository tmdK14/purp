"""live-trading Plan 7 Phase 3C+3E: risk decisions, reconciliation runs, heartbeat

Revision ID: live17riskrecon01
Revises: live16strategyruns01
Create Date: 2026-08-07 00:04:00.000000

- ``live_risk_decisions`` (append-only): one ALLOW/DENY/HALT decision with reason
  codes, summary, checks, snapshot ids; ``risk_decision_id`` UNIQUE.
- ``live_reconciliation_runs`` (append-only): one read-only reconciliation cycle
  with source freshness, mismatches, unresolved items, and health
  (HEALTHY/DEGRADED/STALE/HALTED); ``recon_run_id`` UNIQUE.
- ``live_worker_heartbeats`` (mutable): one row per (worker, environment).

Closed sets are snapshotted as literals (never imported from app enums). No
money columns here. Reversible.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "live17riskrecon01"
down_revision: Union[str, None] = "live16strategyruns01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "live_risk_decisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("risk_decision_id", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False, server_default="AGENT"),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("proposal_id", sa.String(), nullable=True),
        sa.Column("live_agent_id", sa.Integer(), nullable=True),
        sa.Column("agent_id", sa.Integer(), nullable=True),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("reason_codes", sa.JSON(), nullable=False),
        sa.Column("summary", sa.String(), nullable=False, server_default=""),
        sa.Column("checks", sa.JSON(), nullable=True),
        sa.Column("market_snapshot_id", sa.String(), nullable=True),
        sa.Column("reconciliation_run_id", sa.String(), nullable=True),
        sa.Column("correlation_id", sa.String(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("risk_decision_id", name="uq_risk_decision_id"),
        sa.CheckConstraint("decision IN ('ALLOW','DENY','HALT')", name="ck_risk_decision_decision"),
        sa.CheckConstraint("scope IN ('AGENT','GLOBAL')", name="ck_risk_decision_scope"),
        sa.CheckConstraint("environment IN ('testnet','mainnet')", name="ck_risk_decision_environment"),
    )
    op.create_index("ix_risk_decision_agent", "live_risk_decisions", ["live_agent_id"])
    op.create_index("ix_risk_decision_proposal", "live_risk_decisions", ["proposal_id"])
    op.create_index("ix_risk_decision_created_at", "live_risk_decisions", ["created_at"])

    op.create_table(
        "live_reconciliation_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("recon_run_id", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False, server_default="AGENT"),
        sa.Column("live_agent_id", sa.Integer(), nullable=True),
        sa.Column("account_index", sa.Integer(), nullable=True),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("health", sa.String(), nullable=False, server_default="HEALTHY"),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("orders_checked", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("mismatches_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("unknown_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("source_freshness", sa.JSON(), nullable=True),
        sa.Column("mismatches", sa.JSON(), nullable=True),
        sa.Column("unresolved", sa.JSON(), nullable=True),
        sa.Column("correlation_id", sa.String(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("recon_run_id", name="uq_recon_run_id"),
        sa.CheckConstraint("scope IN ('AGENT','GLOBAL')", name="ck_recon_run_scope"),
        sa.CheckConstraint(
            "health IN ('HEALTHY','DEGRADED','STALE','HALTED')", name="ck_recon_run_health"
        ),
        sa.CheckConstraint("environment IN ('testnet','mainnet')", name="ck_recon_run_environment"),
    )
    op.create_index("ix_recon_run_agent", "live_reconciliation_runs", ["live_agent_id"])
    op.create_index("ix_recon_run_created_at", "live_reconciliation_runs", ["created_at"])

    op.create_table(
        "live_worker_heartbeats",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("worker", sa.String(), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="IDLE"),
        sa.Column("last_beat_at", sa.DateTime(), nullable=False),
        sa.Column("cycles", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("worker", "environment", name="uq_worker_heartbeat"),
        sa.CheckConstraint("environment IN ('testnet','mainnet')", name="ck_worker_heartbeat_environment"),
    )


def downgrade() -> None:
    op.drop_table("live_worker_heartbeats")
    op.drop_index("ix_recon_run_created_at", table_name="live_reconciliation_runs")
    op.drop_index("ix_recon_run_agent", table_name="live_reconciliation_runs")
    op.drop_table("live_reconciliation_runs")
    op.drop_index("ix_risk_decision_created_at", table_name="live_risk_decisions")
    op.drop_index("ix_risk_decision_proposal", table_name="live_risk_decisions")
    op.drop_index("ix_risk_decision_agent", table_name="live_risk_decisions")
    op.drop_table("live_risk_decisions")
