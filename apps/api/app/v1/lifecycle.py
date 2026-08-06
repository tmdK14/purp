"""Transactional owner-facing agent lifecycle operations."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import update
from sqlmodel import Session, select

from ..models import AgentDeployment, StrategyAgent
from ..services.agent_risk import (
    HARD_MAX_GROSS_EXPOSURE,
    HARD_MAX_LEVERAGE,
    HARD_MAX_POSITION_FRACTION,
)
from ..services.auth import Principal
from .audit import record_audit_event
from .domain import DeploymentStatus, validate_transition
from .errors import ErrorCode, V1Error
from .idempotency import claim_idempotency, complete_idempotency
from .models import AgentApiKey, AgentVersion, User, Vault, VaultRiskLimits
from .schemas import (
    AgentAggregateCreateRequest,
    AgentAggregateOut,
    AgentOut,
    AgentUpdateRequest,
    AgentVersionCreateRequest,
    AgentVersionOut,
    DeploymentOut,
    DraftDeploymentCreate,
    VaultOut,
    VaultRiskLimitsOut,
)
from .services import get_or_create_user


HARD_MAX_DAILY_LOSS_PCT = Decimal("0.25")
HARD_MAX_DRAWDOWN_PCT = Decimal("0.50")


class LifecycleValidationError(ValueError):
    """A caller-controlled lifecycle payload violates a platform invariant."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _dump(record: Any) -> dict[str, Any]:
    return record.model_dump(mode="json")


def _vault_out(vault: Vault) -> VaultOut:
    return VaultOut(
        id=vault.id,
        agent_id=vault.agent_id,
        name=vault.name,
        base_asset=vault.base_asset,
        mode=vault.mode,
        status=vault.status,
        capacity=format(vault.capacity, "f"),
        minimum_deposit=format(vault.minimum_deposit, "f"),
        maximum_deposit_per_user=format(vault.maximum_deposit_per_user, "f"),
        total_shares=format(vault.total_shares, "f"),
        gross_asset_value=format(vault.gross_asset_value, "f"),
        net_asset_value=format(vault.net_asset_value, "f"),
        share_price=format(vault.share_price, "f"),
        high_water_mark=format(vault.high_water_mark, "f"),
        performance_fee_bps=vault.performance_fee_bps,
        protocol_fee_share_bps=vault.protocol_fee_share_bps,
        deposits_enabled=vault.deposits_enabled,
        withdrawals_enabled=vault.withdrawals_enabled,
        created_at=vault.created_at,
        updated_at=vault.updated_at,
    )


def _risk_limits_out(limits: VaultRiskLimits) -> VaultRiskLimitsOut:
    data = limits.model_dump()
    for field in (
        "max_leverage",
        "max_position_notional",
        "max_position_pct_nav",
        "max_total_exposure_pct_nav",
        "max_market_exposure_pct_nav",
        "max_daily_loss_pct",
        "max_drawdown_pct",
        "max_order_notional",
        "minimum_liquidity",
    ):
        data[field] = format(getattr(limits, field), "f")
    return VaultRiskLimitsOut(**data)


def _aggregate_out(
    agent: StrategyAgent,
    version: AgentVersion,
    vault: Vault,
    limits: VaultRiskLimits,
    deployment: AgentDeployment,
) -> AgentAggregateOut:
    return AgentAggregateOut(
        agent=AgentOut.model_validate(agent),
        version=AgentVersionOut.model_validate(version),
        vault=_vault_out(vault),
        risk_limits=_risk_limits_out(limits),
        deployment=DeploymentOut.model_validate(deployment),
    )


def _decimal_risk_values(request: AgentAggregateCreateRequest) -> dict[str, Any]:
    values = request.risk_limits.model_dump()
    decimal_fields = (
        "max_leverage",
        "max_position_notional",
        "max_position_pct_nav",
        "max_total_exposure_pct_nav",
        "max_market_exposure_pct_nav",
        "max_daily_loss_pct",
        "max_drawdown_pct",
        "max_order_notional",
        "minimum_liquidity",
    )
    for field in decimal_fields:
        values[field] = Decimal(values[field])
        if values[field] < 0:
            raise LifecycleValidationError(f"{field} must be nonnegative")

    maxima = {
        "max_leverage": Decimal(str(HARD_MAX_LEVERAGE)),
        "max_position_pct_nav": Decimal(str(HARD_MAX_POSITION_FRACTION)),
        "max_total_exposure_pct_nav": Decimal(str(HARD_MAX_GROSS_EXPOSURE)),
        "max_market_exposure_pct_nav": Decimal(str(HARD_MAX_POSITION_FRACTION)),
        "max_daily_loss_pct": HARD_MAX_DAILY_LOSS_PCT,
        "max_drawdown_pct": HARD_MAX_DRAWDOWN_PCT,
    }
    for field, maximum in maxima.items():
        if values[field] > maximum:
            raise LifecycleValidationError(
                f"{field} exceeds the platform maximum of {format(maximum, 'f')}"
            )
    return values


