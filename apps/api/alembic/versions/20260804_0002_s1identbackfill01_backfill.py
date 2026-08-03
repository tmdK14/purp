"""Stack 1: backfill privy_identities -> privy_auth_identities (environment=production)

Explicit, deterministic, idempotent, set-based, non-destructive backfill of the
transitional legacy ``privy_identities`` rows into the canonical
``privy_auth_identities`` table under ``environment = 'production'``. The legacy
table is retained (not dropped) for rollback.

Fail-safe: aborts (rolls back) with a SANITIZED count + category — never printing
DIDs, wallet addresses, or any identity data — if it encounters malformed legacy
wallet addresses, mixed-case/normalized wallet collisions, or a pre-existing
canonical binding that conflicts with a legacy row. Unsafe conflicts require
explicit human remediation rather than silently choosing a row.

Safe for an empty legacy table and for repeated runs (already-migrated rows are
skipped by an authoritative NOT EXISTS check).

Revision ID: s1identbackfill01
Revises: s1identcanon01
Create Date: 2026-08-04 00:02:00.000000
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "s1identbackfill01"
down_revision = "s1identcanon01"
branch_labels = None
depends_on = None

_ENV = "production"


def upgrade() -> None:
    conn = op.get_bind()

    # --- guard 1: malformed legacy wallet addresses (both dialects) ---
    malformed = conn.execute(text(
        "SELECT count(*) FROM privy_identities "
        "WHERE primary_wallet_address IS NULL "
        "   OR length(primary_wallet_address) <> 42 "
        "   OR substr(primary_wallet_address, 1, 2) <> '0x'"
    )).scalar() or 0
    if malformed:
        raise RuntimeError(
            f"privy_identities backfill aborted: {malformed} legacy row(s) with a "
            "malformed wallet address; explicit remediation required (no data changed)."
        )

    # --- guard 2: normalized (case-insensitive) wallet collisions in legacy ---
    dup_wallet_groups = conn.execute(text(
        "SELECT count(*) FROM ("
        "  SELECT lower(primary_wallet_address) AS w FROM privy_identities "
        "  GROUP BY lower(primary_wallet_address) HAVING count(*) > 1"
        ") t"
    )).scalar() or 0
    if dup_wallet_groups:
        raise RuntimeError(
            f"privy_identities backfill aborted: {dup_wallet_groups} normalized-wallet "
            "collision group(s) in legacy data; explicit remediation required."
        )

    # --- guard 3: pre-existing canonical rows that CONFLICT with a legacy row ---
    # (same env+DID mapped to a different wallet, or same env+wallet mapped to a
    #  different DID). Identical already-migrated rows are NOT conflicts.
    conflicts = conn.execute(text(
        "SELECT count(*) FROM privy_identities li "
        "JOIN privy_auth_identities ca ON ca.environment = :env AND ("
        "   (ca.privy_user_id = li.privy_user_id "
        "     AND ca.primary_wallet_address <> lower(li.primary_wallet_address)) "
        "OR (ca.primary_wallet_address = lower(li.primary_wallet_address) "
        "     AND ca.privy_user_id <> li.privy_user_id))"
    ), {"env": _ENV}).scalar() or 0
    if conflicts:
        raise RuntimeError(
            f"privy_identities backfill aborted: {conflicts} legacy binding(s) conflict "
            "with an existing canonical row; explicit remediation required."
        )

    # --- backfill: idempotent, set-based, normalized lowercase wallet ---
    conn.execute(text(
        "INSERT INTO privy_auth_identities "
        "(environment, privy_user_id, primary_wallet_address, privy_session_id, "
        " created_at, updated_at, last_verified_at, disabled_at) "
        "SELECT :env, li.privy_user_id, lower(li.primary_wallet_address), NULL, "
        "       li.created_at, li.updated_at, li.last_verified_at, NULL "
        "FROM privy_identities li "
        "WHERE NOT EXISTS ("
        "  SELECT 1 FROM privy_auth_identities ca "
        "  WHERE ca.environment = :env AND ca.privy_user_id = li.privy_user_id) "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM privy_auth_identities ca "
        "  WHERE ca.environment = :env AND ca.primary_wallet_address = lower(li.primary_wallet_address))"
    ), {"env": _ENV})


def downgrade() -> None:
    # Remove ONLY the backfilled production rows (Stack 1 does not switch runtime
    # writers, so no application has written canonical production rows yet). The
    # legacy privy_identities table and its data are left intact for rollback.
    op.get_bind().execute(
        text("DELETE FROM privy_auth_identities WHERE environment = :env"), {"env": _ENV}
    )
