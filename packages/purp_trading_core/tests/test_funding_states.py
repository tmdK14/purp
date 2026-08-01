"""Deposit lifecycle state machine (Plan 4). Pure and deterministic."""
from __future__ import annotations

import pytest

from purp_trading_core.funding_states import (
    DepositState,
    DepositTransitionError,
    assert_deposit_transition,
    is_terminal_deposit_state,
)


def test_happy_path_to_settled():
    path = [
        DepositState.CREATED,
        DepositState.AWAITING_WALLET,
        DepositState.USER_SIGNED,
        DepositState.SUBMITTED,
        DepositState.CHAIN_CONFIRMED,
        DepositState.LIGHTER_PENDING,
        DepositState.SETTLED,
    ]
    for a, b in zip(path, path[1:]):
        assert_deposit_transition(a, b)  # must not raise


def test_cannot_skip_lighter_confirmation():
    # A chain receipt alone is never enough: SUBMITTED cannot jump to SETTLED.
    with pytest.raises(DepositTransitionError):
        assert_deposit_transition(DepositState.SUBMITTED, DepositState.SETTLED)
    with pytest.raises(DepositTransitionError):
        assert_deposit_transition(DepositState.CHAIN_CONFIRMED, DepositState.SETTLED)


def test_reorg_can_invalidate_a_settled_deposit():
    assert_deposit_transition(DepositState.SETTLED, DepositState.REORGED)


def test_manual_review_is_reachable_from_uncertainty():
    for s in (DepositState.SUBMITTED, DepositState.CHAIN_CONFIRMED, DepositState.LIGHTER_PENDING):
        assert_deposit_transition(s, DepositState.MANUAL_REVIEW)


def test_terminal_states_do_not_transition_out():
    for terminal in (DepositState.FAILED, DepositState.EXPIRED):
        assert is_terminal_deposit_state(terminal)
        with pytest.raises(DepositTransitionError):
            assert_deposit_transition(terminal, DepositState.SETTLED)


def test_settled_is_not_a_dead_end_but_is_success():
    assert not is_terminal_deposit_state(DepositState.SETTLED)


def test_unknown_transition_rejected():
    with pytest.raises(DepositTransitionError):
        assert_deposit_transition(DepositState.CREATED, DepositState.SETTLED)
