from __future__ import annotations

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings
from app.main import app
from app.v1 import idempotency
from app.v1.errors import ErrorCode, V1Error
from app.v1.idempotency import (
    canonical_request_hash,
    claim_idempotency,
    complete_idempotency,
)
from app.v1.models import IdempotencyRecord
from app.v1.rate_limit import RuntimeRateLimiter
from app.v1.redaction import contains_secret, redact_bounded_details, redact_secrets


@app.get("/__test_unhandled_error")
def _unhandled_error_probe():
    raise RuntimeError("boom")


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine, tables=[IdempotencyRecord.__table__])
    with Session(engine) as value:
        yield value


@pytest.fixture()
def client():
    value = TestClient(app, raise_server_exceptions=False)
    yield value
    value.close()


def test_redaction_covers_runtime_and_provider_secrets():
    runtime_key = "purp_test_abcdefghijk_" + "x" * 43
    value = {
        "message": f"Authorization: Bearer abc {runtime_key}",
        "provider": "OPENAI_API_KEY=sk-test",
        "nested": ["ANTHROPIC_API_KEY=sk-ant-secret"],
        "opaque": {"api_key": "provider-value-without-known-prefix"},
    }

    redacted = redact_secrets(value)
    text = str(redacted)

    assert "Bearer abc" not in text
    assert "purp_test_" not in text
    assert "sk-test" not in text
    assert "sk-ant-secret" not in text
    assert "provider-value-without-known-prefix" not in text


@pytest.mark.parametrize(
    "secret",
    [
        "AIza" + "A" * 35,
        "hf_" + "b" * 32,
        "gsk_" + "c" * 32,
        "sk-or-v1-" + "d" * 48,
    ],
)
def test_redaction_covers_common_provider_key_formats_without_over_redacting_ids(secret):
    value = f"provider returned {secret} for agent_123 wallet 0x{'a' * 40}"

    redacted = str(redact_secrets(value))

    assert secret not in redacted
    assert contains_secret(value)
    assert "agent_123" in redacted
    assert "0x" + "a" * 40 in redacted


def test_runtime_receive_limit_rejects_content_length_and_chunked_bodies_before_parsing(client):
    headers = {
        "Authorization": "Bearer not-a-real-key",
        "X-Purp-Protocol-Version": "2.0",
        "X-Purp-SDK-Version": "0.2.0",
        "X-Purp-Runtime-Version": "limit-test/0.2.0",
        "X-Purp-Agent-Version": "1",
        "Content-Type": "application/json",
    }
    declared = client.post(
        "/v1/runtime/logs",
        headers={**headers, "Content-Length": "1048577"},
        content=b"{}",
    )

    def chunks():
        yield b"{" + b"x" * 700_000
        yield b"y" * 400_000 + b"}"

    chunked = client.post(
        "/v1/runtime/logs",
        headers=headers,
        content=chunks(),
    )

    for response in (declared, chunked):
        assert response.status_code == 413
        assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
        assert response.json()["details"] == {"maximum_bytes": 1048576}


def test_bounded_details_redacts_and_limits_untrusted_values():
    details = redact_bounded_details(
        {"secret": "Authorization: Bearer token", "oversized": "x" * 10_000}
    )

    assert "token" not in str(details)
    assert len(details["oversized"]) < 10_000


def test_bounded_details_handles_pathologically_large_integers():
    details = redact_bounded_details({"oversized": 10**100_000})

    assert details["oversized"] == "[INTEGER TOO LARGE]"


def test_bounded_details_stops_before_recursing_through_untrusted_depth():
    nested = {"value": "bottom"}
    for _ in range(1_500):
        nested = {"nested": nested}

    details = redact_bounded_details({"nested": nested})

    assert "[TRUNCATED]" in str(details)


def test_bounded_details_replaces_non_finite_floats():
    details = redact_bounded_details(
        {"nan": float("nan"), "positive": float("inf"), "negative": -float("inf")}
    )

    assert details == {
        "nan": "[NON-FINITE FLOAT]",
        "positive": "[NON-FINITE FLOAT]",
        "negative": "[NON-FINITE FLOAT]",
    }


def test_redaction_covers_bytes_and_exceptions_containing_runtime_keys():
    runtime_key = "purp_test_abcdefghijk_" + "x" * 43

    redacted = redact_secrets(
        {"bytes": runtime_key.encode(), "exception": ValueError(runtime_key)}
    )

    assert "purp_test_" not in str(redacted)


