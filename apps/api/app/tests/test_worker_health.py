"""Tests for the worker heartbeat and the ``/health/worker`` surface.

Redis is never contacted: ``worker_heartbeat._redis_client`` is the single seam
these tests replace with a tiny in-memory fake, so there is no new dependency
and no live service. The binding property under test is fail-closed behavior —
every path that cannot produce a fresh, well-formed heartbeat must deny
readiness — plus that no secret (Redis URL / DSN) ever reaches the response.
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app.config import settings
from app.main import app
from app.ops import worker_heartbeat as wh


class FakeRedis:
    """Minimal in-memory stand-in for the bits of ``redis.Redis`` used here."""

    def __init__(self, store: dict | None = None, *, fail: bool = False) -> None:
        self.store = dict(store or {})
        self.fail = fail
        self.sets: list[tuple[str, str, int | None]] = []

    def get(self, key: str):
        if self.fail:
            raise RedisConnectionError("simulated redis outage")
        return self.store.get(key)

    def set(self, key: str, value: str, ex: int | None = None):
        if self.fail:
            raise RedisConnectionError("simulated redis outage")
        self.sets.append((key, value, ex))
        self.store[key] = value
        return True


@pytest.fixture()
def client():
    return TestClient(app)


def _install(monkeypatch, fake: FakeRedis) -> None:
    monkeypatch.setattr(wh, "_redis_client", lambda: fake)


def _fresh_payload(**overrides):
    now = time.time()
    payload = {
        "schema": wh.HEARTBEAT_SCHEMA,
        "ts": now - 1.3,
        "started_at": now - 120.0,
        "source_git_sha": None,
        "loops": {"agent_loop": True, "source_refresh": True},
        "last_success_ts": now - 5.0,
        "last_error_ts": None,
        "degraded_reason": None,
        "submission_enabled": False,
    }
    payload.update(overrides)
    return payload


def test_worker_health_fresh_heartbeat(client, monkeypatch):
    payload = _fresh_payload()
    _install(monkeypatch, FakeRedis({wh.HEARTBEAT_KEY: json.dumps(payload)}))

    response = client.get("/health/worker")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert 0 <= body["heartbeat_age_seconds"] < 60
    assert body["loops"] == {"agent_loop": True, "source_refresh": True}
    assert body["last_success_age_seconds"] is not None
    assert body["last_error_age_seconds"] is None
    assert body["degraded_reason"] is None
    assert body["submission_enabled"] is False


def test_worker_health_stale_heartbeat(client, monkeypatch):
    payload = _fresh_payload(ts=time.time() - 400.0)
    _install(monkeypatch, FakeRedis({wh.HEARTBEAT_KEY: json.dumps(payload)}))

    response = client.get("/health/worker")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "stale_heartbeat"
    assert body["heartbeat_age_seconds"] >= 400.0


def test_worker_health_missing_heartbeat(client, monkeypatch):
    _install(monkeypatch, FakeRedis({}))

    response = client.get("/health/worker")

    assert response.status_code == 503
    assert response.json() == {"status": "missing_heartbeat"}


def test_worker_health_redis_connection_error_fails_closed(client, monkeypatch):
    _install(monkeypatch, FakeRedis(fail=True))

    response = client.get("/health/worker")

    assert response.status_code == 503
    assert response.json() == {"status": "missing_heartbeat"}


def test_worker_health_wrong_schema(client, monkeypatch):
    payload = _fresh_payload(schema="purp-worker-heartbeat/v0")
    _install(monkeypatch, FakeRedis({wh.HEARTBEAT_KEY: json.dumps(payload)}))

    response = client.get("/health/worker")

    assert response.status_code == 503
    assert response.json() == {"status": "invalid_heartbeat"}


def test_write_heartbeat_serializes_canonical_fields(monkeypatch):
    fake = FakeRedis()
    _install(monkeypatch, fake)
    monkeypatch.setattr(settings, "runtime_require_redis", False)
    monkeypatch.delenv("PURP_LIVE_SUBMISSION_ENABLED", raising=False)

    ok = wh.write_heartbeat(
        loops={"agent_loop": True, "source_refresh": True},
        last_success_ts=123.0,
        last_error_ts=None,
        degraded_reason=None,
    )

    assert ok is True
    assert len(fake.sets) == 1
    key, value, ex = fake.sets[0]
    assert key == wh.HEARTBEAT_KEY
    assert ex == wh.HEARTBEAT_TTL_SECONDS
    stored = json.loads(value)
    assert stored["schema"] == wh.HEARTBEAT_SCHEMA
    assert isinstance(stored["ts"], float)
    assert isinstance(stored["started_at"], float)
    assert stored["loops"] == {"agent_loop": True, "source_refresh": True}
    assert stored["last_success_ts"] == 123.0
    assert stored["last_error_ts"] is None
    assert stored["degraded_reason"] is None
    assert stored["submission_enabled"] is False
    # `source_git_sha` is carried through from build_info.json (null placeholder).
    assert "source_git_sha" in stored


def test_write_heartbeat_returns_false_on_redis_failure(monkeypatch):
    _install(monkeypatch, FakeRedis(fail=True))
    monkeypatch.setattr(settings, "runtime_require_redis", False)

    # Must not raise: a transient Redis blip cannot be allowed to kill the loop.
    assert wh.write_heartbeat(loops={"agent_loop": True, "source_refresh": True}) is False


def test_worker_health_response_hides_secrets(client, monkeypatch):
    secret_url = "redis://appuser:supersecretpw@redis.internal:6379/0"
    monkeypatch.setattr(settings, "runtime_redis_url", secret_url)
    _install(monkeypatch, FakeRedis(fail=True))

    body = client.get("/health/worker").text

    assert secret_url not in body
    assert "supersecretpw" not in body
    assert "postgres://" not in body
