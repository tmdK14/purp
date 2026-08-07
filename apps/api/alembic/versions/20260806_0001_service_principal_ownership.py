"""Plan 6A: service-principal users + first-class application-controlled wallet
ownership.

Adds:
  * ``users.principal_type`` (HUMAN|SERVICE), ``is_service_principal``,
    ``service_label``, ``service_environment`` + coherence CHECKs — a non-human
    staging operator principal that can never authenticate.
  * ``agent_privy_wallets.ownership_type`` (USER_CONTROLLED|APPLICATION_CONTROLLED)
    + ``authorization_key_fingerprint``; makes ``privy_user_id`` and ``agent_id``
    nullable so an authorization-key-owned server wallet (no Privy user, no agent)
    is first-class; adds an ownership-coherence CHECK proving APPLICATION_CONTROLLED
    carries no Privy user id; a per-wallet ACTIVE unique index; and narrows the
    per-agent ACTIVE unique index to ``agent_id IS NOT NULL``.

Batch mode (env.py sets render_as_batch on SQLite) rebuilds the tables so the same
revision runs on dev SQLite and prod PostgreSQL. Plain (non-unique) indexes on the
newly-added columns are created OUTSIDE the batch (a batch table rebuild does not
reliably materialize a plain index on a column added in the same batch).
"""
from __future__ import annotations

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision = "svcprincipalown1"
down_revision = "agentdeploylive01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- users: service-principal marker -------------------------------------
    with op.batch_alter_table("users") as batch:
        batch.add_column(
            sa.Column(
                "principal_type",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="HUMAN",
            )
        )
        batch.add_column(
            sa.Column(
                "is_service_principal",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch.add_column(
            sa.Column(
                "service_label",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch.add_column(
            sa.Column(
                "service_environment",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch.create_check_constraint(
            "ck_users_principal_type", "principal_type IN ('HUMAN','SERVICE')"
        )
        batch.create_check_constraint(
            "ck_users_service_principal_coherent",
            "(principal_type='HUMAN' AND is_service_principal = false)"
            " OR (principal_type='SERVICE' AND is_service_principal = true)",
        )

    # --- agent_privy_wallets: first-class ownership --------------------------
    with op.batch_alter_table("agent_privy_wallets") as batch:
        batch.add_column(
            sa.Column(
                "ownership_type",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="USER_CONTROLLED",
            )
        )
        batch.add_column(
            sa.Column(
                "authorization_key_fingerprint",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=True,
            )
        )
        batch.alter_column(
            "privy_user_id",
            existing_type=sqlmodel.sql.sqltypes.AutoString(),
            nullable=True,
        )
        batch.alter_column("agent_id", existing_type=sa.Integer(), nullable=True)
        batch.create_check_constraint(
            "ck_agent_privy_wallet_ownership_type",
            "ownership_type IN ('USER_CONTROLLED','APPLICATION_CONTROLLED')",
        )
        batch.create_check_constraint(
            "ck_agent_privy_wallet_ownership_coherent",
            "(ownership_type='USER_CONTROLLED' AND privy_user_id IS NOT NULL)"
            " OR (ownership_type='APPLICATION_CONTROLLED' AND privy_user_id IS NULL)",
        )
        batch.drop_index("uq_agent_privy_wallet_active")
        batch.create_index(
            "uq_agent_privy_wallet_active",
            ["agent_id", "environment"],
            unique=True,
            sqlite_where=sa.text("status='ACTIVE' AND agent_id IS NOT NULL"),
            postgresql_where=sa.text("status='ACTIVE' AND agent_id IS NOT NULL"),
        )
        batch.create_index(
            "uq_agent_privy_wallet_by_wallet_active",
            ["privy_wallet_id", "environment"],
            unique=True,
            sqlite_where=sa.text("status='ACTIVE'"),
            postgresql_where=sa.text("status='ACTIVE'"),
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_privy_wallets") as batch:
        batch.drop_index("uq_agent_privy_wallet_by_wallet_active")
        batch.drop_index("uq_agent_privy_wallet_active")
        batch.create_index(
            "uq_agent_privy_wallet_active",
            ["agent_id", "environment"],
            unique=True,
            sqlite_where=sa.text("status='ACTIVE'"),
            postgresql_where=sa.text("status='ACTIVE'"),
        )
        batch.drop_constraint("ck_agent_privy_wallet_ownership_coherent", type_="check")
        batch.drop_constraint("ck_agent_privy_wallet_ownership_type", type_="check")
        batch.alter_column("agent_id", existing_type=sa.Integer(), nullable=False)
        batch.alter_column(
            "privy_user_id",
            existing_type=sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
        )
        batch.drop_column("authorization_key_fingerprint")
        batch.drop_column("ownership_type")

    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("ck_users_service_principal_coherent", type_="check")
        batch.drop_constraint("ck_users_principal_type", type_="check")
        batch.drop_column("service_environment")
        batch.drop_column("service_label")
        batch.drop_column("is_service_principal")
        batch.drop_column("principal_type")
