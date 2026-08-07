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
from .funding import (
    ChainTransaction,
    DepositIntent,
    DepositReconciliation,
    VerifiedContractRegistry,
    WithdrawalIntent,
    WithdrawalReadinessCheck,
)
from .fees import (
    CreationFeeEvent,
    FeeCollectionAttempt,
    FeeCorrection,
    FeeEvent,
    FeeLedgerEntry,
    HwmState,
    RealizationEvent,
    RefundObligation,
)
from .compliance import EligibilityDecision, WalletScreeningDecision
from .notifications import (
    EmailVerification,
    NotificationDeliveryAttempt,
    NotificationEvent,
    PushSubscription,
)
from .ownership import LiveAgentOwnershipBinding, LiveAgentSubaccountBinding
from .backtest import LiveBacktest
from .proposals import ProposalTransition, TradeProposal
from .strategy_runs import StrategyRun, StrategySignal
from .risk import RiskDecision
from .reconciliation import ReconciliationRun, WorkerHeartbeat
from .allocation import AllocationPreference, NotificationPreference

__all__ = [
    "AllocationPreference",
    "NotificationPreference",
    "RiskDecision",
    "ReconciliationRun",
    "WorkerHeartbeat",
    "StrategyRun",
    "StrategySignal",
    "TradeProposal",
    "ProposalTransition",
    "LiveBacktest",
    "LiveAgentOwnershipBinding",
    "LiveAgentSubaccountBinding",
    "ChainTransaction",
    "DepositIntent",
    "DepositReconciliation",
    "VerifiedContractRegistry",
    "WithdrawalIntent",
    "WithdrawalReadinessCheck",
    "CreationFeeEvent",
    "FeeCollectionAttempt",
    "FeeCorrection",
    "FeeEvent",
    "FeeLedgerEntry",
    "HwmState",
    "RealizationEvent",
    "RefundObligation",
    "EligibilityDecision",
    "WalletScreeningDecision",
    "EmailVerification",
    "NotificationDeliveryAttempt",
    "NotificationEvent",
    "PushSubscription",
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
