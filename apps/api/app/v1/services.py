"""Transactional V1 foundation services.

No function in this module executes a deposit, withdrawal, fee settlement, or
trade. It only manages Phase 1 identities, immutable versions, credentials,
configuration, and paper-vault foundation records.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlmodel import Session, select

from ..config import settings
from ..models import AgentDeployment, AuditEvent, StrategyAgent
from .audit import record_audit_event
from .domain import VaultStatus, validate_transition
from .credentials import issue_credential, revoke_credential, rotate_credential
from .errors import ErrorCode, V1Error
from .idempotency import claim_idempotency, complete_idempotency
from .models import AgentApiKey, AgentVersion, User, Vault, VaultRiskLimits, VaultTransaction


RUNTIME_SCOPES = frozenset({
    "runtime:read",
    "runtime:heartbeat",
    "runtime:intents:write",
    "runtime:events:write",
})


class ActivatedVersionImmutable(ValueError):
    pass


class CompletedLedgerEntryImmutable(ValueError):
    pass


@dataclass(frozen=True)
class IssuedApiKey:
    record: AgentApiKey
    plaintext: str | None
    replayed: bool = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _dump(record: Any) -> dict[str, Any]:
    return record.model_dump(mode="json")


def _idempotent_resource(
    session: Session,
    *,
    action: str,
    request_id: str,
    resource_type: str,
) -> list[str]:
    if not request_id:
        return []
    events = session.exec(
        select(AuditEvent).where(
            AuditEvent.action == action,
            AuditEvent.request_id == request_id,
            AuditEvent.resource_type == resource_type,
            AuditEvent.outcome == "success",
        )
    ).all()
    return [event.resource_id for event in events]


def get_or_create_user(session: Session, wallet_address: str) -> User:
    user = session.exec(select(User).where(User.wallet_address == wallet_address)).first()
    if user is not None:
        return user
    user = User(wallet_address=wallet_address)
    session.add(user)
    session.flush()
    return user


def create_agent_identity(
    session: Session,
    *,
    wallet_address: str,
    name: str,
    slug: str,
    ticker: str,
    description: str,
    visibility: str,
    idempotency_key: str,
    agent_type: str = "custom",
) -> StrategyAgent:
    payload = {
        "name": name,
        "slug": slug,
        "ticker": ticker,
        "description": description,
        "visibility": visibility,
        "agent_type": agent_type,
    }
    try:
        claim = claim_idempotency(
            session,
            "wallet",
            wallet_address,
            "agents.create",
            idempotency_key,
            payload,
            use_savepoint=False,
        )
    except V1Error as error:
        if error.code != ErrorCode.IDEMPOTENCY_REPLAY:
            raise
        resource_id = error.details.get("resource_id")
        record = session.get(StrategyAgent, int(resource_id)) if resource_id else None
        if record is None or record.owner_address != wallet_address:
            raise V1Error(
                409,
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Idempotent agent resource is unavailable",
            ) from error
        return record

    try:
        if session.exec(select(StrategyAgent).where(StrategyAgent.slug == slug)).first() is not None:
            raise ValueError("agent slug already exists")
        user = get_or_create_user(session, wallet_address)
        record = StrategyAgent(
            owner_address=wallet_address,
            owner_wallet_address=wallet_address,
            owner_user_id=user.id,
            name=name,
            slug=slug,
            ticker=ticker,
            description=description,
            visibility=visibility,
            status="draft",
        )
        session.add(record)
        session.flush()
        record_audit_event(
            session,
            actor_id=wallet_address,
            action="agent.create",
            resource_type="agent",
            resource_id=record.id,
            after=_dump(record),
            request_id=idempotency_key,
        )
        complete_idempotency(
            session,
            claim,
            201,
            "agent",
            str(record.id),
            {"agent_id": record.id},
        )
        session.commit()
        session.refresh(record)
        return record
    except Exception:
        session.rollback()
        raise


def edit_agent_identity(
    session: Session,
    *,
    agent: StrategyAgent,
    changes: dict[str, Any],
    actor_id: str,
    idempotency_key: str,
) -> StrategyAgent:
    for resource_id in _idempotent_resource(
        session,
        action="agent.edit",
        request_id=idempotency_key,
        resource_type="agent",
    ):
        if int(resource_id) == agent.id:
            session.refresh(agent)
            return agent
    allowed = {"name", "slug", "ticker", "description", "avatar_url", "visibility"}
    if "slug" in changes:
        duplicate = session.exec(
            select(StrategyAgent).where(
                StrategyAgent.slug == changes["slug"],
                StrategyAgent.id != agent.id,
            )
        ).first()
        if duplicate is not None:
            raise ValueError("agent slug already exists")
    before = _dump(agent)
    for key, value in changes.items():
        if key not in allowed:
            raise ValueError(f"agent field cannot be updated: {key}")
        setattr(agent, key, value.upper() if key == "ticker" else value)
    agent.updated_at = _now()
    session.add(agent)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="agent.edit",
        resource_type="agent",
        resource_id=agent.id,
        before=before,
        after=_dump(agent),
        request_id=idempotency_key,
    )
    session.commit()
    session.refresh(agent)
    return agent


def issue_api_key(
    session: Session,
    *,
    agent: StrategyAgent,
    scopes: list[str],
    environment: str,
    actor_id: str,
    idempotency_key: str,
    deployment_id: int | None = None,
) -> IssuedApiKey:
    if deployment_id is None:
        raise ValueError("deployment_id is required for new credentials")
    deployment = session.get(AgentDeployment, deployment_id)
    if deployment is None or deployment.agent_id != agent.id:
        raise ValueError("deployment does not belong to agent")
    if deployment.environment != environment:
        raise ValueError("environment does not match deployment")
    issued = issue_credential(
        session,
        agent=agent,
        deployment=deployment,
        scopes=scopes,
        expires_at=None,
        actor_id=actor_id,
        idempotency_key=idempotency_key,
        registry=settings.pepper_registry,
        legacy_scope_version=1,
    )
    return IssuedApiKey(record=issued.record, plaintext=issued.plaintext)


def revoke_api_key(session: Session, *, key: AgentApiKey, actor_id: str) -> AgentApiKey:
    agent = session.get(StrategyAgent, key.agent_id)
    if agent is None:
        raise ValueError("agent does not exist")
    return revoke_credential(session, agent=agent, key=key, actor_id=actor_id)


def rotate_api_key(
    session: Session,
    *,
    agent: StrategyAgent,
    old_key: AgentApiKey,
    actor_id: str,
    idempotency_key: str,
) -> IssuedApiKey:
    if old_key.deployment_id is None:
        raise ValueError("legacy credential has no deployment binding")
    deployment = session.get(AgentDeployment, old_key.deployment_id)
    if deployment is None:
        raise ValueError("credential deployment does not exist")
    issued = rotate_credential(
        session,
        agent=agent,
        deployment=deployment,
        old_key=old_key,
        actor_id=actor_id,
        idempotency_key=idempotency_key,
        registry=settings.pepper_registry,
    )
    return IssuedApiKey(record=issued.record, plaintext=issued.plaintext)


def create_agent_version(
    session: Session,
    *,
    agent: StrategyAgent,
    version_number: int,
    actor_id: str,
    idempotency_key: str,
    strategy_config: dict[str, Any] | None = None,
    **values: Any,
) -> AgentVersion:
    for resource_id in _idempotent_resource(
        session,
        action="agent_version.create",
        request_id=idempotency_key,
        resource_type="agent_version",
    ):
        record = session.get(AgentVersion, int(resource_id))
        if record is not None and record.agent_id == agent.id:
            return record
    existing = session.exec(
        select(AgentVersion).where(
            AgentVersion.agent_id == agent.id,
            AgentVersion.version_number == version_number,
        )
    ).first()
    if existing is not None:
        return existing
    allowed = {
        "version_label", "strategy_type", "runtime_protocol_version", "system_prompt",
        "model_provider", "model_name", "source_commit", "source_repository", "changelog",
        "created_by",
    }
    record = AgentVersion(
        agent_id=agent.id,
        version_number=version_number,
        strategy_config=strategy_config or {},
        **{key: value for key, value in values.items() if key in allowed},
    )
    session.add(record)
    session.flush()
    record_audit_event(
        session,
        actor_id=actor_id,
        action="agent_version.create",
        resource_type="agent_version",
        resource_id=record.id,
        after=_dump(record),
        request_id=idempotency_key,
    )
    session.commit()
    session.refresh(record)
    return record


def update_agent_version(
    session: Session,
    *,
    version: AgentVersion,
    changes: dict[str, Any],
    actor_id: str,
) -> AgentVersion:
    if version.activated_at is not None:
        raise ActivatedVersionImmutable("activated agent versions are immutable")
    allowed = {
        "version_label", "strategy_type", "strategy_config", "runtime_protocol_version",
        "system_prompt", "model_provider", "model_name", "source_commit", "source_repository",
        "changelog",
    }
    before = _dump(version)
    for key, value in changes.items():
        if key not in allowed:
            raise ValueError(f"field cannot be updated: {key}")
        setattr(version, key, value)
    session.add(version)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="agent_version.edit",
        resource_type="agent_version",
        resource_id=version.id,
        before=before,
        after=_dump(version),
    )
    session.commit()
    session.refresh(version)
    return version


def activate_agent_version(
    session: Session,
    *,
    agent: StrategyAgent,
    version: AgentVersion,
    actor_id: str,
) -> AgentVersion:
    if version.agent_id != agent.id:
        raise ValueError("version does not belong to agent")
    if agent.current_version_id == version.id and version.activated_at is not None:
        return version
    before = _dump(agent)
    version.activated_at = version.activated_at or _now()
    agent.current_version_id = version.id
    if agent.status == "draft":
        agent.status = "testing"
    session.add(version)
    session.add(agent)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="agent_version.activate",
        resource_type="agent",
        resource_id=agent.id,
        before=before,
        after=_dump(agent),
    )
    session.commit()
    session.refresh(version)
    return version


def create_vault(
    session: Session,
    *,
    agent: StrategyAgent,
    name: str,
    capacity: Decimal,
    actor_id: str,
    idempotency_key: str,
) -> Vault:
    existing = session.exec(select(Vault).where(Vault.agent_id == agent.id)).first()
    if existing is not None:
        return existing
    record = Vault(agent_id=agent.id, name=name, capacity=capacity)
    session.add(record)
    session.flush()
    agent.vault_id = record.id
    session.add(agent)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="vault.create",
        resource_type="vault",
        resource_id=record.id,
        after=_dump(record),
        request_id=idempotency_key,
    )
    session.commit()
    session.refresh(record)
    return record


def transition_vault(
    session: Session,
    *,
    vault: Vault,
    target: VaultStatus,
    actor_id: str,
    idempotency_key: str,
) -> Vault:
    for resource_id in _idempotent_resource(
        session,
        action="vault.state.change",
        request_id=idempotency_key,
        resource_type="vault",
    ):
        record = session.get(Vault, int(resource_id))
        if record is not None and record.id == vault.id:
            return record
    before = _dump(vault)
    vault.status = validate_transition(VaultStatus(vault.status), target).value
    vault.updated_at = _now()
    session.add(vault)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="vault.state.change",
        resource_type="vault",
        resource_id=vault.id,
        before=before,
        after=_dump(vault),
        request_id=idempotency_key,
    )
    session.commit()
    session.refresh(vault)
    return vault


def set_vault_risk_limits(
    session: Session,
    *,
    vault: Vault,
    values: dict[str, Any],
    actor_id: str,
    idempotency_key: str,
) -> VaultRiskLimits:
    for resource_id in _idempotent_resource(
        session,
        action="vault.risk_limits.update",
        request_id=idempotency_key,
        resource_type="vault_risk_limits",
    ):
        if int(resource_id) == vault.id:
            replay = session.get(VaultRiskLimits, vault.id)
            if replay is not None:
                return replay
    record = session.get(VaultRiskLimits, vault.id)
    before = _dump(record) if record else {}
    if record is None:
        record = VaultRiskLimits(vault_id=vault.id, **values)
    else:
        for key, value in values.items():
            setattr(record, key, value)
        record.updated_at = _now()
    session.add(record)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="vault.risk_limits.update",
        resource_type="vault_risk_limits",
        resource_id=vault.id,
        before=before,
        after=_dump(record),
        request_id=idempotency_key,
    )
    session.commit()
    session.refresh(record)
    return record


def update_vault_transaction(
    session: Session,
    *,
    transaction: VaultTransaction,
    changes: dict[str, Any],
    actor_id: str,
) -> VaultTransaction:
    if transaction.status == "completed":
        raise CompletedLedgerEntryImmutable(
            "completed ledger entries are append-only; create a compensating entry"
        )
    allowed = {"status", "completed_at", "failed_at", "failure_reason", "external_reference"}
    before = _dump(transaction)
    for key, value in changes.items():
        if key not in allowed:
            raise ValueError(f"ledger field cannot be updated: {key}")
        setattr(transaction, key, value)
    session.add(transaction)
    record_audit_event(
        session,
        actor_id=actor_id,
        action="vault_transaction.update",
        resource_type="vault_transaction",
        resource_id=transaction.id,
        before=before,
        after=_dump(transaction),
    )
    session.commit()
    session.refresh(transaction)
    return transaction
