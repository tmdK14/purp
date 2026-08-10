"""Versioned custom-runtime contract."""
from typing import Annotated, Callable, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlmodel import Session, select

from app.venues.lighter.market_meta_provider import (
    provide_runtime_market_meta_resolver,
)
from app.venues.lighter.types import MarketMeta

from ..config import settings
from ..database import get_session
from ..models import AgentDeployment, Market
from .compatibility import evaluate_compatibility
from .credentials import CANONICAL_RUNTIME_SCOPES, FORBIDDEN_RUNTIME_SCOPES
from .errors import ErrorCode, V1Error

from .heartbeat import accept_heartbeat
from .models import RuntimeEvent
from .observability.metrics import RUNTIME_HEARTBEATS_TOTAL
from .readiness import (
    attest_readiness_result,
    finalize_readiness_run,
    readiness_run_out,
    start_readiness_run,
    validate_readiness_run,
)
from .runtime_auth import (
    RuntimePrincipal,
    require_runtime_principal,
    require_runtime_scope,
    require_unpaused_deployment,
)
from .runtime_context import (
    build_runtime_context,
    read_runtime_positions,
    read_runtime_risk_limits,
)
from .runtime_market_data import read_runtime_market_data
from . import runtime_proposals as RP
from . import runtime_reads as RR
from .runtime_proposal_schemas import (
    RuntimeProposalCreateRequest,
    RuntimeProposalCreateResultOut,
    RuntimeProposalRiskOut,
)
from .runtime_read_schemas import RuntimeActivityOut, RuntimeReconciliationOut
from .live.proposal_schemas import PreparedPreviewOut, ProposalListOut, ProposalOut
from .redaction import contains_secret
from .risk.rules import _RISK_INCREASING_ACTIONS
from .runtime_telemetry import submit_structural_intent, write_decision, write_log_batch
from .trade_intents import get_order, get_trade_intent, submit_trade_intent
from .schemas import (
    DecisionAcceptedOut,
    DecisionRequest,
    HeartbeatOut,
    HeartbeatRequest,
    OrderOut,
    RuntimeCapabilitiesOut,
    RuntimeContextOut,
    RuntimeMarketDataOut,
    RuntimeMarketDataQuery,
    RuntimePositionOut,
    RuntimeRiskLimitsOut,
    ReadinessRunOut,
    LogBatchAcceptedOut,
    LogBatchRequest,
    TradeIntentAcceptedOut,
    TradeIntentOut,
    TradeIntentRequest,
)


router = APIRouter(prefix="/v1/runtime", tags=["runtime"])


def _market_admin_disabled(session: Session, symbol: str) -> bool:
    """Whether any ``markets`` row for ``symbol`` carries the admin kill switch.

    Symbol matching is case-insensitive, mirroring the normalized-cache lookup
    in ``risk/context.py::_market_book`` -- a trade intent's `market` field is
    a free-form symbol string, not a market ID, and this must agree with
    whatever row the admin control's `/markets/{market_id}/disable` most
    recently flipped. If more than one venue lists the same symbol, the
    intent is blocked if *any* of them is admin-disabled: this is a safety
    gate, and it must never look past a disabled row to find a permissive one.
    """
    return session.exec(
        select(Market).where(
            Market.symbol.ilike(symbol), Market.admin_disabled.is_(True)
        )
    ).first() is not None


def optional_readiness_run(
    x_purp_readiness_run: Annotated[
        int | None,
        Header(alias="X-Purp-Readiness-Run", ge=1),
    ] = None,
) -> int | None:
    return x_purp_readiness_run


def require_idempotency_key(
    idempotency_key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=8,
            max_length=200,
            pattern=r"^[A-Za-z0-9._:-]+$",
        ),
    ],
) -> str:
    if contains_secret(idempotency_key):
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Idempotency key contains secret-shaped data",
        )
    return idempotency_key


