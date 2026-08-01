"""Live-trading domain SQLModel tables and their append-only enforcement.

Importing this package defines the live-agent tables *and* activates the
ORM-level immutability guard (see :mod:`app.trading.models.immutability`), so
any code that imports these models cannot bypass the append-only guarantee.
"""
from __future__ import annotations

from .coordination import AgentWorkflowLock
from .execution import (
    BalanceSnapshot,
    OrderIntent,
    PositionSnapshot,
    ReconciliationIncident,
    VenueFill,
    VenueOrder,
)
from .immutability import (
    IMMUTABLE_MODELS,
    ImmutableRecordError,
    register_immutability_guard,
)
from .live_agent import (
    EffectiveRiskAuthorization,
    LiveAgent,
    RiskMandateVersion,
    UserApproval,
)

__all__ = [
    "AgentWorkflowLock",
    "EffectiveRiskAuthorization",
    "LiveAgent",
    "RiskMandateVersion",
    "UserApproval",
    "OrderIntent",
    "VenueOrder",
    "VenueFill",
    "PositionSnapshot",
    "BalanceSnapshot",
    "ReconciliationIncident",
    "IMMUTABLE_MODELS",
    "ImmutableRecordError",
    "register_immutability_guard",
]
