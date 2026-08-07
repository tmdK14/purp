"""Trade-proposal lifecycle state machine (Plan 7, Phase 3A).

A :class:`~app.trading.models.proposals.TradeProposal` is the authoritative,
pre-submission decision object an agent produces: a fully specified order that
must pass approval before it could ever reach a venue. It sits *above* the
immutable execution ledger (:mod:`app.trading.models.execution`,
:class:`~app.trading.domain.states.OrderState`) — the ledger records what was
actually sent/filled at a venue, while the proposal records the intent/approval
lifecycle. The two are deliberately separate concerns (the same separation the
project already uses for ``StrategyAgent`` vs. ``LiveAgent``); a proposal is
*not* a duplicate order system.

The proposal state machine is declared as an explicit adjacency table
(:data:`PROPOSAL_TRANSITIONS`) so every allowed edge is auditable at a glance.
Every enum member appears as a key. Self-transitions are never permitted.

Reconciliation edges (an order whose true venue status we must re-derive) are
gated behind the ``via_reconciliation`` flag of
:func:`assert_proposal_transition`, exactly like the execution-ledger machine:
the flag unlocks *only* those edges and loosens no other rule. ``UNKNOWN`` is a
dead end under normal operation; the only way out is reconciliation.

The one edge the *runtime* must never take while global submission is disabled
is ``APPROVED -> SUBMITTING``. The state machine permits it structurally (so it
can be exercised synthetically in tests and is ready for a future submission
phase), but the runtime service enforces the hard block and raises
``SUBMISSION_DISABLED`` — see
:mod:`app.trading.execution.proposal_service`.

Only stdlib is used and no floating-point value appears anywhere in this module.
"""
from __future__ import annotations

from enum import StrEnum

__all__ = [
    "ProposalState",
    "InvalidProposalTransition",
    "PROPOSAL_TRANSITIONS",
    "PROPOSAL_TERMINAL_STATES",
    "PROPOSAL_ACTIVE_STATES",
    "PROPOSAL_RECONCILIATION_EDGES",
    "RECONCILING_RESOLUTIONS",
    "assert_proposal_transition",
    "is_proposal_resolved",
    "is_proposal_active",
]


class ProposalState(StrEnum):
    """Lifecycle states of a single trade proposal (Plan 7, Phase 3A).

    Values equal their names so the state round-trips cleanly through JSON,
    persistence, and logs.
    """

    PROPOSED = "PROPOSED"
    APPROVED = "APPROVED"
    SUBMITTING = "SUBMITTING"
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"
    RECONCILING = "RECONCILING"


class InvalidProposalTransition(Exception):
    """Raised when a proposal transition is not permitted by the machine.

    The message always names both the origin and target states so failures are
    self-describing in logs and test output.
    """

    def __init__(
        self,
        current: ProposalState,
        target: ProposalState,
        *,
        detail: str | None = None,
    ) -> None:
        self.current = current
        self.target = target
        message = f"Invalid proposal transition from {current.name} to {target.name}"
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


# --------------------------------------------------------------------------- #
# Proposal state machine
# --------------------------------------------------------------------------- #
PROPOSAL_TRANSITIONS: dict[ProposalState, frozenset[ProposalState]] = {
    ProposalState.PROPOSED: frozenset(
        {
            ProposalState.APPROVED,
            ProposalState.REJECTED,
            ProposalState.EXPIRED,
        }
    ),
    ProposalState.APPROVED: frozenset(
        {
            # Runtime-blocked while global submission is disabled (the service
            # raises SUBMISSION_DISABLED); the edge exists for synthetic tests
            # and a future submission phase.
            ProposalState.SUBMITTING,
            ProposalState.CANCELLED,
            ProposalState.REJECTED,
            ProposalState.EXPIRED,
        }
    ),
    ProposalState.SUBMITTING: frozenset(
        {
            ProposalState.OPEN,
            ProposalState.PARTIALLY_FILLED,
            ProposalState.FILLED,
            ProposalState.REJECTED,
            ProposalState.CANCELLED,
            # A submit ack that never arrived: we have lost the true state.
            ProposalState.UNKNOWN,
        }
    ),
    ProposalState.OPEN: frozenset(
        {
            ProposalState.PARTIALLY_FILLED,
            ProposalState.FILLED,
            ProposalState.CANCELLED,
            ProposalState.UNKNOWN,
            # Reconciliation entry (gated by via_reconciliation).
            ProposalState.RECONCILING,
        }
    ),
    ProposalState.PARTIALLY_FILLED: frozenset(
        {
            ProposalState.FILLED,
            ProposalState.CANCELLED,
            ProposalState.UNKNOWN,
            ProposalState.RECONCILING,
        }
    ),
    ProposalState.FILLED: frozenset(),
    ProposalState.CANCELLED: frozenset(),
    ProposalState.REJECTED: frozenset(),
    ProposalState.EXPIRED: frozenset(),
    # Leaving UNKNOWN requires reconciliation; there are no *normal* edges out.
    ProposalState.UNKNOWN: frozenset({ProposalState.RECONCILING}),
    # Reconciliation resolves into a plausibly-discoverable state.
    ProposalState.RECONCILING: frozenset(
        {
            ProposalState.OPEN,
            ProposalState.PARTIALLY_FILLED,
            ProposalState.FILLED,
            ProposalState.CANCELLED,
            ProposalState.REJECTED,
            ProposalState.UNKNOWN,
        }
    ),
}