def require_runtime_context_principal(
    principal: RuntimePrincipal = Depends(require_runtime_principal),
    session: Session = Depends(get_session),
) -> RuntimePrincipal:
    deployment = session.get(AgentDeployment, principal.deployment_id)
    if deployment is None or deployment.status == "paused":
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Runtime authority is paused by the owner"
            if deployment is not None
            else "Credential deployment is unavailable",
        )
    for scope in ("vault:read", "positions:read", "risk:read"):
        if scope not in principal.scopes:
            raise V1Error(
                403,
                ErrorCode.SCOPE_DENIED,
                f"Runtime scope is required: {scope}",
            )
    return principal


def require_runtime_proposal_principal(
    principal: RuntimePrincipal = Depends(require_runtime_scope("trade:propose")),
    session: Session = Depends(get_session),
) -> RuntimePrincipal:
    """Authorize a proposal *mutation*: ``trade:propose`` scope + an unpaused
    deployment. Note ``require_runtime_scope`` already refuses every scope except
    ``heartbeat:write`` while the deployment is paused, so a paused runtime can
    neither create nor read proposals (nor read activity/reconciliation); this
    extra dependency keeps the create route's pause failure explicit. Mirrors the
    owner pause invariant."""
    deployment = session.get(AgentDeployment, principal.deployment_id)
    if deployment is None or deployment.status == "paused":
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Runtime authority is paused by the owner"
            if deployment is not None
            else "Credential deployment is unavailable",
        )
    return principal


@router.get(
    "/capabilities",
    response_model=RuntimeCapabilitiesOut,
    description="Authenticated paper-only runtime compatibility and scope metadata.",
)
def runtime_capabilities(
    principal: RuntimePrincipal = Depends(require_runtime_principal),
) -> RuntimeCapabilitiesOut:
    return RuntimeCapabilitiesOut(
        protocol_version=settings.runtime_protocol_supported,
        minimum_protocol_version=settings.runtime_protocol_supported,
        sdk_version=settings.runtime_sdk_supported,
        recommended_sdk_version=settings.runtime_sdk_supported,
        paper_only=True,
        compatibility=evaluate_compatibility(
            principal.protocol_version, principal.sdk_version
        ),
        environment=principal.environment,
        allowed_scopes=sorted(CANONICAL_RUNTIME_SCOPES),
        forbidden_scopes=sorted(FORBIDDEN_RUNTIME_SCOPES),
        effective_scopes=sorted(principal.scopes),
        execution_enabled=False,
        readiness_live_intents_enabled=False,
    )


@router.get("/context", response_model=RuntimeContextOut)
def runtime_context(
    request: Request,
    readiness_run_id: int | None = Depends(optional_readiness_run),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_context_principal),
) -> RuntimeContextOut:
    validate_readiness_run(session, principal, readiness_run_id)
    output = build_runtime_context(session, principal)
    attest_readiness_result(
        session,
        principal,
        readiness_run_id,
        "context",
        request_id=request.state.request_id,
        referenced_resource_type="deployment",
        referenced_resource_id=str(principal.deployment_id),
    )
    session.commit()
    return output


@router.post("/heartbeat", response_model=HeartbeatOut)
def runtime_heartbeat(
    request: HeartbeatRequest,
    http_request: Request,
    readiness_run_id: int | None = Depends(optional_readiness_run),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("heartbeat:write")),
) -> HeartbeatOut:
    # Heartbeat is exempt from the pause gate so a paused runtime can keep
    # reporting health. Readiness evidence is durable, though, and the pause
    # invariant forbids writing it while paused -- so a paused heartbeat is
    # accepted for health only and records no readiness result or event.
    deployment = session.get(AgentDeployment, principal.deployment_id)
    paused = deployment is not None and deployment.status == "paused"
    record_readiness = readiness_run_id is not None and not paused
    if record_readiness:
        validate_readiness_run(session, principal, readiness_run_id)
    try:
        output = accept_heartbeat(
            session,
            principal,
            request,
            commit=not record_readiness,
        )
    except Exception:
        RUNTIME_HEARTBEATS_TOTAL.labels(result="failure").inc()
        raise
    RUNTIME_HEARTBEATS_TOTAL.labels(result="success").inc()
    if record_readiness:
        event = RuntimeEvent(
            agent_id=principal.agent_id,
            deployment_id=principal.deployment_id,
            event_type="runtime.readiness.heartbeat",
            credential_id=principal.credential_id,
            request_id=http_request.state.request_id,
            readiness_run_id=readiness_run_id,
            message="Readiness heartbeat accepted",
            payload={"sequence": request.sequence},
        )
        session.add(event)
        session.flush()
        attest_readiness_result(
            session,
            principal,
            readiness_run_id,
            "heartbeat",
            request_id=http_request.state.request_id,
            referenced_resource_type="runtime_event",
            referenced_resource_id=str(event.id),
        )
        session.commit()
    return output


