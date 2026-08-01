"""Credential + signer-policy lifecycle state machine (Plan 3 item 4).

Explicit states and the only permitted transitions. Key rules:

- the user's L1 private key never enters Purp; registration (which needs an L1
  wallet signature) is a **user action**, modelled as
  ``REGISTRATION_PENDING`` awaiting confirmation;
- no policy becomes active before venue registration is verified
  (``REGISTERED`` precedes ``POLICY_ACTIVE``);
- disabling a policy is immediate and **terminal** for that credential version;
  reactivation requires a new version;
- revocation is idempotent; when venue replacement needs a user signature the
  credential stays ``REVOCATION_PENDING`` (never reported ``REVOKED`` until the
  venue confirms).
"""
from __future__ import annotations

from enum import StrEnum


class CredentialState(StrEnum):
    GENERATED = "GENERATED"
    WRAPPED = "WRAPPED"
    REGISTRATION_PENDING = "REGISTRATION_PENDING"
    REGISTERED = "REGISTERED"
    POLICY_ACTIVE = "POLICY_ACTIVE"
    POLICY_DISABLED = "POLICY_DISABLED"
    REVOCATION_PENDING = "REVOCATION_PENDING"
    REVOKED = "REVOKED"
    REPLACED = "REPLACED"
    ERROR = "ERROR"


class InvalidCredentialTransition(Exception):
    def __init__(self, current: CredentialState, target: CredentialState) -> None:
        self.current = current
        self.target = target
        super().__init__(f"invalid credential transition {current.name} -> {target.name}")


# ERROR is reachable from any non-terminal state; every state lists ERROR.
_TRANSITIONS: dict[CredentialState, frozenset[CredentialState]] = {
    CredentialState.GENERATED: frozenset({CredentialState.WRAPPED, CredentialState.ERROR}),
    CredentialState.WRAPPED: frozenset({CredentialState.REGISTRATION_PENDING, CredentialState.ERROR}),
    CredentialState.REGISTRATION_PENDING: frozenset({CredentialState.REGISTERED, CredentialState.ERROR}),
    CredentialState.REGISTERED: frozenset({CredentialState.POLICY_ACTIVE, CredentialState.ERROR}),
    CredentialState.POLICY_ACTIVE: frozenset(
        {CredentialState.POLICY_DISABLED, CredentialState.REVOCATION_PENDING, CredentialState.ERROR}
    ),
    # Disabling is terminal for this version: only revocation/replacement follow.
    CredentialState.POLICY_DISABLED: frozenset(
        {CredentialState.REVOCATION_PENDING, CredentialState.ERROR}
    ),
    CredentialState.REVOCATION_PENDING: frozenset(
        {CredentialState.REVOKED, CredentialState.REPLACED, CredentialState.ERROR}
    ),
    CredentialState.REVOKED: frozenset(),
    CredentialState.REPLACED: frozenset(),
    CredentialState.ERROR: frozenset({CredentialState.REVOCATION_PENDING}),
}

TERMINAL_STATES = frozenset(
    s for s, targets in _TRANSITIONS.items() if not targets
)


def assert_credential_transition(current: CredentialState, target: CredentialState) -> None:
    if target not in _TRANSITIONS[current]:
        raise InvalidCredentialTransition(current, target)


def can_activate_policy(current: CredentialState) -> bool:
    """A policy may only activate from REGISTERED (venue registration verified)."""
    return current is CredentialState.REGISTERED
