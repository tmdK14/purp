"""Tests for the agent and order state machines (spec S10).

These exercise the transition tables, the guard functions, and the
reconciliation escape hatch for the ``UNKNOWN`` order state.
"""
from __future__ import annotations

import pytest

from app.trading.domain.states import (
    AGENT_TERMINAL_STATES,
    AGENT_TRANSITIONS,
    ORDER_TERMINAL_STATES,
    ORDER_TRANSITIONS,
    UNKNOWN_RECONCILIATION_RESOLUTIONS,
    AgentState,
    InvalidStateTransition,
    OrderState,
    assert_agent_transition,
    assert_order_transition,
    is_order_resolved,
    order_blocks_new_exposure,
)


# --------------------------------------------------------------------------- #
# Enum value/name identity (values equal their names)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("member", list(AgentState))
def test_agent_state_value_equals_name(member: AgentState) -> None:
    assert member.value == member.name


@pytest.mark.parametrize("member", list(OrderState))
def test_order_state_value_equals_name(member: OrderState) -> None:
    assert member.value == member.name


# --------------------------------------------------------------------------- #
# Map completeness: every member is a key
# --------------------------------------------------------------------------- #
def test_agent_transition_map_is_complete() -> None:
    assert set(AGENT_TRANSITIONS) == set(AgentState)


def test_order_transition_map_is_complete() -> None:
    assert set(ORDER_TRANSITIONS) == set(OrderState)


def test_agent_transition_targets_are_valid_states() -> None:
    for targets in AGENT_TRANSITIONS.values():
        assert targets <= set(AgentState)


def test_order_transition_targets_are_valid_states() -> None:
    for targets in ORDER_TRANSITIONS.values():
        assert targets <= set(OrderState)


# --------------------------------------------------------------------------- #
# Agent transitions
# --------------------------------------------------------------------------- #
def test_active_to_emergency_exit_allowed() -> None:
    assert_agent_transition(AgentState.ACTIVE, AgentState.EMERGENCY_EXIT)


def test_active_to_archived_raises() -> None:
    with pytest.raises(InvalidStateTransition):
        assert_agent_transition(AgentState.ACTIVE, AgentState.ARCHIVED)


def test_emergency_exit_incomplete_transitions() -> None:
    assert_agent_transition(
        AgentState.EMERGENCY_EXIT_INCOMPLETE, AgentState.EMERGENCY_EXIT
    )
    assert_agent_transition(
        AgentState.EMERGENCY_EXIT_INCOMPLETE, AgentState.HALTED
    )


def test_halted_to_active_raises_must_go_through_recovering() -> None:
    with pytest.raises(InvalidStateTransition):
        assert_agent_transition(AgentState.HALTED, AgentState.ACTIVE)
    # And the supported path exists.
    assert_agent_transition(AgentState.HALTED, AgentState.RECOVERING)
    assert_agent_transition(AgentState.RECOVERING, AgentState.ACTIVE)


@pytest.mark.parametrize("terminal", sorted(AGENT_TERMINAL_STATES))
def test_agent_terminal_states_have_no_exits(terminal: AgentState) -> None:
    assert AGENT_TRANSITIONS[terminal] == frozenset()
    for target in AgentState:
        with pytest.raises(InvalidStateTransition):
            assert_agent_transition(terminal, target)


def test_agent_terminal_states_membership() -> None:
    assert AGENT_TERMINAL_STATES == frozenset({AgentState.ARCHIVED})


@pytest.mark.parametrize("state", list(AgentState))
def test_agent_self_transition_raises(state: AgentState) -> None:
    with pytest.raises(InvalidStateTransition):
        assert_agent_transition(state, state)


def test_agent_invalid_transition_message_cites_states() -> None:
    with pytest.raises(InvalidStateTransition) as excinfo:
        assert_agent_transition(AgentState.ACTIVE, AgentState.ARCHIVED)
    message = str(excinfo.value)
    assert "ACTIVE" in message
    assert "ARCHIVED" in message


