"""Runtime-credential (pepper) configuration readiness guard.

Covers the config-invariant helper and the fail-closed ``/health/credentials``
endpoint that catches a missing/inconsistent credential pepper at readiness time
instead of only when ``POST /v1/agents/{id}/keys`` returns 503. No test reveals a
secret, and the guard's own output is asserted secret-free.
"""

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import Settings, runtime_credential_config_status
from app.main import app


def _settings(**over) -> Settings:
    base = dict(
        agent_key_pepper="unit-test-pepper",
        agent_key_pepper_version=1,
        agent_key_previous_peppers_json="{}",
    )
    base.update(over)
    return Settings(**base)


# --------------------------------------------------------------------------- #
# runtime_credential_config_status invariants
# --------------------------------------------------------------------------- #
def test_status_valid_config_is_ok():
    assert runtime_credential_config_status(_settings()) == (True, "ok")


def test_status_missing_current_pepper_fails():
    ok, reason = runtime_credential_config_status(_settings(agent_key_pepper=""))
    assert ok is False
    assert reason == "current credential pepper is unavailable"


def test_status_malformed_previous_map_fails_closed():
    ok, reason = runtime_credential_config_status(
        _settings(agent_key_previous_peppers_json="not-json")
    )
    assert ok is False
    assert reason == "previous credential pepper map is malformed"


def test_status_previous_version_with_empty_secret_fails_closed():
    ok, reason = runtime_credential_config_status(
        _settings(agent_key_previous_peppers_json='{"2": ""}')
    )
    assert ok is False
    assert reason == "a configured credential pepper version has an empty secret"


def test_status_invalid_version_fails():
    ok, _reason = runtime_credential_config_status(_settings(agent_key_pepper_version=0))
    assert ok is False


# --------------------------------------------------------------------------- #
# /health/credentials endpoint (fail-closed, component-level, sanitized)
# --------------------------------------------------------------------------- #
@pytest.fixture
def client():
    return TestClient(app)


def test_health_credentials_ok(client, monkeypatch):
    monkeypatch.setattr(main_module, "settings", _settings())
    response = client.get("/health/credentials")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_credentials_missing_pepper_returns_503(client, monkeypatch):
    monkeypatch.setattr(main_module, "settings", _settings(agent_key_pepper=""))
    response = client.get("/health/credentials")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["reason"] == "current credential pepper is unavailable"


def test_health_credentials_malformed_previous_returns_503(client, monkeypatch):
    monkeypatch.setattr(
        main_module, "settings", _settings(agent_key_previous_peppers_json="{bad")
    )
    response = client.get("/health/credentials")
    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"


def test_health_credentials_missing_referenced_version_returns_503(client, monkeypatch):
    # current version points at an empty secret -> fail closed.
    monkeypatch.setattr(
        main_module,
        "settings",
        _settings(agent_key_pepper="", agent_key_pepper_version=2),
    )
    response = client.get("/health/credentials")
    assert response.status_code == 503


def test_health_credentials_never_leaks_secret(client, monkeypatch):
    secret = "SUPER-SECRET-PEPPER-VALUE-must-not-leak"
    # ok path: the response body is only {"status": "ok"} and carries no secret.
    monkeypatch.setattr(main_module, "settings", _settings(agent_key_pepper=secret))
    ok_resp = client.get("/health/credentials")
    assert ok_resp.status_code == 200
    assert secret not in ok_resp.text

    # failure path: even with a real secret present in a previous version, the
    # sanitized reason never echoes it.
    monkeypatch.setattr(
        main_module,
        "settings",
        _settings(
            agent_key_pepper="",
            agent_key_pepper_version=2,
            agent_key_previous_peppers_json='{"1": "' + secret + '"}',
        ),
    )
    fail_resp = client.get("/health/credentials")
    assert fail_resp.status_code == 503
    assert secret not in fail_resp.text
