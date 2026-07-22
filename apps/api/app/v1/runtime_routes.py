"""Versioned custom-runtime contract."""
from fastapi import APIRouter, Depends

from .compatibility import evaluate_compatibility
from .credentials import CANONICAL_RUNTIME_SCOPES, FORBIDDEN_RUNTIME_SCOPES
from .runtime_auth import RuntimePrincipal, require_runtime_principal
from .schemas import RuntimeCapabilitiesOut


router = APIRouter(prefix="/v1/runtime", tags=["runtime"])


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