# --------------------------------------------------------------------------- #
# Order transitions
# --------------------------------------------------------------------------- #
def test_unknown_to_filled_requires_reconciliation() -> None:
    with pytest.raises(InvalidStateTransition):
        assert_order_transition(OrderState.UNKNOWN, OrderState.FILLED)
    assert_order_transition(
        OrderState.UNKNOWN, OrderState.FILLED, via_reconciliation=True
    )


def test_unknown_to_submitted_raises_even_with_reconciliation() -> None:
    with pytest.raises(InvalidStateTransition):
        assert_order_transition(OrderState.UNKNOWN, OrderState.SUBMITTED)
    with pytest.raises(InvalidStateTransition):
        assert_order_transition(
            OrderState.UNKNOWN, OrderState.SUBMITTED, via_reconciliation=True
        )


@pytest.mark.parametrize("resolution", sorted(UNKNOWN_RECONCILIATION_RESOLUTIONS))
def test_unknown_reconciliation_resolutions_allowed(
    resolution: OrderState,
) -> None:
    assert_order_transition(
        OrderState.UNKNOWN, resolution, via_reconciliation=True
    )
    with pytest.raises(InvalidStateTransition):
        assert_order_transition(OrderState.UNKNOWN, resolution)


def test_reconciliation_does_not_loosen_other_rules() -> None:
    with pytest.raises(InvalidStateTransition):
        assert_order_transition(OrderState.FILLED, OrderState.CANCELLED)
    with pytest.raises(InvalidStateTransition):
        assert_order_transition(
            OrderState.FILLED, OrderState.CANCELLED, via_reconciliation=True
        )


def test_normal_order_transition_allowed() -> None:
    assert_order_transition(OrderState.INTENT_CREATED, OrderState.POLICY_APPROVED)
    assert_order_transition(OrderState.SUBMITTED, OrderState.PARTIALLY_FILLED)
    assert_order_transition(OrderState.PARTIALLY_FILLED, OrderState.FILLED)


@pytest.mark.parametrize("terminal", sorted(ORDER_TERMINAL_STATES))
def test_order_terminal_states_have_no_exits(terminal: OrderState) -> None:
    assert ORDER_TRANSITIONS[terminal] == frozenset()
    for target in OrderState:
        with pytest.raises(InvalidStateTransition):
            assert_order_transition(terminal, target)
        with pytest.raises(InvalidStateTransition):
            assert_order_transition(terminal, target, via_reconciliation=True)


def test_order_terminal_states_membership() -> None:
    assert ORDER_TERMINAL_STATES == frozenset(
        {
            OrderState.FILLED,
            OrderState.CANCELLED,
            OrderState.REJECTED,
            OrderState.EXPIRED,
        }
    )


@pytest.mark.parametrize("state", list(OrderState))
def test_order_self_transition_raises(state: OrderState) -> None:
    with pytest.raises(InvalidStateTransition):
        assert_order_transition(state, state)
    with pytest.raises(InvalidStateTransition):
        assert_order_transition(state, state, via_reconciliation=True)


def test_order_invalid_transition_message_cites_states() -> None:
    with pytest.raises(InvalidStateTransition) as excinfo:
        assert_order_transition(OrderState.FILLED, OrderState.CANCELLED)
    message = str(excinfo.value)
    assert "FILLED" in message
    assert "CANCELLED" in message


# --------------------------------------------------------------------------- #
# Guard helpers
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("state", sorted(ORDER_TERMINAL_STATES))
def test_is_order_resolved_true_for_terminal(state: OrderState) -> None:
    assert is_order_resolved(state) is True


@pytest.mark.parametrize(
    "state", [s for s in OrderState if s not in ORDER_TERMINAL_STATES]
)
def test_is_order_resolved_false_for_non_terminal(state: OrderState) -> None:
    assert is_order_resolved(state) is False


def test_order_blocks_new_exposure_semantics() -> None:
    assert order_blocks_new_exposure(OrderState.UNKNOWN) is True
    assert order_blocks_new_exposure(OrderState.SUBMITTED) is True
    assert order_blocks_new_exposure(OrderState.FILLED) is False


@pytest.mark.parametrize("state", list(OrderState))
def test_order_blocks_new_exposure_is_inverse_of_resolved(
    state: OrderState,
) -> None:
    assert order_blocks_new_exposure(state) is not is_order_resolved(state)
