"""Minimal emergency gateway (Plan 3 item 7 / Decision E).

The ONLY externally reachable surface for emergency use when the main API or
frontend is unavailable. It exposes exactly four operations:

- authenticated halt;
- authenticated credential revocation;
- incident status;
- remaining-exposure status.

It holds no credentials, signs nothing, submits no orders, cannot update
strategies/mandates, and exposes no deposit/withdrawal or general account API.
It forwards to the private emergency controller over mTLS. Every mutating call
requires authentication, a strict schema, a one-time replay nonce, and is rate
limited.
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Mapping, Protocol

# The closed operation allowlist. There is deliberately no order-entry,
# signer-access, mandate-update, or funds operation here.
OPERATIONS = frozenset({"halt", "revoke_credential", "incident_status", "exposure_status"})

# Operations that require a non-empty auth token and are mutating.
_MUTATING = frozenset({"halt", "revoke_credential"})


class EmergencyControllerClient(Protocol):
    """mTLS client to the private emergency controller."""

    def halt(self, *, agent_id: str, reason: str) -> dict: ...
    def revoke_credential(self, *, agent_id: str, reason: str) -> dict: ...
    def incident_status(self, *, agent_id: str) -> dict: ...
    def exposure_status(self, *, agent_id: str) -> dict: ...


class GatewayError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True, slots=True)
class GatewayRequest:
    operation: str
    agent_id: str
    reason: str = ""
    auth_token: str = ""
    nonce: str = ""

    def __post_init__(self) -> None:
        if self.operation not in OPERATIONS:
            raise GatewayError("UNSUPPORTED_OPERATION", f"{self.operation!r} not allowed")
        if not self.agent_id:
            raise GatewayError("INVALID_REQUEST", "agent_id required")
        if self.operation in _MUTATING and not self.reason.strip():
            raise GatewayError("INVALID_REQUEST", "reason required for mutating operations")


def parse_gateway_request(payload: Mapping) -> GatewayRequest:
    """Strict parse: reject unknown fields and unknown operations."""
    allowed = set(GatewayRequest.__dataclass_fields__)
    extra = set(payload) - allowed
    if extra:
        raise GatewayError("UNKNOWN_FIELD", f"unknown fields: {sorted(extra)}")
    return GatewayRequest(**{k: payload[k] for k in payload})


class EmergencyGateway:
    def __init__(
        self,
        *,
        controller: EmergencyControllerClient,
        auth_token: str,
        rate_limit_per_minute: int = 30,
    ) -> None:
        self._controller = controller
        self._auth_token = auth_token
        self._rate = rate_limit_per_minute
        self._seen_nonces: set[str] = set()
        self._calls: list[float] = []

    def _authenticate(self, request: GatewayRequest) -> None:
        if request.operation in _MUTATING:
            if not self._auth_token or not request.auth_token:
                raise GatewayError("UNAUTHENTICATED", "auth token required")
            if not hmac.compare_digest(request.auth_token, self._auth_token):
                raise GatewayError("UNAUTHENTICATED", "invalid auth token")
            if not request.nonce:
                raise GatewayError("INVALID_REQUEST", "replay nonce required")
            if request.nonce in self._seen_nonces:
                raise GatewayError("REPLAYED", "nonce already used")
            self._seen_nonces.add(request.nonce)

    def _rate_limit(self, now: float) -> None:
        self._calls = [t for t in self._calls if now - t < 60.0]
        if len(self._calls) >= self._rate:
            raise GatewayError("RATE_LIMITED", "too many requests")
        self._calls.append(now)

    def handle(self, request: GatewayRequest, *, now: float = 0.0) -> dict:
        self._rate_limit(now)
        self._authenticate(request)
        if request.operation == "halt":
            return self._controller.halt(agent_id=request.agent_id, reason=request.reason)
        if request.operation == "revoke_credential":
            return self._controller.revoke_credential(agent_id=request.agent_id, reason=request.reason)
        if request.operation == "incident_status":
            return self._controller.incident_status(agent_id=request.agent_id)
        if request.operation == "exposure_status":
            return self._controller.exposure_status(agent_id=request.agent_id)
        raise GatewayError("UNSUPPORTED_OPERATION", request.operation)  # unreachable