@router.get("/positions", response_model=list[RuntimePositionOut])
def runtime_positions(
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("positions:read")),
) -> list[RuntimePositionOut]:
    return read_runtime_positions(session, principal)


@router.get("/risk-limits", response_model=RuntimeRiskLimitsOut)
def runtime_risk_limits(
    request: Request,
    readiness_run_id: int | None = Depends(optional_readiness_run),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("risk:read")),
) -> RuntimeRiskLimitsOut:
    validate_readiness_run(session, principal, readiness_run_id)
    output = read_runtime_risk_limits(session, principal)
    attest_readiness_result(
        session,
        principal,
        readiness_run_id,
        "risk_limits",
        request_id=request.state.request_id,
        referenced_resource_type="vault_risk_limits",
        referenced_resource_id=str(output.vault_id),
    )
    session.commit()
    return output


@router.get("/market-data", response_model=list[RuntimeMarketDataOut])
def runtime_market_data(
    request: Request,
    markets: str = Query(min_length=1, max_length=2000),
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = Query(
        default="1m"
    ),
    limit: int = Query(default=100, ge=1, le=500),
    readiness_run_id: int | None = Depends(optional_readiness_run),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("market:read")),
) -> list[RuntimeMarketDataOut]:
    validate_readiness_run(session, principal, readiness_run_id)
    query = RuntimeMarketDataQuery(
        markets=markets,
        timeframe=timeframe,
        limit=limit,
    )
    try:
        output = read_runtime_market_data(session, principal, query)
    except V1Error as error:
        if readiness_run_id is not None:
            expected = error.code == ErrorCode.UNSUPPORTED_MARKET
            attest_readiness_result(
                session,
                principal,
                readiness_run_id,
                "invalid_market" if expected else "market_data",
                request_id=request.state.request_id,
                referenced_resource_type="error",
                referenced_resource_id=request.state.request_id,
                status="passed" if expected else "failed",
                failure_code=error.code.value,
                diagnostic_details=error.details,
            )
            session.commit()
        raise
    attest_readiness_result(
        session,
        principal,
        readiness_run_id,
        "market_data",
        request_id=request.state.request_id,
        referenced_resource_type="normalized_market_data",
        referenced_resource_id=",".join(item.market for item in output),
    )
    session.commit()
    return output


@router.post(
    "/decisions",
    response_model=DecisionAcceptedOut,
    status_code=status.HTTP_201_CREATED,
    description="Records a bounded untrusted decision claim; it never executes a trade.",
)
def runtime_decision(
    request: DecisionRequest,
    http_request: Request,
    readiness_run_id: int | None = Depends(optional_readiness_run),
    idempotency_key: str = Depends(require_idempotency_key),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("decision:write")),
) -> DecisionAcceptedOut:
    validate_readiness_run(session, principal, readiness_run_id)
    try:
        output = write_decision(
            session,
            principal,
            request,
            idempotency_key,
            commit=readiness_run_id is None,
        )
    except V1Error as error:
        if readiness_run_id is not None:
            attest_readiness_result(
                session,
                principal,
                readiness_run_id,
                "decision_write",
                request_id=http_request.state.request_id,
                referenced_resource_type="error",
                referenced_resource_id=http_request.state.request_id,
                status="failed",
                failure_code=error.code.value,
                diagnostic_details=error.details,
            )
            session.commit()
        raise
    attest_readiness_result(
        session,
        principal,
        readiness_run_id,
        "decision_write",
        request_id=http_request.state.request_id,
        referenced_resource_type="decision",
        referenced_resource_id=str(output.id),
    )
    session.commit()
    return output


