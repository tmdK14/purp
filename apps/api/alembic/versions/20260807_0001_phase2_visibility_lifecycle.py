"""Plan 7 Phase 2: agent visibility CHECK + public-listing index, and the
onboarding lifecycle states on live_agents.

Adds:
  * ``strategy_agents`` CHECK ``ck_strategy_agent_visibility``
    (visibility IN public|private|unlisted) + plain index ``ix_agent_visibility``
    for public-marketplace listing lookups.
  * Extends ``live_agents`` CHECK ``ck_live_agent_state`` to include the Phase 2
    onboarding waypoints AWAITING_ACCOUNT / AWAITING_REGISTRATION /
    AWAITING_FUNDING / READY (a strictly forward chain to READY). Superset of the
    prior set, so every existing row remains valid.

Batch mode (env.py sets render_as_batch on SQLite) rebuilds the table so the same
revision runs on dev SQLite and prod PostgreSQL. The state list is snapshotted
here (not imported from the app enum) so the migration is self-contained.
"""
from __future__ import annotations

from alembic import op

revision = "phase2vislife01"
down_revision = "svcprincipalown1"
branch_labels = None
depends_on = None

# Snapshot of AgentState names AFTER this migration (18) — kept literal so a
# later enum change cannot silently rewrite this historical revision.
_STATES_NEW = (
    "DRAFT", "BACKTEST_READY", "PROVISIONING",
    "AWAITING_ACCOUNT", "AWAITING_REGISTRATION", "AWAITING_FUNDING", "READY",
    "TESTNET_READY", "MAINNET_READY", "ACTIVE", "PAUSING",
    "EMERGENCY_EXIT", "EMERGENCY_EXIT_INCOMPLETE", "HALTED", "RECOVERING",
    "REVOKED", "ARCHIVED", "ERROR",
)
# Snapshot BEFORE this migration (14) — for downgrade.
_STATES_OLD = (
    "DRAFT", "BACKTEST_READY", "PROVISIONING", "TESTNET_READY", "MAINNET_READY",
    "ACTIVE", "PAUSING", "EMERGENCY_EXIT", "EMERGENCY_EXIT_INCOMPLETE",
    "HALTED", "RECOVERING", "REVOKED", "ARCHIVED", "ERROR",
)


def _in_list(names: tuple[str, ...]) -> str:
    return ", ".join(f"'{n}'" for n in names)


def upgrade() -> None:
    # --- strategy_agents: visibility closed set ------------------------------
    with op.batch_alter_table("strategy_agents") as batch:
        batch.create_check_constraint(
            "ck_strategy_agent_visibility",
            f"visibility IN ({_in_list(('public', 'private', 'unlisted'))})",
        )
    # Plain index created outside the batch (a batch table rebuild does not
    # reliably materialize a plain index on the same pass).
    op.create_index("ix_agent_visibility", "strategy_agents", ["visibility"])

    # --- live_agents: extend the state CHECK with onboarding waypoints --------
    with op.batch_alter_table("live_agents") as batch:
        batch.drop_constraint("ck_live_agent_state", type_="check")
        batch.create_check_constraint(
            "ck_live_agent_state", f"state IN ({_in_list(_STATES_NEW)})"
        )


def downgrade() -> None:
    with op.batch_alter_table("live_agents") as batch:
        batch.drop_constraint("ck_live_agent_state", type_="check")
        batch.create_check_constraint(
            "ck_live_agent_state", f"state IN ({_in_list(_STATES_OLD)})"
        )
    op.drop_index("ix_agent_visibility", table_name="strategy_agents")
    with op.batch_alter_table("strategy_agents") as batch:
        batch.drop_constraint("ck_strategy_agent_visibility", type_="check")
