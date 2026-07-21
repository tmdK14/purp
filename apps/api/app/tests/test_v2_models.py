from app.models import AgentDeployment
from app.v1.models import (
    AgentApiKey,
    IdempotencyRecord,
    ReadinessResult,
    ReadinessRun,
    RuntimeEvent,
    TradeIntent,
)


def test_phase2_credential_and_deployment_fields_exist():
    assert {
        "digest_algorithm", "pepper_version", "credential_schema_version",
        "legacy_scope_version", "replacement_key_id", "replaced_key_id",
    } <= set(AgentApiKey.__table__.c.keys())
    assert {
        "state_version", "heartbeat_sequence", "runtime_boot_id",
        "runtime_protocol_version", "sdk_version", "runtime_version",
        "runtime_language", "runtime_metadata", "last_heartbeat_persisted_at",
        "last_healthy_sample_at",
    } <= set(AgentDeployment.__table__.c.keys())


def test_custom_deployment_may_bind_only_an_agent_version():
    assert AgentDeployment.__table__.c.route_version_id.nullable is True
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in AgentDeployment.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    }
    assert "ck_agent_deployment_version_reference" in checks
    assert "route_version_id IS NOT NULL" in checks["ck_agent_deployment_version_reference"]
    assert "agent_version_id IS NOT NULL" in checks["ck_agent_deployment_version_reference"]


def test_readiness_evidence_tables_are_registered():
    assert {"idempotency_records", "readiness_runs", "readiness_results"} <= {
        IdempotencyRecord.__tablename__, ReadinessRun.__tablename__, ReadinessResult.__tablename__
    }


def test_runtime_event_can_reference_attested_and_deduplicated_work():
    assert {
        "credential_id", "request_id", "readiness_run_id", "log_batch_id",
        "transition_from", "transition_to", "state_version",
    } <= set(RuntimeEvent.__table__.c.keys())


def test_trade_intent_has_queryable_readiness_isolation():
    assert {"readiness_run_id", "is_readiness_test"} <= set(TradeIntent.__table__.c.keys())
