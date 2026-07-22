import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest


API_ROOT = Path(__file__).resolve().parents[2]
PHASE1_REVISION = "4352f7392ef0"
PHASE2_REVISION = "74ac0c85427e"
UNSAFE_DOWNGRADE_MESSAGE = (
    "Phase 2 credential or readiness evidence requires a forward fix"
)
UNSAFE_HEARTBEAT_DOWNGRADE_MESSAGE = (
    "Phase 2 heartbeat authority evidence requires a forward fix"
)


def alembic(
    database: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=API_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=check,
    )


def table_names(database: Path) -> set[str]:
    with sqlite3.connect(database) as connection:
        return {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }


def column_names(database: Path, table: str) -> set[str]:
    with sqlite3.connect(database) as connection:
        return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def index_sql(database: Path, index: str) -> str:
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name = ?",
            (index,),
        ).fetchone()
    assert row is not None
    return row[0]


def table_sql(database: Path, table: str) -> str:
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name = ?", (table,)
        ).fetchone()
    assert row is not None
    return row[0]


def column_notnull(database: Path, table: str, column: str) -> int:
    with sqlite3.connect(database) as connection:
        row = next(
            item for item in connection.execute(f"PRAGMA table_info({table})")
            if item[1] == column
        )
    return row[3]


def insert_legacy_credential(database: Path) -> None:
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            INSERT INTO agent_api_keys (
                id, agent_id, key_prefix, key_hash, scopes, environment, created_at
            ) VALUES (1, 999, 'legacy', 'legacy-hash', '[]', 'paper', CURRENT_TIMESTAMP)
            """
        )


def insert_legacy_deployment(database: Path) -> None:
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            INSERT INTO agent_deployments (
                id, agent_id, route_version_id, spec_hash, owner_address,
                idempotency_key, mode, status, status_reason, starting_equity_usd,
                equity_usd, peak_equity_usd, day_start_equity_usd, day_started_on,
                evaluation_interval_seconds, consecutive_errors, consecutive_stale_runs,
                created_at, updated_at
            ) VALUES (
                1, 999, 999, 'legacy-route', '0xowner', 'legacy-route-deployment',
                'paper', 'running', '', 10000, 10000, 10000, 10000, '', 3600, 0, 0,
                CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            )
            """
        )


def test_phase2_migration_upgrade_downgrade_and_upgrade_again(tmp_path):
    database = tmp_path / "migration.db"
    alembic(database, "upgrade", PHASE1_REVISION)
    insert_legacy_credential(database)
    insert_legacy_deployment(database)

    alembic(database, "upgrade", PHASE2_REVISION)
    assert {
        "idempotency_records",
        "readiness_runs",
        "readiness_results",
        "runtime_heartbeat_retired_boots",
    } <= table_names(database)
    assert {
        "digest_algorithm", "pepper_version", "credential_schema_version",
        "legacy_scope_version", "replacement_key_id", "replaced_key_id",
    } <= column_names(database, "agent_api_keys")
    assert {
        "state_version", "heartbeat_sequence", "runtime_boot_id",
        "accepted_heartbeat_sequence", "accepted_runtime_boot_id",
        "runtime_protocol_version", "sdk_version", "runtime_version",
        "runtime_language", "runtime_metadata", "last_heartbeat_persisted_at",
        "last_healthy_sample_at",
    } <= column_names(database, "agent_deployments")
    assert column_notnull(database, "agent_deployments", "route_version_id") == 0
    deployment_sql = table_sql(database, "agent_deployments")
    assert "ck_agent_deployment_version_reference" in deployment_sql
    assert "route_version_id IS NOT NULL OR agent_version_id IS NOT NULL" in deployment_sql
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            """
            SELECT route_version_id, agent_version_id, accepted_runtime_boot_id,
                   accepted_heartbeat_sequence
            FROM agent_deployments WHERE id = 1
            """
        ).fetchone() == (999, None, "", None)
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            """
            SELECT digest_algorithm, pepper_version, credential_schema_version,
                   legacy_scope_version
            FROM agent_api_keys WHERE id = 1
            """
        ).fetchone() == ("sha256_legacy", None, 1, 1)

    log_index = index_sql(database, "uq_runtime_event_log_batch")
    assert "credential_id, log_batch_id" in log_index
    assert "WHERE log_batch_id IS NOT NULL" in log_index
    transition_index = index_sql(database, "uq_runtime_event_transition_version")
    assert "deployment_id, event_type, state_version" in transition_index
    assert "WHERE state_version IS NOT NULL" in transition_index
    replacement_index = index_sql(database, "uq_agent_api_key_replaced_key_id")
    assert "UNIQUE INDEX" in replacement_index
    assert "replaced_key_id" in replacement_index

    alembic(database, "downgrade", PHASE1_REVISION)
    assert "idempotency_records" not in table_names(database)
    assert "runtime_heartbeat_retired_boots" not in table_names(database)
    assert "digest_algorithm" not in column_names(database, "agent_api_keys")
    assert column_notnull(database, "agent_deployments", "route_version_id") == 1
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT route_version_id FROM agent_deployments WHERE id = 1"
        ).fetchone() == (999,)

    alembic(database, "upgrade", PHASE2_REVISION)
    assert {"idempotency_records", "readiness_runs", "readiness_results"} <= table_names(database)
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            """
            SELECT accepted_runtime_boot_id, accepted_heartbeat_sequence
            FROM agent_deployments WHERE id = 1
            """
        ).fetchone() == ("", None)


