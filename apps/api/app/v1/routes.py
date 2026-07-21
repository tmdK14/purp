"""Versioned Purp V1 foundation endpoints."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlmodel import Session, select

from ..config import settings
from ..database import get_session
from ..models import AgentDeployment, StrategyAgent
from ..services.auth import Principal, require_principal, require_scope
from .domain import InvalidStateTransition
from .credentials import (
    issue_credential,
    list_credentials,
    revoke_credential,
    rotate_credential,
)
from .errors import ErrorCode, V1Error
from .feature_flags import FeatureContext, FeatureFlag, is_feature_enabled
from .feature_flags import set_feature_override
from .models import AgentApiKey, AgentVersion, Vault, VaultRiskLimits
from .schemas import (
    AgentApiKeyCreateRequest,
    AgentApiKeyCreatedOut,
    AgentApiKeyMetadataOut,
    AgentApiKeyOut,
    LegacyAgentApiKeyCreateRequest,
    AgentCreateRequest,
    AgentOut,
    AgentUpdateRequest,
    AgentVersionCreateRequest,
    AgentVersionOut,
    VaultCreateRequest,
    VaultOut,
    VaultRiskLimitsOut,
    VaultRiskLimitsRequest,
    VaultStateRequest,
    FeatureFlagOverrideOut,
    FeatureFlagOverrideRequest,
)
from .services import (
    activate_agent_version,
    create_agent_identity,
    create_agent_version,
    create_vault,
    transition_vault,
    set_vault_risk_limits,
    edit_agent_identity,
)


router = APIRouter(prefix="/v1", tags=["v1"])
admin_router = APIRouter(prefix="/v1/admin", tags=["admin"])


def _idempotency_key(value: str = Header(alias="Idempotency-Key", min_length=8, max_length=128)) -> str:
    return value


def _owned_agent(session: Session, agent_id: int, principal: Principal) -> StrategyAgent:
    agent = session.get(StrategyAgent, agent_id)
    if agent is None or (not principal.is_admin and agent.owner_address != principal.address):
        raise HTTPException(status_code=404, detail="agent not found")
    return agent


def _owned_vault(session: Session, vault_id: int, principal: Principal) -> Vault:
    vault = session.get(Vault, vault_id)
    if vault is None:
        raise HTTPException(status_code=404, detail="vault not found")
    _owned_agent(session, vault.agent_id, principal)
    return vault


def _credential_deployment(
    session: Session,
    *,
    agent: StrategyAgent,
    deployment_id: int | None,
    environment: str | None = None,
) -> AgentDeployment:
    if deployment_id is not None:
        deployment = session.get(AgentDeployment, deployment_id)
        if deployment is None or deployment.agent_id != agent.id:
            raise V1Error(404, ErrorCode.DEPLOYMENT_UNAVAILABLE, "Deployment is unavailable")
        return deployment
    candidates = list(
        session.exec(select(AgentDeployment).where(AgentDeployment.agent_id == agent.id)).all()
    )
    if environment is not None:
        candidates = [item for item in candidates if item.environment == environment]
    if len(candidates) != 1:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Exactly one matching deployment is required",
        )
    return candidates[0]


def _deprecated_key_headers(response: Response, agent_id: int) -> None:
    response.headers["Deprecation"] = "true"
    response.headers["Link"] = f'</v1/agents/{agent_id}/keys>; rel="successor-version"'
    response.headers["X-Purp-Legacy-Scope-Version"] = "1"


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
    decimals = (
        "max_leverage", "max_position_notional", "max_position_pct_nav",
        "max_total_exposure_pct_nav", "max_market_exposure_pct_nav", "max_daily_loss_pct",
        "max_drawdown_pct", "max_order_notional", "minimum_liquidity",
    )
    data = limits.model_dump()
    for field in decimals:
        data[field] = format(getattr(limits, field), "f")
    return VaultRiskLimitsOut(**data)


def _api_key_out(record: AgentApiKey, *, plaintext: str | None = None, replayed: bool = False) -> AgentApiKeyOut:
    return AgentApiKeyOut(
        id=record.id,
        agent_id=record.agent_id,
        deployment_id=record.deployment_id,
        key_prefix=record.key_prefix,
        scopes=record.scopes,
        environment=record.environment,
        expires_at=record.expires_at,
        last_used_at=record.last_used_at,
        revoked_at=record.revoked_at,
        created_at=record.created_at,
        replacement_key_id=record.replacement_key_id,
        replaced_key_id=record.replaced_key_id,
        plaintext=plaintext,
        replayed=replayed,
    )


def _credential_metadata_out(record: AgentApiKey) -> AgentApiKeyMetadataOut:
    return AgentApiKeyMetadataOut.model_validate(record)


def _credential_created_out(record: AgentApiKey, plaintext: str) -> AgentApiKeyCreatedOut:
    return AgentApiKeyCreatedOut(**_credential_metadata_out(record).model_dump(), plaintext=plaintext)


@router.post(
    "/agents",
    response_model=AgentOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a V1 agent identity",
    description="Creates a paper-first V1 agent identity. No runtime or capital permission is granted.",
)
def create_agent_endpoint(
    request: AgentCreateRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    context = FeatureContext(user_id=principal.address)
    if not is_feature_enabled(FeatureFlag.AGENT_CREATION, context, config=settings):
        raise HTTPException(status_code=404, detail="feature disabled: agent_creation_enabled")
    type_flag = FeatureFlag.CUSTOM_AGENTS if request.agent_type == "custom" else FeatureFlag.TEMPLATE_AGENTS
    if not is_feature_enabled(type_flag, context, config=settings):
        raise HTTPException(status_code=404, detail=f"feature disabled: {type_flag.value}")
    try:
        return create_agent_identity(
            session,
            wallet_address=principal.address,
            name=request.name,
            slug=request.slug,
            ticker=request.ticker.upper(),
            description=request.description,
            visibility=request.visibility,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("/agents/{agent_id}", response_model=AgentOut, summary="Edit a V1 agent identity")
def edit_agent_endpoint(
    agent_id: int,
    request: AgentUpdateRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    try:
        return edit_agent_identity(
            session,
            agent=agent,
            changes=request.model_dump(exclude_none=True),
            actor_id=principal.address,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/agents/{agent_id}/versions",
    response_model=AgentVersionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create an immutable-on-activation agent version",
)
def create_version_endpoint(
    agent_id: int,
    request: AgentVersionCreateRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    return create_agent_version(
        session,
        agent=agent,
        actor_id=principal.address,
        idempotency_key=idempotency_key,
        created_by=agent.owner_user_id,
        **request.model_dump(),
    )


@router.post(
    "/agents/{agent_id}/versions/{version_id}/activate",
    response_model=AgentVersionOut,
    summary="Activate an agent version",
)
def activate_version_endpoint(
    agent_id: int,
    version_id: int,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    del idempotency_key  # activation is naturally idempotent on the same version
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    version = session.get(AgentVersion, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="agent version not found")
    try:
        return activate_agent_version(session, agent=agent, version=version, actor_id=principal.address)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/agents/{agent_id}/keys",
    response_model=AgentApiKeyCreatedOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a deployment-bound runtime credential",
    description="Returns the fixed-format plaintext once; listings and replays contain metadata only.",
)
def create_credential_endpoint(
    agent_id: int,
    request: AgentApiKeyCreateRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    deployment = _credential_deployment(
        session, agent=agent, deployment_id=request.deployment_id
    )
    issued = issue_credential(
        session,
        agent=agent,
        deployment=deployment,
        scopes=request.scopes,
        expires_at=request.expires_at,
        actor_id=principal.address,
        idempotency_key=idempotency_key,
        registry=settings.pepper_registry,
    )
    return _credential_created_out(issued.record, issued.plaintext)


@router.get(
    "/agents/{agent_id}/keys",
    response_model=list[AgentApiKeyMetadataOut],
    summary="List runtime credential metadata",
)
def list_credentials_endpoint(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    return [_credential_metadata_out(record) for record in list_credentials(session, agent=agent)]


@router.post(
    "/agents/{agent_id}/keys/{key_id}/rotate",
    response_model=AgentApiKeyCreatedOut,
    status_code=status.HTTP_201_CREATED,
    summary="Rotate a runtime credential",
)
def rotate_credential_endpoint(
    agent_id: int,
    key_id: int,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    old_key = session.get(AgentApiKey, key_id)
    if old_key is None or old_key.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="credential not found")
    deployment = _credential_deployment(
        session,
        agent=agent,
        deployment_id=old_key.deployment_id,
        environment=old_key.environment,
    )
    issued = rotate_credential(
        session,
        agent=agent,
        deployment=deployment,
        old_key=old_key,
        actor_id=principal.address,
        idempotency_key=idempotency_key,
        registry=settings.pepper_registry,
    )
    return _credential_created_out(issued.record, issued.plaintext)


@router.post(
    "/agents/{agent_id}/keys/{key_id}/revoke",
    response_model=AgentApiKeyMetadataOut,
    summary="Revoke a runtime credential",
)
def revoke_credential_endpoint(
    agent_id: int,
    key_id: int,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    del idempotency_key  # revocation is naturally idempotent
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    key = session.get(AgentApiKey, key_id)
    if key is None or key.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="credential not found")
    return _credential_metadata_out(
        revoke_credential(session, agent=agent, key=key, actor_id=principal.address)
    )


@router.post(
    "/agents/{agent_id}/api-keys",
    response_model=AgentApiKeyOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a scoped runtime API key (deprecated)",
    deprecated=True,
)
def create_api_key_endpoint(
    agent_id: int,
    request: LegacyAgentApiKeyCreateRequest,
    response: Response,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    deployment = _credential_deployment(
        session,
        agent=agent,
        deployment_id=request.deployment_id,
        environment=request.environment,
    )
    if request.environment is not None and request.environment != deployment.environment:
        raise V1Error(
            409,
            ErrorCode.ENVIRONMENT_DENIED,
            "Legacy environment claim does not match the deployment",
        )
    issued = issue_credential(
        session,
        agent=agent,
        deployment=deployment,
        scopes=request.scopes,
        expires_at=request.expires_at,
        actor_id=principal.address,
        idempotency_key=idempotency_key,
        registry=settings.pepper_registry,
        legacy_scope_version=1,
    )
    _deprecated_key_headers(response, agent_id)
    return _api_key_out(issued.record, plaintext=issued.plaintext)


@router.post(
    "/agents/{agent_id}/api-keys/{key_id}/rotate",
    response_model=AgentApiKeyOut,
    status_code=status.HTTP_201_CREATED,
    summary="Rotate a runtime API key (deprecated)",
    deprecated=True,
)
def rotate_api_key_endpoint(
    agent_id: int,
    key_id: int,
    response: Response,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    old_key = session.get(AgentApiKey, key_id)
    if old_key is None or old_key.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="API key not found")
    deployment = _credential_deployment(
        session,
        agent=agent,
        deployment_id=old_key.deployment_id,
        environment=old_key.environment,
    )
    issued = rotate_credential(
        session,
        agent=agent,
        deployment=deployment,
        old_key=old_key,
        actor_id=principal.address,
        idempotency_key=idempotency_key,
        registry=settings.pepper_registry,
    )
    _deprecated_key_headers(response, agent_id)
    return _api_key_out(issued.record, plaintext=issued.plaintext)


@router.delete(
    "/agents/{agent_id}/api-keys/{key_id}",
    response_model=AgentApiKeyOut,
    summary="Revoke a runtime API key (deprecated)",
    deprecated=True,
)
def revoke_api_key_endpoint(
    agent_id: int,
    key_id: int,
    response: Response,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    del idempotency_key
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    key = session.get(AgentApiKey, key_id)
    if key is None or key.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="API key not found")
    _deprecated_key_headers(response, agent_id)
    return _api_key_out(
        revoke_credential(session, agent=agent, key=key, actor_id=principal.address)
    )


@router.post(
    "/agents/{agent_id}/vaults",
    response_model=VaultOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create the agent's one V1 paper vault",
    description="Creates accounting configuration only; Phase 1 performs no deposits, withdrawals, fees, or paper execution.",
)
def create_vault_endpoint(
    agent_id: int,
    request: VaultCreateRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    try:
        capacity = Decimal(request.capacity)
    except InvalidOperation as exc:
        raise HTTPException(status_code=422, detail="capacity must be a decimal string") from exc
    if capacity < 0:
        raise HTTPException(status_code=422, detail="capacity must be nonnegative")
    return _vault_out(create_vault(
        session,
        agent=agent,
        name=request.name,
        capacity=capacity,
        actor_id=principal.address,
        idempotency_key=idempotency_key,
    ))


@router.get("/vaults/{vault_id}", response_model=VaultOut, summary="Read a V1 paper vault")
def get_vault_endpoint(
    vault_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    return _vault_out(_owned_vault(session, vault_id, principal))


@router.post("/vaults/{vault_id}/state", response_model=VaultOut, summary="Transition a V1 vault state")
def transition_vault_endpoint(
    vault_id: int,
    request: VaultStateRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    vault = _owned_vault(session, vault_id, principal)
    try:
        return _vault_out(transition_vault(
            session,
            vault=vault,
            target=request.status,
            actor_id=principal.address,
            idempotency_key=idempotency_key,
        ))
    except InvalidStateTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.put(
    "/vaults/{vault_id}/risk-limits",
    response_model=VaultRiskLimitsOut,
    summary="Create or replace platform-owned vault risk limits",
)
def set_vault_risk_limits_endpoint(
    vault_id: int,
    request: VaultRiskLimitsRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    vault = _owned_vault(session, vault_id, principal)
    data = request.model_dump()
    decimal_fields = (
        "max_leverage", "max_position_notional", "max_position_pct_nav",
        "max_total_exposure_pct_nav", "max_market_exposure_pct_nav", "max_daily_loss_pct",
        "max_drawdown_pct", "max_order_notional", "minimum_liquidity",
    )
    for field in decimal_fields:
        data[field] = Decimal(data[field])
        if data[field] < 0:
            raise HTTPException(status_code=422, detail=f"{field} must be nonnegative")
    record = set_vault_risk_limits(
        session,
        vault=vault,
        values=data,
        actor_id=principal.address,
        idempotency_key=idempotency_key,
    )
    return _risk_limits_out(record)


@admin_router.put(
    "/feature-flags",
    response_model=FeatureFlagOverrideOut,
    summary="Create or replace a feature-flag override",
    description="Administrative backend override. Every change is idempotent and audited.",
)
def feature_flag_override_endpoint(
    request: FeatureFlagOverrideRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="admin access required")
    try:
        return set_feature_override(
            session,
            flag=request.flag,
            subject_type=request.subject_type,
            subject_id=request.subject_id,
            enabled=request.enabled,
            actor_id=principal.address,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
