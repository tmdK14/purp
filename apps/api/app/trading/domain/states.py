"""Agent and order lifecycle state machines (spec S10).

This module defines the two finite state machines that govern the live-trading
domain:

* :class:`AgentState` -- the lifecycle of a trading agent, from ``DRAFT`` through
  provisioning, activation, emergency exit, and eventual archival.
* :class:`OrderState` -- the lifecycle of a single order, from an internal intent
  through venue acknowledgement, fills, and terminal resolution.

Transitions are declared as explicit adjacency tables
(:data:`AGENT_TRANSITIONS`, :data:`ORDER_TRANSITIONS`) rather than being derived,
so the allowed edges are auditable at a glance. Every enum member appears as a
key in its table. Self-transitions are never permitted.

The ``UNKNOWN`` order state models an order whose true venue status we have lost
track of (e.g. a submit ack that never arrived). Per spec S10 it is a dead end
under normal operation: the only way out is an explicit *reconciliation* against
the venue, and only into a state we could plausibly discover the order to be in
(see :data:`UNKNOWN_RECONCILIATION_RESOLUTIONS`). The ``via_reconciliation`` flag
on :func:`assert_order_transition` unlocks *only* those edges and loosens no
other rule.

Only stdlib is used and no floating-point values appear anywhere in this module.
"""
from __future__ import annotations

from enum import StrEnum

__all__ = [
    "AgentState",
    "OrderState",
    "InvalidStateTransition",
    "AGENT_TRANSITIONS",
    "ORDER_TRANSITIONS",
    "AGENT_TERMINAL_STATES",
    "ORDER_TERMINAL_STATES",
    "UNKNOWN_RECONCILIATION_RESOLUTIONS",
    "assert_agent_transition",
    "assert_order_transition",
    "is_order_resolved",
    "order_blocks_new_exposure",
]


class AgentState(StrEnum):
    """Lifecycle states of a trading agent (spec S10).

    Values equal their names so the state round-trips cleanly through JSON,
    persistence, and logs.
    """

    DRAFT = "DRAFT"
    BACKTEST_READY = "BACKTEST_READY"
    PROVISIONING = "PROVISIONING"
    # Plan 7 Phase 2: onboarding waypoints between provisioning and readiness.
    # AWAITING_ACCOUNT      -> no Lighter account index yet (deposit side-effect).
    # AWAITING_REGISTRATION -> account exists, api-key ChangePubKey not registered.
    # AWAITING_FUNDING      -> registered, collateral not yet funded.
    # READY                 -> onboarding complete, not yet activated.
    AWAITING_ACCOUNT = "AWAITING_ACCOUNT"
    AWAITING_REGISTRATION = "AWAITING_REGISTRATION"
    AWAITING_FUNDING = "AWAITING_FUNDING"
    READY = "READY"
    TESTNET_READY = "TESTNET_READY"
    MAINNET_READY = "MAINNET_READY"
    ACTIVE = "ACTIVE"
    PAUSING = "PAUSING"
    EMERGENCY_EXIT = "EMERGENCY_EXIT"
    EMERGENCY_EXIT_INCOMPLETE = "EMERGENCY_EXIT_INCOMPLETE"
    HALTED = "HALTED"
    RECOVERING = "RECOVERING"
    REVOKED = "REVOKED"
    ARCHIVED = "ARCHIVED"
    ERROR = "ERROR"


class OrderState(StrEnum):
    """Lifecycle states of a single order (spec S10).

    Values equal their names so the state round-trips cleanly through JSON,
    persistence, and logs.
    """

    INTENT_CREATED = "INTENT_CREATED"
    POLICY_APPROVED = "POLICY_APPROVED"
    SIGNED = "SIGNED"
    SUBMITTED = "SUBMITTED"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"


class InvalidStateTransition(Exception):
    """Raised when a state transition is not permitted by the machine (spec S10).

    The message always names both the origin and target states so failures are
    self-describing in logs and test output.
    """

    def __init__(
        self,
        current: AgentState | OrderState,
        target: AgentState | OrderState,
        *,
        detail: str | None = None,
    ) -> None:
        self.current = current
        self.target = target
        message = (
            f"Invalid state transition from {current.name} to {target.name}"
        )
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


