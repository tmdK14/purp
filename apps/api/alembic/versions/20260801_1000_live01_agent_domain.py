"""live-trading plan 1: live-agent domain tables + agent_versions.content_hash

Revision ID: live01agent01
Revises: ws2admin0001
Create Date: 2026-08-01 10:00:00.000000

Adds the schema for the live-trading domain (Plan 1, Task 3):

- ``live_agents``: the mutable operational row for one live agent, one-to-one
  with a V1 ``strategy_agents`` row (``agent_id`` UNIQUE). ``environment`` and
  ``state`` carry named CHECK constraints; the ``state`` CHECK enumerates every
  ``AgentState`` name so it cannot drift from the state machine. The composite
  unique index ``uq_live_agent_env_subaccount`` on
  ``(environment, venue_account_index)`` treats NULL sub-account indices as
  distinct (both PostgreSQL and SQLite), so not-yet-provisioned agents never
  collide.
- ``risk_mandate_versions``: an immutable, append-only versioned risk mandate.
  All monetary/quantity columns are exact ``NUMERIC(38, 18)`` (TEXT affinity on
  SQLite, matching the ORM's ``PreciseNumeric``). CHECK constraints enforce a
  positive version number, a bounded ``recovery_mode``, and
  ``max_emergency_slippage_bps >= normal_slippage_bps``.
- ``effective_risk_authorizations``: which mandate version is in force for an
  agent. Immutable except for ``status`` (CHECK active/superseded/revoked);
  ``idempotency_key`` is UNIQUE.
- ``user_approvals``: a fully immutable record that a user approved a
  content-hashed subject; ``idempotency_key`` is UNIQUE.
- ``agent_versions.content_hash`` (NOT NULL, server_default ''): the SHA-256 of
  the canonical strategy content, populated for live agents.

The exact-decimal columns follow ``20260724_1800_phase4_sqlite_exact_decimals``:
``NUMERIC(38, 18)`` with a SQLite ``String`` variant, the only exact SQLite
storage. The ``agent_versions`` ALTER goes through ``batch_alter_table`` so the
migration runs unchanged on SQLite (table rebuild) and PostgreSQL (in-place).

Reversible: ``downgrade()`` drops the four tables and the added column,
restoring the prior schema exactly.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

from app.trading.domain.states import AgentState


revision: str = "live01agent01"
down_revision: Union[str, None] = "ws2admin0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# NUMERIC(38, 18) with a TEXT variant on SQLite -- the only exact SQLite
# storage, matching the ORM's PreciseNumeric.
NUMERIC = sa.Numeric(38, 18).with_variant(sa.String(), "sqlite")


def _money(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        NUMERIC,
        nullable=nullable,
        server_default=None if nullable else sa.text("0"),
    )


# Built from the enum so the CHECK matches the state machine exactly.
_AGENT_STATE_NAMES = ", ".join(f"'{state.name}'" for state in AgentState)


def upgrade() -> None:
    op.create_table(
        "live_agents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "agent_id",
            sa.Integer(),
            sa.ForeignKey("strategy_agents.id"),
            nullable=False,
        ),
        sa.Column("environment", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "state",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="DRAFT",
        ),
        sa.Column("venue_account_index", sa.Integer(), nullable=True),
        sa.Column("venue_api_key_index", sa.Integer(), nullable=True),
        sa.Column(
            "active_strategy_version_id",
            sa.Integer(),
            sa.ForeignKey("agent_versions.id"),
            nullable=True,
        ),
        # NOTE: the FK to risk_mandate_versions is added *after* that table is
        # created below — the two tables reference each other, and PostgreSQL
        # enforces FK targets at creation time (SQLite does not).
        sa.Column("active_mandate_version_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "environment IN ('testnet','mainnet')",
            name="ck_live_agent_environment",
        ),
        sa.CheckConstraint(
            f"state IN ({_AGENT_STATE_NAMES})",
            name="ck_live_agent_state",
        ),
    )
    with op.batch_alter_table("live_agents", schema=None) as batch_op:
        batch_op.create_index(
            "uq_live_agent_agent_id", ["agent_id"], unique=True
        )
        batch_op.create_index(
            batch_op.f("ix_live_agents_state"), ["state"], unique=False
        )
        batch_op.create_index(
            "uq_live_agent_env_subaccount",
            ["environment", "venue_account_index"],
            unique=True,
        )

    op.create_table(
        "risk_mandate_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "live_agent_id",
            sa.Integer(),
            sa.ForeignKey("live_agents.id"),
            nullable=False,
        ),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("permitted_markets", sa.JSON(), nullable=False),
        _money("max_leverage"),
        _money("max_position_notional_per_market"),
        _money("max_total_deployed_margin"),
        _money("max_single_order_notional"),
        _money("daily_loss_halt"),
        _money("max_drawdown"),
        _money("normal_slippage_bps"),
        _money("max_emergency_slippage_bps"),
        sa.Column(
            "max_open_positions", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column(
            "recovery_mode",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="manual",
        ),
        sa.Column(
            "content_hash",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "approved_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True
        ),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("version_number > 0", name="ck_mandate_version_positive"),
        sa.CheckConstraint(
            "recovery_mode IN ('manual','automatic')",
            name="ck_mandate_recovery_mode",
        ),
        sa.CheckConstraint(
            "max_emergency_slippage_bps >= normal_slippage_bps",
            name="ck_mandate_emergency_ge_normal",
        ),
    )
    with op.batch_alter_table("risk_mandate_versions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_risk_mandate_versions_live_agent_id"),
            ["live_agent_id"],
            unique=False,
        )
        batch_op.create_index(
            "uq_mandate_agent_version",
            ["live_agent_id", "version_number"],
            unique=True,
        )

    # Close the circular reference now that both tables exist (see NOTE above).
    with op.batch_alter_table("live_agents", schema=None) as batch_op:
        batch_op.create_foreign_key(
            "fk_live_agent_active_mandate_version",
            "risk_mandate_versions",
            ["active_mandate_version_id"],
            ["id"],
        )

    op.create_table(
        "effective_risk_authorizations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "live_agent_id",
            sa.Integer(),
            sa.ForeignKey("live_agents.id"),
            nullable=False,
        ),
        sa.Column(
            "mandate_version_id",
            sa.Integer(),
            sa.ForeignKey("risk_mandate_versions.id"),
            nullable=False,
        ),
        sa.Column(
            "authorized_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True
        ),
        sa.Column("authorized_at", sa.DateTime(), nullable=False),
        sa.Column(
            "status",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="active",
        ),
        sa.Column(
            "idempotency_key", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "status IN ('active','superseded','revoked')",
            name="ck_effective_risk_status",
        ),
    )
    with op.batch_alter_table(
        "effective_risk_authorizations", schema=None
    ) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_effective_risk_authorizations_live_agent_id"),
            ["live_agent_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_effective_risk_idempotency_key",
            ["idempotency_key"],
            unique=True,
        )

    op.create_table(
        "user_approvals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False
        ),
        sa.Column(
            "live_agent_id",
            sa.Integer(),
            sa.ForeignKey("live_agents.id"),
            nullable=True,
        ),
        sa.Column(
            "approval_type", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column(
            "subject_type", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column("subject_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "subject_version", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column(
            "content_hash", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column("approved_at", sa.DateTime(), nullable=False),
        sa.Column(
            "correlation_id",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
            server_default="",
        ),
        sa.Column(
            "idempotency_key", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    with op.batch_alter_table("user_approvals", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_user_approvals_user_id"), ["user_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_user_approvals_live_agent_id"),
            ["live_agent_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_user_approval_idempotency_key",
            ["idempotency_key"],
            unique=True,
        )

    with op.batch_alter_table("agent_versions", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "content_hash",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.create_index(
            batch_op.f("ix_agent_versions_content_hash"),
            ["content_hash"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_versions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_agent_versions_content_hash"))
        batch_op.drop_column("content_hash")

    with op.batch_alter_table("user_approvals", schema=None) as batch_op:
        batch_op.drop_index("ix_user_approval_idempotency_key")
        batch_op.drop_index(batch_op.f("ix_user_approvals_live_agent_id"))
        batch_op.drop_index(batch_op.f("ix_user_approvals_user_id"))
    op.drop_table("user_approvals")

    with op.batch_alter_table(
        "effective_risk_authorizations", schema=None
    ) as batch_op:
        batch_op.drop_index("ix_effective_risk_idempotency_key")
        batch_op.drop_index(
            batch_op.f("ix_effective_risk_authorizations_live_agent_id")
        )
    op.drop_table("effective_risk_authorizations")

    with op.batch_alter_table("live_agents", schema=None) as batch_op:
        batch_op.drop_constraint(
            "fk_live_agent_active_mandate_version", type_="foreignkey"
        )

    with op.batch_alter_table("risk_mandate_versions", schema=None) as batch_op:
        batch_op.drop_index("uq_mandate_agent_version")
        batch_op.drop_index(batch_op.f("ix_risk_mandate_versions_live_agent_id"))
    op.drop_table("risk_mandate_versions")

    with op.batch_alter_table("live_agents", schema=None) as batch_op:
        batch_op.drop_index("uq_live_agent_env_subaccount")
        batch_op.drop_index(batch_op.f("ix_live_agents_state"))
        batch_op.drop_index("uq_live_agent_agent_id")
    op.drop_table("live_agents")