def _validate_identity(session: Session, request: AgentAggregateCreateRequest) -> None:
    if request.identity.agent_type not in {"custom", "template"}:
        raise LifecycleValidationError("unsupported agent type")
    duplicate = session.exec(
        select(StrategyAgent).where(StrategyAgent.slug == request.identity.slug)
    ).first()
    if duplicate is not None:
        raise LifecycleValidationError("agent slug already exists")


def create_agent_aggregate(
    session: Session,
    principal: Principal,
    request: AgentAggregateCreateRequest,
    idempotency_key: str,
) -> AgentAggregateOut:
    """Create the complete agent aggregate in one commit.

    The vault and deployment are created in the ``restricted_live`` live-testnet
    vocabulary, but always disabled at rest: the vault starts ``draft`` and the
    deployment ``pending``. Neither can execute until venue readiness passes
    (see ``execution/interface.py``); creation grants no capital or runtime
    permission and never a simulated (paper/shadow) mode.
    """
    try:
        claim = claim_idempotency(
            session,
            "wallet",
            principal.address,
            "agents.create",
            idempotency_key,
            request.model_dump(mode="json"),
            use_savepoint=False,
        )
        _validate_identity(session, request)
        risk_values = _decimal_risk_values(request)
        vault_capacity = Decimal(request.vault.capacity)
        if vault_capacity < 0:
            raise LifecycleValidationError("vault capacity must be nonnegative")
        user = get_or_create_user(session, principal.address)
        # Plan 7 Phase 2: a service principal must not create a public marketplace
        # agent through the human endpoint (defense in depth atop auth, which
        # already refuses service principals a session).
        if request.identity.visibility == "public" and getattr(
            user, "is_service_principal", False
        ):
            raise LifecycleValidationError(
                "service principals cannot create public marketplace agents"
            )
        published_at = _now() if request.identity.visibility == "public" else None
        agent = StrategyAgent(
            owner_address=principal.address,
            owner_wallet_address=principal.address,
            owner_user_id=user.id,
            name=request.identity.name,
            slug=request.identity.slug,
            ticker=request.identity.ticker.upper(),
            description=request.identity.description,
            visibility=request.identity.visibility,
            status="draft",
            published_at=published_at,
        )
        session.add(agent)
        session.flush()

        version_values = request.version.model_dump()
        version = AgentVersion(
            agent_id=agent.id,
            created_by=user.id,
            **version_values,
        )
        vault = Vault(
            agent_id=agent.id,
            name=request.vault.name,
            base_asset=request.vault.base_asset,
            capacity=vault_capacity,
            mode="restricted_live",
            status="draft",
        )
        session.add_all([version, vault])
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)

        limits = VaultRiskLimits(vault_id=vault.id, **risk_values)
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash=request.deployment.spec_hash,
            owner_address=principal.address,
            idempotency_key=idempotency_key,
            mode="restricted_live",
            environment="restricted_live",
            status="pending",
            started_at=None,
        )
        session.add_all([limits, deployment])
        session.flush()
        resources = (
            ("agent.create", "agent", agent),
            ("agent_version.create", "agent_version", version),
            ("vault.create", "vault", vault),
            ("vault.risk_limits.update", "vault_risk_limits", limits),
            ("deployment.create", "deployment", deployment),
        )
        for action, resource_type, record in resources:
            resource_id = record.vault_id if isinstance(record, VaultRiskLimits) else record.id
            record_audit_event(
                session,
                actor_id=principal.address,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                after=_dump(record),
                request_id=idempotency_key,
            )
        complete_idempotency(
            session,
            claim,
            201,
            "agent",
            str(agent.id),
            {"agent_id": agent.id, "deployment_id": deployment.id},
        )
        session.commit()
        for record in (agent, version, vault, limits, deployment):
            session.refresh(record)
        return _aggregate_out(agent, version, vault, limits, deployment)
    except Exception:
        session.rollback()
        raise


