from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select

from app.config import settings
from app.models import AgentDeployment, AuditEvent, StrategyAgent
from app.v1.errors import ErrorCode, V1Error
from app.v1.models import AgentApiKey, AgentVersion, User, Vault, VaultTransaction
from app.v1.services import (
    ActivatedVersionImmutable,
    CompletedLedgerEntryImmutable,
    activate_agent_version,
    create_agent_version,
    create_vault,
    issue_api_key,
    revoke_api_key,
    rotate_api_key,
    update_agent_version,
    update_vault_transaction,
)


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as value:
        yield value


@pytest.fixture
def agent(session):
    user = User(wallet_address="0x" + "a" * 40)
    session.add(user)
    session.flush()
    value = StrategyAgent(
        owner_address=user.wallet_address,
        owner_wallet_address=user.wallet_address,
        owner_user_id=user.id,
        name="Risk Cat",
    )
    session.add(value)
    session.commit()
    session.refresh(value)
    return value


@pytest.fixture(autouse=True)
def credential_pepper(monkeypatch):
    monkeypatch.setattr(settings, "agent_key_pepper", "phase1-adapter-test-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")


@pytest.fixture
def deployment(session, agent):
    version = AgentVersion(
        agent_id=agent.id,
        version_number=1,
        activated_at=datetime.now(timezone.utc),
    )
    session.add(version)
    session.flush()
    agent.current_version_id = version.id
    value = AgentDeployment(
        agent_id=agent.id,
        route_version_id=1,
        agent_version_id=version.id,
        spec_hash="phase1-adapter",
        owner_address=agent.owner_address,
        idempotency_key="phase1-adapter-deployment",
        environment="restricted_live",
        mode="restricted_live",
        status="running",
    )
    session.add(agent)
    session.add(value)
    session.commit()
    session.refresh(value)
    return value


def test_api_key_plaintext_is_returned_once_and_never_persisted(session, agent, deployment):
    issued = issue_api_key(
        session,
        agent=agent,
        scopes=["runtime:intents:write", "runtime:heartbeat"],
        environment="restricted_live",
        actor_id=agent.owner_address,
        idempotency_key="key-create-1",
        deployment_id=deployment.id,
    )
    assert issued.plaintext.startswith("purp_")

    record = session.get(AgentApiKey, issued.record.id)
    serialized = " ".join(str(value) for value in record.model_dump().values())
    assert issued.plaintext not in serialized
    assert record.key_hash not in issued.plaintext

    with pytest.raises(V1Error) as replay:
        issue_api_key(
            session,
            agent=agent,
            scopes=["runtime:intents:write", "runtime:heartbeat"],
            environment="restricted_live",
            actor_id=agent.owner_address,
            idempotency_key="key-create-1",
            deployment_id=deployment.id,
        )
    assert replay.value.code == ErrorCode.IDEMPOTENCY_REPLAY


def test_agent_api_key_rejects_privileged_scopes(session, agent, deployment):
    with pytest.raises(V1Error) as exc:
        issue_api_key(
            session,
            agent=agent,
            scopes=["withdrawals:write"],
            environment="restricted_live",
            actor_id=agent.owner_address,
            idempotency_key="key-create-2",
            deployment_id=deployment.id,
        )
    assert exc.value.code == ErrorCode.SCOPE_DENIED


def test_activated_agent_versions_are_immutable(session, agent):
    version = create_agent_version(
        session,
        agent=agent,
        version_number=1,
        actor_id=agent.owner_address,
        idempotency_key="version-1",
        strategy_config={"market": "BTC"},
    )
    activate_agent_version(session, agent=agent, version=version, actor_id=agent.owner_address)

    with pytest.raises(ActivatedVersionImmutable):
        update_agent_version(
            session,
            version=version,
            changes={"version_label": "changed"},
            actor_id=agent.owner_address,
        )


def test_vault_creation_is_idempotent_and_audited(session, agent):
    first = create_vault(
        session,
        agent=agent,
        name="Risk Cat Vault",
        capacity=Decimal("100000.00"),
        actor_id=agent.owner_address,
        idempotency_key="vault-create-1",
    )
    second = create_vault(
        session,
        agent=agent,
        name="Risk Cat Vault",
        capacity=Decimal("100000.00"),
        actor_id=agent.owner_address,
        idempotency_key="vault-create-1",
    )
    assert first.id == second.id
    assert len(session.exec(select(Vault)).all()) == 1
    assert session.exec(
        select(AuditEvent).where(AuditEvent.action == "vault.create")
    ).first() is not None


def test_completed_ledger_entry_cannot_be_edited(session, agent):
    vault = create_vault(
        session,
        agent=agent,
        name="Immutable Vault",
        capacity=Decimal("100"),
        actor_id=agent.owner_address,
        idempotency_key="vault-create-2",
    )
    transaction = VaultTransaction(
        vault_id=vault.id,
        user_id=agent.owner_user_id,
        transaction_type="deposit",
        status="completed",
        idempotency_key="deposit-1",
        asset_amount=Decimal("10"),
        share_amount=Decimal("10"),
        share_price=Decimal("1"),
        completed_at=datetime.now(timezone.utc),
    )
    session.add(transaction)
    session.commit()

    with pytest.raises(CompletedLedgerEntryImmutable):
        update_vault_transaction(
            session,
            transaction=transaction,
            changes={"asset_amount": Decimal("11")},
            actor_id=agent.owner_address,
        )


def test_key_revoke_writes_an_audit_event(session, agent, deployment):
    issued = issue_api_key(
        session,
        agent=agent,
        scopes=["runtime:read"],
        environment="restricted_live",
        actor_id=agent.owner_address,
        idempotency_key="key-create-3",
        deployment_id=deployment.id,
    )
    revoke_api_key(session, key=issued.record, actor_id=agent.owner_address)
    assert issued.record.revoked_at is not None
    assert session.exec(
        select(AuditEvent).where(AuditEvent.action == "api_key.revoke")
    ).first() is not None


def test_key_rotation_revokes_old_key_and_is_audited(session, agent, deployment):
    original = issue_api_key(
        session,
        agent=agent,
        scopes=["runtime:read"],
        environment="restricted_live",
        actor_id=agent.owner_address,
        idempotency_key="key-create-4",
        deployment_id=deployment.id,
    ).record
    rotated = rotate_api_key(
        session,
        agent=agent,
        old_key=original,
        actor_id=agent.owner_address,
        idempotency_key="key-rotate-1",
    )
    assert rotated.plaintext is not None
    assert rotated.record.id != original.id
    assert original.revoked_at is not None
    assert session.exec(
        select(AuditEvent).where(AuditEvent.action == "api_key.rotate")
    ).first() is not None
