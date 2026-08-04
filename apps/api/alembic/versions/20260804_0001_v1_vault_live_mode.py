"""V1 vault live-mode contract: restricted_live only, archive legacy paper/shadow

Revision ID: v1vaultlive01
Revises: live14privyauth01
Create Date: 2026-08-04 00:00:00.000000

Removes the simulated ``paper``/``shadow`` vocabulary from the *active* V1
vault / order / deployment / credential contract. ``restricted_live`` becomes
the only accepted value; the CHECK constraints are replaced accordingly:

- ``vaults.mode``           -> ``mode = 'restricted_live' OR archived``
- ``vaults`` (new)          -> ``NOT archived OR status <> 'active'``
- ``orders.execution_mode`` -> ``execution_mode = 'restricted_live' OR archived``
- ``agent_api_keys.environment`` -> ``environment = 'restricted_live' OR revoked_at IS NOT NULL``

The shared ``agent_deployments.mode`` CHECK is deliberately left unchanged: that
table is consumed by the out-of-scope Launchpad runtime, and the V1 deployment
contract is restricted_live-only, enforced at the V1 boundary instead.

Legacy-row policy (§5, PREFERRED): at-rest ``paper``/``shadow`` rows are
ARCHIVED / DISABLED, never converted to live and never auto-activated:

- ``vaults`` / ``orders``    -> new boolean ``archived`` marker set True. The
  historical ``mode`` value is preserved for the audit trail; the disabled
  marker makes the row inert (a vault can never activate; the guard constraint
  above forbids an archived vault from being ``active``).
- ``agent_api_keys``         -> the legacy key is REVOKED (``revoked_at`` set),
  which both disables it and satisfies the new environment CHECK.

An UNKNOWN / ambiguous mode (anything outside the documented legacy + live
vocabulary) ABORTS the migration rather than being silently converted; ids,
ownership and timestamps are preserved throughout. No table is dropped.

CHECK constraints are altered through ``batch_alter_table`` because SQLite
cannot ALTER a constraint in place; the same path is correct on PostgreSQL.
Only SANITIZED COUNTS are logged -- never a DID, wallet, account index or user
id.

Downgrade restores the pre-revision CHECK constraints (accepting
``paper``/``shadow`` again) and drops the ``archived`` markers. It does NOT
un-archive rows: the archival is a one-way safety action, so a downgraded and
re-upgraded database converges to the same archived state.
"""
from __future__ import annotations

import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op, context


revision: str = "v1vaultlive01"
down_revision: Union[str, None] = "live14privyauth01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_LOG = logging.getLogger("alembic.runtime.migration")

# The documented legacy simulation vocabulary that this revision archives.
_LEGACY_MODES = ("paper", "shadow")
# Everything the pre-revision contract accepted, per column. A value outside
# these sets is UNKNOWN and aborts (never silently converted to live).
_KNOWN_VAULT_MODES = ("paper", "shadow", "restricted_live")
_KNOWN_ORDER_MODES = ("paper", "shadow", "restricted_live")
_KNOWN_KEY_ENVS = ("paper", "shadow", "restricted_live")


class AmbiguousModeError(RuntimeError):
    """A row carries a mode outside the documented vocabulary: fail closed."""


def _scalar(bind, sql: str) -> int:
    return int(bind.execute(sa.text(sql)).scalar() or 0)


def _emit_sanitized_counts(bind) -> None:
    """Log SANITIZED aggregate counts only -- never a per-row identifier."""
    total = _scalar(bind, "SELECT COUNT(*) FROM vaults")
    paper = _scalar(bind, "SELECT COUNT(*) FROM vaults WHERE mode = 'paper'")
    shadow = _scalar(bind, "SELECT COUNT(*) FROM vaults WHERE mode = 'shadow'")
    live = _scalar(bind, "SELECT COUNT(*) FROM vaults WHERE mode = 'restricted_live'")
    unknown = _scalar(
        bind,
        "SELECT COUNT(*) FROM vaults WHERE mode NOT IN "
        "('paper','shadow','restricted_live')",
    )
    # Live vaults whose agent has no ACTIVE venue/account binding: they cannot
    # activate until an operator wires a Lighter account + API key. Counted
    # defensively -- the binding table may predate this DB.
    try:
        missing_binding = _scalar(
            bind,
            "SELECT COUNT(*) FROM vaults v WHERE v.mode = 'restricted_live' "
            "AND NOT EXISTS (SELECT 1 FROM lighter_api_key_bindings b "
            "WHERE b.agent_id = v.agent_id AND b.status = 'ACTIVE')",
        )
    except Exception:  # pragma: no cover - table absent on very old DBs
        missing_binding = -1

    order_paper = _scalar(
        bind, "SELECT COUNT(*) FROM orders WHERE execution_mode IN ('paper','shadow')"
    )
    key_legacy = _scalar(
        bind,
        "SELECT COUNT(*) FROM agent_api_keys WHERE environment IN ('paper','shadow')",
    )

    _LOG.info(
        "v1_vault_live_mode pre-migration (SANITIZED COUNTS ONLY): "
        "vaults total=%d paper=%d shadow=%d restricted_live=%d unknown=%d "
        "missing_live_venue_binding=%d; legacy orders=%d; legacy api_keys=%d",
        total, paper, shadow, live, unknown, missing_binding,
        order_paper, key_legacy,
    )