@pytest.mark.parametrize(
    ("accepted_runtime_boot_id", "accepted_heartbeat_sequence"),
    [
        ("boot-000000000001", None),
        ("", 7),
        ("boot-000000000001", 7),
    ],
)
def test_phase2_migration_refuses_to_discard_current_heartbeat_authority(
    tmp_path, accepted_runtime_boot_id, accepted_heartbeat_sequence
):
    database = tmp_path / "current-heartbeat-authority.db"
    alembic(database, "upgrade", PHASE1_REVISION)
    insert_legacy_deployment(database)
    alembic(database, "upgrade", PHASE2_REVISION)

    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            UPDATE agent_deployments
            SET accepted_runtime_boot_id = ?, accepted_heartbeat_sequence = ?
            WHERE id = 1
            """,
            (accepted_runtime_boot_id, accepted_heartbeat_sequence),
        )
        assert connection.execute(
            "SELECT COUNT(*) FROM runtime_heartbeat_retired_boots"
        ).fetchone() == (0,)

    result = alembic(database, "downgrade", PHASE1_REVISION, check=False)

    assert result.returncode != 0
    assert UNSAFE_HEARTBEAT_DOWNGRADE_MESSAGE in result.stderr
    assert {
        "idempotency_records",
        "readiness_runs",
        "readiness_results",
        "runtime_heartbeat_retired_boots",
    } <= table_names(database)
    assert {
        "accepted_runtime_boot_id",
        "accepted_heartbeat_sequence",
    } <= column_names(database, "agent_deployments")
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            """
            SELECT accepted_runtime_boot_id, accepted_heartbeat_sequence
            FROM agent_deployments WHERE id = 1
            """
        ).fetchone() == (accepted_runtime_boot_id, accepted_heartbeat_sequence)


@pytest.mark.parametrize(
    "evidence", ["credential", "readiness_run", "readiness_result", "retired_boot"]
)
def test_phase2_migration_refuses_to_discard_security_or_readiness_evidence(
    tmp_path, evidence
):
    database = tmp_path / f"{evidence}.db"
    alembic(database, "upgrade", PHASE2_REVISION)

    with sqlite3.connect(database) as connection:
        if evidence == "credential":
            connection.execute(
                """
                INSERT INTO agent_api_keys (
                    agent_id, key_prefix, key_hash, scopes, environment, created_at,
                    digest_algorithm, credential_schema_version, legacy_scope_version
                ) VALUES (
                    999, 'phase2', 'phase2-hash', '[]', 'paper', CURRENT_TIMESTAMP,
                    'HMAC_SHA256', 2, 1
                )
                """
            )
        elif evidence == "readiness_run":
            connection.execute(
                """
                INSERT INTO readiness_runs (
                    agent_id, deployment_id, agent_version_id, credential_id, status,
                    protocol_version, sdk_version, runtime_version, validity_fingerprint,
                    started_at
                ) VALUES (
                    999, 999, 999, 999, 'running', '1.0', '0.2.0', 'test',
                    'fingerprint', CURRENT_TIMESTAMP
                )
                """
            )
        elif evidence == "readiness_result":
            connection.execute(
                """
                INSERT INTO readiness_results (
                    readiness_run_id, test_name, status, deployment_id,
                    agent_version_id, credential_id, protocol_version, sdk_version,
                    runtime_version, request_id, referenced_resource_type,
                    referenced_resource_id, failure_code, diagnostic_details,
                    started_at, completed_at
                ) VALUES (
                    999, 'context', 'passed', 999, 999, 999, '1.0', '0.2.0',
                    'test', '', '', '', '', '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        else:
            connection.execute(
                """
                INSERT INTO runtime_heartbeat_retired_boots (
                    deployment_id, runtime_boot_id, retired_at
                ) VALUES (999, 'boot-000000000001', CURRENT_TIMESTAMP)
                """
            )

    result = alembic(database, "downgrade", PHASE1_REVISION, check=False)
    assert result.returncode != 0
    if evidence == "retired_boot":
        assert "heartbeat authority evidence requires a forward fix" in result.stderr
    else:
        assert UNSAFE_DOWNGRADE_MESSAGE in result.stderr
    assert {
        "idempotency_records",
        "readiness_runs",
        "readiness_results",
        "runtime_heartbeat_retired_boots",
    } <= table_names(database)


def test_phase2_migration_refuses_to_downgrade_custom_version_only_deployment(tmp_path):
    database = tmp_path / "custom-deployment.db"
    alembic(database, "upgrade", PHASE2_REVISION)
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            INSERT INTO agent_deployments (
                agent_id, route_version_id, agent_version_id, spec_hash, owner_address,
                idempotency_key, mode, status, status_reason, starting_equity_usd,
                equity_usd, peak_equity_usd, day_start_equity_usd, day_started_on,
                evaluation_interval_seconds, consecutive_errors, consecutive_stale_runs,
                created_at, updated_at
            ) VALUES (
                999, NULL, 999, 'custom-version', '0xowner', 'custom-version-only',
                'paper', 'pending', '', 10000, 10000, 10000, 10000, '', 3600, 0, 0,
                CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            )
            """
        )

    result = alembic(database, "downgrade", PHASE1_REVISION, check=False)
    assert result.returncode != 0
    assert "custom deployment requires a forward fix" in result.stderr
    assert column_notnull(database, "agent_deployments", "route_version_id") == 0