#: Proposal states with no outgoing transitions -- the proposal is resolved.
PROPOSAL_TERMINAL_STATES: frozenset[ProposalState] = frozenset(
    {
        ProposalState.FILLED,
        ProposalState.CANCELLED,
        ProposalState.REJECTED,
        ProposalState.EXPIRED,
    }
)

#: States that still occupy an active queue slot (excludes terminal + EXPIRED).
PROPOSAL_ACTIVE_STATES: frozenset[ProposalState] = frozenset(
    {
        ProposalState.PROPOSED,
        ProposalState.APPROVED,
        ProposalState.SUBMITTING,
        ProposalState.OPEN,
        ProposalState.PARTIALLY_FILLED,
        ProposalState.UNKNOWN,
        ProposalState.RECONCILING,
    }
)

#: Edges that may ONLY be taken via reconciliation (via_reconciliation=True).
PROPOSAL_RECONCILIATION_EDGES: frozenset[tuple[ProposalState, ProposalState]] = (
    frozenset(
        {
            (ProposalState.OPEN, ProposalState.RECONCILING),
            (ProposalState.PARTIALLY_FILLED, ProposalState.RECONCILING),
            (ProposalState.UNKNOWN, ProposalState.RECONCILING),
            (ProposalState.RECONCILING, ProposalState.OPEN),
            (ProposalState.RECONCILING, ProposalState.PARTIALLY_FILLED),
            (ProposalState.RECONCILING, ProposalState.FILLED),
            (ProposalState.RECONCILING, ProposalState.CANCELLED),
            (ProposalState.RECONCILING, ProposalState.REJECTED),
            (ProposalState.RECONCILING, ProposalState.UNKNOWN),
        }
    )
)

#: States reconciliation may resolve a RECONCILING proposal into.
RECONCILING_RESOLUTIONS: frozenset[ProposalState] = frozenset(
    target
    for (src, target) in PROPOSAL_RECONCILIATION_EDGES
    if src is ProposalState.RECONCILING
)


def assert_proposal_transition(
    current: ProposalState,
    target: ProposalState,
    *,
    via_reconciliation: bool = False,
) -> None:
    """Assert that ``current -> target`` is a permitted proposal transition.

    Fails closed: any edge not present in :data:`PROPOSAL_TRANSITIONS` raises
    :class:`InvalidProposalTransition`. Reconciliation-only edges
    (:data:`PROPOSAL_RECONCILIATION_EDGES`) are permitted *only* when
    ``via_reconciliation`` is True; the flag unlocks nothing else.
    """
    if current == target:
        raise InvalidProposalTransition(
            current, target, detail="self-transitions are never permitted"
        )
    allowed = PROPOSAL_TRANSITIONS.get(current)
    if allowed is None:  # pragma: no cover - every member is a key by construction
        raise InvalidProposalTransition(
            current, target, detail=f"{current.name} is not a known state"
        )
    if target not in allowed:
        raise InvalidProposalTransition(current, target)
    edge = (current, target)
    if edge in PROPOSAL_RECONCILIATION_EDGES and not via_reconciliation:
        raise InvalidProposalTransition(
            current,
            target,
            detail="this edge is reachable only via reconciliation",
        )


def is_proposal_resolved(state: ProposalState) -> bool:
    """True when the proposal has reached a terminal state."""
    return state in PROPOSAL_TERMINAL_STATES


def is_proposal_active(state: ProposalState) -> bool:
    """True when the proposal still occupies an active queue slot."""
    return state in PROPOSAL_ACTIVE_STATES


# Every enum member must be a key in the transition table (fail-fast at import).
assert set(PROPOSAL_TRANSITIONS) == set(ProposalState), (
    "PROPOSAL_TRANSITIONS must cover every ProposalState"
)