def _abort_on_unknown(bind) -> None:
    """Refuse to migrate a row whose mode is outside the documented vocabulary."""
    checks = (
        ("vaults", "mode", _KNOWN_VAULT_MODES),
        ("orders", "execution_mode", _KNOWN_ORDER_MODES),
        ("agent_api_keys", "environment", _KNOWN_KEY_ENVS),
    )
    for table, column, known in checks:
        placeholders = ",".join(f"'{value}'" for value in known)
        count = _scalar(
            bind,
            f"SELECT COUNT(*) FROM {table} WHERE {column} NOT IN ({placeholders})",
        )
        if count:
            raise AmbiguousModeError(
                f"{count} {table} row(s) carry an unknown {column}; refusing to "
                "migrate (fail closed rather than convert to live)."
            )


def _archive_legacy_rows(bind) -> None:
    """Disable every legacy paper/shadow row BEFORE the strict CHECKs land."""
    # Vaults / orders: set the archived marker; preserve the historical mode.
    # A currently-active legacy vault is also DISABLED (moved to 'closed'): an
    # archived vault can never be active (ck_vault_archived_never_active), and
    # §5 requires an explicit operator re-activation after venue readiness.
    bind.execute(
        sa.text(
            "UPDATE vaults SET archived = true, "
            "status = CASE WHEN status = 'active' THEN 'closed' ELSE status END "
            "WHERE mode IN ('paper','shadow')"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE orders SET archived = true "
            "WHERE execution_mode IN ('paper','shadow')"
        )
    )
    # Credentials: revoke (disable) legacy keys; this also satisfies the new CHECK.
    bind.execute(
        sa.text(
            "UPDATE agent_api_keys SET revoked_at = CURRENT_TIMESTAMP "
            "WHERE environment IN ('paper','shadow') AND revoked_at IS NULL"
        )
    )


def upgrade() -> None:
    offline = context.is_offline_mode()

    # 1. Add the disabled/archived markers first: the strict vault/order CHECKs
    #    reference them, so they must exist (and legacy rows must be flagged)
    #    before the constraint rebuild copies data into the checked table.
    with op.batch_alter_table("vaults") as batch:
        batch.add_column(
            sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    op.create_index("ix_vaults_archived", "vaults", ["archived"])
    with op.batch_alter_table("orders") as batch:
        batch.add_column(
            sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    op.create_index("ix_orders_archived", "orders", ["archived"])

    # 2. Inspect + disable legacy rows (online only: needs row reads).
    if not offline:
        bind = op.get_bind()
        _emit_sanitized_counts(bind)
        _abort_on_unknown(bind)
        _archive_legacy_rows(bind)

    # 3. Replace the CHECK constraints with the restricted_live-only contract.
    with op.batch_alter_table("vaults") as batch:
        batch.drop_constraint("ck_vault_mode", type_="check")
        batch.create_check_constraint(
            "ck_vault_mode", "mode = 'restricted_live' OR archived"
        )
        batch.create_check_constraint(
            "ck_vault_archived_never_active", "NOT archived OR status <> 'active'"
        )

    with op.batch_alter_table("orders") as batch:
        batch.drop_constraint("ck_order_execution_mode_simulated", type_="check")
        batch.drop_constraint("ck_order_shadow_names_its_venue", type_="check")
        batch.create_check_constraint(
            "ck_order_execution_mode_simulated",
            "execution_mode = 'restricted_live' OR archived",
        )

    with op.batch_alter_table("agent_api_keys") as batch:
        batch.drop_constraint("ck_agent_api_key_environment", type_="check")
        batch.create_check_constraint(
            "ck_agent_api_key_environment",
            "environment = 'restricted_live' OR revoked_at IS NOT NULL",
        )
    # NOTE: ``agent_deployments.mode`` is deliberately left unchanged. That
    # shared table is consumed by the out-of-scope Launchpad runtime; the V1
    # deployment contract is restricted_live-only and enforced at the V1
    # boundary (schemas + lifecycle + credential/readiness gates).


def downgrade() -> None:
    # Restore the pre-revision CHECK constraints (paper/shadow accepted again).
    # Archived rows are left archived: the disabling is one-way by design.
    with op.batch_alter_table("agent_api_keys") as batch:
        batch.drop_constraint("ck_agent_api_key_environment", type_="check")
        batch.create_check_constraint(
            "ck_agent_api_key_environment",
            "environment IN ('paper','shadow','restricted_live')",
        )

    with op.batch_alter_table("orders") as batch:
        batch.drop_constraint("ck_order_execution_mode_simulated", type_="check")
        # The rollback point tolerates ``restricted_live`` order rows created
        # under the newer contract (they cannot be represented as paper/shadow),
        # so the restored constraint is widened to preserve rather than reject
        # them. Crossing the Phase 3 downgrade later removes the column entirely.
        batch.create_check_constraint(
            "ck_order_execution_mode_simulated",
            "execution_mode IN ('paper','shadow','restricted_live')",
        )
        batch.create_check_constraint(
            "ck_order_shadow_names_its_venue",
            "execution_mode <> 'shadow' OR venue <> ''",
        )

    with op.batch_alter_table("vaults") as batch:
        batch.drop_constraint("ck_vault_archived_never_active", type_="check")
        batch.drop_constraint("ck_vault_mode", type_="check")
        batch.create_check_constraint(
            "ck_vault_mode", "mode IN ('paper','shadow','restricted_live')"
        )

    op.drop_index("ix_orders_archived", table_name="orders")
    with op.batch_alter_table("orders") as batch:
        batch.drop_column("archived")
    op.drop_index("ix_vaults_archived", table_name="vaults")
    with op.batch_alter_table("vaults") as batch:
        batch.drop_column("archived")