@router.post(
    "/logs",
    response_model=LogBatchAcceptedOut,
    status_code=status.HTTP_201_CREATED,
    description="Stores one redacted runtime event per operationally deduplicated batch ID.",
)
def runtime_logs(
    request: LogBatchRequest,
    http_request: Request,
    readiness_run_id: int | None = Depends(optional_readiness_run),
    idempotency_key: str = Depends(require_idempotency_key),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("logs:write")),
) -> LogBatchAcceptedOut:
    del idempotency_key  # Transport contract only; log deduplication is batch-ID based.
    validate_readiness_run(session, principal, readiness_run_id)
    if readiness_run_id is not None:
        if request.readiness_run_id not in (None, readiness_run_id):
            raise V1Error(
                409,
                ErrorCode.READINESS_RESTRICTED,
                "Readiness header and payload do not match",
            )
        request = request.model_copy(update={"readiness_run_id": readiness_run_id})
    try:
        output = write_log_batch(
            session,
            principal,
            request,
            request_id=http_request.state.request_id,
            commit=readiness_run_id is None,
        )
    except V1Error as error:
        if readiness_run_id is not None:
            attest_readiness_result(
                session,
                principal,
                readiness_run_id,
                "log_write",
                request_id=http_request.state.request_id,
                referenced_resource_type="error",
                referenced_resource_id=http_request.state.request_id,
                status="failed",
                failure_code=error.code.value,
                diagnostic_details=error.details,
            )
            session.commit()
        raise
    attest_readiness_result(
        session,
        principal,
        readiness_run_id,
        "log_write",
        request_id=http_request.state.request_id,
        referenced_resource_type="log_batch",
        referenced_resource_id=str(output.id),
    )
    session.commit()
    return output