def test_bounded_details_detects_sensitive_suffix_before_truncating_key():
    opaque_secret = "provider-value-without-known-prefix"
    overlong_sensitive_key = "x" * 1_100 + "_api_key"

    details = redact_bounded_details({overlong_sensitive_key: opaque_secret})

    assert opaque_secret not in str(details)


def test_v1_error_has_stable_bounded_envelope(client):
    response = client.get("/v1/runtime/context")

    assert response.status_code == 401
    assert set(response.json()) == {"code", "message", "request_id", "details"}
    assert response.json()["code"] == ErrorCode.RUNTIME_AUTH_REQUIRED
    assert response.headers["x-request-id"] == response.json()["request_id"]
    assert re.fullmatch(r"req_[0-9a-f]{32}", response.json()["request_id"])


def test_request_ids_are_server_generated_and_unique(client):
    first = client.get("/v1/runtime/context", headers={"x-request-id": "attacker"})
    second = client.get("/v1/runtime/context")

    assert first.headers["x-request-id"] != "attacker"
    assert first.headers["x-request-id"] != second.headers["x-request-id"]


def test_request_id_is_present_on_unhandled_errors_and_cors_preflight(client):
    failed = client.get("/__test_unhandled_error")
    preflight = client.options(
        "/health",
        headers={
            "origin": "http://localhost:3000",
            "access-control-request-method": "GET",
        },
    )

    assert failed.status_code == 500
    assert re.fullmatch(r"req_[0-9a-f]{32}", failed.headers["x-request-id"])
    assert preflight.status_code == 200
    assert re.fullmatch(r"req_[0-9a-f]{32}", preflight.headers["x-request-id"])


def test_canonical_request_hash_is_order_independent():
    assert canonical_request_hash({"name": "one", "settings": {"b": 2, "a": 1}}) == (
        canonical_request_hash({"settings": {"a": 1, "b": 2}, "name": "one"})
    )


def test_durable_idempotency_rejects_a_changed_payload(session):
    claim_idempotency(
        session, "wallet", "0xabc", "agents.create", "same-key", {"name": "one"}
    )

    with pytest.raises(V1Error) as exc:
        claim_idempotency(
            session, "wallet", "0xabc", "agents.create", "same-key", {"name": "two"}
        )

    assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT


def test_completed_idempotency_returns_only_bounded_replay_metadata(session):
    claim = claim_idempotency(
        session, "runtime", "7", "runtime.decisions", "decision-1", {"side": "buy"}
    )
    complete_idempotency(
        session,
        claim,
        response_status=201,
        resource_type="decision",
        resource_id="42",
        response_body={"authorization": "Bearer secret"},
    )

    assert "secret" not in str(claim.record.response_body)
    with pytest.raises(V1Error) as exc:
        claim_idempotency(
            session, "runtime", "7", "runtime.decisions", "decision-1", {"side": "buy"}
        )

    assert exc.value.code == ErrorCode.IDEMPOTENCY_REPLAY
    assert exc.value.details == {
        "response_status": 201,
        "resource_type": "decision",
        "resource_id": "42",
    }


def test_idempotency_completion_redacts_non_string_secret_values(session):
    runtime_key = "purp_test_abcdefghijk_" + "x" * 43
    claim = claim_idempotency(
        session, "runtime", "7", "runtime.logs", "log-1", {"batch": 1}
    )

    complete_idempotency(
        session,
        claim,
        response_status=202,
        resource_type="log_batch",
        resource_id="17",
        response_body={
            "bytes": runtime_key.encode(),
            "exception": RuntimeError(runtime_key),
        },
    )

    assert "purp_test_" not in str(claim.record.response_body)


def test_expired_idempotency_claim_can_be_replaced_with_a_new_payload(session):
    expired = claim_idempotency(
        session, "wallet", "0xabc", "agents.create", "expired-key", {"name": "old"}
    )
    expired.record.expires_at = idempotency.utcnow() - timedelta(seconds=1)
    session.flush()

    replacement = claim_idempotency(
        session, "wallet", "0xabc", "agents.create", "expired-key", {"name": "new"}
    )

    assert replacement.record is not expired.record
    assert replacement.record.request_hash == canonical_request_hash({"name": "new"})