def edit_agent(
    session: Session,
    principal: Principal,
    agent: StrategyAgent,
    request: AgentUpdateRequest,
    idempotency_key: str,
) -> StrategyAgent:
    payload = request.model_dump(exclude_none=True, mode="json")
    try:
        claim = claim_idempotency(
            session, "wallet", principal.address, "agents.edit", idempotency_key, payload,
            use_savepoint=False,
        )
        if "slug" in payload:
            duplicate = session.exec(
                select(StrategyAgent).where(
                    StrategyAgent.slug == payload["slug"], StrategyAgent.id != agent.id
                )
            ).first()
            if duplicate is not None:
                raise LifecycleValidationError("agent slug already exists")
        # Plan 7 Phase 2: an archived agent cannot be made public without first
        # being restored (fail closed — never silently republish a dead agent).
        if payload.get("visibility") == "public" and agent.status == "archived":
            raise LifecycleValidationError(
                "archived agent cannot be made public; restore it first"
            )
        before = _dump(agent)
        for field, value in payload.items():
            setattr(agent, field, value.upper() if field == "ticker" else value)
        if payload.get("visibility") == "public" and agent.published_at is None:
            agent.published_at = _now()
        elif payload.get("visibility") != "public" and "visibility" in payload:
            agent.published_at = None
        agent.updated_at = _now()
        session.add(agent)
        record_audit_event(
            session,
            actor_id=principal.address,
            action="agent.edit",
            resource_type="agent",
            resource_id=agent.id,
            before=before,
            after=_dump(agent),
            request_id=idempotency_key,
        )
        complete_idempotency(session, claim, 200, "agent", str(agent.id), {"agent_id": agent.id})
        session.commit()
        session.refresh(agent)
        return agent
    except Exception:
        session.rollback()
        raise


def create_version(
    session: Session,
    principal: Principal,
    agent: StrategyAgent,
    request: AgentVersionCreateRequest,
    idempotency_key: str,
) -> AgentVersion:
    payload = request.model_dump(mode="json")
    try:
        claim = claim_idempotency(
            session,
            "wallet",
            principal.address,
            f"agents.{agent.id}.versions.create",
            idempotency_key,
            payload,
            use_savepoint=False,
        )
        existing = session.exec(
            select(AgentVersion).where(
                AgentVersion.agent_id == agent.id,
                AgentVersion.version_number == request.version_number,
            )
        ).first()
        if existing is not None:
            message = (
                "activated agent versions are immutable"
                if existing.activated_at is not None
                else "agent version number already exists"
            )
            raise LifecycleValidationError(message)
        version = AgentVersion(
            agent_id=agent.id,
            created_by=agent.owner_user_id,
            **request.model_dump(),
        )
        session.add(version)
        session.flush()
        record_audit_event(
            session,
            actor_id=principal.address,
            action="agent_version.create",
            resource_type="agent_version",
            resource_id=version.id,
            after=_dump(version),
            request_id=idempotency_key,
        )
        complete_idempotency(
            session, claim, 201, "agent_version", str(version.id), {"version_id": version.id}
        )
        session.commit()
        session.refresh(version)
        return version
    except Exception:
        session.rollback()
        raise


def activate_version(
    session: Session,
    principal: Principal,
    agent: StrategyAgent,
    version: AgentVersion,
    idempotency_key: str,
) -> AgentVersion:
    try:
        claim = claim_idempotency(
            session,
            "wallet",
            principal.address,
            f"agents.{agent.id}.versions.activate",
            idempotency_key,
            {"version_id": version.id},
            use_savepoint=False,
        )
        if version.agent_id != agent.id:
            raise LifecycleValidationError("version does not belong to agent")
        before = _dump(agent)
        version.activated_at = version.activated_at or _now()
        agent.current_version_id = version.id
        if agent.status == "draft":
            agent.status = "testing"
        agent.updated_at = _now()
        session.add_all([agent, version])
        record_audit_event(
            session,
            actor_id=principal.address,
            action="agent_version.activate",
            resource_type="agent",
            resource_id=agent.id,
            before=before,
            after=_dump(agent),
            request_id=idempotency_key,
        )
        complete_idempotency(
            session, claim, 200, "agent_version", str(version.id), {"version_id": version.id}
        )
        session.commit()
        session.refresh(version)
        return version
    except Exception:
        session.rollback()
        raise


