"""Plan 5 ownership-binding migration validation."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.models import StrategyAgent
from app.trading.models.live_agent import LiveAgent
from app.trading.models.ownership import LiveAgentSubaccountBinding
from app.v1.live.authz import bind_owner, bind_subaccount
from app.v1.live.binding_validation import validate_bindings

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _agent(session, *, owner_user_id, environment="mainnet", state="DRAFT", sub=None):
    sa = StrategyAgent(owner_address="0xo", owner_user_id=owner_user_id, name="A")
    session.add(sa); session.commit(); session.refresh(sa)
    la = LiveAgent(agent_id=sa.id, environment=environment, state=state, venue_account_index=sub)
    session.add(la); session.commit(); session.refresh(la)
    return la


def test_clean_bindings_pass(session):
    la = _agent(session, owner_user_id=1, sub=5)
    bind_owner(session, live_agent_id=la.id, owner_user_id=1, evidence="e", now=NOW)
    bind_subaccount(session, live_agent_id=la.id, environment="mainnet", subaccount_index=5,
                    evidence="p", now=NOW)
    report = validate_bindings(session)
    assert report.ok


def test_agent_with_null_owner_is_reported_and_unbound(session):
    la = _agent(session, owner_user_id=None)  # ambiguous: no owner user
    report = validate_bindings(session)
    assert la.id in report.agents_without_owner_binding
    assert la.id in report.agents_missing_strategy_owner
    assert not report.ok


def test_provisioned_without_subaccount_binding_reported(session):
    la = _agent(session, owner_user_id=1, sub=9)  # has venue index, no binding
    bind_owner(session, live_agent_id=la.id, owner_user_id=1, evidence="e", now=NOW)
    report = validate_bindings(session)
    assert la.id in report.provisioned_without_subaccount_binding


def test_same_active_subaccount_for_two_agents_is_impossible(session):
    la1 = _agent(session, owner_user_id=1)
    la2 = _agent(session, owner_user_id=2)
    bind_subaccount(session, live_agent_id=la1.id, environment="mainnet", subaccount_index=7,
                    evidence="p", now=NOW)
    # Second ACTIVE binding on the same (env, index) for a different agent -> DB blocks it.
    with pytest.raises(IntegrityError):
        session.add(
            LiveAgentSubaccountBinding(
                live_agent_id=la2.id, environment="mainnet", subaccount_index=7,
                binding_version=1, status="ACTIVE", created_at=NOW, updated_at=NOW,
            )
        )
        session.commit()
    session.rollback()


def test_conflicting_owner_binding_reported(session):
    la = _agent(session, owner_user_id=1)
    bind_owner(session, live_agent_id=la.id, owner_user_id=999, evidence="e", now=NOW)  # wrong owner
    report = validate_bindings(session)
    assert la.id in report.conflicting_owner_records
