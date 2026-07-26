"""Versioned Purp V1 foundation endpoints."""
from __future__ import annotations

import hmac
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal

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
from .admin_auth import (
    MACHINE_ADMIN_LABEL,
    AdminPrincipal,
    require_admin_principal,
    require_machine_admin,
)
from .domain import InvalidStateTransition
from .compatibility import evaluate_compatibility
from .credentials import (
    issue_credential,
    list_credentials,
    revoke_credential,
    rotate_credential,
)
from .errors import ErrorCode, V1Error, request_id
from .owner_close import owner_close_position
from .feature_flags import FeatureContext, FeatureFlag, is_feature_enabled
from .feature_flags import set_feature_override
from .models import (
    AgentApiKey,
    AgentVersion,
    Fill,
    Order,
    PaperBalanceEntry,
    Position,
    RiskDecision,
    TradeIntent,
    User,
    Vault,
    VaultRiskLimits,
    VaultRiskState,
)
from .models import ReadinessRun
from .money import parse_money, qs
from .vaults import paper_balances
from .readiness import readiness_run_out
from .redaction import contains_secret
from .runtime_telemetry import public_trade_intents_statement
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
    OwnerCloseRequest,
    OwnerFillOut,
    OwnerFillPageOut,
    OwnerOrderOut,
    OwnerOrderPageOut,
    OwnerPositionOut,
    OwnerRiskDecisionOut,
    OwnerRiskDecisionPageOut,
    OwnerRiskStateOut,
    OwnerTradeIntentOut,
    OwnerTradeIntentPageOut,
    DeveloperEarningsOut,
    DeveloperEarningsSplitOut,
    FeeAccrualOut,
    FeeAccrualPageOut,
    FeeReverseRequest,
    FeeSettleRequest,
    InvariantFindingOut,
    InvariantReportOut,
    PaperBalanceOut,
    VaultFeeConfigRequest,
    PaperGrantOut,
    PaperGrantRequest,
    PublicVaultOut,
    ReadinessRunOut,
    StreamTicketOut,
)
from .audit import record_audit_event
from .services import (
    create_agent_identity,
    create_vault,
    get_or_create_user,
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
    from .vaults.system_keys import is_system_key

    if is_system_key(value):
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Idempotency keys beginning with 'sys:' are reserved for the platform",
        )
    return value


def _optional_machine_admin(
    x_admin_token: str | None = Header(default=None),
) -> AdminPrincipal | None:
    """Resolve the shared machine-admin token, never raising.

    Unlike :func:`app.v1.admin_auth.require_machine_admin`, a missing,
    disabled, or invalid token simply yields ``None`` here -- this is used by
    read views that fall back to the public projection rather than deny the
    request outright. It never widens visibility on an invalid token.
    """
    if not settings.admin_token or not x_admin_token:
        return None
    if not hmac.compare_digest(x_admin_token, settings.admin_token):
        return None
    return AdminPrincipal(
        principal_type="machine_admin",
        actor_id=MACHINE_ADMIN_LABEL,
        wallet_address=None,
        machine_key_label=MACHINE_ADMIN_LABEL,
        admin_session_id=None,
    )


