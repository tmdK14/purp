"""Launchpad agent-deployment live-mode contract: restricted_live only.

Revision ID: agentdeploylive01
Revises: v1vaultlive01
Create Date: 2026-08-04 00:00:00.000000

Removes the simulated ``paper``/``shadow`` (and the ambiguous public ``live``)
vocabulary from the *active* Launchpad agent-deployment contract. The shared
``agent_deployments`` table -- deliberately left broad by ``v1vaultlive01`` --
is now aligned with the V1 vault/order contract: ``restricted_live`` is the only
accepted active mode.

- ``agent_deployments.mode``   -> ``mode = 'restricted_live' OR archived``
- ``agent_deployments`` (new)  -> ``NOT archived OR status <> 'running'``
- ``strategy_agents.status``   -> drops ``'paper'``/``'shadow'`` from the IN list

Legacy-row policy (§5, PREFERRED): at-rest ``paper``/``shadow``/``live``
deployments are ARCHIVED / DISABLED, never converted to live and never
auto-activated:

- ``agent_deployments`` -> new boolean ``archived`` marker set True; the
  historical ``mode`` value is preserved for the audit trail; a
  currently-executing row is moved to ``status='stopped'`` (an archived
  deployment can never be ``running`` -- ``ck_agent_deployment_archived_never_running``).
  No signer readiness, account binding or collateral is fabricated; an operator
  must explicitly create a fresh restricted_live deployment after full
  live-testnet readiness.
- ``strategy_agents`` rows whose lifecycle status was ``paper``/``shadow`` are
  moved to the terminal, non-executable ``archived`` status.

The three write-only ``paper`` boolean columns on ``agent_decisions`` /
``agent_position_snapshots`` / ``agent_metric_snapshots`` are dropped: they
labelled synthetic output that no longer exists.

An UNKNOWN / ambiguous deployment mode or agent status (anything outside the
documented pre-revision vocabulary) ABORTS the migration transactionally rather
than being silently converted. Only SANITIZED COUNTS are logged -- never an
agent id, wallet, account index, credential or user id.

Downgrade restores the pre-revision CHECK constraints (accepting
``paper``/``shadow``/``live`` again), re-adds the dropped columns, and drops the
``archived`` marker. It does NOT un-archive rows: archival is one-way, so a
downgraded and re-upgraded database converges to the same archived state.
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op, context


revision: str = "agentdeploylive01"
down_revision: Union[str, None] = "v1vaultlive01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_LOG = logging.getLogger("alembic.runtime.migration")

# Documented legacy deployment modes this revision archives.
_LEGACY_MODES = ("paper", "shadow", "live")
# Everything the pre-revision deployment CHECK accepted. A value outside this
# set is UNKNOWN and aborts (never silently converted to live).
_KNOWN_DEPLOY_MODES = ("paper", "shadow", "live", "restricted_live")
# Everything the pre-revision strategy_agents.status CHECK accepted.
_KNOWN_AGENT_STATUS = (
    "draft", "profiling", "routing", "testing", "ready",
    "paper", "shadow", "live", "restricted_live", "paused", "failed", "archived",
)
_LEGACY_AGENT_STATUS = ("paper", "shadow")

# The restricted_live-only status set the new CHECK enforces.
_NEW_AGENT_STATUS = (
    "draft", "profiling", "routing", "testing", "ready",
    "live", "restricted_live", "paused", "failed", "archived",
)

# Deployment statuses that represent a live/executing runtime position. When a
# legacy row is archived these are collapsed to the inert 'stopped'.
_EXECUTING_STATUSES = (
    "running", "starting", "degraded", "disconnected", "paused",
    "pending", "stopping",
)


class AmbiguousModeError(RuntimeError):
    """A row carries a mode/status outside the documented vocabulary: fail closed."""


def _scalar(bind, sql: str) -> int:
    return int(bind.execute(sa.text(sql)).scalar() or 0)


def _emit_sanitized_counts(bind) -> None:
    """Log SANITIZED aggregate counts only -- never a per-row identifier."""
    total = _scalar(bind, "SELECT COUNT(*) FROM agent_deployments")
    paper = _scalar(bind, "SELECT COUNT(*) FROM agent_deployments WHERE mode = 'paper'")
    shadow = _scalar(bind, "SELECT COUNT(*) FROM agent_deployments WHERE mode = 'shadow'")
    live = _scalar(bind, "SELECT COUNT(*) FROM agent_deployments WHERE mode = 'live'")
    restricted = _scalar(
        bind, "SELECT COUNT(*) FROM agent_deployments WHERE mode = 'restricted_live'"
    )
    unknown = _scalar(
        bind,
        "SELECT COUNT(*) FROM agent_deployments WHERE mode NOT IN "
        "('paper','shadow','live','restricted_live')",
    )
    active_legacy = _scalar(
        bind,
        "SELECT COUNT(*) FROM agent_deployments WHERE mode IN ('paper','shadow','live') "
        "AND status NOT IN ('stopped','killed','failed')",
    )
    # restricted_live deployments whose agent has no ACTIVE venue/account binding:
    # they cannot execute until an operator wires a Lighter account + API key.
    # Counted defensively -- the binding table may predate this DB.
    try:
        missing_binding = _scalar(
            bind,
            "SELECT COUNT(*) FROM agent_deployments d "
            "WHERE d.mode = 'restricted_live' AND NOT EXISTS ("
            "  SELECT 1 FROM lighter_api_key_bindings b "
            "  WHERE b.agent_id = d.agent_id AND b.status = 'ACTIVE')",
        )
    except Exception:  # pragma: no cover - table absent on very old DBs
        missing_binding = -1

    legacy_status_agents = _scalar(
        bind,
        "SELECT COUNT(*) FROM strategy_agents WHERE status IN ('paper','shadow')",
    )

    _LOG.info(
        "agent_deployment_live_mode pre-migration (SANITIZED COUNTS ONLY): "
        "deployments total=%d paper=%d shadow=%d live=%d restricted_live=%d "
        "unknown=%d active_legacy=%d missing_live_venue_binding=%d; "
        "legacy_status_agents=%d",
        total, paper, shadow, live, restricted, unknown, active_legacy,
        missing_binding, legacy_status_agents,
    )


def _abort_on_unknown(bind) -> None:
    """Refuse to migrate a row whose mode/status is outside the documented vocab."""
    deploy_unknown = _scalar(
        bind,
        "SELECT COUNT(*) FROM agent_deployments WHERE mode NOT IN "
        "('paper','shadow','live','restricted_live')",
    )
    if deploy_unknown:
        raise AmbiguousModeError(
            f"{deploy_unknown} agent_deployments row(s) carry an unknown mode; "
            "refusing to migrate (fail closed rather than convert to live)."
        )
    placeholders = ",".join(f"'{value}'" for value in _KNOWN_AGENT_STATUS)
    status_unknown = _scalar(
        bind,
        f"SELECT COUNT(*) FROM strategy_agents WHERE status NOT IN ({placeholders})",
    )
    if status_unknown:
        raise AmbiguousModeError(
            f"{status_unknown} strategy_agents row(s) carry an unknown status; "
            "refusing to migrate (fail closed)."
        )


def _archive_legacy_rows(bind) -> None:
    """Disable every legacy paper/shadow/live row BEFORE the strict CHECKs land."""
    # Deployments: set the archived marker; preserve the historical mode; move
    # any executing row to the inert 'stopped' (an archived deployment can never
    # be running -- ck_agent_deployment_archived_never_running).
    exec_list = ",".join(f"'{s}'" for s in _EXECUTING_STATUSES)
    bind.execute(
        sa.text(
            "UPDATE agent_deployments SET archived = true, "
            f"status = CASE WHEN status IN ({exec_list}) THEN 'stopped' ELSE status END, "
            "status_reason = 'archived by agent-deployment live-mode migration "
            "(legacy non-restricted_live; requires explicit operator re-activation)' "
            "WHERE mode IN ('paper','shadow','live')"
        )
    )
    # Agents: move any paper/shadow lifecycle status to the terminal 'archived'.
    bind.execute(
        sa.text(
            "UPDATE strategy_agents SET status = 'archived' "
            "WHERE status IN ('paper','shadow')"
        )
    )


def upgrade() -> None:
    offline = context.is_offline_mode()

    # 1. Add the archived marker first: the strict deployment CHECK references it.
    with op.batch_alter_table("agent_deployments") as batch:
        batch.add_column(
            sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    op.create_index("ix_agent_deployments_archived", "agent_deployments", ["archived"])

    # 2. Inspect + disable legacy rows (online only: needs row reads).
    if not offline:
        bind = op.get_bind()
        _emit_sanitized_counts(bind)
        _abort_on_unknown(bind)
        _archive_legacy_rows(bind)

    # 3. Replace the CHECK constraints with the restricted_live-only contract.
    with op.batch_alter_table("agent_deployments") as batch:
        batch.drop_constraint("ck_agent_deployment_mode", type_="check")
        batch.create_check_constraint(
            "ck_agent_deployment_mode", "mode = 'restricted_live' OR archived"
        )
        batch.create_check_constraint(
            "ck_agent_deployment_archived_never_running",
            "NOT archived OR status <> 'running'",
        )
        # New rows default to the live environment, not the retired 'paper'.
        batch.alter_column(
            "environment", server_default=sa.text("'restricted_live'")
        )

    with op.batch_alter_table("strategy_agents") as batch:
        batch.drop_constraint("ck_strategy_agent_status", type_="check")
        status_list = ",".join(f"'{s}'" for s in _NEW_AGENT_STATUS)
        batch.create_check_constraint(
            "ck_strategy_agent_status", f"status IN ({status_list})"
        )

    # 4. Drop the write-only synthetic `paper` labels on decisions/positions/metrics.
    for table in ("agent_decisions", "agent_position_snapshots", "agent_metric_snapshots"):
        with op.batch_alter_table(table) as batch:
            batch.drop_column("paper")


def downgrade() -> None:
    # Re-add the synthetic `paper` columns (NOT NULL; default True to backfill).
    for table in ("agent_decisions", "agent_position_snapshots", "agent_metric_snapshots"):
        with op.batch_alter_table(table) as batch:
            batch.add_column(
                sa.Column("paper", sa.Boolean(), nullable=False, server_default=sa.true())
            )

    # Restore the pre-revision CHECK constraints (paper/shadow/live accepted).
    # Archived rows are left archived: the disabling is one-way by design.
    with op.batch_alter_table("strategy_agents") as batch:
        batch.drop_constraint("ck_strategy_agent_status", type_="check")
        status_list = ",".join(f"'{s}'" for s in _KNOWN_AGENT_STATUS)
        batch.create_check_constraint(
            "ck_strategy_agent_status", f"status IN ({status_list})"
        )

    with op.batch_alter_table("agent_deployments") as batch:
        batch.drop_constraint("ck_agent_deployment_archived_never_running", type_="check")
        batch.drop_constraint("ck_agent_deployment_mode", type_="check")
        batch.create_check_constraint(
            "ck_agent_deployment_mode",
            "mode IN ('paper','shadow','live','restricted_live')",
        )
        batch.alter_column("environment", server_default=sa.text("'paper'"))

    op.drop_index("ix_agent_deployments_archived", table_name="agent_deployments")
    with op.batch_alter_table("agent_deployments") as batch:
        batch.drop_column("archived")
