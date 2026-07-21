"""Versioned custom-runtime contract. Phase 1 exposes capability metadata only."""
from fastapi import APIRouter

from .schemas import RuntimeCapabilitiesOut
from .services import RUNTIME_SCOPES


router = APIRouter(prefix="/v1/runtime", tags=["runtime"])


@router.get(
    "/capabilities",
    response_model=RuntimeCapabilitiesOut,
    description="Paper-only Phase 1 runtime contract. Trade execution, custody, transfers, and withdrawals are unavailable.",
)
def runtime_capabilities() -> RuntimeCapabilitiesOut:
    return RuntimeCapabilitiesOut(
        protocol_version="1.0",
        paper_only=True,
        allowed_scopes=sorted(RUNTIME_SCOPES),
        forbidden_scopes=[
            "custody:*",
            "keys:admin",
            "risk:admin",
            "transfers:write",
            "withdrawals:write",
        ],
    )
