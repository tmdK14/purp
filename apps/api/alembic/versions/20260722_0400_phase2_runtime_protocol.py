"""phase2 runtime protocol

Revision ID: 74ac0c85427e
Revises: 4352f7392ef0
Create Date: 2026-07-22 04:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = "74ac0c85427e"
down_revision: Union[str, None] = "4352f7392ef0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "idempotency_records",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("principal_type", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("principal_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("endpoint", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("idempotency_key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("request_hash", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("response_body", sa.JSON(), nullable=False),
        sa.Column("resource_type", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("resource_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_idempotency_records"),
    )
    op.create_index(
        "uq_idempotency_principal_endpoint_key",
        "idempotency_records",
        ["principal_type", "principal_id", "endpoint", "idempotency_key"],
        unique=True,
    )
    op.create_index(
        "ix_idempotency_expires",
        "idempotency_records",
        ["expires_at"],
        unique=False,
    )

    op.create_table(
        "readiness_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("deployment_id", sa.Integer(), nullable=False),
        sa.Column("agent_version_id", sa.Integer(), nullable=False),
        sa.Column("credential_id", sa.Integer(), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("protocol_version", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("sdk_version", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("runtime_version", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("validity_fingerprint", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["agent_id"], ["strategy_agents.id"], name="fk_readiness_runs_agent_id"
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["agent_deployments.id"],
            name="fk_readiness_runs_deployment_id",
        ),
        sa.ForeignKeyConstraint(
            ["agent_version_id"],
            ["agent_versions.id"],
            name="fk_readiness_runs_agent_version_id",
        ),
        sa.ForeignKeyConstraint(
            ["credential_id"],
            ["agent_api_keys.id"],
            name="fk_readiness_runs_credential_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_readiness_runs"),
    )
    op.create_index(
        "ix_readiness_runs_agent_id", "readiness_runs", ["agent_id"], unique=False
    )
    op.create_index(
        "ix_readiness_runs_deployment_id",
        "readiness_runs",
        ["deployment_id"],
        unique=False,
    )

    op.create_table(
        "readiness_results",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("readiness_run_id", sa.Integer(), nullable=False),
        sa.Column("test_name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("deployment_id", sa.Integer(), nullable=False),
        sa.Column("agent_version_id", sa.Integer(), nullable=False),
        sa.Column("credential_id", sa.Integer(), nullable=False),
        sa.Column("protocol_version", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("sdk_version", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("runtime_version", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("request_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "referenced_resource_type",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
        ),
        sa.Column(
            "referenced_resource_id",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=False,
        ),
        sa.Column("failure_code", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("diagnostic_details", sa.JSON(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["readiness_run_id"],
            ["readiness_runs.id"],
            name="fk_readiness_results_readiness_run_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_readiness_results"),
    )
    op.create_index(
        "ix_readiness_results_readiness_run_id",
        "readiness_results",
        ["readiness_run_id"],
        unique=False,
    )
    op.create_index(
        "uq_readiness_run_test",
        "readiness_results",
        ["readiness_run_id", "test_name"],
        unique=True,
    )

    op.create_table(
        "runtime_heartbeat_retired_boots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("deployment_id", sa.Integer(), nullable=False),
        sa.Column(
            "runtime_boot_id", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column("retired_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["agent_deployments.id"],
            name="fk_runtime_heartbeat_retired_boots_deployment_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_runtime_heartbeat_retired_boots"),
    )
    op.create_index(
        "ix_runtime_heartbeat_retired_boots_deployment_id",
        "runtime_heartbeat_retired_boots",
        ["deployment_id"],
        unique=False,
    )
    op.create_index(
        "uq_runtime_heartbeat_retired_boot",
        "runtime_heartbeat_retired_boots",
        ["deployment_id", "runtime_boot_id"],
        unique=True,
    )

    with op.batch_alter_table("agent_api_keys", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "digest_algorithm",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="sha256_legacy",
            )
        )
        batch_op.add_column(sa.Column("pepper_version", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "credential_schema_version", sa.Integer(), nullable=False, server_default="1"
            )
        )
        batch_op.add_column(
            sa.Column("legacy_scope_version", sa.Integer(), nullable=False, server_default="1")
        )
        batch_op.add_column(sa.Column("replacement_key_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("replaced_key_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_agent_api_keys_replacement_key_id",
            "agent_api_keys",
            ["replacement_key_id"],
            ["id"],
        )
        batch_op.create_foreign_key(
            "fk_agent_api_keys_replaced_key_id",
            "agent_api_keys",
            ["replaced_key_id"],
            ["id"],
        )
        batch_op.create_index(
            "uq_agent_api_key_replaced_key_id",
            ["replaced_key_id"],
            unique=True,
        )

    with op.batch_alter_table("agent_deployments", schema=None) as batch_op:
        batch_op.alter_column(
            "route_version_id", existing_type=sa.Integer(), nullable=True
        )
        batch_op.create_check_constraint(
            "ck_agent_deployment_version_reference",
            "route_version_id IS NOT NULL OR agent_version_id IS NOT NULL",
        )
        batch_op.add_column(
            sa.Column("state_version", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(sa.Column("heartbeat_sequence", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "runtime_boot_id",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column("accepted_heartbeat_sequence", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "accepted_runtime_boot_id",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "runtime_protocol_version",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "sdk_version",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "runtime_version",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "runtime_language",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "runtime_metadata",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
        batch_op.add_column(
            sa.Column("last_heartbeat_persisted_at", sa.DateTime(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("last_healthy_sample_at", sa.DateTime(), nullable=True)
        )

    op.execute(
        sa.text(
            "UPDATE agent_deployments "
            "SET accepted_runtime_boot_id = runtime_boot_id, "
            "accepted_heartbeat_sequence = heartbeat_sequence"
        )
    )

    with op.batch_alter_table("runtime_events", schema=None) as batch_op:
        batch_op.add_column(sa.Column("credential_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "request_id",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(sa.Column("readiness_run_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("log_batch_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "transition_from",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "transition_to",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(sa.Column("state_version", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_runtime_events_credential_id",
            "agent_api_keys",
            ["credential_id"],
            ["id"],
        )
        batch_op.create_foreign_key(
            "fk_runtime_events_readiness_run_id",
            "readiness_runs",
            ["readiness_run_id"],
            ["id"],
        )
        batch_op.create_index(
            "uq_runtime_event_log_batch",
            ["credential_id", "log_batch_id"],
            unique=True,
            sqlite_where=sa.text("log_batch_id IS NOT NULL"),
            postgresql_where=sa.text("log_batch_id IS NOT NULL"),
        )
        batch_op.create_index(
            "uq_runtime_event_transition_version",
            ["deployment_id", "event_type", "state_version"],
            unique=True,
            sqlite_where=sa.text("state_version IS NOT NULL"),
            postgresql_where=sa.text("state_version IS NOT NULL"),
        )

    with op.batch_alter_table("trade_intents", schema=None) as batch_op:
        batch_op.add_column(sa.Column("readiness_run_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "is_readiness_test", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch_op.create_foreign_key(
            "fk_trade_intents_readiness_run_id",
            "readiness_runs",
            ["readiness_run_id"],
            ["id"],
        )
        batch_op.create_index(
            "ix_trade_intents_readiness_run_id", ["readiness_run_id"], unique=False
        )
        batch_op.create_index(
            "ix_trade_intents_is_readiness_test", ["is_readiness_test"], unique=False
        )


def downgrade() -> None:
    connection = op.get_bind()
    has_retired_boot = connection.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM runtime_heartbeat_retired_boots)")
    ).scalar()
    has_current_heartbeat_authority = connection.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM agent_deployments "
            "WHERE accepted_runtime_boot_id <> '' "
            "OR accepted_heartbeat_sequence IS NOT NULL)"
        )
    ).scalar()
    if has_retired_boot or has_current_heartbeat_authority:
        raise RuntimeError(
            "Phase 2 heartbeat authority evidence requires a forward fix"
        )
    has_schema_v2_credential = connection.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM agent_api_keys "
            "WHERE credential_schema_version >= 2)"
        )
    ).scalar()
    has_readiness_run = connection.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM readiness_runs)")
    ).scalar()
    has_readiness_result = connection.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM readiness_results)")
    ).scalar()
    has_custom_deployment = connection.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM agent_deployments "
            "WHERE route_version_id IS NULL)"
        )
    ).scalar()
    if has_custom_deployment:
        raise RuntimeError("Phase 2 custom deployment requires a forward fix")
    if has_schema_v2_credential or has_readiness_run or has_readiness_result:
        raise RuntimeError(
            "Phase 2 credential or readiness evidence requires a forward fix"
        )

    op.drop_index(
        "uq_runtime_heartbeat_retired_boot",
        table_name="runtime_heartbeat_retired_boots",
    )
    op.drop_index(
        "ix_runtime_heartbeat_retired_boots_deployment_id",
        table_name="runtime_heartbeat_retired_boots",
    )
    op.drop_table("runtime_heartbeat_retired_boots")

    with op.batch_alter_table("trade_intents", schema=None) as batch_op:
        batch_op.drop_index("ix_trade_intents_is_readiness_test")
        batch_op.drop_index("ix_trade_intents_readiness_run_id")
        batch_op.drop_constraint(
            "fk_trade_intents_readiness_run_id", type_="foreignkey"
        )
        batch_op.drop_column("is_readiness_test")
        batch_op.drop_column("readiness_run_id")

    with op.batch_alter_table("runtime_events", schema=None) as batch_op:
        batch_op.drop_index("uq_runtime_event_transition_version")
        batch_op.drop_index("uq_runtime_event_log_batch")
        batch_op.drop_constraint(
            "fk_runtime_events_readiness_run_id", type_="foreignkey"
        )
        batch_op.drop_constraint("fk_runtime_events_credential_id", type_="foreignkey")
        batch_op.drop_column("state_version")
        batch_op.drop_column("transition_to")
        batch_op.drop_column("transition_from")
        batch_op.drop_column("log_batch_id")
        batch_op.drop_column("readiness_run_id")
        batch_op.drop_column("request_id")
        batch_op.drop_column("credential_id")

    with op.batch_alter_table("agent_deployments", schema=None) as batch_op:
        batch_op.drop_constraint(
            "ck_agent_deployment_version_reference", type_="check"
        )
        batch_op.alter_column(
            "route_version_id", existing_type=sa.Integer(), nullable=False
        )
        batch_op.drop_column("last_healthy_sample_at")
        batch_op.drop_column("last_heartbeat_persisted_at")
        batch_op.drop_column("runtime_metadata")
        batch_op.drop_column("runtime_language")
        batch_op.drop_column("runtime_version")
        batch_op.drop_column("sdk_version")
        batch_op.drop_column("runtime_protocol_version")
        batch_op.drop_column("accepted_runtime_boot_id")
        batch_op.drop_column("accepted_heartbeat_sequence")
        batch_op.drop_column("runtime_boot_id")
        batch_op.drop_column("heartbeat_sequence")
        batch_op.drop_column("state_version")

    with op.batch_alter_table("agent_api_keys", schema=None) as batch_op:
        batch_op.drop_index("uq_agent_api_key_replaced_key_id")
        batch_op.drop_constraint(
            "fk_agent_api_keys_replaced_key_id", type_="foreignkey"
        )
        batch_op.drop_constraint(
            "fk_agent_api_keys_replacement_key_id", type_="foreignkey"
        )
        batch_op.drop_column("replaced_key_id")
        batch_op.drop_column("replacement_key_id")
        batch_op.drop_column("legacy_scope_version")
        batch_op.drop_column("credential_schema_version")
        batch_op.drop_column("pepper_version")
        batch_op.drop_column("digest_algorithm")

    op.drop_index("uq_readiness_run_test", table_name="readiness_results")
    op.drop_index(
        "ix_readiness_results_readiness_run_id", table_name="readiness_results"
    )
    op.drop_table("readiness_results")
    op.drop_index("ix_readiness_runs_deployment_id", table_name="readiness_runs")
    op.drop_index("ix_readiness_runs_agent_id", table_name="readiness_runs")
    op.drop_table("readiness_runs")
    op.drop_index("ix_idempotency_expires", table_name="idempotency_records")
    op.drop_index(
        "uq_idempotency_principal_endpoint_key", table_name="idempotency_records"
    )
    op.drop_table("idempotency_records")
