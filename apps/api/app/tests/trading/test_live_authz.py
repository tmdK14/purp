"""Plan 5 ownership/subaccount bindings + authorization service."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401
from app.trading.models.immutability import ImmutableRecordError
from app.trading.models.ownership import LiveAgentOwnershipBinding
from app.v1.live.authz import (
    authorize_agent,
    bind_owner,
    bind_subaccount,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def test_bind_owner_is_idempotent_and_single_active(session):
    a = bind_owner(session, live_agent_id=1, owner_user_id=10, evidence="e", now=NOW)
    b = bind_owner(session, live_agent_id=1, owner_user_id=10, evidence="e", now=NOW)
    assert a.id == b.id and a.transfer_state == "ACTIVE"


def test_authorize_agent_owner_match(session):
    bind_owner(session, live_agent_id=1, owner_user_id=10, evidence="e", now=NOW)
    ctx = authorize_agent(session, live_agent_id=1, principal_user_id=10, environment="mainnet")
    assert ctx.owner_user_id == 10 and ctx.subaccount_index is None


def test_authorize_rejects_wrong_owner(session):
    bind_owner(session, live_agent_id=1, owner_user_id=10, evidence="e", now=NOW)
    with pytest.raises(LiveApiError) as ei:
        authorize_agent(session, live_agent_id=1, principal_user_id=99)
    assert ei.value.code == LiveErrorCode.AGENT_ACCESS_DENIED


def test_authorize_unknown_agent_is_not_found(session):
    with pytest.raises(LiveApiError) as ei:
        authorize_agent(session, live_agent_id=404, principal_user_id=10)
    assert ei.value.code == LiveErrorCode.AGENT_NOT_FOUND


def test_authorize_resolves_subaccount_from_binding(session):
    bind_owner(session, live_agent_id=1, owner_user_id=10, evidence="e", now=NOW)
    bind_subaccount(session, live_agent_id=1, environment="mainnet", subaccount_index=7,
                    evidence="prov", now=NOW)
    ctx = authorize_agent(session, live_agent_id=1, principal_user_id=10, environment="mainnet")
    assert ctx.subaccount_index == 7


def test_client_supplied_conflicting_subaccount_rejected(session):
    bind_owner(session, live_agent_id=1, owner_user_id=10, evidence="e", now=NOW)
    bind_subaccount(session, live_agent_id=1, environment="mainnet", subaccount_index=7,
                    evidence="prov", now=NOW)
    with pytest.raises(LiveApiError) as ei:
        authorize_agent(session, live_agent_id=1, principal_user_id=10,
                        environment="mainnet", claimed_subaccount_index=8)
    assert ei.value.code == LiveErrorCode.AGENT_ACCESS_DENIED


def test_subaccount_index_not_reused_across_agents(session):
    bind_subaccount(session, live_agent_id=1, environment="mainnet", subaccount_index=7,
                    evidence="p", now=NOW)
    # Same index, different agent, same environment, both ACTIVE -> unique index blocks it.
    with pytest.raises(IntegrityError):
        session.add(
            __import__("app.trading.models.ownership", fromlist=["LiveAgentSubaccountBinding"])
            .LiveAgentSubaccountBinding(
                live_agent_id=2, environment="mainnet", subaccount_index=7,
                binding_version=1, status="ACTIVE", created_at=NOW, updated_at=NOW,
            )
        )
        session.commit()
    session.rollback()


def test_ownership_binding_owner_is_immutable(session):
    b = bind_owner(session, live_agent_id=1, owner_user_id=10, evidence="e", now=NOW)
    b.owner_user_id = 999
    with pytest.raises(ImmutableRecordError):
        session.commit()
    session.rollback()
    # but transfer_state may move (explicit transfer workflow)
    b = session.get(LiveAgentOwnershipBinding, b.id)
    b.transfer_state = "SUPERSEDED"
    session.commit()