def create_deployment(
    session: Session,
    principal: Principal,
    agent: StrategyAgent,
    request: DraftDeploymentCreate,
    idempotency_key: str,
) -> AgentDeployment:
    payload = request.model_dump(mode="json")
    try:
        claim = claim_idempotency(
            session,
            "wallet",
            principal.address,
            f"agents.{agent.id}.deployments.create",
            idempotency_key,
            payload,
            use_savepoint=False,
        )
        # Serialize deployment replacement per agent. Different idempotency
        # keys may race, but the lock makes the later transaction observe and
        # supersede the earlier one instead of leaving two authoritative
        # runtimes for one environment.
        locked_agent = session.exec(
            select(StrategyAgent)
            .where(StrategyAgent.id == agent.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()
        version_id = (
            locked_agent.current_version_id
            if request.agent_version_id is None
            else request.agent_version_id
        )
        version = session.get(AgentVersion, version_id) if version_id is not None else None
        if version is None or version.agent_id != locked_agent.id:
            raise LifecycleValidationError("agent version is unavailable")
        now = _now()
        superseded = list(
            session.exec(
                select(AgentDeployment)
                .where(
                    AgentDeployment.agent_id == locked_agent.id,
                    AgentDeployment.environment == request.environment,
                    AgentDeployment.status.notin_(("stopped", "killed", "failed")),
                )
                .with_for_update()
            ).all()
        )
        for previous in superseded:
            before = _dump(previous)
            previous.status = "stopped"
            previous.status_reason = "Superseded by a newer deployment."
            previous.state_version += 1
            previous.stopped_at = now
            previous.updated_at = now
            session.add(previous)
            session.exec(
                update(AgentApiKey)
                .where(
                    AgentApiKey.deployment_id == previous.id,
                    AgentApiKey.revoked_at.is_(None),
                )
                .values(revoked_at=now)
                .execution_options(synchronize_session=False)
            )
            record_audit_event(
                session,
                actor_id=principal.address,
                action="deployment.supersede",
                resource_type="deployment",
                resource_id=previous.id,
                before=before,
                after=_dump(previous),
                request_id=idempotency_key,
            )
        deployment = AgentDeployment(
            agent_id=locked_agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash=request.spec_hash,
            owner_address=locked_agent.owner_address,
            idempotency_key=idempotency_key,
            # Must match the environment the supersession query filtered on
            # above; hardcoding a value here would leave two active deployments
            # the day a second environment is accepted. `mode` stays an
            # independent field: it is the live-execution gate (see
            # readiness.py and runtime_telemetry.py, which require mode AND
            # environment to be "restricted_live" as two separate facts).
            # Deriving one from the other would collapse that pair, so each
            # Literal must be widened deliberately.
            mode=request.mode,
            environment=request.environment,
            status="pending",
            started_at=None,
        )
        session.add(deployment)
        session.flush()
        record_audit_event(
            session,
            actor_id=principal.address,
            action="deployment.create",
            resource_type="deployment",
            resource_id=deployment.id,
            after=_dump(deployment),
            request_id=idempotency_key,
        )
        complete_idempotency(
            session, claim, 201, "deployment", str(deployment.id), {"deployment_id": deployment.id}
        )
        session.commit()
        session.refresh(deployment)
        return deployment
    except Exception:
        session.rollback()
        raise


def transition_owner_deployment(
    session: Session,
    principal: Principal,
    agent: StrategyAgent,
    *,
    action: str,
    idempotency_key: str,
) -> AgentDeployment:
    target = DeploymentStatus.PAUSED if action == "pause" else DeploymentStatus.STARTING
    allowed = (
        {DeploymentStatus.RUNNING, DeploymentStatus.DEGRADED, DeploymentStatus.DISCONNECTED}
        if action == "pause"
        else {DeploymentStatus.PAUSED}
    )
    try:
        claim = claim_idempotency(
            session,
            "wallet",
            principal.address,
            f"agents.{agent.id}.{action}",
            idempotency_key,
            {},
            use_savepoint=False,
        )
        session.exec(
            select(StrategyAgent)
            .where(StrategyAgent.id == agent.id)
            .with_for_update()
        ).one()
        deployments = session.exec(
            select(AgentDeployment)
            .where(AgentDeployment.agent_id == agent.id)
            .order_by(AgentDeployment.created_at.desc(), AgentDeployment.id.desc())
            .with_for_update()
        ).all()
        allowed_values = {state.value for state in allowed}
        deployment = next(
            (item for item in deployments if item.status in allowed_values), None
        )
        if deployment is None:
            raise LifecycleValidationError(f"agent has no deployment that can {action}")
        before = _dump(deployment)
        deployment.status = validate_transition(DeploymentStatus(deployment.status), target).value
        deployment.status_reason = f"{action.title()}d by the owner."
        deployment.state_version += 1
        deployment.updated_at = _now()
        agent.status = "paused" if action == "pause" else "testing"
        agent.updated_at = _now()
        session.add_all([agent, deployment])
        record_audit_event(
            session,
            actor_id=principal.address,
            action=f"deployment.{action}",
            resource_type="deployment",
            resource_id=deployment.id,
            before=before,
            after=_dump(deployment),
            request_id=idempotency_key,
        )
        complete_idempotency(
            session, claim, 200, "deployment", str(deployment.id), {"deployment_id": deployment.id}
        )
        session.commit()
        session.refresh(deployment)
        return deployment
    except Exception:
        session.rollback()
        raise


def lifecycle_conflict(error: LifecycleValidationError) -> V1Error:
    return V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, str(error))
