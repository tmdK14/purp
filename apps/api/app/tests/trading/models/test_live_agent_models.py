"""TDD coverage for the live-agent domain models (Plan 1, Task 3).

These tests pin three guarantees of the live-trading schema:

* **Immutability at the ORM layer.** Risk mandates and user approvals are
  append-only; effective risk authorizations are immutable except for their
  ``status``; a strategy version's content is frozen while its lifecycle
  markers stay mutable. The guard is a ``before_flush`` listener installed by
  importing :mod:`app.trading.models`.
* **Exact decimals only.** Mandate money/quantity fields round-trip as
  ``decimal.Decimal`` and reject ``float`` inputs at construction.
* **Database-level uniqueness and CHECK constraints.** One live agent per V1
  agent, one sub-account per (environment, index), one mandate version number
  per agent, and ``max_emergency_slippage_bps >= normal_slippage_bps``.

The pattern is the repo standard: an in-memory SQLite engine with
``SQLModel.metadata.create_all``. SQLite enforces CHECK constraints and unique
indexes, so both are exercised for real here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

# Importing the app models registers every referenced table (users,
# strategy_agents, agent_versions, ...) in the shared metadata so
# ``create_all`` can build the live-agent tables and their foreign keys.
import app.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.trading.models import (
    EffectiveRiskAuthorization,
    ImmutableRecordError,
    LiveAgent,
    RiskMandateVersion,
    UserApproval,
)
from app.v1.models import AgentVersion


def _now() -> datetime:
    return datetime.now(timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as value:
        yield value


def _make_live_agent(
    session: Session,
    *,
    agent_id: int = 1,
    environment: str = "testnet",
    venue_account_index: int | None = None,
) -> LiveAgent:
    agent = LiveAgent(
        agent_id=agent_id,
        environment=environment,
        venue_account_index=venue_account_index,
    )
    session.add(agent)
    session.commit()
    session.refresh(agent)
    return agent


def _make_mandate(
    session: Session,
    live_agent_id: int,
    *,
    version_number: int = 1,
    normal_slippage_bps: Decimal = Decimal("10"),
    max_emergency_slippage_bps: Decimal = Decimal("50"),
    commit: bool = True,
) -> RiskMandateVersion:
    mandate = RiskMandateVersion(
        live_agent_id=live_agent_id,
        version_number=version_number,
        permitted_markets=["BTC-USD"],
        max_leverage=Decimal("5"),
        max_position_notional_per_market=Decimal("100000"),
        max_total_deployed_margin=Decimal("50000"),
        max_single_order_notional=Decimal("10000"),
        daily_loss_halt=Decimal("2500"),
        max_drawdown=Decimal("5000"),
        normal_slippage_bps=normal_slippage_bps,
        max_emergency_slippage_bps=max_emergency_slippage_bps,
        content_hash="hash-" + str(version_number),
    )
    session.add(mandate)
    if commit:
        session.commit()
        session.refresh(mandate)
    return mandate


# --------------------------------------------------------------------------- #
# Immutability
# --------------------------------------------------------------------------- #
def test_strategy_version_content_is_immutable(session: Session) -> None:
    version = AgentVersion(agent_id=1, version_number=1, strategy_config={"a": 1})
    session.add(version)
    session.commit()

    version.strategy_config = {"changed": True}
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_strategy_version_lifecycle_fields_stay_mutable(session: Session) -> None:
    version = AgentVersion(agent_id=1, version_number=1, strategy_config={"a": 1})
    session.add(version)
    session.commit()

    version.activated_at = _now()
    version.version_label = "v1-live"
    session.flush()  # whitelisted lifecycle fields: must not raise
    session.commit()

    session.refresh(version)
    assert version.version_label == "v1-live"


def test_mandate_version_is_append_only(session: Session) -> None:
    agent = _make_live_agent(session)
    mandate = _make_mandate(session, agent.id)

    mandate.max_leverage = Decimal("999")
    with pytest.raises(ImmutableRecordError):
        session.flush()
    session.rollback()

    mandate = session.get(RiskMandateVersion, mandate.id)
    session.delete(mandate)
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_effective_risk_authorization_status_is_mutable_but_rest_frozen(
    session: Session,
) -> None:
    agent = _make_live_agent(session)
    mandate = _make_mandate(session, agent.id)
    auth = EffectiveRiskAuthorization(
        live_agent_id=agent.id,
        mandate_version_id=mandate.id,
        authorized_at=_now(),
        idempotency_key="auth-1",
    )
    session.add(auth)
    session.commit()

    # status is whitelisted -> mutable
    auth.status = "revoked"
    session.flush()
    session.commit()
    session.refresh(auth)
    assert auth.status == "revoked"

    # any other field -> frozen
    auth.mandate_version_id = 12345
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_user_approval_is_append_only(session: Session) -> None:
    agent = _make_live_agent(session)
    approval = UserApproval(
        user_id=1,
        live_agent_id=agent.id,
        approval_type="risk_mandate_version",
        subject_type="risk_mandate_version",
        subject_id="1",
        subject_version="1",
        content_hash="abc",
        approved_at=_now(),
        idempotency_key="approval-1",
    )
    session.add(approval)
    session.commit()

    approval.content_hash = "tampered"
    with pytest.raises(ImmutableRecordError):
        session.flush()
    session.rollback()

    approval = session.get(UserApproval, approval.id)
    session.delete(approval)
    with pytest.raises(ImmutableRecordError):
        session.flush()


# --------------------------------------------------------------------------- #
# Uniqueness and constraints
# --------------------------------------------------------------------------- #
def test_subaccount_unique_per_environment(session: Session) -> None:
    _make_live_agent(session, agent_id=1, environment="mainnet", venue_account_index=7)
    session.add(
        LiveAgent(agent_id=2, environment="mainnet", venue_account_index=7)
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()

    # Two rows with a NULL sub-account index in the same environment are fine:
    # NULLs are distinct on the composite unique index.
    session.add(LiveAgent(agent_id=3, environment="mainnet", venue_account_index=None))
    session.add(LiveAgent(agent_id=4, environment="mainnet", venue_account_index=None))
    session.commit()


def test_live_agent_agent_id_unique(session: Session) -> None:
    _make_live_agent(session, agent_id=42)
    session.add(LiveAgent(agent_id=42, environment="testnet"))
    with pytest.raises(IntegrityError):
        session.commit()


def test_mandate_decimal_fields_are_decimal(session: Session) -> None:
    agent = _make_live_agent(session)
    mandate = _make_mandate(session, agent.id)

    fetched = session.get(RiskMandateVersion, mandate.id)
    session.refresh(fetched)
    assert isinstance(fetched.max_leverage, Decimal)
    assert fetched.max_leverage == Decimal("5")
    assert isinstance(fetched.daily_loss_halt, Decimal)

    # A float for a decimal field is rejected at the domain boundary.
    with pytest.raises((TypeError, ValueError)):
        RiskMandateVersion(
            live_agent_id=agent.id,
            version_number=2,
            permitted_markets=["BTC-USD"],
            max_leverage=5.0,  # float: must be rejected
        )


def test_emergency_slippage_check_constraint(session: Session) -> None:
    agent = _make_live_agent(session)
    # emergency (10) < normal (50): CHECK max_emergency >= normal is violated.
    # Values chosen so the SQLite TEXT-affinity comparison of the canonical
    # zero-padded decimal strings orders the same as the numbers.
    _make_mandate(
        session,
        agent.id,
        normal_slippage_bps=Decimal("50"),
        max_emergency_slippage_bps=Decimal("10"),
        commit=False,
    )
    with pytest.raises(IntegrityError):
        session.commit()


def test_mandate_version_number_unique_per_agent(session: Session) -> None:
    agent = _make_live_agent(session)
    _make_mandate(session, agent.id, version_number=1)
    _make_mandate(session, agent.id, version_number=1, commit=False)
    with pytest.raises(IntegrityError):
        session.commit()
