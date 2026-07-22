"""Versioned custom-runtime contract."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlmodel import Session

from ..database import get_session
from .compatibility import evaluate_compatibility
from .credentials import CANONICAL_RUNTIME_SCOPES, FORBIDDEN_RUNTIME_SCOPES
from .errors import ErrorCode, V1Error
from .heartbeat import accept_heartbeat
from .runtime_auth import RuntimePrincipal, require_runtime_principal, require_runtime_scope
from .runtime_context import (
    build_runtime_context,
    read_runtime_positions,
    read_runtime_risk_limits,
)
from .runtime_market_data import read_runtime_market_data
from .redaction import contains_secret
from .runtime_telemetry import submit_structural_intent, write_decision, write_log_batch
from .schemas import (
    DecisionAcceptedOut,
    DecisionRequest,
    HeartbeatOut,
    HeartbeatRequest,
    RuntimeCapabilitiesOut,
    RuntimeContextOut,
    RuntimeMarketDataOut,
    RuntimeMarketDataQuery,
    RuntimePositionOut,
    RuntimeRiskLimitsOut,
    LogBatchAcceptedOut,
    LogBatchRequest,
    TradeIntentAcceptedOut,
    TradeIntentRequest,
)


router = APIRouter(prefix="/v1/runtime", tags=["runtime"])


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
) -> RuntimePrincipal:
    for scope in ("vault:read", "positions:read", "risk:read"):
        if scope not in principal.scopes:
            raise V1Error(
                403,
                ErrorCode.SCOPE_DENIED,
                f"Runtime scope is required: {scope}",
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
        protocol_version="2.0",
        minimum_protocol_version="2.0",
        sdk_version="0.2.0",
        recommended_sdk_version="0.2.0",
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
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_context_principal),
) -> RuntimeContextOut:
    return build_runtime_context(session, principal)


@router.post("/heartbeat", response_model=HeartbeatOut)
def runtime_heartbeat(
    request: HeartbeatRequest,
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("heartbeat:write")),
) -> HeartbeatOut:
    return accept_heartbeat(session, principal, request)


@router.get("/positions", response_model=list[RuntimePositionOut])
def runtime_positions(
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("positions:read")),
) -> list[RuntimePositionOut]:
    return read_runtime_positions(session, principal)


@router.get("/risk-limits", response_model=RuntimeRiskLimitsOut)
def runtime_risk_limits(
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("risk:read")),
) -> RuntimeRiskLimitsOut:
    return read_runtime_risk_limits(session, principal)


@router.get("/market-data", response_model=list[RuntimeMarketDataOut])
def runtime_market_data(
    markets: str = Query(min_length=1, max_length=2000),
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = Query(
        default="1m"
    ),
    limit: int = Query(default=100, ge=1, le=500),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("market:read")),
) -> list[RuntimeMarketDataOut]:
    query = RuntimeMarketDataQuery(
        markets=markets,
        timeframe=timeframe,
        limit=limit,
    )
    return read_runtime_market_data(session, principal, query)


@router.post(
    "/decisions",
    response_model=DecisionAcceptedOut,
    status_code=status.HTTP_201_CREATED,
    description="Records a bounded untrusted decision claim; it never executes a trade.",
)
def runtime_decision(
    request: DecisionRequest,
    idempotency_key: str = Depends(require_idempotency_key),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("decision:write")),
) -> DecisionAcceptedOut:
    return write_decision(session, principal, request, idempotency_key)


@router.post(
    "/logs",
    response_model=LogBatchAcceptedOut,
    status_code=status.HTTP_201_CREATED,
    description="Stores one redacted runtime event per operationally deduplicated batch ID.",
)
def runtime_logs(
    request: LogBatchRequest,
    http_request: Request,
    idempotency_key: str = Depends(require_idempotency_key),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("logs:write")),
) -> LogBatchAcceptedOut:
    del idempotency_key  # Transport contract only; log deduplication is batch-ID based.
    return write_log_batch(
        session,
        principal,
        request,
        request_id=http_request.state.request_id,
    )


@router.post(
    "/trade-intents",
    response_model=TradeIntentAcceptedOut,
    status_code=status.HTTP_201_CREATED,
    description="Validates and stores a paper-only structural intent; execution is disabled.",
)
def runtime_trade_intent(
    request: TradeIntentRequest,
    idempotency_key: str = Depends(require_idempotency_key),
    session: Session = Depends(get_session),
    principal: RuntimePrincipal = Depends(require_runtime_scope("trade:propose")),
) -> TradeIntentAcceptedOut:
    return submit_structural_intent(session, principal, request, idempotency_key)
