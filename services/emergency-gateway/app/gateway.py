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


class NonceStore(Protocol):
    """Replay-nonce store. Production uses shared/persistent storage so a
    gateway restart cannot let a prior nonce replay."""

    def seen(self, nonce: str) -> bool: ...
    def remember(self, nonce: str) -> None: ...


class InMemoryNonceStore:
    """Default in-process store. Production should inject a persistent store."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def seen(self, nonce: str) -> bool:
        return nonce in self._seen

    def remember(self, nonce: str) -> None:
        self._seen.add(nonce)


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
    # Optional short-lived request expiry (epoch ms). 0 = not provided.
    expires_at_ms: int = 0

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
        nonce_store: NonceStore | None = None,
    ) -> None:
        self._controller = controller
        self._auth_token = auth_token
        self._rate = rate_limit_per_minute
        self._nonces = nonce_store or InMemoryNonceStore()
        # Per-principal call windows so an unauthenticated flood cannot exhaust a
        # legitimate operator's emergency budget.
        self._calls: dict[str, list[float]] = {}

    def _check_expiry(self, request: GatewayRequest, now: float) -> None:
        # Short-lived expiry: when a request carries expires_at_ms, reject it once
        # the window has passed (before consuming a nonce). Optional for backward
        # compatibility; the isolated signer service requires it on its own path.
        if request.expires_at_ms and now * 1000.0 > float(request.expires_at_ms):
            raise GatewayError("EXPIRED", "request expired")

    def _authenticate(self, request: GatewayRequest) -> None:
        if request.operation in _MUTATING:
            if not self._auth_token or not request.auth_token:
                raise GatewayError("UNAUTHENTICATED", "auth token required")
            if not hmac.compare_digest(request.auth_token, self._auth_token):
                raise GatewayError("UNAUTHENTICATED", "invalid auth token")
            if not request.nonce:
                raise GatewayError("INVALID_REQUEST", "replay nonce required")
            if self._nonces.seen(request.nonce):
                raise GatewayError("REPLAYED", "nonce already used")
            self._nonces.remember(request.nonce)

    def _rate_limit(self, principal: str, now: float) -> None:
        window = [t for t in self._calls.get(principal, []) if now - t < 60.0]
        if len(window) >= self._rate:
            raise GatewayError("RATE_LIMITED", "too many requests")
        window.append(now)
        self._calls[principal] = window

    def handle(self, request: GatewayRequest, *, now: float) -> dict:
        # Reject expired mutating requests before consuming a nonce. Then
        # authenticate FIRST so an unauthenticated flood cannot deny a legitimate
        # halt; then rate-limit per authenticated principal (or per agent for the
        # unauthenticated read operations).
        self._check_expiry(request, now)
        self._authenticate(request)
        principal = request.auth_token if request.operation in _MUTATING else request.agent_id
        self._rate_limit(principal, now)
        try:
            if request.operation == "halt":
                return self._controller.halt(agent_id=request.agent_id, reason=request.reason)
            if request.operation == "revoke_credential":
                return self._controller.revoke_credential(agent_id=request.agent_id, reason=request.reason)
            if request.operation == "incident_status":
                return self._controller.incident_status(agent_id=request.agent_id)
            if request.operation == "exposure_status":
                return self._controller.exposure_status(agent_id=request.agent_id)
        except GatewayError:
            raise
        except Exception as exc:  # controller/API/DB unavailable -> controlled error, never leak
            raise GatewayError("CONTROLLER_UNAVAILABLE", type(exc).__name__) from exc
        raise GatewayError("UNSUPPORTED_OPERATION", request.operation)  # unreachable