@router.post(
    "/trade-intents",
    # The live execution path returns ``TradeIntentOut``; the readiness/structural
    # path returns ``TradeIntentAcceptedOut``. FastAPI cannot coerce both through a
    # single ``response_model`` (the accepted shape lacks the intent-out fields),
    # so the 201 success body is documented explicitly here -- the primary
    # execution response -- while ``response_model=None`` leaves the two return
    # shapes un-coerced. ``TradeIntentAcceptedOut`` stays intentionally
    # unpublished: the surface must not advertise an execution-disabled body.
    response_model=None,
    status_code=status.HTTP_201_CREATED,
    responses={status.HTTP_201_CREATED: {"model": TradeIntentOut}},
    description=(
        "Orchestrates a live trade intent through the risk engine to paper "
        "execution (201 TradeIntentOut on approval, 422 on risk rejection). A "
        "readiness-run intent keeps the Phase 2 structural-record behavior and "
        "never executes."
    ),
)
def runtime_trade_intent(
    request: TradeIntentRequest,
    http_request: Request,
    readiness_run_id: int | None = Depends(optional_readiness_run),
    idempotency_key: str = Depends(require_idempotency_key),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("trade:propose")),
) -> TradeIntentOut | TradeIntentAcceptedOut:
    validate_readiness_run(session, principal, readiness_run_id)
    if readiness_run_id is None and request.readiness_run_id is None:
        # Emergency risk-increase chokepoint: server-side, before risk
        # evaluation or order creation, and enforced regardless of the
        # client/runtime's own readiness or connectivity state. Only
        # open/increase (risk-increasing) actions are blocked; reduce/close
        # always keep flowing so a globally-disabled vault can still shed
        # risk, exactly like the owner-close path that never reaches here.
        # A resolver failure raises uncaught -- fail closed, never fall back
        # to silently allowing the intent.
        if request.action in _RISK_INCREASING_ACTIONS:
            # Live-trading Plan 1: forward simulation was removed and no live
            # adapter exists yet, so risk-increasing intents are refused
            # unconditionally. Reduce/close intents keep flowing to the
            # execution seam, which also refuses (EXECUTION_DISABLED) — the
            # carve-out shape is preserved for when live execution ships.
            raise V1Error(
                409,
                ErrorCode.EXECUTION_DISABLED,
                "Execution is disabled: forward simulation was removed and "
                "no live adapter is enabled",
            )
            # (Plan 2 cleanup) The per-market admin kill-switch check that used
            # to sit here was unreachable after the unconditional refusal above
            # and has been removed. When live execution ships, the market-
            # disabled gate returns as an explicit check in the live path.
        # Live path: full risk -> execution orchestration, which owns its commit.
        # A readiness intent identified by either the header or the payload keeps
        # the Phase 2 structural-record behavior below and never executes.
        return submit_trade_intent(
            session,
            principal,
            request,
            idempotency_key,
            request_id=http_request.state.request_id,
        )

    # Readiness path: structural record only -- no risk decision, no execution.
    # Identified by the header or the payload; the header-vs-payload match and
    # the server attestation only apply when the header is present, exactly as
    # in Phase 2.
    if readiness_run_id is not None:
        if request.readiness_run_id not in (None, readiness_run_id):
            raise V1Error(
                409,
                ErrorCode.READINESS_RESTRICTED,
                "Readiness header and payload do not match",
            )
        request = request.model_copy(update={"readiness_run_id": readiness_run_id})
    try:
        output = submit_structural_intent(
            session,
            principal,
            request,
            idempotency_key,
            commit=readiness_run_id is None,
        )
    except V1Error as error:
        if readiness_run_id is not None:
            expected = error.code == ErrorCode.IDEMPOTENCY_REPLAY
            resource_id = str(
                error.details.get("resource_id", http_request.state.request_id)
            )
            attest_readiness_result(
                session,
                principal,
                readiness_run_id,
                "duplicate_idempotency" if expected else "intent_schema",
                request_id=http_request.state.request_id,
                referenced_resource_type="trade_intent" if expected else "error",
                referenced_resource_id=resource_id,
                status="passed" if expected else "failed",
                failure_code=error.code.value,
                diagnostic_details=error.details,
            )
            session.commit()
        raise
    attest_readiness_result(
        session,
        principal,
        readiness_run_id,
        "intent_schema",
        request_id=http_request.state.request_id,
        referenced_resource_type="trade_intent",
        referenced_resource_id=str(output.id),
    )
    session.commit()
    return output


@router.get(
    "/trade-intents/{intent_id}",
    response_model=TradeIntentOut,
    description="Reads one trade intent scoped to the authenticated deployment.",
)
def runtime_get_trade_intent(
    intent_id: int,
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("trade:propose")),
) -> TradeIntentOut:
    return get_trade_intent(session, principal, intent_id)


@router.get(
    "/orders/{order_id}",
    response_model=OrderOut,
    description="Reads one order scoped to the authenticated deployment.",
)
def runtime_get_order(
    order_id: int,
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("trade:propose")),
) -> OrderOut:
    return get_order(session, principal, order_id)


# --------------------------------------------------------------------------- #
# Proposals: the runtime -> proposal lifecycle bridge (Plan 7). Every route is
# scoped to the credential's own agent. Non-submitting: the terminal artifact is
# a stored ``submission_disabled=True`` prepared preview -- there is no approve /
# submit / sign route here.
# --------------------------------------------------------------------------- #
@router.post(
    "/proposals",
    response_model=RuntimeProposalCreateResultOut,
    status_code=status.HTTP_201_CREATED,
    description=(
        "Creates a non-submitting trade proposal from a runtime strategy action "
        "and returns the authoritative server-side risk verdict. Idempotent on "
        "the Idempotency-Key; never signs or submits an order."
    ),
)
def runtime_create_proposal(
    request: RuntimeProposalCreateRequest,
    idempotency_key: str = Depends(require_idempotency_key),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_proposal_principal),
    market_meta_resolver: Callable[[int, str], MarketMeta] = Depends(
        provide_runtime_market_meta_resolver
    ),
) -> RuntimeProposalCreateResultOut:
    return RP.create_runtime_proposal(
        session, principal, request, idempotency_key, market_meta_resolver
    )


