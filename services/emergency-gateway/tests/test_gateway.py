"""Emergency gateway: closed 4-operation surface, auth, replay (Plan 3 item 7)."""
from __future__ import annotations

import pytest

from app.cli import build_request, main
from app.gateway import (
    EmergencyGateway,
    GatewayError,
    GatewayRequest,
    OPERATIONS,
    parse_gateway_request,
)

_TOKEN = "emergency-token-xyz"


class FakeController:
    def __init__(self):
        self.calls = []

    def halt(self, *, agent_id, reason):
        self.calls.append(("halt", agent_id)); return {"halted": agent_id}

    def revoke_credential(self, *, agent_id, reason):
        self.calls.append(("revoke", agent_id)); return {"revocation": "pending"}

    def incident_status(self, *, agent_id):
        self.calls.append(("incident", agent_id)); return {"incidents": []}

    def exposure_status(self, *, agent_id):
        self.calls.append(("exposure", agent_id)); return {"remaining": "0"}


def _gw():
    return EmergencyGateway(controller=FakeController(), auth_token=_TOKEN)


def test_operation_allowlist_is_exactly_four():
    assert OPERATIONS == {"halt", "revoke_credential", "incident_status", "exposure_status"}


@pytest.mark.parametrize("op", ["place_order", "withdraw", "transfer", "update_mandate",
                                 "deposit", "get_account", "sign", "rotate_key"])
def test_forbidden_operations_are_unrepresentable(op):
    with pytest.raises(GatewayError):
        GatewayRequest(operation=op, agent_id="a")
    with pytest.raises(GatewayError):
        parse_gateway_request({"operation": op, "agent_id": "a"})


def test_unknown_fields_rejected():
    with pytest.raises(GatewayError):
        parse_gateway_request({"operation": "halt", "agent_id": "a", "reason": "x",
                               "auth_token": _TOKEN, "nonce": "n1", "destination": "0xevil"})


def test_halt_requires_auth_and_reason_and_nonce():
    gw = _gw()
    with pytest.raises(GatewayError):  # missing reason
        GatewayRequest(operation="halt", agent_id="a", auth_token=_TOKEN, nonce="n")
    with pytest.raises(GatewayError):  # bad token
        gw.handle(GatewayRequest(operation="halt", agent_id="a", reason="r",
                                 auth_token="wrong", nonce="n"), now=0.0)


def test_authenticated_halt_forwards_to_controller():
    gw = _gw()
    out = gw.handle(GatewayRequest(operation="halt", agent_id="a", reason="incident",
                                   auth_token=_TOKEN, nonce="n1"), now=0.0)
    assert out == {"halted": "a"}


def test_replay_nonce_rejected():
    gw = _gw()
    req = GatewayRequest(operation="revoke_credential", agent_id="a", reason="r",
                         auth_token=_TOKEN, nonce="n1")
    gw.handle(req, now=0.0)
    with pytest.raises(GatewayError):
        gw.handle(GatewayRequest(operation="revoke_credential", agent_id="a", reason="r",
                                 auth_token=_TOKEN, nonce="n1"), now=0.0)


def test_status_operations_do_not_require_auth():
    gw = _gw()
    assert gw.handle(GatewayRequest(operation="exposure_status", agent_id="a"), now=0.0) == {"remaining": "0"}
    assert gw.handle(GatewayRequest(operation="incident_status", agent_id="a"), now=0.0) == {"incidents": []}


def test_rate_limit():
    gw = EmergencyGateway(controller=FakeController(), auth_token=_TOKEN, rate_limit_per_minute=2)
    gw.handle(GatewayRequest(operation="exposure_status", agent_id="a"), now=0.0)
    gw.handle(GatewayRequest(operation="exposure_status", agent_id="a"), now=0.1)
    with pytest.raises(GatewayError):
        gw.handle(GatewayRequest(operation="exposure_status", agent_id="a"), now=0.2)


def test_cli_builds_and_sends_and_rejects_bad_op():
    gw = _gw()
    rc = main(["halt", "--agent", "a", "--reason", "boom", "--token", _TOKEN, "--nonce", "n9"],
              send=lambda req: gw.handle(req, now=0.0))
    assert rc == 0
    rc2 = main(["withdraw", "--agent", "a"], send=lambda req: gw.handle(req, now=0.0))
    assert rc2 == 2  # forbidden operation


def test_unauthenticated_flood_cannot_deny_a_legitimate_halt():
    # Per-principal rate limiting: an unauthenticated read flood on one agent
    # must not exhaust a mutating halt (different principal = the auth token).
    gw = EmergencyGateway(controller=FakeController(), auth_token=_TOKEN, rate_limit_per_minute=2)
    gw.handle(GatewayRequest(operation="exposure_status", agent_id="flooder"), now=0.0)
    gw.handle(GatewayRequest(operation="exposure_status", agent_id="flooder"), now=0.1)
    with pytest.raises(GatewayError):  # flooder is now limited
        gw.handle(GatewayRequest(operation="exposure_status", agent_id="flooder"), now=0.2)
    # The legitimate authenticated halt still goes through (separate principal).
    out = gw.handle(GatewayRequest(operation="halt", agent_id="v", reason="r",
                                   auth_token=_TOKEN, nonce="n-legit"), now=0.3)
    assert out == {"halted": "v"}


