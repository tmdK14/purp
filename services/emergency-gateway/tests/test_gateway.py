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
                                 auth_token="wrong", nonce="n"))


def test_authenticated_halt_forwards_to_controller():
    gw = _gw()
    out = gw.handle(GatewayRequest(operation="halt", agent_id="a", reason="incident",
                                   auth_token=_TOKEN, nonce="n1"))
    assert out == {"halted": "a"}


def test_replay_nonce_rejected():
    gw = _gw()
    req = GatewayRequest(operation="revoke_credential", agent_id="a", reason="r",
                         auth_token=_TOKEN, nonce="n1")
    gw.handle(req)
    with pytest.raises(GatewayError):
        gw.handle(GatewayRequest(operation="revoke_credential", agent_id="a", reason="r",
                                 auth_token=_TOKEN, nonce="n1"))


def test_status_operations_do_not_require_auth():
    gw = _gw()
    assert gw.handle(GatewayRequest(operation="exposure_status", agent_id="a")) == {"remaining": "0"}
    assert gw.handle(GatewayRequest(operation="incident_status", agent_id="a")) == {"incidents": []}


def test_rate_limit():
    gw = EmergencyGateway(controller=FakeController(), auth_token=_TOKEN, rate_limit_per_minute=2)
    gw.handle(GatewayRequest(operation="exposure_status", agent_id="a"), now=0.0)
    gw.handle(GatewayRequest(operation="exposure_status", agent_id="a"), now=0.1)
    with pytest.raises(GatewayError):
        gw.handle(GatewayRequest(operation="exposure_status", agent_id="a"), now=0.2)


def test_cli_builds_and_sends_and_rejects_bad_op():
    gw = _gw()
    rc = main(["halt", "--agent", "a", "--reason", "boom", "--token", _TOKEN, "--nonce", "n9"],
              send=lambda req: gw.handle(req))
    assert rc == 0
    rc2 = main(["withdraw", "--agent", "a"], send=lambda req: gw.handle(req))
    assert rc2 == 2  # forbidden operation
