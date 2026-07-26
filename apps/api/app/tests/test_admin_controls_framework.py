"""TDD coverage for the shared atomic admin-control framework (WS2 Task 5).

Owner gate under test: mutation + audit event + idempotency completion must
commit atomically -- all or nothing. `FeatureFlagOverride` stands in as the
generic lock/mutation target; the framework itself is agnostic to the model.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app import models as _legacy_models  # noqa: F401 - registers full metadata
from app.models import AuditEvent
from app.v1.admin_auth import AdminPrincipal
from app.v1.admin_controls import (
    AdminControlResult,
    execute_admin_control,
    validate_reason,
)
from app.v1.errors import ErrorCode, V1Error
from app.v1.models import FeatureFlagOverride, IdempotencyRecord


@pytest.fixture()
def engine():
    value = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(value)
    return value


@pytest.fixture()
def session(engine):
    with Session(engine) as db_session:
        yield db_session


HUMAN_PRINCIPAL = AdminPrincipal(
    principal_type="human_admin",
    actor_id="0x" + "a" * 40,
    wallet_address="0x" + "a" * 40,
    machine_key_label=None,
    admin_session_id=1,
)

VALID_REASON = "operator confirmed this action is required"


def _make_target(session: Session, *, flag_name: str = "kill_switch") -> FeatureFlagOverride:
    target = FeatureFlagOverride(
        flag_name=flag_name,
        subject_type="global",
        subject_id="*",
        enabled=True,
        created_by="setup",
        idempotency_key=f"setup-{flag_name}",
    )
    session.add(target)
    session.commit()
    session.refresh(target)
    return target


def _target_lock_for(target_id: int):
    def _lock(session: Session) -> FeatureFlagOverride:
        return session.exec(
            select(FeatureFlagOverride)
            .where(FeatureFlagOverride.id == target_id)
            .with_for_update()
        ).one()

    return _lock


def _make_apply(counter: list[int] | None = None):
    def _apply(session: Session, target: FeatureFlagOverride) -> tuple[dict, dict, dict]:
        if counter is not None:
            counter.append(1)
        before = {"enabled": target.enabled}
        target.enabled = False
        session.add(target)
        session.flush()
        after = {"enabled": target.enabled}
        return before, after, {"flag_id": target.id, "enabled": target.enabled}

    return _apply


def _run(
    session: Session,
    target: FeatureFlagOverride,
    *,
    idempotency_key: str = "key-1",
    reason: str = VALID_REASON,
    confirm: bool = True,
    expected_state: str | None = None,
    apply_counter: list[int] | None = None,
    principal: AdminPrincipal = HUMAN_PRINCIPAL,
    endpoint: str = "/v1/admin/flags/disable",
    audit_action: str = "flag.disable",
) -> AdminControlResult:
    return execute_admin_control(
        session,
        principal=principal,
        endpoint=endpoint,
        idempotency_key=idempotency_key,
        request_payload={"reason": reason, "confirm": confirm, "expected_state": expected_state},
        target_lock=_target_lock_for(target.id),
        apply=_make_apply(apply_counter),
        audit_action=audit_action,
        resource_type="feature_flag_override",
        resource_id=str(target.id),
        request_id="req_test",
    )


def test_reason_too_short_and_too_long_rejected():
    with pytest.raises(V1Error) as short_exc:
        validate_reason("short12")  # 7 chars
    assert short_exc.value.status_code == 422
    assert short_exc.value.code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(V1Error) as long_exc:
        validate_reason("x" * 501)
    assert long_exc.value.status_code == 422
    assert long_exc.value.code == ErrorCode.VALIDATION_ERROR


def test_reason_with_control_characters_rejected():
    with pytest.raises(V1Error):
        validate_reason("bad\x00reason")
    with pytest.raises(V1Error):
        validate_reason("x\x1by" + "z" * 10)


def test_confirm_false_is_rejected(session):
    target = _make_target(session)
    with pytest.raises(V1Error) as exc:
        _run(session, target, confirm=False)
    assert exc.value.status_code == 422


def test_same_key_same_request_returns_stored_result(session):
    target = _make_target(session)
    counter: list[int] = []

    first = _run(session, target, apply_counter=counter)
    assert first.replayed is False
    assert counter == [1]

    second = _run(session, target, apply_counter=counter)
    assert second.replayed is True
    assert counter == [1]  # apply() not invoked again
    assert second.response_body == first.response_body


def test_same_key_different_reason_returns_idempotency_conflict(session):
    target = _make_target(session)
    _run(session, target)
    with pytest.raises(V1Error) as exc:
        _run(session, target, reason="a totally different valid reason string")
    assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT


def test_same_key_different_target_returns_idempotency_conflict(session):
    target_a = _make_target(session, flag_name="flag_a")
    target_b = _make_target(session, flag_name="flag_b")
    _run(session, target_a)
    with pytest.raises(V1Error) as exc:
        _run(session, target_b)
    assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT


def test_audit_event_written_in_same_transaction(session):
    target = _make_target(session)
    result = _run(session, target)
    assert result.audit_event_id is not None
    event = session.get(AuditEvent, result.audit_event_id)
    assert event is not None
    assert event.action == "flag.disable"
    assert event.actor_type == "human_admin"
    assert event.resource_id == str(target.id)


def test_audit_failure_prevents_mutation_commit(session, monkeypatch):
    target = _make_target(session)
    target_id = target.id

    def _boom(*args, **kwargs):
        raise RuntimeError("audit sink unavailable")

    monkeypatch.setattr("app.v1.admin_controls.record_audit_event", _boom)

    with pytest.raises(RuntimeError):
        _run(session, target)

    session.rollback()
    persisted = session.get(FeatureFlagOverride, target_id)
    assert persisted.enabled is True  # mutation was never committed

    claim = session.exec(
        select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == "key-1")
    ).first()
    assert claim is None  # idempotency claim was never committed either


def test_framework_commits_exactly_once(session, monkeypatch):
    target = _make_target(session)
    commit_calls = []
    original_commit = session.commit

    def _spy_commit():
        commit_calls.append(1)
        return original_commit()

    monkeypatch.setattr(session, "commit", _spy_commit)
    _run(session, target)
    assert len(commit_calls) == 1


def test_no_rollback_of_outer_transaction(session, monkeypatch):
    target = _make_target(session)

    def _boom_rollback(*args, **kwargs):
        raise AssertionError("execute_admin_control must not call session.rollback()")

    monkeypatch.setattr(session, "rollback", _boom_rollback)
    # Should complete without ever touching rollback.
    _run(session, target)


def test_stored_replay_response_is_bounded_and_secret_free(session):
    target = _make_target(session)

    def _apply_with_secret(session: Session, target: FeatureFlagOverride):
        before = {"enabled": target.enabled}
        target.enabled = False
        session.add(target)
        session.flush()
        after = {"enabled": target.enabled}
        response = {
            "flag_id": target.id,
            "api_key": "sk-" + "a" * 40,
            "note": "x" * 5000,
        }
        return before, after, response

    result = execute_admin_control(
        session,
        principal=HUMAN_PRINCIPAL,
        endpoint="/v1/admin/flags/disable",
        idempotency_key="secret-key",
        request_payload={"reason": VALID_REASON, "confirm": True, "expected_state": None},
        target_lock=_target_lock_for(target.id),
        apply=_apply_with_secret,
        audit_action="flag.disable",
        resource_type="feature_flag_override",
        resource_id=str(target.id),
        request_id="req_test",
    )
    assert "sk-" not in str(result.response_body)
    assert "[REDACTED]" in result.response_body["api_key"]
    assert len(result.response_body["note"]) < 5000

    stored = session.exec(
        select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == "secret-key")
    ).first()
    assert "sk-" not in str(stored.response_body)


def test_same_key_different_action_returns_idempotency_conflict(session):
    target = _make_target(session)
    _run(session, target, audit_action="flag.disable")
    with pytest.raises(V1Error) as exc:
        _run(session, target, audit_action="flag.enable")
    assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT


def test_reason_boundary_values_accepted():
    validate_reason("x" * 8)  # exactly 8 chars, must not raise
    validate_reason("x" * 500)  # exactly 500 chars, must not raise

    with pytest.raises(V1Error):
        validate_reason("x" * 7)
    with pytest.raises(V1Error):
        validate_reason("x" * 501)


def test_audit_before_after_are_redacted(session):
    target = _make_target(session)

    def _apply_with_secret(session: Session, target: FeatureFlagOverride):
        before = {"enabled": target.enabled, "api_key": "sk-" + "a" * 40}
        target.enabled = False
        session.add(target)
        session.flush()
        after = {"enabled": target.enabled, "api_key": "sk-" + "b" * 40}
        return before, after, {"flag_id": target.id, "enabled": target.enabled}

    result = execute_admin_control(
        session,
        principal=HUMAN_PRINCIPAL,
        endpoint="/v1/admin/flags/disable",
        idempotency_key="audit-secret-key",
        request_payload={"reason": VALID_REASON, "confirm": True, "expected_state": None},
        target_lock=_target_lock_for(target.id),
        apply=_apply_with_secret,
        audit_action="flag.disable",
        resource_type="feature_flag_override",
        resource_id=str(target.id),
        request_id="req_test",
    )

    event = session.get(AuditEvent, result.audit_event_id)
    assert event is not None
    assert "sk-" not in str(event.before)
    assert "sk-" not in str(event.after)
    assert "[REDACTED]" in event.before["api_key"]
    assert "[REDACTED]" in event.after["api_key"]


def test_target_is_locked_before_mutation(session):
    target = _make_target(session)
    call_order: list[str] = []

    def _lock(session: Session) -> FeatureFlagOverride:
        call_order.append("lock")
        return session.exec(
            select(FeatureFlagOverride)
            .where(FeatureFlagOverride.id == target.id)
            .with_for_update()
        ).one()

    def _apply(session: Session, locked_target: FeatureFlagOverride):
        call_order.append("apply")
        before = {"enabled": locked_target.enabled}
        locked_target.enabled = False
        session.add(locked_target)
        session.flush()
        after = {"enabled": locked_target.enabled}
        return before, after, {"flag_id": locked_target.id}

    execute_admin_control(
        session,
        principal=HUMAN_PRINCIPAL,
        endpoint="/v1/admin/flags/disable",
        idempotency_key="lock-key",
        request_payload={"reason": VALID_REASON, "confirm": True, "expected_state": None},
        target_lock=_lock,
        apply=_apply,
        audit_action="flag.disable",
        resource_type="feature_flag_override",
        resource_id=str(target.id),
        request_id="req_test",
    )
    assert call_order == ["lock", "apply"]
