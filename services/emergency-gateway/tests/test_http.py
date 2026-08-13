"""HTTP surface tests for the emergency gateway (offline, no network)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.gateway import EmergencyGateway, GatewayError
from app.http import build_app

_TOKEN = "operator-token-value"
_AGENT = "agent-6"


class _FakeController:
    """Records forwarded calls; returns canned sanitized results."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self._fail = fail

    def _maybe_fail(self) -> None:
        if self._fail:
            raise RuntimeError("controller down")

    def halt(self, *, agent_id: str, reason: str) -> dict:
        self._maybe_fail()
        self.calls.append(("halt", agent_id))
        return {"halted": True}

    def revoke_credential(self, *, agent_id: str, reason: str) -> dict:
        self._maybe_fail()
        self.calls.append(("revoke_credential", agent_id))
        return {"revoked": True}

    def incident_status(self, *, agent_id: str) -> dict:
        self._maybe_fail()
        self.calls.append(("incident_status", agent_id))
        return {"status": "EMERGENCY_EXIT_INCOMPLETE"}

    def exposure_status(self, *, agent_id: str) -> dict:
        self._maybe_fail()
        self.calls.append(("exposure_status", agent_id))
        return {"position": "0"}


def _client(controller: _FakeController | None = None, *, now: float = 1000.0):
    ctrl = controller or _FakeController()
    gw = EmergencyGateway(controller=ctrl, auth_token=_TOKEN)
    return TestClient(build_app(gateway=gw, now=lambda: now)), ctrl


def test_health_is_unauthenticated_and_reveals_no_state():
    client, _ = _client()
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert _AGENT not in resp.text and _TOKEN not in resp.text


def test_authenticated_halt_is_forwarded():
    client, ctrl = _client()
    resp = client.post(
        "/v1/emergency",
        json={
            "operation": "halt",
            "agent_id": _AGENT,
            "reason": "operator halt",
            "auth_token": _TOKEN,
            "nonce": "n-1",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert ctrl.calls == [("halt", _AGENT)]


def test_missing_token_is_401_and_not_forwarded():
    client, ctrl = _client()
    resp = client.post(
        "/v1/emergency",
        json={"operation": "halt", "agent_id": _AGENT, "reason": "x", "nonce": "n-2"},
    )
    assert resp.status_code == 401
    assert resp.json() == {"error": "UNAUTHENTICATED"}
    assert ctrl.calls == []


def test_wrong_token_is_401_and_never_echoed():
    client, ctrl = _client()
    resp = client.post(
        "/v1/emergency",
        json={
            "operation": "halt",
            "agent_id": _AGENT,
            "reason": "x",
            "auth_token": "wrong-token",
            "nonce": "n-3",
        },
    )
    assert resp.status_code == 401
    # Neither the real nor the supplied token may appear in the response.
    assert _TOKEN not in resp.text and "wrong-token" not in resp.text
    assert ctrl.calls == []


def test_replayed_nonce_is_409_and_forwarded_once():
    client, ctrl = _client()
    body = {
        "operation": "halt",
        "agent_id": _AGENT,
        "reason": "x",
        "auth_token": _TOKEN,
        "nonce": "n-replay",
    }
    assert client.post("/v1/emergency", json=body).status_code == 200
    second = client.post("/v1/emergency", json=body)
    assert second.status_code == 409
    assert second.json() == {"error": "REPLAYED"}
    assert len(ctrl.calls) == 1


def test_unsupported_operation_is_refused():
    client, ctrl = _client()
    resp = client.post(
        "/v1/emergency",
        json={"operation": "withdraw", "agent_id": _AGENT, "auth_token": _TOKEN},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] in {"UNSUPPORTED_OPERATION", "INVALID_REQUEST"}
    assert ctrl.calls == []


def test_unknown_field_is_rejected():
    client, ctrl = _client()
    resp = client.post(
        "/v1/emergency",
        json={
            "operation": "incident_status",
            "agent_id": _AGENT,
            "sneaky": "value",
        },
    )
    assert resp.status_code == 400
    assert resp.json() == {"error": "UNKNOWN_FIELD"}
    assert ctrl.calls == []


def test_read_operation_needs_no_token():
    client, ctrl = _client()
    resp = client.post(
        "/v1/emergency", json={"operation": "incident_status", "agent_id": _AGENT}
    )
    assert resp.status_code == 200
    assert ctrl.calls == [("incident_status", _AGENT)]


def test_expired_request_is_refused_before_forwarding():
    client, ctrl = _client(now=2000.0)
    resp = client.post(
        "/v1/emergency",
        json={
            "operation": "halt",
            "agent_id": _AGENT,
            "reason": "x",
            "auth_token": _TOKEN,
            "nonce": "n-exp",
            "expires_at_ms": 1000,  # far in the past relative to now=2000s
        },
    )
    assert resp.status_code == 400
    assert resp.json() == {"error": "EXPIRED"}
    assert ctrl.calls == []


def test_controller_failure_is_503_without_internal_detail():
    client, _ = _client(_FakeController(fail=True))
    resp = client.post(
        "/v1/emergency",
        json={
            "operation": "halt",
            "agent_id": _AGENT,
            "reason": "x",
            "auth_token": _TOKEN,
            "nonce": "n-fail",
        },
    )
    assert resp.status_code == 503
    assert resp.json() == {"error": "CONTROLLER_UNAVAILABLE"}
    # No stack detail / internal exception text leaks to the caller.
    assert "controller down" not in resp.text and "RuntimeError" not in resp.text


def test_malformed_body_is_refused():
    client, ctrl = _client()
    resp = client.post(
        "/v1/emergency", content=b"not json", headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 400
    assert ctrl.calls == []


def test_rate_limit_returns_429():
    ctrl = _FakeController()
    gw = EmergencyGateway(controller=ctrl, auth_token=_TOKEN, rate_limit_per_minute=2)
    client = TestClient(build_app(gateway=gw, now=lambda: 1000.0))
    body = {"operation": "exposure_status", "agent_id": _AGENT}
    assert client.post("/v1/emergency", json=body).status_code == 200
    assert client.post("/v1/emergency", json=body).status_code == 200
    third = client.post("/v1/emergency", json=body)
    assert third.status_code == 429
    assert third.json() == {"error": "RATE_LIMITED"}
