"""live-trading Plan 7 Phase 3A: trade proposals + append-only transition log

Revision ID: live15proposals01
Revises: phase2vislife01
Create Date: 2026-08-07 00:02:00.000000

Adds the non-submitting trade-proposal state machine's persistence:

- ``live_trade_proposals``: the authoritative, deterministic pre-submission
  decision object. ``proposal_id``, ``idempotency_key`` and ``client_order_id``
  are each UNIQUE, making creation exactly-once at the database level. The
  ``state`` CHECK enumerates every ProposalState name; ``environment``, ``side``
  and ``approval_mode`` are bounded closed sets; ``quantity`` must be positive.
- ``live_proposal_transitions``: the append-only lifecycle log (previous/new
  state, actor, reason, idempotency-key *fingerprint*, correlation id). No secret
  material is ever stored.

Every monetary/quantity column is exact ``NUMERIC(38, 18)`` (TEXT affinity on
SQLite, matching the ORM's ``PreciseNumeric``). The ProposalState name list is
SNAPSHOTTED here as literals (never imported from the app enum) so a later enum
change cannot silently rewrite this historical revision — matching the SQLite
batch-rebuild discipline used across this project.

Reversible: ``downgrade()`` drops both tables in reverse dependency order.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "live15proposals01"
down_revision: Union[str, None] = "phase2vislife01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


NUMERIC = sa.Numeric(38, 18).with_variant(sa.String(), "sqlite")

# Snapshot of ProposalState names (11) — kept literal so a later enum change
# cannot silently rewrite this historical revision.
_PROPOSAL_STATES = (
    "PROPOSED", "APPROVED", "SUBMITTING", "OPEN", "PARTIALLY_FILLED",
    "FILLED", "CANCELLED", "REJECTED", "EXPIRED", "UNKNOWN", "RECONCILING",
)


def _in_list(names: tuple[str, ...]) -> str:
    return ", ".join(f"'{n}'" for n in names)


def _money(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        NUMERIC,
        nullable=nullable,
        server_default=None if nullable else sa.text("0"),
    )


def upgrade() -> None:
    op.create_table(
        "live_trade_proposals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proposal_id", sa.String(), nullable=False),
        sa.Column(
            "live_agent_id",
            sa.Integer(),
            sa.ForeignKey("live_agents.id"),
            nullable=False,
        ),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column(
            "strategy_version_id",
            sa.Integer(),
            sa.ForeignKey("agent_versions.id"),
            nullable=False,
        ),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("strategy_run_id", sa.String(), nullable=True),
        sa.Column("market_snapshot_id", sa.String(), nullable=True),
        sa.Column("risk_decision_id", sa.String(), nullable=True),
        sa.Column("market", sa.String(), nullable=False),
        sa.Column("market_id", sa.Integer(), nullable=False),
        sa.Column("side", sa.String(), nullable=False),
        sa.Column("order_type", sa.String(), nullable=False),
        sa.Column("time_in_force", sa.String(), nullable=False),
        sa.Column("reduce_only", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        _money("quantity"),
        _money("price", nullable=True),
        _money("stop_price", nullable=True),
        _money("take_profit_price", nullable=True),
        sa.Column("rationale", sa.String(), nullable=False, server_default=""),
        _money("confidence", nullable=True),
        sa.Column("client_order_id", sa.String(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("canonical_payload_hash", sa.String(), nullable=False, server_default=""),
        sa.Column("correlation_id", sa.String(), nullable=False, server_default=""),
        sa.Column("state", sa.String(), nullable=False, server_default="PROPOSED"),
        sa.Column("approval_mode", sa.String(), nullable=False, server_default="MANUAL"),
        sa.Column("approved_by", sa.String(), nullable=True),
        sa.Column("last_reason_code", sa.String(), nullable=True),
        sa.Column("venue_order_id", sa.String(), nullable=True),
        _money("cumulative_filled_qty"),
        _money("remaining_qty", nullable=True),
        sa.Column("prepared_preview_json", sa.JSON(), nullable=True),
        sa.Column("generated_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("rejected_at", sa.DateTime(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(), nullable=True),
        sa.Column("expired_at", sa.DateTime(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("proposal_id", name="uq_trade_proposal_proposal_id"),
        sa.UniqueConstraint("idempotency_key", name="uq_trade_proposal_idempotency"),
        sa.UniqueConstraint("client_order_id", name="uq_trade_proposal_client_order_id"),
        sa.CheckConstraint(
            "environment IN ('testnet','mainnet')",
            name="ck_trade_proposal_environment",
        ),
        sa.CheckConstraint("side IN ('buy','sell')", name="ck_trade_proposal_side"),
        sa.CheckConstraint(
            "approval_mode IN ('MANUAL','AUTONOMOUS')",
            name="ck_trade_proposal_approval_mode",
        ),
        sa.CheckConstraint(
            f"state IN ({_in_list(_PROPOSAL_STATES)})",
            name="ck_trade_proposal_state",
        ),
        sa.CheckConstraint("quantity > 0", name="ck_trade_proposal_quantity_positive"),
    )
    op.create_index("ix_trade_proposal_agent_state", "live_trade_proposals", ["live_agent_id", "state"])
    op.create_index("ix_trade_proposal_state", "live_trade_proposals", ["state"])
    op.create_index("ix_trade_proposal_created_at", "live_trade_proposals", ["created_at"])
    op.create_index("ix_trade_proposal_expires_at", "live_trade_proposals", ["expires_at"])

    op.create_table(
        "live_proposal_transitions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "proposal_pk",
            sa.Integer(),
            sa.ForeignKey("live_trade_proposals.id"),
            nullable=False,
        ),
        sa.Column("proposal_id", sa.String(), nullable=False),
        sa.Column("prev_state", sa.String(), nullable=True),
        sa.Column("new_state", sa.String(), nullable=False),
        sa.Column("actor_type", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), nullable=True),
        sa.Column("reason_code", sa.String(), nullable=False),
        sa.Column("idempotency_key_fingerprint", sa.String(), nullable=True),
        sa.Column("correlation_id", sa.String(), nullable=False, server_default=""),
        sa.Column("via_reconciliation", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            f"new_state IN ({_in_list(_PROPOSAL_STATES)})",
            name="ck_proposal_transition_new_state",
        ),
    )
    op.create_index("ix_proposal_transition_proposal", "live_proposal_transitions", ["proposal_pk"])
    op.create_index("ix_proposal_transition_created_at", "live_proposal_transitions", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_proposal_transition_created_at", table_name="live_proposal_transitions")
    op.drop_index("ix_proposal_transition_proposal", table_name="live_proposal_transitions")
    op.drop_table("live_proposal_transitions")
    op.drop_index("ix_trade_proposal_expires_at", table_name="live_trade_proposals")
    op.drop_index("ix_trade_proposal_created_at", table_name="live_trade_proposals")
    op.drop_index("ix_trade_proposal_state", table_name="live_trade_proposals")
    op.drop_index("ix_trade_proposal_agent_state", table_name="live_trade_proposals")
    op.drop_table("live_trade_proposals")
