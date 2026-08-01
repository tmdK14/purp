"""live-trading plan 2: per-agent workflow lock (fencing + priority)

Revision ID: live03coord01
Revises: live02exec01
Create Date: 2026-08-01 13:00:00.000000

Adds ``live_agent_workflow_locks`` (Plan 2, Task 7): one lock row per live agent
that serializes workflows against that agent, with a monotonic ``fencing_token``
and a ``priority`` so a higher-priority workflow can preempt a lower one.

Unlike the execution ledger this is *mutable* operational state -- the same row
is reused for the agent's whole life and its holder/priority/lease/``active``
fields move on every acquire and release. Only ``fencing_token`` is
one-directional (increments on every acquire, never resets). A unique index on
``live_agent_id`` enforces one row per agent; a CHECK keeps ``priority``
non-negative.

Reversible: ``downgrade()`` drops the table (and its index) in full.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = "live03coord01"
down_revision: Union[str, None] = "live02exec01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "live_agent_workflow_locks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "live_agent_id",
            sa.Integer(),
            sa.ForeignKey("live_agents.id"),
            nullable=False,
        ),
        sa.Column(
            "fencing_token",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "holder",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "priority", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("acquired_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column(
            "active", sa.Boolean(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("priority >= 0", name="ck_agent_lock_priority"),
    )
    with op.batch_alter_table(
        "live_agent_workflow_locks", schema=None
    ) as batch_op:
        # One lock row per agent.
        batch_op.create_index(
            "uq_agent_lock_live_agent", ["live_agent_id"], unique=True
        )


def downgrade() -> None:
    with op.batch_alter_table(
        "live_agent_workflow_locks", schema=None
    ) as batch_op:
        batch_op.drop_index("uq_agent_lock_live_agent")
    op.drop_table("live_agent_workflow_locks")
