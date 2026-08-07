"""Phase 3A: proposal state-machine tests (pure, no DB).

Covers the state-machine acceptance criteria:
* every declared edge is accepted;
* every enum member is a key;
* terminal states have no outgoing edges;
* self-transitions are rejected;
* a representative set of non-edges fails closed;
* reconciliation edges are gated behind ``via_reconciliation``.
"""
from __future__ import annotations

import pytest

from app.trading.domain.proposal_states import (
    PROPOSAL_ACTIVE_STATES,
    PROPOSAL_RECONCILIATION_EDGES,
    PROPOSAL_TERMINAL_STATES,
    PROPOSAL_TRANSITIONS,
    RECONCILING_RESOLUTIONS,
    InvalidProposalTransition,
    ProposalState,
    assert_proposal_transition,
    is_proposal_active,
    is_proposal_resolved,
)


def test_every_enum_member_is_a_transition_key():
    assert set(PROPOSAL_TRANSITIONS) == set(ProposalState)


def test_every_declared_edge_is_accepted():
    for current, targets in PROPOSAL_TRANSITIONS.items():
        for target in targets:
            edge = (current, target)
            via = edge in PROPOSAL_RECONCILIATION_EDGES
            # Should not raise for a declared edge (reconciliation edges need flag).
            assert_proposal_transition(current, target, via_reconciliation=via)


def test_terminal_states_have_no_outgoing_edges():
    for state in PROPOSAL_TERMINAL_STATES:
        assert PROPOSAL_TRANSITIONS[state] == frozenset()


def test_terminal_states_are_the_expected_set():
    assert PROPOSAL_TERMINAL_STATES == frozenset(
        {
            ProposalState.FILLED,
            ProposalState.CANCELLED,
            ProposalState.REJECTED,
            ProposalState.EXPIRED,
        }
    )


def test_active_states_exclude_terminal_and_expired():
    assert PROPOSAL_ACTIVE_STATES.isdisjoint(PROPOSAL_TERMINAL_STATES)
    assert ProposalState.EXPIRED not in PROPOSAL_ACTIVE_STATES


def test_self_transitions_are_rejected():
    for state in ProposalState:
        with pytest.raises(InvalidProposalTransition):
            assert_proposal_transition(state, state)
        # Even with the reconciliation flag, a self-transition is never allowed.
        with pytest.raises(InvalidProposalTransition):
            assert_proposal_transition(state, state, via_reconciliation=True)


@pytest.mark.parametrize(
    "current,target",
    [
        (ProposalState.PROPOSED, ProposalState.OPEN),
        (ProposalState.PROPOSED, ProposalState.SUBMITTING),
        (ProposalState.PROPOSED, ProposalState.FILLED),
        (ProposalState.APPROVED, ProposalState.FILLED),
        (ProposalState.APPROVED, ProposalState.OPEN),
        (ProposalState.OPEN, ProposalState.APPROVED),
        (ProposalState.OPEN, ProposalState.SUBMITTING),
        (ProposalState.SUBMITTING, ProposalState.APPROVED),
        (ProposalState.UNKNOWN, ProposalState.FILLED),
        (ProposalState.UNKNOWN, ProposalState.OPEN),
    ],
)
def test_representative_non_edges_fail_closed(current, target):
    with pytest.raises(InvalidProposalTransition):
        assert_proposal_transition(current, target)
    # The reconciliation flag must not unlock a non-edge either.
    with pytest.raises(InvalidProposalTransition):
        assert_proposal_transition(current, target, via_reconciliation=True)


@pytest.mark.parametrize("terminal", sorted(PROPOSAL_TERMINAL_STATES))
def test_terminal_states_go_nowhere(terminal):
    for target in ProposalState:
        if target is terminal:
            continue
        with pytest.raises(InvalidProposalTransition):
            assert_proposal_transition(terminal, target)
        with pytest.raises(InvalidProposalTransition):
            assert_proposal_transition(terminal, target, via_reconciliation=True)


@pytest.mark.parametrize("edge", sorted(PROPOSAL_RECONCILIATION_EDGES))
def test_reconciliation_edges_require_the_flag(edge):
    current, target = edge
    # Without the flag: fails closed.
    with pytest.raises(InvalidProposalTransition):
        assert_proposal_transition(current, target)
    # With the flag: permitted.
    assert_proposal_transition(current, target, via_reconciliation=True)


def test_reconciliation_gating_specific_entries():
    for current in (
        ProposalState.OPEN,
        ProposalState.PARTIALLY_FILLED,
        ProposalState.UNKNOWN,
    ):
        with pytest.raises(InvalidProposalTransition):
            assert_proposal_transition(current, ProposalState.RECONCILING)
        assert_proposal_transition(
            current, ProposalState.RECONCILING, via_reconciliation=True
        )


def test_reconciling_resolutions_all_gated_and_reachable_with_flag():
    for target in RECONCILING_RESOLUTIONS:
        with pytest.raises(InvalidProposalTransition):
            assert_proposal_transition(ProposalState.RECONCILING, target)
        assert_proposal_transition(
            ProposalState.RECONCILING, target, via_reconciliation=True
        )


def test_reconciling_resolutions_expected_set():
    assert RECONCILING_RESOLUTIONS == frozenset(
        {
            ProposalState.OPEN,
            ProposalState.PARTIALLY_FILLED,
            ProposalState.FILLED,
            ProposalState.CANCELLED,
            ProposalState.REJECTED,
            ProposalState.UNKNOWN,
        }
    )


def test_flag_does_not_loosen_non_reconciliation_edges():
    # A normal edge behaves identically regardless of the flag.
    assert_proposal_transition(ProposalState.PROPOSED, ProposalState.APPROVED)
    assert_proposal_transition(
        ProposalState.PROPOSED, ProposalState.APPROVED, via_reconciliation=True
    )
    # SUBMITTING->UNKNOWN is a normal (non-reconciliation) edge.
    assert (ProposalState.SUBMITTING, ProposalState.UNKNOWN) not in (
        PROPOSAL_RECONCILIATION_EDGES
    )
    assert_proposal_transition(ProposalState.SUBMITTING, ProposalState.UNKNOWN)
    assert_proposal_transition(
        ProposalState.SUBMITTING, ProposalState.UNKNOWN, via_reconciliation=True
    )


def test_is_proposal_resolved_and_active_helpers():
    for state in PROPOSAL_TERMINAL_STATES:
        assert is_proposal_resolved(state) is True
        assert is_proposal_active(state) is False
    for state in PROPOSAL_ACTIVE_STATES:
        assert is_proposal_active(state) is True
        assert is_proposal_resolved(state) is False
    # EXPIRED is terminal but not "active".
    assert is_proposal_resolved(ProposalState.EXPIRED) is True
    assert is_proposal_active(ProposalState.EXPIRED) is False


def test_invalid_transition_message_names_both_states():
    err = InvalidProposalTransition(ProposalState.FILLED, ProposalState.OPEN)
    assert "FILLED" in str(err)
    assert "OPEN" in str(err)
    assert err.current is ProposalState.FILLED
    assert err.target is ProposalState.OPEN
