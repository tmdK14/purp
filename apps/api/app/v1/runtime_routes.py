"""Versioned custom-runtime contract."""
from typing import Literal

from fastapi import APIRouter, Depends, Query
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
from .schemas import (
    HeartbeatOut,
    HeartbeatRequest,
    RuntimeCapabilitiesOut,
    RuntimeContextOut,
    RuntimeMarketDataOut,
    RuntimeMarketDataQuery,
    RuntimePositionOut,
    RuntimeRiskLimitsOut,
)


router = APIRouter(prefix="/v1/runtime", tags=["runtime"])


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
