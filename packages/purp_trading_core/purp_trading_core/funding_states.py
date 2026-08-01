"""Deposit lifecycle state machine (Plan 4). Pure, deterministic, no I/O.

A chain receipt alone is never sufficient: a deposit only reaches ``SETTLED``
after chain confirmation AND Lighter collateral crediting AND clean
reconciliation (enforced by the funding service, not this machine). This module
pins the *allowed transitions* so an invalid jump (e.g. ``SUBMITTED`` →
``SETTLED``) is structurally rejected.
"""
from __future__ import annotations

from enum import StrEnum


class DepositState(StrEnum):
    CREATED = "CREATED"
    AWAITING_WALLET = "AWAITING_WALLET"
    USER_SIGNED = "USER_SIGNED"
    SUBMITTED = "SUBMITTED"
    CHAIN_CONFIRMED = "CHAIN_CONFIRMED"
    LIGHTER_PENDING = "LIGHTER_PENDING"
    SETTLED = "SETTLED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"
    REORGED = "REORGED"
    MANUAL_REVIEW = "MANUAL_REVIEW"


class DepositTransitionError(ValueError):
    """Raised on a disallowed deposit-state transition."""


# Fully terminal states (no outgoing transitions).
_TERMINAL: frozenset[DepositState] = frozenset({DepositState.FAILED, DepositState.EXPIRED})

_TRANSITIONS: dict[DepositState, frozenset[DepositState]] = {
    DepositState.CREATED: frozenset(
        {DepositState.AWAITING_WALLET, DepositState.EXPIRED, DepositState.FAILED}
    ),
    DepositState.AWAITING_WALLET: frozenset(
        {DepositState.USER_SIGNED, DepositState.EXPIRED, DepositState.FAILED}
    ),
    DepositState.USER_SIGNED: frozenset(
        {DepositState.SUBMITTED, DepositState.EXPIRED, DepositState.FAILED}
    ),
    DepositState.SUBMITTED: frozenset(
        {
            DepositState.CHAIN_CONFIRMED,
            DepositState.FAILED,
            DepositState.REORGED,
            DepositState.MANUAL_REVIEW,
            DepositState.EXPIRED,
        }
    ),
    DepositState.CHAIN_CONFIRMED: frozenset(
        {
            DepositState.LIGHTER_PENDING,
            DepositState.REORGED,
            DepositState.MANUAL_REVIEW,
            DepositState.FAILED,
        }
    ),
    DepositState.LIGHTER_PENDING: frozenset(
        {DepositState.SETTLED, DepositState.MANUAL_REVIEW, DepositState.REORGED}
    ),
    DepositState.SETTLED: frozenset(
        {DepositState.REORGED, DepositState.MANUAL_REVIEW}
    ),
    DepositState.REORGED: frozenset(
        {DepositState.MANUAL_REVIEW, DepositState.FAILED}
    ),
    DepositState.MANUAL_REVIEW: frozenset(
        {DepositState.SETTLED, DepositState.FAILED, DepositState.REORGED}
    ),
    DepositState.FAILED: frozenset(),
    DepositState.EXPIRED: frozenset(),
}


def is_terminal_deposit_state(state: DepositState) -> bool:
    return state in _TERMINAL


def assert_deposit_transition(current: DepositState, target: DepositState) -> None:
    """Raise :class:`DepositTransitionError` if ``current -> target`` is not allowed."""
    if target not in _TRANSITIONS.get(current, frozenset()):
        raise DepositTransitionError(f"illegal deposit transition {current} -> {target}")
