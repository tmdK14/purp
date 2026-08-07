"""Normalized agent lifecycle mapping (Plan 7 Phase 2) — backend-owned.

The approved architecture keeps two records:
  * ``StrategyAgent`` — the marketplace/profile record (``status``).
  * ``LiveAgent`` + :class:`AgentState` — the authoritative execution lifecycle.

The frontend must never set execution lifecycle directly. It receives a single
normalized lifecycle response computed HERE, deterministically. Impossible
combinations fail closed to ``BLOCKED`` with a reason rather than guessing.
"""
from __future__ import annotations

from dataclasses import dataclass

from .states import AgentState

# Normalized, frontend-facing lifecycle vocabulary (Phase 2 §3 onboarding status).
DRAFT = "DRAFT"
AWAITING_ACCOUNT = "AWAITING_ACCOUNT"
# Derived onboarding step between account and registration: an account index
# exists but no api-key slot has been generated/registered yet. Not a persisted
# AgentState — computed here from discovery input.
AWAITING_API_KEY = "AWAITING_API_KEY"
AWAITING_REGISTRATION = "AWAITING_REGISTRATION"
AWAITING_FUNDING = "AWAITING_FUNDING"
READY = "READY"
ACTIVE = "ACTIVE"
PAUSED = "PAUSED"
HALTED = "HALTED"
ARCHIVED = "ARCHIVED"
BLOCKED = "BLOCKED"

NORMALIZED_LIFECYCLES = frozenset({
    DRAFT, AWAITING_ACCOUNT, AWAITING_API_KEY, AWAITING_REGISTRATION,
    AWAITING_FUNDING, READY, ACTIVE, PAUSED, HALTED, ARCHIVED, BLOCKED,
})

# Execution AgentState -> normalized lifecycle (when a LiveAgent exists).
_STATE_MAP: dict[AgentState, str] = {
    AgentState.DRAFT: DRAFT,
    AgentState.BACKTEST_READY: DRAFT,
    AgentState.PROVISIONING: AWAITING_ACCOUNT,
    AgentState.AWAITING_ACCOUNT: AWAITING_ACCOUNT,
    AgentState.AWAITING_REGISTRATION: AWAITING_REGISTRATION,
    AgentState.AWAITING_FUNDING: AWAITING_FUNDING,
    AgentState.READY: READY,
    AgentState.TESTNET_READY: READY,
    AgentState.MAINNET_READY: READY,
    AgentState.ACTIVE: ACTIVE,
    AgentState.PAUSING: PAUSED,
    AgentState.HALTED: HALTED,
    AgentState.EMERGENCY_EXIT: HALTED,
    AgentState.EMERGENCY_EXIT_INCOMPLETE: HALTED,
    AgentState.RECOVERING: HALTED,
    AgentState.REVOKED: BLOCKED,
    AgentState.ERROR: BLOCKED,
    AgentState.ARCHIVED: ARCHIVED,
}

# Marketplace StrategyAgent.status -> normalized lifecycle (no LiveAgent yet).
_STATUS_MAP: dict[str, str] = {
    "draft": DRAFT, "profiling": DRAFT, "routing": DRAFT, "testing": DRAFT,
    "ready": READY, "live": ACTIVE, "restricted_live": ACTIVE,
    "paused": PAUSED, "failed": BLOCKED, "archived": ARCHIVED,
}


@dataclass(frozen=True, slots=True)
class NormalizedLifecycle:
    lifecycle: str
    blocker: str | None
    # Execution is globally submission-disabled in Phase 1/2; surfaced so the UI
    # shows an honest "execution disabled" status and never implies live trading.
    execution_enabled: bool
    source_status: str
    source_state: str | None


def normalize_lifecycle(
    *,
    agent_status: str,
    live_state: str | None,
    submission_enabled: bool = False,
    has_api_key: bool | None = None,
) -> NormalizedLifecycle:
    """Deterministically map (marketplace status, execution state) -> normalized.

    Fail closed to ``BLOCKED`` on any unknown/incoherent input. ``execution_enabled``
    is True only when the execution state is ACTIVE AND submission is enabled; in
    Phase 1/2 submission is always disabled, so it is always False.
    """
    status = (agent_status or "").strip().lower()

    # No execution record yet: derive from the marketplace status alone.
    if live_state is None:
        mapped = _STATUS_MAP.get(status)
        if mapped is None:
            return NormalizedLifecycle(
                lifecycle=BLOCKED, blocker=f"unknown_agent_status:{status or 'empty'}",
                execution_enabled=False, source_status=status, source_state=None,
            )
        return NormalizedLifecycle(
            lifecycle=mapped, blocker=None, execution_enabled=False,
            source_status=status, source_state=None,
        )

    # Execution record present: AgentState is authoritative.
    try:
        state = AgentState(live_state)
    except ValueError:
        return NormalizedLifecycle(
            lifecycle=BLOCKED, blocker=f"unknown_execution_state:{live_state}",
            execution_enabled=False, source_status=status, source_state=live_state,
        )

    mapped = _STATE_MAP[state]

    # Refinement: in the registration-waiting state, if discovery shows no api-key
    # slot yet, surface the finer AWAITING_API_KEY step.
    if mapped == AWAITING_REGISTRATION and has_api_key is False:
        mapped = AWAITING_API_KEY

    # Coherence: an archived marketplace record must not present as running.
    if status == "archived" and mapped in {ACTIVE, PAUSED, READY,
                                           AWAITING_ACCOUNT, AWAITING_API_KEY,
                                           AWAITING_REGISTRATION, AWAITING_FUNDING}:
        return NormalizedLifecycle(
            lifecycle=BLOCKED, blocker="archived_record_with_live_state",
            execution_enabled=False, source_status=status, source_state=live_state,
        )

    execution_enabled = mapped == ACTIVE and bool(submission_enabled)
    return NormalizedLifecycle(
        lifecycle=mapped, blocker=None, execution_enabled=execution_enabled,
        source_status=status, source_state=live_state,
    )


__all__ = [
    "NormalizedLifecycle", "normalize_lifecycle", "NORMALIZED_LIFECYCLES",
    "DRAFT", "AWAITING_ACCOUNT", "AWAITING_API_KEY", "AWAITING_REGISTRATION",
    "AWAITING_FUNDING", "READY", "ACTIVE", "PAUSED", "HALTED", "ARCHIVED", "BLOCKED",
]
