"""Plan 5 HTTP idempotency wrapper (Decision P2)."""
from __future__ import annotations

import pytest
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401  registers idempotency_records
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import CommandResult, build_scope, run_idempotent


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _result(n: int) -> CommandResult:
    return CommandResult(
        status=201, body={"created": n}, domain_key=f"domain:{n}",
        operation_reference=f"op:{n}",
    )


def test_scope_binds_operation_agent_environment():
    scope = build_scope(operation="create_deposit_intent", agent_id=12, environment="mainnet")
    assert scope == "live:create_deposit_intent:agent=12:env=mainnet"


def test_first_call_executes_and_persists(session):
    calls = []
    def execute():
        calls.append(1)
        return _result(1)
    status, body = run_idempotent(
        session, user_id=5, operation="create_agent", key="key-1234",
        payload={"name": "a"}, execute=execute,
    )
    assert status == 201 and body == {"created": 1}
    assert len(calls) == 1


def test_replay_same_key_same_content_returns_stored_without_reexecuting(session):
    calls = []
    def execute():
        calls.append(1)
        return _result(1)
    run_idempotent(session, user_id=5, operation="create_agent", key="key-1234",
                   payload={"name": "a"}, execute=execute)
    # Replay: execute must NOT run again; stored response returned.
    status, body = run_idempotent(
        session, user_id=5, operation="create_agent", key="key-1234",
        payload={"name": "a"}, execute=execute,
    )
    assert status == 201 and body == {"created": 1}
    assert len(calls) == 1  # not re-executed
    assert "_domain_key" not in body  # internal bookkeeping stripped


def test_same_key_different_content_is_conflict(session):
    run_idempotent(session, user_id=5, operation="create_agent", key="key-1234",
                   payload={"name": "a"}, execute=lambda: _result(1))
    with pytest.raises(LiveApiError) as ei:
        run_idempotent(session, user_id=5, operation="create_agent", key="key-1234",
                       payload={"name": "DIFFERENT"}, execute=lambda: _result(2))
    assert ei.value.code == LiveErrorCode.IDEMPOTENCY_CONFLICT


def test_scope_isolates_different_users(session):
    run_idempotent(session, user_id=5, operation="create_agent", key="shared-key",
                   payload={"name": "a"}, execute=lambda: _result(1))
    # A different user with the same key is a separate scope -> executes.
    calls = []
    def execute():
        calls.append(1)
        return _result(2)
    run_idempotent(session, user_id=6, operation="create_agent", key="shared-key",
                   payload={"name": "a"}, execute=execute)
    assert len(calls) == 1