def _optional_principal(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> Principal | None:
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


_OWNER_ORDER_STATUSES = Literal[
    "pending", "submitted", "partially_filled", "filled",
    "cancelled", "rejected", "failed", "expired",
]

# Every owner list read is paginated by ``id``, never by offset: an offset
# shifts underneath a caller when a concurrent insert lands between pages, an
# auto-incrementing id never does. ``cursor`` is the last id seen; the next
# page is every matching row with a strictly greater id, in id order.
_OWNER_PAGE_MAX_LIMIT = 200


def _owner_trade_intent_out(intent: TradeIntent) -> OwnerTradeIntentOut:
    return OwnerTradeIntentOut(
        id=intent.id,
        client_intent_id=intent.client_intent_id,
        status=intent.status,
        action=intent.action,
        side=intent.side,
        market=intent.market,
        order_type=intent.order_type,
        requested_notional=(
            qs(intent.requested_notional) if intent.requested_notional is not None else None
        ),
        requested_quantity=(
            qs(intent.requested_quantity) if intent.requested_quantity is not None else None
        ),
        limit_price=qs(intent.limit_price) if intent.limit_price is not None else None,
        reduce_only=intent.reduce_only,
        time_in_force=intent.time_in_force,
        # Deliberately unverified: this is the agent's own claim, not something
        # the risk engine checked. The field name says so; see schema docstring.
        stated_reason=intent.reason,
        confidence=qs(intent.confidence) if intent.confidence is not None else None,
        created_at=intent.created_at,
        processed_at=intent.processed_at,
    )


def _owner_risk_decision_out(decision: RiskDecision) -> OwnerRiskDecisionOut:
    # Only the per-rule name+passed entries survive; the trailing book-snapshot
    # entry (no "rule" key) and the per-rule timing are internal.
    rules = [
        {"rule": entry["rule"], "passed": entry["passed"]}
        for entry in decision.rules_evaluated
        if "rule" in entry
    ]
    return OwnerRiskDecisionOut(
        id=decision.id,
        trade_intent_id=decision.trade_intent_id,
        decision=decision.decision,
        reason_code=decision.reason_code,
        message=decision.human_message,
        rejected_rule=decision.rejected_rule,
        limit_value=qs(decision.limit_value) if decision.limit_value is not None else None,
        requested_value=(
            qs(decision.requested_value) if decision.requested_value is not None else None
        ),
        rules_evaluated=rules,
        created_at=decision.created_at,
    )


def _owner_order_out(order: Order) -> OwnerOrderOut:
    return OwnerOrderOut(
        id=order.id,
        trade_intent_id=order.trade_intent_id,
        vault_id=order.vault_id,
        execution_mode=order.execution_mode,
        venue=order.venue,
        market=order.market,
        side=order.side,
        action=order.action,
        order_type=order.order_type,
        time_in_force=order.time_in_force,
        reduce_only=order.reduce_only,
        status=order.status,
        quantity=qs(order.quantity),
        filled_quantity=qs(order.filled_quantity),
        remaining_quantity=qs(order.remaining_quantity),
        notional=qs(order.notional),
        limit_price=qs(order.limit_price) if order.limit_price is not None else None,
        average_fill_price=(
            qs(order.average_fill_price) if order.average_fill_price is not None else None
        ),
        fees_paid=qs(order.fees_paid),
        rejection_code=order.rejection_code,
        submitted_at=order.submitted_at,
        updated_at=order.updated_at,
    )


def _owner_fill_out(fill: Fill) -> OwnerFillOut:
    return OwnerFillOut(
        id=fill.id,
        order_id=fill.order_id,
        venue_fill_id=fill.venue_fill_id,
        quantity=qs(fill.quantity),
        price=qs(fill.price),
        notional=qs(fill.notional),
        fee=qs(fill.fee),
        fee_asset=fill.fee_asset,
        liquidity_type=fill.liquidity_type,
        is_maker=fill.is_maker,
        filled_at=fill.filled_at,
        created_at=fill.created_at,
    )


def _owner_position_out(position: Position) -> OwnerPositionOut:
    return OwnerPositionOut(
        id=position.id,
        market=position.market,
        side=position.side,
        quantity=qs(position.quantity),
        entry_price=qs(position.entry_price),
        mark_price=qs(position.mark_price),
        notional=qs(position.notional),
        leverage=qs(position.leverage),
        unrealized_pnl=qs(position.unrealized_pnl),
        realized_pnl=qs(position.realized_pnl),
        fees_paid=qs(position.fees_paid),
        funding_paid=qs(position.funding_paid),
        liquidation_price=(
            qs(position.liquidation_price) if position.liquidation_price is not None else None
        ),
        status=position.status,
        opened_at=position.opened_at,
        updated_at=position.updated_at,
        closed_at=position.closed_at,
    )


def _owner_risk_state_out(vault_id: int, state: VaultRiskState | None) -> OwnerRiskStateOut:
    if state is None:
        # No breach has ever touched this vault: report the same safe default
        # the risk engine itself would use (``ensure_risk_state``'s defaults),
        # not a 404 -- an owner workspace read must never 500 or hide a vault
        # behind a row that simply hasn't been created yet.
        return OwnerRiskStateOut(
            vault_id=vault_id,
            close_only=False,
            close_only_reason="",
            close_only_since=None,
            requires_manual_reset=False,
            day_start_nav=qs(Decimal("0")),
            peak_nav=qs(Decimal("0")),
            updated_at=datetime.now(timezone.utc),
        )
    return OwnerRiskStateOut(
        vault_id=state.vault_id,
        close_only=state.close_only,
        close_only_reason=state.close_only_reason,
        close_only_since=state.close_only_since,
        requires_manual_reset=state.requires_manual_reset,
        day_start_nav=qs(state.day_start_nav),
        peak_nav=qs(state.peak_nav),
        updated_at=state.updated_at,
    )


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
    admin: AdminPrincipal | None = Depends(_optional_machine_admin),
    session: Session = Depends(get_session),
):
    agent = session.get(StrategyAgent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    manages = admin is not None or (
        principal is not None and agent.owner_address == principal.address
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
    sdk_version = settings.runtime_sdk_supported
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


@router.get(
    "/agents/{agent_id}/trade-intents",
    response_model=OwnerTradeIntentPageOut,
    summary="List an agent's trade intents (owner workspace)",
)
def list_owner_trade_intents_endpoint(
    agent_id: int,
    limit: int = Query(default=50, ge=1, le=_OWNER_PAGE_MAX_LIMIT),
    cursor: int | None = Query(default=None, ge=1),
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    statement = public_trade_intents_statement().where(TradeIntent.agent_id == agent.id)
    if cursor is not None:
        statement = statement.where(TradeIntent.id > cursor)
    statement = statement.order_by(TradeIntent.id).limit(limit + 1)
    rows = list(session.exec(statement).all())
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return OwnerTradeIntentPageOut(
        items=[_owner_trade_intent_out(row) for row in rows[:limit]],
        next_cursor=next_cursor,
    )


@router.get(
    "/agents/{agent_id}/risk-decisions",
    response_model=OwnerRiskDecisionPageOut,
    summary="List an agent's risk decisions (owner workspace)",
)
def list_owner_risk_decisions_endpoint(
    agent_id: int,
    limit: int = Query(default=50, ge=1, le=_OWNER_PAGE_MAX_LIMIT),
    cursor: int | None = Query(default=None, ge=1),
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    statement = (
        select(RiskDecision)
        .join(TradeIntent, TradeIntent.id == RiskDecision.trade_intent_id)
        .where(
            TradeIntent.agent_id == agent.id,
            TradeIntent.is_readiness_test.is_(False),
        )
    )
    if cursor is not None:
        statement = statement.where(RiskDecision.id > cursor)
    statement = statement.order_by(RiskDecision.id).limit(limit + 1)
    rows = list(session.exec(statement).all())
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return OwnerRiskDecisionPageOut(
        items=[_owner_risk_decision_out(row) for row in rows[:limit]],
        next_cursor=next_cursor,
    )


@router.get(
    "/agents/{agent_id}/orders",
    response_model=OwnerOrderPageOut,
    summary="List an agent's orders (owner workspace)",
)
def list_owner_orders_endpoint(
    agent_id: int,
    limit: int = Query(default=50, ge=1, le=_OWNER_PAGE_MAX_LIMIT),
    cursor: int | None = Query(default=None, ge=1),
    status: _OWNER_ORDER_STATUSES | None = Query(default=None),
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    statement = (
        select(Order)
        .join(TradeIntent, TradeIntent.id == Order.trade_intent_id)
        .where(
            Order.agent_id == agent.id,
            TradeIntent.is_readiness_test.is_(False),
        )
    )
    if status is not None:
        statement = statement.where(Order.status == status)
    if cursor is not None:
        statement = statement.where(Order.id > cursor)
    statement = statement.order_by(Order.id).limit(limit + 1)
    rows = list(session.exec(statement).all())
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return OwnerOrderPageOut(
        items=[_owner_order_out(row) for row in rows[:limit]],
        next_cursor=next_cursor,
    )


@router.get(
    "/agents/{agent_id}/fills",
    response_model=OwnerFillPageOut,
    summary="List an agent's fills (owner workspace)",
)
def list_owner_fills_endpoint(
    agent_id: int,
    limit: int = Query(default=50, ge=1, le=_OWNER_PAGE_MAX_LIMIT),
    cursor: int | None = Query(default=None, ge=1),
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    statement = (
        select(Fill)
        .join(Order, Order.id == Fill.order_id)
        .join(TradeIntent, TradeIntent.id == Order.trade_intent_id)
        .where(
            Order.agent_id == agent.id,
            TradeIntent.is_readiness_test.is_(False),
        )
    )
    if cursor is not None:
        statement = statement.where(Fill.id > cursor)
    statement = statement.order_by(Fill.id).limit(limit + 1)
    rows = list(session.exec(statement).all())
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return OwnerFillPageOut(
        items=[_owner_fill_out(row) for row in rows[:limit]],
        next_cursor=next_cursor,
    )


@router.get(
    "/agents/{agent_id}/positions",
    response_model=list[OwnerPositionOut],
    summary="List an agent's current and closed positions (owner workspace)",
    description="The only owner read that is cacheable: positions are already public performance data.",
)
def list_owner_positions_endpoint(
    agent_id: int,
    response: Response,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(Position).where(Position.agent_id == agent.id).order_by(Position.id)
    ).all()
    response.headers["Cache-Control"] = "public, max-age=5"
    return [_owner_position_out(row) for row in rows]


@router.post(
    "/agents/{agent_id}/positions/{market}/close",
    response_model=OwnerOrderOut,
    summary="Owner-side reduce-only close of an open position",
    description=(
        "The vault owner's configured closing path. It flattens (or partially "
        "reduces) an open position regardless of agent/deployment pause state or "
        "any close-only risk state, because an owner shutting down risk must "
        "never be trapped by their own pause. Deliberately does NOT run the "
        "25-rule risk engine -- the engine could only ever block a risk-reducing "
        "close -- and records no risk decision (the intent's decision reads as "
        "null, as a decision-less structural intent already does)."
    ),
)
def owner_close_position_endpoint(
    agent_id: int,
    market: str,
    request: OwnerCloseRequest,
    http_request: Request,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    order = owner_close_position(
        session,
        agent=agent,
        market=market,
        quantity=request.quantity,
        reason=request.reason,
        actor_address=principal.address,
        idempotency_key=idempotency_key,
        request_id=request_id(http_request),
    )
    return _owner_order_out(order)


@router.get(
    "/agents/{agent_id}/risk-state",
    response_model=OwnerRiskStateOut,
    summary="Read an agent's vault risk posture (owner workspace)",
)
def get_owner_risk_state_endpoint(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    # An owned agent with no vault yet is a real, reachable state (the legacy
    # launchpad path creates agents vault-less). 404 would conflate it with
    # "not your agent"; the codebase precedent for this condition is the 409
    # the developer-runtime projection already returns.
    if agent.vault_id is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Agent has no vault; risk state is unavailable",
        )
    vault = session.get(Vault, agent.vault_id)
    if vault is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Agent has no vault; risk state is unavailable",
        )
    state = session.get(VaultRiskState, vault.id)
    return _owner_risk_state_out(vault.id, state)


@router.get(
    "/paper-balance",
    response_model=PaperBalanceOut,
    summary="Read the caller's paper USDC balance",
    description=(
        "Simulated balance only; it has no monetary value. While paper deposits "
        "are enabled, the first read applies the one-time initial grant."
    ),
)
def get_paper_balance_endpoint(
    response: Response,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    # An authenticated balance must never be served from a shared cache.
    response.headers["Cache-Control"] = "private, no-store"
    user = get_or_create_user(session, principal.address)
    balance = paper_balances.ensure_initial_grant(session, user.id)
    granted = (
        session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.user_id == user.id,
                PaperBalanceEntry.entry_type == "initial_grant",
            )
        ).first()
        is not None
    )
    session.commit()
    return PaperBalanceOut(
        balance=qs(balance.balance),
        initial_granted=granted,
    )


@admin_router.post(
    "/paper-grants",
    response_model=PaperGrantOut,
    summary="Grant paper USDC to a user",
    description="Administrative simulated-balance grant. Audited and idempotent.",
)
def admin_paper_grant_endpoint(
    request: PaperGrantRequest,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    if session.get(User, request.user_id) is None:
        raise HTTPException(status_code=404, detail="user not found")
    try:
        amount = parse_money(request.amount)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        entry = paper_balances.admin_grant(
            session,
            user_id=request.user_id,
            amount=amount,
            idempotency_key=idempotency_key,
            note=request.note,
            actor=admin.actor_id,
        )
    except V1Error as error:
        if error.code != ErrorCode.IDEMPOTENCY_REPLAY:
            raise
        entry_id = error.details.get("entry_id")
        entry = session.get(PaperBalanceEntry, int(entry_id)) if entry_id else None
        if entry is None:
            raise
        return PaperGrantOut(
            entry_id=entry.id,
            user_id=entry.user_id,
            amount=qs(entry.amount),
            balance_after=qs(entry.balance_after),
            replayed=True,
        )
    session.commit()
    return PaperGrantOut(
        entry_id=entry.id,
        user_id=entry.user_id,
        amount=qs(entry.amount),
        balance_after=qs(entry.balance_after),
    )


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


@router.get(
    "/vaults/{vault_id}",
    response_model=VaultOut | PublicVaultOut,
    summary="Read a V1 paper vault",
    description=(
        "The owner (or an admin) receives the full vault record; everyone "
        "else receives the public card, which never carries any investor's "
        "account information."
    ),
)
def get_vault_endpoint(
    vault_id: int,
    response: Response,
    principal: Principal | None = Depends(_optional_principal),
    admin: AdminPrincipal | None = Depends(_optional_machine_admin),
    session: Session = Depends(get_session),
):
    vault = session.get(Vault, vault_id)
    if vault is None:
        raise HTTPException(status_code=404, detail="vault not found")
    agent = session.get(StrategyAgent, vault.agent_id)
    if agent is not None and (
        admin is not None or (principal is not None and agent.owner_address == principal.address)
    ):
        return _vault_out(vault)
    from .investor_routes import _public_vault_out

    response.headers["Cache-Control"] = "public, max-age=30"
    return _public_vault_out(vault)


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


@router.get(
    "/agents/{agent_id}/earnings",
    response_model=DeveloperEarningsOut,
    summary="Read an agent's simulated developer earnings",
    description="Public paper V1: every amount is simulated and never paid out.",
)
def developer_earnings_endpoint(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    if agent.vault_id is None:
        raise HTTPException(status_code=404, detail="agent has no vault")
    vault = session.get(Vault, agent.vault_id)
    if vault is None:
        raise HTTPException(status_code=404, detail="agent has no vault")
    from .vaults import earnings as earnings_service

    summary = earnings_service.earnings_summary(
        session, vault, now=datetime.now(timezone.utc)
    )

    def _opt(value):
        return qs(value) if value is not None else None

    return DeveloperEarningsOut(
        simulated=True,
        vault_id=summary.vault_id,
        currency="PAPER_USDC",
        nav_available=summary.nav_available,
        gross_vault_profit=_opt(summary.gross_vault_profit),
        high_water_mark=qs(summary.high_water_mark),
        current_share_price=_opt(summary.current_share_price),
        eligible_profit=_opt(summary.eligible_profit),
        pending_accrual=DeveloperEarningsSplitOut(
            gross=_opt(summary.pending_gross),
            developer=_opt(summary.pending_developer),
            protocol=_opt(summary.pending_protocol),
        ),
        settled=DeveloperEarningsSplitOut(
            gross=qs(summary.settled_gross),
            developer=qs(summary.settled_developer),
            protocol=qs(summary.settled_protocol),
        ),
    )


@router.get(
    "/agents/{agent_id}/earnings/periods",
    response_model=FeeAccrualPageOut,
    summary="Read an agent's fee-accrual history",
)
def developer_earnings_periods_endpoint(
    agent_id: int,
    cursor: int | None = Query(default=None, ge=1),
    limit: int = Query(default=25, ge=1, le=100),
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)
    if agent.vault_id is None:
        raise HTTPException(status_code=404, detail="agent has no vault")
    from .vaults import earnings as earnings_service

    rows, next_cursor = earnings_service.earnings_periods(
        session, agent.vault_id, cursor=cursor, limit=limit
    )
    return FeeAccrualPageOut(
        items=[_fee_accrual_out(row) for row in rows],
        next_cursor=next_cursor,
    )


@router.patch(
    "/vaults/{vault_id}/fees",
    response_model=VaultOut,
    summary="Configure a vault's performance fee terms",
    description=(
        "Owner-only. Fee terms are locked once investors hold shares -- a "
        "developer can never change the fee retroactively for current investors."
    ),
)
def configure_vault_fees_endpoint(
    vault_id: int,
    request: VaultFeeConfigRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    del idempotency_key  # setting the same terms twice is naturally idempotent
    require_scope(principal, "account:trade")
    vault = _owned_vault(session, vault_id, principal)
    from .vaults import fees as fee_service

    fee_service.validate_fee_config(
        vault,
        performance_fee_bps=request.performance_fee_bps,
        protocol_fee_share_bps=request.protocol_fee_share_bps,
    )
    vault.performance_fee_bps = request.performance_fee_bps
    vault.protocol_fee_share_bps = request.protocol_fee_share_bps
    vault.updated_at = datetime.now(timezone.utc)
    session.add(vault)
    record_audit_event(
        session,
        actor_id=principal.address,
        action="vault.fee_config",
        resource_type="vault",
        resource_id=vault.id,
        after={
            "performance_fee_bps": request.performance_fee_bps,
            "protocol_fee_share_bps": request.protocol_fee_share_bps,
        },
    )
    session.commit()
    session.refresh(vault)
    return _vault_out(vault)


@admin_router.post(
    "/vaults/{vault_id}/fees/settle",
    response_model=FeeAccrualOut,
    summary="Settle a vault's performance fee period",
)
def admin_settle_fees_endpoint(
    vault_id: int,
    request: FeeSettleRequest,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    del idempotency_key  # the period key itself is the idempotency key
    vault = session.exec(
        select(Vault).where(Vault.id == vault_id).with_for_update()
    ).first()
    if vault is None:
        raise HTTPException(status_code=404, detail="vault not found")
    from .vaults import fees as fee_service

    accrual, replayed = fee_service.settle_fees(
        session,
        vault=vault,
        period_start=request.period_start,
        period_end=request.period_end,
        period_key=request.period_key,
        now=datetime.now(timezone.utc),
        actor=admin.actor_id,
    )
    session.commit()
    session.refresh(accrual)
    return _fee_accrual_out(accrual, replayed=replayed)


@admin_router.post(
    "/fee-accruals/{accrual_id}/reverse",
    response_model=FeeAccrualOut,
    summary="Reverse a settled performance fee with compensating entries",
)
def admin_reverse_fee_endpoint(
    accrual_id: int,
    request: FeeReverseRequest,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    del idempotency_key  # a second reversal of the same accrual is refused
    from .models import FeeAccrual
    from .vaults import fees as fee_service

    accrual = session.get(FeeAccrual, accrual_id)
    if accrual is None:
        raise HTTPException(status_code=404, detail="fee accrual not found")
    reversal = fee_service.reverse_settlement(
        session,
        accrual=accrual,
        reason=request.reason,
        now=datetime.now(timezone.utc),
        actor=admin.actor_id,
    )
    session.commit()
    session.refresh(reversal)
    return _fee_accrual_out(reversal)


def _fee_accrual_out(accrual, *, replayed: bool = False):
    return FeeAccrualOut(
        id=accrual.id,
        vault_id=accrual.vault_id,
        period_key=accrual.period_key,
        period_start=accrual.period_start,
        period_end=accrual.period_end,
        starting_high_water_mark=qs(accrual.starting_high_water_mark),
        ending_share_price=qs(accrual.ending_share_price),
        eligible_profit=qs(accrual.eligible_profit),
        gross_performance_fee=qs(accrual.gross_performance_fee),
        developer_fee=qs(accrual.developer_fee),
        protocol_fee=qs(accrual.protocol_fee),
        new_high_water_mark=(
            qs(accrual.new_high_water_mark)
            if accrual.new_high_water_mark is not None
            else None
        ),
        status=accrual.status,
        settled_at=accrual.settled_at,
        reversal_of_id=accrual.reversal_of_id,
        replayed=replayed,
    )


@admin_router.post(
    "/jobs/vault-accounting/run",
    response_model=dict[str, int],
    summary="Run one vault-accounting job cycle",
    description=(
        "Snapshots, aggregation, fee settlement (when enabled) and invariant "
        "checks. Every step is idempotent; running twice changes nothing."
    ),
)
def run_vault_accounting_endpoint(
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    del idempotency_key  # the cycle is idempotent by construction
    from ..jobs.vault_accounting import run_vault_accounting_cycle

    return run_vault_accounting_cycle(session, now=datetime.now(timezone.utc))


@admin_router.get(
    "/accounting/invariants",
    response_model=InvariantReportOut,
    summary="Run the accounting invariant checks",
    description=(
        "Re-derives every balance from the authoritative ledger. Read-only by "
        "default; pass raise_alerts=true to record findings as critical alerts."
    ),
)
def accounting_invariants_endpoint(
    vault_id: int | None = Query(default=None),
    raise_alerts: bool = Query(default=False),
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
):
    from .vaults import invariants as invariant_service

    findings = invariant_service.run_invariant_checks(
        session, vault_id=vault_id, now=datetime.now(timezone.utc)
    )
    if raise_alerts and findings:
        invariant_service.raise_alerts(session, findings)
        session.commit()
    return InvariantReportOut(
        clean=not findings,
        findings=[
            InvariantFindingOut(
                check=finding.check,
                vault_id=finding.vault_id,
                message=finding.message,
                details=finding.details,
            )
            for finding in findings
        ],
    )


@admin_router.put(
    "/feature-flags",
    response_model=FeatureFlagOverrideOut,
    summary="Create or replace a feature-flag override",
    description="Administrative backend override. Every change is idempotent and audited.",
)
def feature_flag_override_endpoint(
    request: FeatureFlagOverrideRequest,
    admin: AdminPrincipal = Depends(require_machine_admin),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    try:
        return set_feature_override(
            session,
            flag=request.flag,
            subject_type=request.subject_type,
            subject_id=request.subject_id,
            enabled=request.enabled,
            actor_id=admin.actor_id,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
