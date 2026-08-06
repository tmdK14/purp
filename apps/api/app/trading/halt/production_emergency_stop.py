"""Production global emergency stop (Plan 7, Phase 1).

Extends the existing halt architecture with a PRODUCTION-scoped, operator-only
global stop. The durable, cross-service, restart-fail-closed, environment-
isolated source of truth is the ``PURP_EMERGENCY_STOP_ENABLED`` env flag, read
independently by the API, the worker, and the signer. Because it is env-driven:

  * it survives restart (an operator must clear it — fail closed);
  * it is uniform across API / worker / signer (each reads its own env);
  * production and staging are separate deployments, so their states are
    isolated by construction.

When active it BLOCKS new executable commands and prevents autonomous strategies
from producing submit-ready orders, while PRESERVING market ingestion and
account/order/position reconciliation (those are reads and never gated here).

There is deliberately NO public HTTP mutation endpoint. Activation/clearing is an
operator dashboard action (setting the env flag); the operator CLI arms + audits
it and produces a gated *plan* for clearing. The stop is idempotent: evaluating
or re-affirming an already-active stop is a no-op.
"""
from __future__ import annotations

from dataclasses import dataclass

from .triggers import HaltProfile, HaltTrigger

# The production emergency stop maps onto the PURP_KILL_SWITCH critical profile:
# pause new exposure, cancel orders, no auto-flatten from stale data.
EMERGENCY_TRIGGER = HaltTrigger.PURP_KILL_SWITCH


class ProductionEmergencyStopError(RuntimeError):
    """Raised when an executable command is attempted under an active stop."""


@dataclass(frozen=True, slots=True)
class EmergencyStopState:
    active: bool
    environment: str
    source: str  # "env_flag" | "inactive"
    reason: str

    @property
    def blocks_new_commands(self) -> bool:
        return self.active

    @property
    def blocks_autonomous_submit(self) -> bool:
        return self.active

    # Reads are never gated — ingestion + reconciliation must keep running so the
    # operator can see and reconcile state during a stop.
    @property
    def preserves_market_ingestion(self) -> bool:
        return True

    @property
    def preserves_reconciliation(self) -> bool:
        return True


def evaluate_emergency_stop(*, enabled: bool, environment: str) -> EmergencyStopState:
    """Derive the current stop state from the durable env flag (fail closed)."""
    if enabled:
        return EmergencyStopState(
            active=True,
            environment=environment,
            source="env_flag",
            reason="PURP_EMERGENCY_STOP_ENABLED=true",
        )
    return EmergencyStopState(
        active=False, environment=environment, source="inactive", reason="",
    )


def assert_commands_allowed(state: EmergencyStopState) -> None:
    """Fail closed if a new executable command is attempted under an active stop."""
    if state.active:
        raise ProductionEmergencyStopError(
            f"production emergency stop is ACTIVE (environment={state.environment!r}, "
            f"source={state.source}); new executable commands are blocked."
        )


def sanitized_audit_event(
    state: EmergencyStopState, *, actor: str, action: str
) -> dict:
    """A secret-free audit record for activate/clear/status transitions."""
    return {
        "kind": "production_emergency_stop",
        "action": action,           # "activate" | "clear" | "status"
        "actor": actor,             # operator identity label, never a token
        "environment": state.environment,
        "active": state.active,
        "source": state.source,
        "reason": state.reason,
        "trigger": str(EMERGENCY_TRIGGER),
    }


def emergency_halt_profile() -> HaltProfile:
    from .triggers import halt_profile  # local import to avoid cycles
    return halt_profile(EMERGENCY_TRIGGER)


__all__ = [
    "EmergencyStopState", "ProductionEmergencyStopError", "EMERGENCY_TRIGGER",
    "evaluate_emergency_stop", "assert_commands_allowed", "sanitized_audit_event",
    "emergency_halt_profile",
]