# --------------------------------------------------------------------------- #
# Agent state machine (spec S10)
# --------------------------------------------------------------------------- #
AGENT_TRANSITIONS: dict[AgentState, frozenset[AgentState]] = {
    AgentState.DRAFT: frozenset(
        {AgentState.BACKTEST_READY, AgentState.ARCHIVED}
    ),
    AgentState.BACKTEST_READY: frozenset(
        {AgentState.DRAFT, AgentState.PROVISIONING, AgentState.ARCHIVED}
    ),
    AgentState.PROVISIONING: frozenset(
        {
            AgentState.AWAITING_ACCOUNT,
            AgentState.TESTNET_READY,
            AgentState.MAINNET_READY,
            AgentState.ERROR,
        }
    ),
    # Onboarding waypoints (Plan 7 Phase 2): a strictly forward chain to READY,
    # each escapable to ARCHIVED/ERROR. None auto-flatten or submit anything.
    AgentState.AWAITING_ACCOUNT: frozenset(
        {AgentState.AWAITING_REGISTRATION, AgentState.ARCHIVED, AgentState.ERROR}
    ),
    AgentState.AWAITING_REGISTRATION: frozenset(
        {AgentState.AWAITING_FUNDING, AgentState.ARCHIVED, AgentState.ERROR}
    ),
    AgentState.AWAITING_FUNDING: frozenset(
        {AgentState.READY, AgentState.ARCHIVED, AgentState.ERROR}
    ),
    AgentState.READY: frozenset(
        {AgentState.ACTIVE, AgentState.REVOKED, AgentState.ARCHIVED}
    ),
    AgentState.TESTNET_READY: frozenset(
        {AgentState.ACTIVE, AgentState.REVOKED, AgentState.ARCHIVED}
    ),
    AgentState.MAINNET_READY: frozenset(
        {AgentState.ACTIVE, AgentState.REVOKED, AgentState.ARCHIVED}
    ),
    AgentState.ACTIVE: frozenset(
        {
            AgentState.PAUSING,
            AgentState.EMERGENCY_EXIT,
            AgentState.REVOKED,
            AgentState.ERROR,
        }
    ),
    AgentState.PAUSING: frozenset(
        {
            AgentState.HALTED,
            AgentState.EMERGENCY_EXIT,
            AgentState.REVOKED,
            AgentState.ERROR,
        }
    ),
    AgentState.EMERGENCY_EXIT: frozenset(
        {
            AgentState.HALTED,
            AgentState.EMERGENCY_EXIT_INCOMPLETE,
            AgentState.REVOKED,
            AgentState.ERROR,
        }
    ),
    AgentState.EMERGENCY_EXIT_INCOMPLETE: frozenset(
        {
            AgentState.EMERGENCY_EXIT,
            AgentState.HALTED,
            AgentState.REVOKED,
            AgentState.ERROR,
        }
    ),
    AgentState.HALTED: frozenset(
        {AgentState.RECOVERING, AgentState.REVOKED, AgentState.ARCHIVED}
    ),
    AgentState.RECOVERING: frozenset(
        {
            AgentState.ACTIVE,
            AgentState.HALTED,
            AgentState.EMERGENCY_EXIT,
            AgentState.REVOKED,
            AgentState.ERROR,
        }
    ),
    AgentState.REVOKED: frozenset({AgentState.ARCHIVED}),
    AgentState.ARCHIVED: frozenset(),
    AgentState.ERROR: frozenset(
        {AgentState.HALTED, AgentState.REVOKED, AgentState.ARCHIVED}
    ),
}

#: Agent states with no outgoing transitions (spec S10).
AGENT_TERMINAL_STATES: frozenset[AgentState] = frozenset(
    state for state, targets in AGENT_TRANSITIONS.items() if not targets
)