def test_auth_runs_before_rate_limit():
    # A bad token is rejected as UNAUTHENTICATED, not consumed by the rate limiter.
    gw = EmergencyGateway(controller=FakeController(), auth_token=_TOKEN, rate_limit_per_minute=1)
    with pytest.raises(GatewayError) as ei:
        gw.handle(GatewayRequest(operation="halt", agent_id="a", reason="r",
                                 auth_token="wrong", nonce="n"), now=0.0)
    assert ei.value.code == "UNAUTHENTICATED"


def test_nonce_store_persists_across_gateway_restart():
    from app.gateway import InMemoryNonceStore

    shared = InMemoryNonceStore()
    gw1 = EmergencyGateway(controller=FakeController(), auth_token=_TOKEN, nonce_store=shared)
    gw1.handle(GatewayRequest(operation="halt", agent_id="a", reason="r",
                              auth_token=_TOKEN, nonce="n-shared"), now=0.0)
    # A "restarted" gateway sharing the persistent store still rejects the replay.
    gw2 = EmergencyGateway(controller=FakeController(), auth_token=_TOKEN, nonce_store=shared)
    with pytest.raises(GatewayError):
        gw2.handle(GatewayRequest(operation="halt", agent_id="a", reason="r",
                                  auth_token=_TOKEN, nonce="n-shared"), now=0.0)


# ---- Plan 6 additions: expiry, controller-unavailable, idempotency, cancellation ----
def test_expired_mutating_request_rejected():
    gw = _gw()
    # expires at 1000ms; now=2.0s -> 2000ms > 1000ms => EXPIRED (before nonce consumed)
    with pytest.raises(GatewayError) as ei:
        gw.handle(GatewayRequest(operation="halt", agent_id="a", reason="r",
                                 auth_token=_TOKEN, nonce="n-exp", expires_at_ms=1000), now=2.0)
    assert ei.value.code == "EXPIRED"


def test_valid_expiry_accepted():
    gw = _gw()
    out = gw.handle(GatewayRequest(operation="halt", agent_id="a", reason="r",
                                   auth_token=_TOKEN, nonce="n-ok", expires_at_ms=60_000), now=1.0)
    assert out == {"halted": "a"}


def test_expired_request_does_not_consume_nonce():
    gw = _gw()
    with pytest.raises(GatewayError):
        gw.handle(GatewayRequest(operation="halt", agent_id="a", reason="r",
                                 auth_token=_TOKEN, nonce="reuse", expires_at_ms=1000), now=2.0)
    # same nonce still usable once the request is within its window
    out = gw.handle(GatewayRequest(operation="halt", agent_id="a", reason="r",
                                   auth_token=_TOKEN, nonce="reuse", expires_at_ms=60_000), now=1.0)
    assert out == {"halted": "a"}


class _BrokenController(FakeController):
    def halt(self, *, agent_id, reason):
        raise RuntimeError("controller down")


def test_controller_unavailable_surfaces_controlled_error():
    gw = EmergencyGateway(controller=_BrokenController(), auth_token=_TOKEN)
    with pytest.raises(GatewayError) as ei:
        gw.handle(GatewayRequest(operation="halt", agent_id="a", reason="r",
                                 auth_token=_TOKEN, nonce="n-brk"), now=0.0)
    assert ei.value.code == "CONTROLLER_UNAVAILABLE"


def test_halt_idempotent_across_distinct_nonces():
    ctrl = FakeController()
    gw = EmergencyGateway(controller=ctrl, auth_token=_TOKEN)
    a = gw.handle(GatewayRequest(operation="halt", agent_id="x", reason="r",
                                 auth_token=_TOKEN, nonce="h1"), now=0.0)
    b = gw.handle(GatewayRequest(operation="halt", agent_id="x", reason="r",
                                 auth_token=_TOKEN, nonce="h2"), now=0.1)
    assert a == b == {"halted": "x"}  # repeated halt is safe/consistent


def test_cancellation_read_preserved_after_halt():
    ctrl = FakeController()
    gw = EmergencyGateway(controller=ctrl, auth_token=_TOKEN)
    gw.handle(GatewayRequest(operation="halt", agent_id="x", reason="r",
                             auth_token=_TOKEN, nonce="h1"), now=0.0)
    # after a halt, exposure/incident reads still work (no lockout of recovery reads)
    assert gw.handle(GatewayRequest(operation="exposure_status", agent_id="x"), now=0.2) == {"remaining": "0"}
    assert gw.handle(GatewayRequest(operation="incident_status", agent_id="x"), now=0.3) == {"incidents": []}