def test_idempotency_unique_race_recovers_without_poisoning_session(
    tmp_path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path / 'idempotency-race.db'}")
    SQLModel.metadata.create_all(engine, tables=[IdempotencyRecord.__table__])
    original_load_claim = idempotency.load_claim
    calls = 0

    def load_claim_after_competing_insert(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            with Session(engine) as competitor:
                competitor.add(
                    IdempotencyRecord(
                        principal_type="runtime",
                        principal_id="7",
                        endpoint="runtime.decisions",
                        idempotency_key="raced-key",
                        request_hash=canonical_request_hash({"side": "buy"}),
                        expires_at=idempotency.utcnow() + timedelta(hours=24),
                    )
                )
                competitor.commit()
            return None
        return original_load_claim(*args, **kwargs)

    monkeypatch.setattr(idempotency, "load_claim", load_claim_after_competing_insert)

    with Session(engine) as session:
        with pytest.raises(V1Error) as exc:
            claim_idempotency(
                session,
                "runtime",
                "7",
                "runtime.decisions",
                "raced-key",
                {"side": "buy"},
            )

        assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
        follow_up = claim_idempotency(
            session,
            "runtime",
            "7",
            "runtime.decisions",
            "different-key",
            {"side": "sell"},
        )
        assert follow_up.record.idempotency_key == "different-key"


def test_local_rate_limiter_enforces_fixed_windows():
    now = [100.0]
    limiter = RuntimeRateLimiter(redis_url="", require_redis=False, clock=lambda: now[0])

    limiter.startup()
    limiter.hit("credential:7", limit=2, window_seconds=60)
    limiter.hit("credential:7", limit=2, window_seconds=60)
    with pytest.raises(V1Error) as exc:
        limiter.hit("credential:7", limit=2, window_seconds=60)
    assert exc.value.code == ErrorCode.RATE_LIMITED

    now[0] += 61
    limiter.hit("credential:7", limit=2, window_seconds=60)


def test_local_cleanup_preserves_active_counters_across_window_sizes():
    now = [120.0]
    limiter = RuntimeRateLimiter(redis_url="", require_redis=False, clock=lambda: now[0])
    limiter.startup()
    limiter.hit("protected", limit=1, window_seconds=60)

    for index in range(9_999):
        limiter.hit(f"short:{index}", limit=1, window_seconds=1)
    now[0] = 122.0
    limiter.hit("cleanup-trigger", limit=1, window_seconds=1)

    with pytest.raises(V1Error) as exc:
        limiter.hit("protected", limit=1, window_seconds=60)
    assert exc.value.code == ErrorCode.RATE_LIMITED


def test_local_limiter_fails_closed_at_active_key_cardinality_limit():
    limiter = RuntimeRateLimiter(redis_url="", require_redis=False, clock=lambda: 120.0)
    limiter.startup()
    for index in range(10_000):
        limiter.hit(f"active:{index}", limit=1, window_seconds=60)

    with pytest.raises(V1Error) as exc:
        limiter.hit("active:overflow", limit=1, window_seconds=60)

    assert exc.value.code == ErrorCode.RATE_LIMITED
    assert len(limiter._local) == 10_000


def test_redis_increment_and_expiry_are_atomic():
    class FakeRedis:
        def __init__(self):
            self.calls = []

        def ping(self):
            return True

        def eval(self, script, key_count, key, ttl):
            self.calls.append((script, key_count, key, ttl))
            return 1

    fake = FakeRedis()
    limiter = RuntimeRateLimiter(
        redis_url="redis://fake/0",
        require_redis=True,
        redis_factory=lambda _url: fake,
    )
    limiter.startup()

    limiter.hit("credential:atomic", limit=2, window_seconds=60)

    assert len(fake.calls) == 1
    assert "INCR" in fake.calls[0][0]
    assert "EXPIRE" in fake.calls[0][0]


def test_required_redis_failure_is_fatal_at_startup():
    class UnavailableRedis:
        def ping(self):
            raise ConnectionError("redis unavailable")

    limiter = RuntimeRateLimiter(
        redis_url="redis://unavailable/0",
        require_redis=True,
        redis_factory=lambda _url: UnavailableRedis(),
    )

    with pytest.raises(RuntimeError, match="Redis is required"):
        limiter.startup()


def test_runtime_settings_have_exact_phase_two_defaults():
    configured = Settings(_env_file=None)

    assert configured.runtime_heartbeat_interval_seconds == 15
    assert configured.runtime_heartbeat_persist_seconds == 30
    assert configured.runtime_healthy_sample_seconds == 300
    assert configured.runtime_degraded_seconds == 45
    assert configured.runtime_disconnected_seconds == 120
    assert configured.runtime_monitor_seconds == 10
    assert configured.runtime_last_used_persist_seconds == 300
    assert configured.runtime_decision_max_bytes == 32 * 1024
    assert configured.runtime_log_batch_max_bytes == 64 * 1024
    assert configured.runtime_log_batch_max_items == 100
    assert configured.runtime_market_candle_limit == 500
