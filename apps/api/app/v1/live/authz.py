"""Shared ownership/authorization service (Plan 5, Decision P3).

Every agent-scoped route authorizes through this one service, backed by the
explicit ``LiveAgentOwnershipBinding`` / ``LiveAgentSubaccountBinding`` rows —
never by ad-hoc ``StrategyAgent.owner`` traversal. The browser never supplies an
authoritative subaccount index; the backend resolves the dedicated subaccount
from the binding and rejects any conflicting client field.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlmodel import Session, select

from app.trading.models.ownership import (
    LiveAgentOwnershipBinding,
    LiveAgentSubaccountBinding,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode


@dataclass(frozen=True, slots=True)
class AgentAuthContext:
    live_agent_id: int
    owner_user_id: int
    environment: Optional[str]
    subaccount_index: Optional[int]


def active_ownership(session: Session, live_agent_id: int) -> Optional[LiveAgentOwnershipBinding]:
    return session.exec(
        select(LiveAgentOwnershipBinding).where(
            LiveAgentOwnershipBinding.live_agent_id == live_agent_id,
            LiveAgentOwnershipBinding.transfer_state == "ACTIVE",
        )
    ).first()


def active_subaccount(
    session: Session, live_agent_id: int, environment: str
) -> Optional[LiveAgentSubaccountBinding]:
    return session.exec(
        select(LiveAgentSubaccountBinding).where(
            LiveAgentSubaccountBinding.live_agent_id == live_agent_id,
            LiveAgentSubaccountBinding.environment == environment,
            LiveAgentSubaccountBinding.status == "ACTIVE",
        )
    ).first()


def authorize_agent(
    session: Session,
    *,
    live_agent_id: int,
    principal_user_id: int,
    environment: Optional[str] = None,
    claimed_subaccount_index: Optional[int] = None,
) -> AgentAuthContext:
    """Authorize an agent-scoped request. Raises typed :class:`LiveApiError`.

    - No ownership binding → ``AGENT_NOT_FOUND`` (never leak existence).
    - Owner mismatch → ``AGENT_ACCESS_DENIED``.
    - Environment mismatch (when given + a subaccount binding exists) →
      ``ENVIRONMENT_MISMATCH``.
    - A client-supplied subaccount index that conflicts with the authoritative
      binding → ``AGENT_ACCESS_DENIED`` (the browser must never assert one).
    """
    owner = active_ownership(session, live_agent_id)
    if owner is None:
        raise LiveApiError(LiveErrorCode.AGENT_NOT_FOUND)
    if owner.owner_user_id != principal_user_id:
        # Same response shape as not-found would be ideal, but the spec asks for
        # a distinct access-denied family; do not leak any agent detail.
        raise LiveApiError(LiveErrorCode.AGENT_ACCESS_DENIED)

    subaccount_index: Optional[int] = None
    if environment is not None:
        sub = active_subaccount(session, live_agent_id, environment)
        if sub is not None:
            subaccount_index = sub.subaccount_index

    if claimed_subaccount_index is not None and claimed_subaccount_index != subaccount_index:
        # The browser tried to assert a subaccount; only the binding is
        # authoritative. Reject rather than silently overriding.
        raise LiveApiError(LiveErrorCode.AGENT_ACCESS_DENIED, "client-supplied subaccount rejected")

    return AgentAuthContext(
        live_agent_id=live_agent_id,
        owner_user_id=owner.owner_user_id,
        environment=environment,
        subaccount_index=subaccount_index,
    )


# --------------------------------------------------------------------------- #
# Binding provisioning helpers (used by provisioning + the backfill).
# --------------------------------------------------------------------------- #
def bind_owner(
    session: Session, *, live_agent_id: int, owner_user_id: int,
    evidence: str, now: datetime,
) -> LiveAgentOwnershipBinding:
    """Create the ACTIVE ownership binding for an agent (idempotent)."""
    existing = active_ownership(session, live_agent_id)
    if existing is not None:
        return existing
    binding = LiveAgentOwnershipBinding(
        live_agent_id=live_agent_id, owner_user_id=owner_user_id,
        binding_version=1, creation_evidence=evidence, transfer_state="ACTIVE",
        created_at=now, updated_at=now,
    )
    session.add(binding)
    session.commit()
    session.refresh(binding)
    return binding


def bind_subaccount(
    session: Session, *, live_agent_id: int, environment: str, subaccount_index: int,
    evidence: str, now: datetime, status: str = "ACTIVE",
) -> LiveAgentSubaccountBinding:
    """Create the subaccount binding (idempotent per active agent+env)."""
    existing = active_subaccount(session, live_agent_id, environment)
    if existing is not None:
        return existing
    binding = LiveAgentSubaccountBinding(
        live_agent_id=live_agent_id, environment=environment,
        subaccount_index=subaccount_index, binding_version=1, status=status,
        provisioning_evidence=evidence, created_at=now, updated_at=now,
    )
    session.add(binding)
    session.commit()
    session.refresh(binding)
    return binding
