"""Resolve the agent's ACTIVE Lighter API-key binding (Plan 6 split custody).

Resolution is by (agent_id, environment) only — NEVER by public key or fingerprint
alone. A testnet binding can never satisfy a lookup in another environment.
"""
from __future__ import annotations

from typing import Optional

from sqlmodel import Session, select

from .lighter_boundary import SignerBoundaryError

_VALID_ENVIRONMENTS = {"testnet", "mainnet"}


def resolve_lighter_api_key_binding(session: Session, *, agent_id: int, environment: str):
    """Return the single ACTIVE agent↔Lighter-API-key binding, or None.

    Never resolves by public key. Environment is matched exactly (no testnet→
    mainnet leak)."""
    from app.v1.models import LighterApiKeyBinding  # local import to avoid cycles

    if environment not in _VALID_ENVIRONMENTS:
        raise SignerBoundaryError(f"invalid environment {environment!r}")
    return session.exec(
        select(LighterApiKeyBinding).where(
            LighterApiKeyBinding.agent_id == agent_id,
            LighterApiKeyBinding.environment == environment,
            LighterApiKeyBinding.status == "ACTIVE",
        )
    ).first()


# Legal API-key lifecycle transitions (rotation state machine + revocation).
_TRANSITIONS: dict[str, set[str]] = {
    "PENDING_REGISTRATION": {"ACTIVE", "ERROR", "REVOKED"},
    "ACTIVE": {"ROTATING", "DISABLED", "REVOKED", "ERROR"},
    "ROTATING": {"ACTIVE", "REVOKED", "ERROR"},
    "DISABLED": {"ACTIVE", "REVOKED"},
    "ERROR": {"DISABLED", "REVOKED"},
    "REVOKED": set(),  # terminal
}


def is_legal_status_transition(current: str, nxt: str) -> bool:
    """Whether a binding may move from ``current`` to ``nxt``. REVOKED is terminal."""
    return nxt in _TRANSITIONS.get(current, set())


def assert_status_transition(current: str, nxt: str) -> None:
    if not is_legal_status_transition(current, nxt):
        raise SignerBoundaryError(f"illegal API-key status transition {current!r} -> {nxt!r}")


__all__ = [
    "resolve_lighter_api_key_binding",
    "is_legal_status_transition",
    "assert_status_transition",
]
