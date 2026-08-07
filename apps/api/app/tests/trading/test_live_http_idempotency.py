"""Plan 5 HTTP idempotency: states, restart, concurrency, failures, canonicalization."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import (
    CommandResult,
    IdemState,
    build_scope,
    canonical_hash,
    run_idempotent,
)
from app.v1.models import IdempotencyRecord


@pytest.fixture()
def engine():
    e = create_engine("sqlite://")
    SQLModel.metadata.create_all(e)
    return e


def _result(n: int) -> CommandResult:
    return CommandResult(status=201, body={"created": n}, domain_key=f"d:{n}", operation_reference=f"op:{n}")


def _run(session, **kw):
    base = dict(user_id=5, operation="create_agent", key="key-1234",
                payload={"name": "a"}, execute=lambda: _result(1))
    base.update(kw)
    return run_idempotent(session, **base)


def test_scope_binds_operation_agent_environment():
    assert build_scope(operation="x", agent_id=12, environment="mainnet") == "live:x:agent=12:env=mainnet"


def test_first_call_executes(engine):
    with Session(engine) as s:
        calls = []
        _run(s, execute=lambda: (calls.append(1) or _result(1)))
        assert len(calls) == 1


def test_replay_after_process_restart_returns_stored(engine):
    with Session(engine) as s:
        _run(s)
    # A brand-new Session (simulating a new process) sees the persisted record.
    with Session(engine) as s2:
        calls = []
        status, body = _run(s2, execute=lambda: (calls.append(1) or _result(2)))
        assert status == 201 and body == {"created": 1} and calls == []


def test_concurrent_same_key_second_is_conflict(engine):
    # First request is left IN_PROGRESS (its handler "blocks"); a second identical
    # request must conflict and must not run the domain service.
    with Session(engine) as s1, Session(engine) as s2:
        rec = IdempotencyRecord(
            principal_type="live_user", principal_id="5",
            endpoint=build_scope(operation="create_agent", agent_id=None, environment=None),
            idempotency_key="key-1234", request_hash=canonical_hash({"name": "a"}),
            status=IdemState.IN_PROGRESS,
            expires_at=__import__("datetime").datetime(2999, 1, 1),
        )
        s1.add(rec); s1.commit()
        calls = []
        with pytest.raises(LiveApiError) as ei:
            _run(s2, execute=lambda: (calls.append(1) or _result(9)))
        assert ei.value.code == LiveErrorCode.IDEMPOTENCY_CONFLICT
        assert calls == []


def test_same_key_different_body_conflict(engine):
    with Session(engine) as s:
        _run(s)
        with pytest.raises(LiveApiError) as ei:
            _run(s, payload={"name": "OTHER"})
        assert ei.value.code == LiveErrorCode.IDEMPOTENCY_CONFLICT


def test_same_key_different_agent_is_separate_scope(engine):
    with Session(engine) as s:
        _run(s, agent_id=1)
        calls = []
        _run(s, agent_id=2, execute=lambda: (calls.append(1) or _result(2)))
        assert calls == [1]  # different agent scope -> executes


def test_same_key_different_environment_is_separate_scope(engine):
    with Session(engine) as s:
        _run(s, environment="testnet")
        calls = []
        _run(s, environment="mainnet", execute=lambda: (calls.append(1) or _result(2)))
        assert calls == [1]


def test_same_key_different_user_is_separate_scope(engine):
    with Session(engine) as s:
        _run(s, user_id=5)
        calls = []
        _run(s, user_id=6, execute=lambda: (calls.append(1) or _result(2)))
        assert calls == [1]


def test_business_rejection_is_failed_final_and_replays_same_error(engine):
    def rejecting():
        raise LiveApiError(LiveErrorCode.CONTRACT_REGISTRY_UNVERIFIED)
    with Session(engine) as s:
        with pytest.raises(LiveApiError):
            _run(s, execute=rejecting)
        rec = s.exec(select(IdempotencyRecord)).first()
        assert rec.status == IdemState.FAILED_FINAL
        # Replay re-raises the SAME typed error, never a raw body.
        with pytest.raises(LiveApiError) as ei:
            _run(s, execute=rejecting)
        assert ei.value.code == LiveErrorCode.CONTRACT_REGISTRY_UNVERIFIED
        assert "message" not in (rec.response_body or {})  # no raw body cached


def test_unexpected_failure_is_failed_retryable_and_can_retry(engine):
    with Session(engine) as s:
        with pytest.raises(RuntimeError):
            _run(s, execute=lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        rec = s.exec(select(IdempotencyRecord)).first()
        assert rec.status == IdemState.FAILED_RETRYABLE
        assert rec.response_body == {}  # no raw exception body cached
        # A later same-key request may retry and succeed.
        calls = []
        status, body = _run(s, execute=lambda: (calls.append(1) or _result(7)))
        assert status == 201 and calls == [1]


def test_completed_replay_does_not_call_domain_twice(engine):
    with Session(engine) as s:
        calls = []
        _run(s, execute=lambda: (calls.append(1) or _result(1)))
        _run(s, execute=lambda: (calls.append(1) or _result(1)))
        assert calls == [1]


def test_canonical_hash_is_key_order_independent_and_handles_decimal_and_time():
    from datetime import datetime, timezone
    a = canonical_hash({"a": 1, "b": Decimal("2.5"), "t": datetime(2026, 8, 1, tzinfo=timezone.utc)})
    b = canonical_hash({"t": datetime(2026, 8, 1, tzinfo=timezone.utc), "b": Decimal("2.5"), "a": 1})
    assert a == b
