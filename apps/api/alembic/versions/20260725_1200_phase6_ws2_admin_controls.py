"""phase6 ws2 admin controls: admin sessions/login requests + control state

Revision ID: ws2admin0001
Revises: 2f6c8a1d9e40
Create Date: 2026-07-25 12:00:00.000000

Adds the schema Phase 6 Workstream 2 (Admin Controls) needs:

- ``admin_login_requests``: one PKCE-style wallet-signature login attempt from
  creation through approval and exchange. ``exchange_code_hash`` carries a
  UNIQUE index -- that is what makes the code-for-session exchange single-use
  at the database level, not merely by application convention.
- ``admin_sessions``: the bearer session issued after a completed login.
  ``token_prefix`` is unique+indexed for fast lookup/display without ever
  storing the raw token; ``expires_at`` is indexed for the sweep that expires
  stale sessions.
- ``markets.admin_disabled`` (NOT NULL, default false): an admin kill switch
  independent of the venue-reported ``is_active`` flag.
- ``strategy_agents.performance_under_review_at`` (nullable): set while an
  admin has flagged an agent's performance for review.
- ``vault_risk_state.close_only_manual_set_at`` / ``.close_only_manual_actor``
  (both nullable): provenance for a close-only flag an admin set by hand, kept
  apart from the risk engine's own automated ``close_only_since``/
  ``close_only_reason`` columns.

All three ALTERs go through ``batch_alter_table`` so the same migration runs
unchanged on SQLite (table rebuild) and PostgreSQL (in-place ALTER) -- the
same convention as ``20260724_1850_vault_marketplace_metrics_ranks.py``.

Reversible: ``downgrade()`` drops both new tables and the three added columns,
restoring the prior schema exactly.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "ws2admin0001"
down_revision: Union[str, None] = "2f6c8a1d9e40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "admin_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("token_prefix", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("pepper_version", sa.Integer(), nullable=False),
        sa.Column("wallet_address", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("exchange_request_id", sa.String(), nullable=True),
        sa.Column("client_label", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("admin_sessions", schema=None) as batch_op:
        batch_op.create_index(
            "ix_admin_sessions_token_prefix", ["token_prefix"], unique=True
        )
        batch_op.create_index(
            "ix_admin_sessions_expires_at", ["expires_at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_admin_sessions_wallet_address"),
            ["wallet_address"],
            unique=False,
        )

    op.create_table(
        "admin_login_requests",
        sa.Column("request_id", sa.String(), nullable=False),
        sa.Column("pkce_challenge", sa.String(), nullable=False),
        sa.Column("pkce_method", sa.String(), nullable=False),
        sa.Column("redirect_uri", sa.String(), nullable=False),
        sa.Column("state_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("approving_wallet", sa.String(), nullable=True),
        sa.Column("exchange_code_hash", sa.String(), nullable=True),
        sa.Column("exchange_code_expires_at", sa.DateTime(), nullable=True),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("failure_reason", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("request_id"),
    )
    with op.batch_alter_table("admin_login_requests", schema=None) as batch_op:
        batch_op.create_index(
            "ix_admin_login_requests_exchange_code_hash",
            ["exchange_code_hash"],
            unique=True,
        )
        batch_op.create_index(
            "ix_admin_login_requests_expires_at", ["expires_at"], unique=False
        )
        batch_op.create_index(
            "ix_admin_login_requests_exchange_code_expires_at",
            ["exchange_code_expires_at"],
            unique=False,
        )

    with op.batch_alter_table("markets", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "admin_disabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )

    with op.batch_alter_table("strategy_agents", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("performance_under_review_at", sa.DateTime(), nullable=True)
        )

    with op.batch_alter_table("vault_risk_state", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("close_only_manual_set_at", sa.DateTime(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("close_only_manual_actor", sa.String(), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("vault_risk_state", schema=None) as batch_op:
        batch_op.drop_column("close_only_manual_actor")
        batch_op.drop_column("close_only_manual_set_at")

    with op.batch_alter_table("strategy_agents", schema=None) as batch_op:
        batch_op.drop_column("performance_under_review_at")

    with op.batch_alter_table("markets", schema=None) as batch_op:
        batch_op.drop_column("admin_disabled")

    with op.batch_alter_table("admin_login_requests", schema=None) as batch_op:
        batch_op.drop_index("ix_admin_login_requests_exchange_code_expires_at")
        batch_op.drop_index("ix_admin_login_requests_expires_at")
        batch_op.drop_index("ix_admin_login_requests_exchange_code_hash")
    op.drop_table("admin_login_requests")

    with op.batch_alter_table("admin_sessions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_admin_sessions_wallet_address"))
        batch_op.drop_index("ix_admin_sessions_expires_at")
        batch_op.drop_index("ix_admin_sessions_token_prefix")
    op.drop_table("admin_sessions")