@router.get(
    "/proposals",
    response_model=ProposalListOut,
    description="Lists proposals owned by the authenticated runtime's agent.",
)
def runtime_list_proposals(
    state: str | None = Query(default=None),
    include_expired: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("trade:propose")),
) -> ProposalListOut:
    return RP.list_runtime_proposals(
        session,
        principal,
        state=state,
        include_expired=include_expired,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/proposals/{proposal_id}",
    response_model=ProposalOut,
    description="Reads one proposal scoped to the authenticated runtime's agent.",
)
def runtime_get_proposal(
    proposal_id: str,
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("trade:propose")),
) -> ProposalOut:
    return RP.get_runtime_proposal(session, principal, proposal_id)


@router.get(
    "/proposals/{proposal_id}/risk",
    response_model=RuntimeProposalRiskOut,
    description="Reads the authoritative risk verdict for one owned proposal.",
)
def runtime_get_proposal_risk(
    proposal_id: str,
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("trade:propose")),
) -> RuntimeProposalRiskOut:
    return RP.get_runtime_proposal_risk(session, principal, proposal_id)


@router.get(
    "/proposals/{proposal_id}/preview",
    response_model=PreparedPreviewOut,
    description="Reads the non-submitting prepared-order preview for one proposal.",
)
def runtime_get_proposal_preview(
    proposal_id: str,
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("trade:propose")),
) -> PreparedPreviewOut:
    return RP.get_runtime_proposal_preview(session, principal, proposal_id)


# --------------------------------------------------------------------------- #
# Observability reads: the agent watches the outcome of its own work. Read-only,
# own-agent scoped; the runtime never controls reconciliation.
# --------------------------------------------------------------------------- #
@router.get(
    "/activity",
    response_model=RuntimeActivityOut,
    description=(
        "Recent-first feed of the agent's own decisions, proposals, risk "
        "verdicts, and reconciliation runs."
    ),
)
def runtime_activity(
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("risk:read")),
) -> RuntimeActivityOut:
    return RR.read_runtime_activity(session, principal, limit=limit)


@router.get(
    "/reconciliation",
    response_model=RuntimeReconciliationOut,
    description="Latest reconciliation health for the agent's own live account.",
)
def runtime_reconciliation(
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("risk:read")),
) -> RuntimeReconciliationOut:
    return RR.read_runtime_reconciliation(session, principal)


@router.post(
    "/readiness-runs",
    response_model=ReadinessRunOut,
    status_code=status.HTTP_201_CREATED,
    description="Starts an immutable paper-only server-attested readiness run.",
)
def runtime_readiness_start(
    request: Request,
    idempotency_key: str = Depends(require_idempotency_key),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_unpaused_deployment),
) -> ReadinessRunOut:
    run = start_readiness_run(
        session,
        principal,
        idempotency_key,
        request_id=request.state.request_id,
    )
    return readiness_run_out(session, run)


@router.post(
    "/readiness-runs/{run_id}/finalize",
    response_model=ReadinessRunOut,
    description="Finalizes solely from immutable required endpoint evidence.",
)
def runtime_readiness_finalize(
    run_id: int,
    request: Request,
    idempotency_key: str = Depends(require_idempotency_key),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_unpaused_deployment),
) -> ReadinessRunOut:
    run = finalize_readiness_run(
        session,
        principal,
        run_id,
        idempotency_key,
        request_id=request.state.request_id,
    )
    return readiness_run_out(session, run)