# --------------------------------------------------------------------------- #
# Order state machine (spec S10)
# --------------------------------------------------------------------------- #
ORDER_TRANSITIONS: dict[OrderState, frozenset[OrderState]] = {
    OrderState.INTENT_CREATED: frozenset(
        {
            OrderState.POLICY_APPROVED,
            OrderState.REJECTED,
            OrderState.EXPIRED,
        }
    ),
    OrderState.POLICY_APPROVED: frozenset(
        {OrderState.SIGNED, OrderState.REJECTED, OrderState.EXPIRED}
    ),
    OrderState.SIGNED: frozenset(
        {OrderState.SUBMITTED, OrderState.EXPIRED, OrderState.UNKNOWN}
    ),
    OrderState.SUBMITTED: frozenset(
        {
            OrderState.ACKNOWLEDGED,
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.REJECTED,
            OrderState.EXPIRED,
            OrderState.UNKNOWN,
        }
    ),
    OrderState.ACKNOWLEDGED: frozenset(
        {
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.CANCEL_REQUESTED,
            OrderState.CANCELLED,
            OrderState.EXPIRED,
            OrderState.UNKNOWN,
        }
    ),
    OrderState.PARTIALLY_FILLED: frozenset(
        {
            OrderState.FILLED,
            OrderState.CANCEL_REQUESTED,
            OrderState.CANCELLED,
            OrderState.EXPIRED,
            OrderState.UNKNOWN,
        }
    ),
    OrderState.CANCEL_REQUESTED: frozenset(
        {
            OrderState.CANCELLED,
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.EXPIRED,
            OrderState.UNKNOWN,
        }
    ),
    OrderState.FILLED: frozenset(),
    OrderState.CANCELLED: frozenset(),
    OrderState.REJECTED: frozenset(),
    OrderState.EXPIRED: frozenset(),
    # Leaving UNKNOWN requires reconciliation; there are no *normal* edges out.
    OrderState.UNKNOWN: frozenset(),
}

#: Order states with no outgoing transitions -- an order is resolved (spec S10).
ORDER_TERMINAL_STATES: frozenset[OrderState] = frozenset(
    {
        OrderState.FILLED,
        OrderState.CANCELLED,
        OrderState.REJECTED,
        OrderState.EXPIRED,
    }
)

#: States an ``UNKNOWN`` order may be resolved into by reconciliation (spec S10).
UNKNOWN_RECONCILIATION_RESOLUTIONS: frozenset[OrderState] = frozenset(
    {
        OrderState.ACKNOWLEDGED,
        OrderState.PARTIALLY_FILLED,
        OrderState.FILLED,
        OrderState.CANCELLED,
        OrderState.REJECTED,
        OrderState.EXPIRED,
    }
)


def assert_agent_transition(current: AgentState, target: AgentState) -> None:
    """Assert that ``current -> target`` is a legal agent transition (spec S10).

    Raises :class:`InvalidStateTransition` when the edge is not present in
    :data:`AGENT_TRANSITIONS`. Self-transitions are never legal and terminal
    states have no outgoing edges.
    """
    if target not in AGENT_TRANSITIONS[current]:
        raise InvalidStateTransition(current, target)


def assert_order_transition(
    current: OrderState,
    target: OrderState,
    *,
    via_reconciliation: bool = False,
) -> None:
    """Assert that ``current -> target`` is a legal order transition (spec S10).

    Normal edges come from :data:`ORDER_TRANSITIONS`. The ``via_reconciliation``
    flag unlocks *only* the escape edges out of :data:`OrderState.UNKNOWN` listed
    in :data:`UNKNOWN_RECONCILIATION_RESOLUTIONS`; it loosens no other rule (for
    example ``FILLED -> CANCELLED`` still raises with the flag set). Raises
    :class:`InvalidStateTransition` otherwise.
    """
    if via_reconciliation and current is OrderState.UNKNOWN:
        if target in UNKNOWN_RECONCILIATION_RESOLUTIONS:
            return
        raise InvalidStateTransition(
            current,
            target,
            detail="not a permitted reconciliation resolution",
        )
    if target not in ORDER_TRANSITIONS[current]:
        raise InvalidStateTransition(current, target)


def is_order_resolved(state: OrderState) -> bool:
    """Return ``True`` only for terminal (resolved) order states (spec S10)."""
    return state in ORDER_TERMINAL_STATES


def order_blocks_new_exposure(state: OrderState) -> bool:
    """Return ``True`` when an order in ``state`` blocks new exposure (spec S10).

    Any unresolved order -- including ``UNKNOWN`` -- blocks new
    position-changing orders. Only terminal states free up exposure.
    """
    return not is_order_resolved(state)
