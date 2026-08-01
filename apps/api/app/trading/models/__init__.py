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
from .signer import (
    CredentialLifecycleEvent,
    EmergencyExitAttempt,
    HaltIncident,
    HealthQuorumObservation,
    RecoveryDecision,
    RecoveryObservation,
    RevocationRecord,
    RiskEvaluationRecord,
    SignerDecisionRecord,
    SignerPolicy,
    SigningDomainVerification,
    SigningRequestRecord,
    WrappedCredentialRef,
)

__all__ = [
    "AgentWorkflowLock",
    "CredentialLifecycleEvent",
    "EmergencyExitAttempt",
    "HaltIncident",
    "HealthQuorumObservation",
    "RecoveryDecision",
    "RecoveryObservation",
    "RevocationRecord",
    "RiskEvaluationRecord",
    "SignerDecisionRecord",
    "SignerPolicy",
    "SigningDomainVerification",
    "SigningRequestRecord",
    "WrappedCredentialRef",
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
