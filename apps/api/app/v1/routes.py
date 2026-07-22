"""Versioned Purp V1 foundation endpoints."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from ..config import settings
from ..database import engine, get_session
from ..models import AgentDeployment, StrategyAgent, UserSession
from ..services.auth import (
    Principal,
    _hash,
    require_principal,
    require_scope,
    require_wallet_principal,
)
from .domain import InvalidStateTransition
from .compatibility import evaluate_compatibility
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
from .models import ReadinessRun
from .readiness import readiness_run_out
from .redaction import contains_secret
from .sse import (
    STREAM_TICKET_TTL_SECONDS,
    consume_stream_ticket,
    mint_stream_ticket_record,
    stream_agent_events,
)
from .lifecycle import (
    LifecycleValidationError,
    activate_version,
    create_agent_aggregate,
    create_deployment,
    create_version,
    edit_agent,
    lifecycle_conflict,
    transition_owner_deployment,
)
from .schemas import (
    AgentAggregateCreateRequest,
    AgentAggregateOut,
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
    DeploymentOut,
    DeveloperRuntimeProjectionOut,
    DraftDeploymentCreate,
    VaultCreateRequest,
    VaultOut,
    VaultRiskLimitsOut,
    VaultRiskLimitsRequest,
    VaultStateRequest,
    FeatureFlagOverrideOut,
    FeatureFlagOverrideRequest,
    ReadinessRunOut,
    StreamTicketOut,
)
from .services import (
    create_agent_identity,
    create_vault,
    transition_vault,
    set_vault_risk_limits,
)


router = APIRouter(prefix="/v1", tags=["v1"])
admin_router = APIRouter(prefix="/v1/admin", tags=["admin"])


def _stream_engine() -> Engine:
    """Return the engine without creating a request-lifetime DB session."""
    return engine


def _idempotency_key(value: str = Header(alias="Idempotency-Key", min_length=8, max_length=128)) -> str:
    if contains_secret(value):
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Idempotency key contains secret-shaped data",
        )
    return value


def _optional_principal(
    authorization: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> Principal | None:
    if settings.admin_token and x_admin_token == settings.admin_token:
        return Principal(address="admin", scopes=frozenset({"*"}), is_admin=True)
    if authorization is None:
        return None
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="invalid or expired session")
    raw = authorization.split(" ", 1)[1].strip()
    record = session.exec(select(UserSession).where(UserSession.token_hash == _hash(raw))).first()
    now = datetime.now(timezone.utc)
    expires_at = record.expires_at if record is not None else now
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if record is None or record.revoked_at is not None or expires_at <= now:
        raise HTTPException(status_code=401, detail="invalid or expired session")
    return Principal(
        address=record.address,
        scopes=frozenset(scope for scope in record.scopes.split(",") if scope),
        session_id=record.id,
    )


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
    response_model=AgentAggregateOut | AgentOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a V1 agent identity",
    description="Creates a paper-first V1 agent identity. No runtime or capital permission is granted.",
)
def create_agent_endpoint(
    request: AgentAggregateCreateRequest | AgentCreateRequest,
    principal: Principal = Depends(require_wallet_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    context = FeatureContext(user_id=principal.address)
    if not is_feature_enabled(FeatureFlag.AGENT_CREATION, context, config=settings):
        raise HTTPException(status_code=404, detail="feature disabled: agent_creation_enabled")
    identity = request.identity if isinstance(request, AgentAggregateCreateRequest) else request
    type_flag = FeatureFlag.CUSTOM_AGENTS if identity.agent_type == "custom" else FeatureFlag.TEMPLATE_AGENTS
    if not is_feature_enabled(type_flag, context, config=settings):
        raise HTTPException(status_code=404, detail=f"feature disabled: {type_flag.value}")
    if isinstance(request, AgentAggregateCreateRequest):
        try:
            return create_agent_aggregate(session, principal, request, idempotency_key)
        except LifecycleValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        return create_agent_identity(
            session,
            wallet_address=principal.address,
            name=request.name,
            slug=request.slug,
            ticker=request.ticker.upper(),
            description=request.description,
            visibility=request.visibility,
            agent_type=request.agent_type,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/agents/{agent_id}", response_model=AgentOut, summary="Read an agent identity")
def get_agent_endpoint(
    agent_id: int,
    principal: Principal | None = Depends(_optional_principal),
    session: Session = Depends(get_session),
):
    agent = session.get(StrategyAgent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    manages = principal is not None and (
        principal.is_admin or agent.owner_address == principal.address
    )
    if not manages and not (agent.visibility == "public" and agent.published_at is not None):
        raise HTTPException(status_code=404, detail="agent not found")
    return agent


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
        return edit_agent(session, principal, agent, request, idempotency_key)
    except LifecycleValidationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/agents/{agent_id}/versions",
    response_model=list[AgentVersionOut],
    summary="List an agent's immutable versions",
)
def list_versions_endpoint(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    return session.exec(
        select(AgentVersion)
        .where(AgentVersion.agent_id == agent.id)
        .order_by(AgentVersion.version_number)
    ).all()


@router.get(
    "/agents/{agent_id}/developer-runtime",
    response_model=DeveloperRuntimeProjectionOut,
    summary="Read the backend-attested custom-runtime setup projection",
)
def get_developer_runtime_projection_endpoint(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    if agent.current_version_id is None or agent.vault_id is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "An activated version and vault are required for runtime setup",
        )
    version = session.get(AgentVersion, agent.current_version_id)
    limits = session.get(VaultRiskLimits, agent.vault_id)
    deployment = session.exec(
        select(AgentDeployment)
        .where(
            AgentDeployment.agent_id == agent.id,
            AgentDeployment.agent_version_id == agent.current_version_id,
            AgentDeployment.status.notin_(("stopped", "killed", "failed")),
        )
        .order_by(AgentDeployment.id.desc())
    ).first()
    if version is None or limits is None or deployment is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Runtime setup projection is incomplete",
        )
    sdk_version = "0.2.0"
    return DeveloperRuntimeProjectionOut(
        version=AgentVersionOut.model_validate(version),
        deployment=DeploymentOut.model_validate(deployment),
        risk_limits=_risk_limits_out(limits),
        protocol_version=version.runtime_protocol_version,
        sdk_version=sdk_version,
        compatibility=evaluate_compatibility(
            version.runtime_protocol_version, sdk_version
        ),
        agent_version_number=version.version_number,
    )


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
    try:
        return create_version(session, principal, agent, request, idempotency_key)
    except LifecycleValidationError as exc:
        raise lifecycle_conflict(exc) from exc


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
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    version = session.get(AgentVersion, version_id)
    if version is None or version.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="agent version not found")
    try:
        return activate_version(session, principal, agent, version, idempotency_key)
    except LifecycleValidationError as exc:
        raise lifecycle_conflict(exc) from exc


@router.get(
    "/agents/{agent_id}/deployments",
    response_model=list[DeploymentOut],
    summary="List an agent's deployments",
)
def list_deployments_endpoint(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    return session.exec(
        select(AgentDeployment)
        .where(AgentDeployment.agent_id == agent.id)
        .order_by(AgentDeployment.created_at, AgentDeployment.id)
    ).all()


@router.post(
    "/agents/{agent_id}/deployments",
    response_model=DeploymentOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a version-bound draft deployment",
)
def create_deployment_endpoint(
    agent_id: int,
    request: DraftDeploymentCreate,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    try:
        return create_deployment(session, principal, agent, request, idempotency_key)
    except LifecycleValidationError as exc:
        raise lifecycle_conflict(exc) from exc


def _owner_deployment_transition(
    agent_id: int,
    action: str,
    principal: Principal,
    idempotency_key: str,
    session: Session,
) -> AgentDeployment:
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    try:
        return transition_owner_deployment(
            session, principal, agent, action=action, idempotency_key=idempotency_key
        )
    except LifecycleValidationError as exc:
        raise lifecycle_conflict(exc) from exc


@router.post("/agents/{agent_id}/pause", response_model=DeploymentOut)
def pause_agent_endpoint(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    return _owner_deployment_transition(agent_id, "pause", principal, idempotency_key, session)


@router.post("/agents/{agent_id}/resume", response_model=DeploymentOut)
def resume_agent_endpoint(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    return _owner_deployment_transition(agent_id, "resume", principal, idempotency_key, session)


@router.get(
    "/agents/{agent_id}/readiness-runs",
    response_model=list[ReadinessRunOut],
    summary="List immutable runtime readiness history",
)
def list_readiness_runs_endpoint(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    runs = session.exec(
        select(ReadinessRun)
        .where(ReadinessRun.agent_id == agent.id)
        .order_by(ReadinessRun.started_at.desc(), ReadinessRun.id.desc())
        .limit(100)
    ).all()
    return [readiness_run_out(session, run) for run in runs]


@router.get(
    "/agents/{agent_id}/readiness-runs/{run_id}",
    response_model=ReadinessRunOut,
    summary="Read one immutable runtime readiness run",
)
def get_readiness_run_endpoint(
    agent_id: int,
    run_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    run = session.get(ReadinessRun, run_id)
    if run is None or run.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="readiness run not found")
    return readiness_run_out(session, run)


@router.post(
    "/agents/{agent_id}/stream-ticket",
    response_model=StreamTicketOut,
    summary="Mint a single-use owner event-stream ticket",
)
def mint_v1_stream_ticket_endpoint(
    agent_id: int,
    idempotency_key: str = Depends(_idempotency_key),
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    del idempotency_key  # Each single-use ticket is intentionally a fresh credential.
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    raw = mint_stream_ticket_record(session, principal, agent.id)
    return StreamTicketOut(ticket=raw, expires_in_seconds=STREAM_TICKET_TTL_SECONDS)


@router.get(
    "/agents/{agent_id}/events",
    summary="Open a bounded deployment/runtime/readiness event stream",
)
async def v1_agent_events_endpoint(
    agent_id: int,
    request: Request,
    ticket: str = Query(min_length=32, max_length=200),
    last_event_id: int | None = Query(default=None, ge=0, le=9_223_372_036_854_775_807),
    resume_header: int | None = Header(
        default=None,
        alias="Last-Event-ID",
        ge=0,
        le=9_223_372_036_854_775_807,
    ),
    database_engine: Engine = Depends(_stream_engine),
):
    with Session(database_engine) as session:
        consumed = consume_stream_ticket(session, ticket, agent_id)
        agent = session.get(StrategyAgent, agent_id)
        if agent is None or (
            consumed.address != "admin" and agent.owner_address != consumed.address
        ):
            raise HTTPException(status_code=404, detail="agent not found")
    cursor = last_event_id if last_event_id is not None else (resume_header or 0)
    return StreamingResponse(
        stream_agent_events(
            request,
            database_engine,
            agent_id,
            last_event_id=cursor,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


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


@router.get(
    "/vaults/{vault_id}/risk-limits",
    response_model=VaultRiskLimitsOut,
    summary="Read current platform-owned vault risk limits",
)
def get_vault_risk_limits_endpoint(
    vault_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    _owned_vault(session, vault_id, principal)
    limits = session.exec(
        select(VaultRiskLimits).where(VaultRiskLimits.vault_id == vault_id)
    ).one_or_none()
    if limits is None:
        raise HTTPException(status_code=404, detail="vault risk limits not found")
    return _risk_limits_out(limits)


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
