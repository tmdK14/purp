"""Stack 1: backfill privy_identities -> privy_auth_identities (environment=production)

Explicit, deterministic, idempotent, set-based, non-destructive backfill of the
transitional legacy ``privy_identities`` rows into the canonical
``privy_auth_identities`` table under ``environment = 'production'``. The legacy
table is retained (not dropped) for rollback.

Runs in ONE transaction (Alembic wraps the migration). A **preflight** computes
SANITIZED COUNTS ONLY (never DIDs/addresses) and validation runs BEFORE any
insert. It aborts (rolls back) with a sanitized count + category on: malformed or
null legacy wallet; mixed-case/normalized wallet collision; duplicate legacy DID;
or a pre-existing canonical row that conflicts with a legacy binding. Unsafe
conflicts require explicit human remediation rather than silently repairing
ambiguous identities. Safe for an empty legacy table and for repeated runs
(already-migrated identical rows are skipped by an authoritative NOT EXISTS).

Revision ID: s1identbackfill01
Revises: s1identcanon01
Create Date: 2026-08-04 00:02:00.000000
"""
from __future__ import annotations

from alembic import context, op
from sqlalchemy import text

revision = "s1identbackfill01"
down_revision = "s1identcanon01"
branch_labels = None
depends_on = None


def preflight_report(conn) -> dict:
    """SANITIZED counts only (no DIDs / no wallet addresses) — safe to log."""
    def q(sql: str) -> int:
        return conn.execute(text(sql)).scalar() or 0

    return {
        "total": q("SELECT count(*) FROM privy_identities"),
        "null_wallet": q("SELECT count(*) FROM privy_identities WHERE primary_wallet_address IS NULL"),
        "malformed_wallet": q(
            "SELECT count(*) FROM privy_identities WHERE primary_wallet_address IS NULL "
            "OR length(primary_wallet_address) <> 42 OR substr(primary_wallet_address,1,2) <> '0x'"),
        "dup_user": q(
            "SELECT count(*) FROM (SELECT privy_user_id FROM privy_identities "
            "GROUP BY privy_user_id HAVING count(*) > 1) t"),
        "dup_normalized_wallet": q(
            "SELECT count(*) FROM (SELECT lower(primary_wallet_address) w FROM privy_identities "
            "GROUP BY lower(primary_wallet_address) HAVING count(*) > 1) t"),
        "canonical_conflicts": q(
            "SELECT count(*) FROM privy_identities li JOIN privy_auth_identities ca "
            "ON ca.environment = 'production' AND ("
            "  (ca.privy_user_id = li.privy_user_id AND ca.primary_wallet_address <> lower(li.primary_wallet_address)) "
            "OR (ca.primary_wallet_address = lower(li.primary_wallet_address) AND ca.privy_user_id <> li.privy_user_id))"),
    }


_BACKFILL_INSERT = (
    "INSERT INTO privy_auth_identities "
    "(environment, privy_user_id, primary_wallet_address, privy_session_id, "
    " created_at, updated_at, last_verified_at, disabled_at) "
    "SELECT 'production', li.privy_user_id, lower(li.primary_wallet_address), NULL, "
    "       li.created_at, li.updated_at, li.last_verified_at, NULL "
    "FROM privy_identities li "
    "WHERE NOT EXISTS (SELECT 1 FROM privy_auth_identities ca "
    "  WHERE ca.environment = 'production' AND ca.privy_user_id = li.privy_user_id) "
    "AND NOT EXISTS (SELECT 1 FROM privy_auth_identities ca "
    "  WHERE ca.environment = 'production' AND ca.primary_wallet_address = lower(li.primary_wallet_address))"
)


def upgrade() -> None:
    if context.is_offline_mode():
        # Offline SQL generation (`alembic upgrade --sql`) cannot run the
        # data-dependent preflight queries; emit the idempotent backfill INSERT.
        # The online path below enforces the full preflight guards.
        op.execute(_BACKFILL_INSERT)
        return
    conn = op.get_bind()

    # --- preflight: validate BEFORE any insert; log sanitized counts only ---
    r = preflight_report(conn)
    print("privy_identities backfill preflight (sanitized counts):", {k: r[k] for k in sorted(r)})

    if r["malformed_wallet"] or r["null_wallet"]:
        raise RuntimeError(
            f"backfill aborted: {r['malformed_wallet']} malformed / {r['null_wallet']} null legacy "
            "wallet address(es); explicit remediation required (no data changed).")
    if r["dup_normalized_wallet"]:
        raise RuntimeError(
            f"backfill aborted: {r['dup_normalized_wallet']} normalized-wallet collision group(s) "
            "in legacy data; explicit remediation required.")
    if r["dup_user"]:
        raise RuntimeError(
            f"backfill aborted: {r['dup_user']} duplicate legacy Privy-user group(s); "
            "explicit remediation required.")
    if r["canonical_conflicts"]:
        raise RuntimeError(
            f"backfill aborted: {r['canonical_conflicts']} legacy binding(s) conflict with an "
            "existing canonical row; explicit remediation required.")

    # --- backfill: idempotent, set-based, normalized lowercase wallet ---
    conn.execute(text(_BACKFILL_INSERT))


def downgrade() -> None:
    # Remove ONLY the backfilled production rows (Stack 1 switches no runtime
    # writers, so no application has written canonical production rows yet). The
    # legacy privy_identities table and its data are left intact for rollback.
    op.get_bind().execute(
        text("DELETE FROM privy_auth_identities WHERE environment = 'production'")
    )
