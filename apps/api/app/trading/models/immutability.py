"""ORM-level append-only enforcement for the live-agent governance records.

Governance rows -- risk mandates, effective risk authorizations, user
approvals, and the content of a strategy version -- are the audit trail that a
live agent was authorized to trade with real capital. They must be *append
only*: a correction is a new, compensating record, never an edit or a delete of
an existing one. Enforcing that only in service code would leave the guarantee
one forgotten call site away from being false.

This module installs a single ``before_flush`` listener on SQLAlchemy's
``Session`` (SQLModel's ``Session`` is a subclass, so a class-level listener
covers it too) that, for every registered model:

* raises :class:`ImmutableRecordError` if a dirty instance has genuinely
  changed any attribute outside that model's mutable whitelist, and
* raises :class:`ImmutableRecordError` if a registered instance is being
  deleted at all -- immutable records are never deleted.

:data:`IMMUTABLE_MODELS` maps each guarded model to the *whitelist* of field
names that may legitimately change after insert (empty for fully immutable
records). Registration is idempotent, so importing this module more than once
never stacks duplicate listeners.
"""
from __future__ import annotations

from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from app.models import AuditEvent, PaperVault, PaperVaultSnapshot
from app.v1.models import AgentVersion

from .execution import (
    BalanceSnapshot,
    OrderIntent,
    PositionSnapshot,
    ReconciliationIncident,
    VenueFill,
    VenueOrder,
)
from .live_agent import (
    EffectiveRiskAuthorization,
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
from .ownership import LiveAgentOwnershipBinding, LiveAgentSubaccountBinding
from .backtest import LiveBacktest
from .proposals import ProposalTransition, TradeProposal
from .strategy_runs import StrategyRun, StrategySignal
from .risk import RiskDecision
from .reconciliation import ReconciliationRun
from .notifications import (
    EmailVerification,
    NotificationDeliveryAttempt,
    NotificationEvent,
    PushSubscription,
)


class ImmutableRecordError(Exception):
    """Raised when an append-only record is edited or deleted.

    The message always names the model class and, for edits, the offending
    field(s), so a failure is self-describing in logs and test output.
    """

    def __init__(
        self,
        model: type,
        fields: tuple[str, ...] = (),
        *,
        deleted: bool = False,
    ) -> None:
        self.model = model
        self.fields = fields
        if deleted:
            message = (
                f"{model.__name__} is an append-only record and must never be "
                "deleted; write a compensating record instead"
            )
        else:
            field_list = ", ".join(fields)
            message = (
                f"{model.__name__} is immutable; refusing to change "
                f"non-mutable field(s): {field_list}"
            )
        super().__init__(message)


class ArchivedRecordError(Exception):
    """Raised when an archived (frozen, read-only) record is written to.

    The paper/shadow trading estate is retained for audit but must never take
    another write: no inserts, no edits, no deletes. Reads remain allowed. The
    message names the model and the attempted operation so the failure is
    self-describing in logs and test output.
    """

    def __init__(self, model: type, operation: str) -> None:
        self.model = model
        self.operation = operation
        super().__init__(
            f"{model.__name__} is an archived, read-only record; "
            f"refusing to {operation} it. Paper records are preserved for "
            "audit only and can no longer be written."
        )


# Model -> whitelist of field names that may change after insert.
# An empty frozenset means the record is fully immutable.
IMMUTABLE_MODELS: dict[type, frozenset[str]] = {
    # The content of a strategy version is frozen; only its lifecycle markers
    # (label and activation/retirement timestamps) move after insert.
    AgentVersion: frozenset({"activated_at", "retired_at", "version_label"}),
    RiskMandateVersion: frozenset(),
    EffectiveRiskAuthorization: frozenset({"status"}),
    UserApproval: frozenset(),
    # Audit facts are append-only: corrections are compensating records,
    # never edits (live-trading Plan 1 Task 6).
    AuditEvent: frozenset(),
    # Execution ledger (live-trading Plan 2 Task 5). The intent, fills, and the
    # position/balance observations are frozen facts. A VenueOrder's lifecycle
    # (state/fills/timestamps) moves; a ReconciliationIncident's resolution moves.
    OrderIntent: frozenset(),
    VenueFill: frozenset(),
    PositionSnapshot: frozenset(),
    BalanceSnapshot: frozenset(),
    VenueOrder: frozenset(
        {
            "state",
            "venue_order_index",
            "cumulative_filled_qty",
            "remaining_cancelled_qty",
            "average_fill_price",
            "final_venue_status",
            "submitted_at",
            "acknowledged_at",
            "resolved_at",
            "updated_at",
        }
    ),
    ReconciliationIncident: frozenset({"resolved", "resolution", "resolved_at"}),
    # Signer / halt / emergency / recovery (live-trading Plan 3). Append-only
    # facts are fully frozen; operational rows expose a narrow status whitelist.
    CredentialLifecycleEvent: frozenset(),
    SigningRequestRecord: frozenset(),
    SignerDecisionRecord: frozenset(),
    RiskEvaluationRecord: frozenset(),
    HealthQuorumObservation: frozenset(),
    EmergencyExitAttempt: frozenset(),
    RecoveryObservation: frozenset(),
    RecoveryDecision: frozenset(),
    SigningDomainVerification: frozenset(),
    SignerPolicy: frozenset({"status", "disabled_at"}),
    WrappedCredentialRef: frozenset({"status"}),
    HaltIncident: frozenset({"resolved", "resolved_at"}),
    RevocationRecord: frozenset(
        {"status", "venue_confirmed", "user_action_required", "updated_at"}
    ),
    # ------------------------------------------------------------------- #
    # Plan 4 — funding, fees/accounting, compliance, notifications.
    # Append-only facts are fully frozen; operational rows expose a narrow
    # status/observation whitelist.
    # ------------------------------------------------------------------- #
    VerifiedContractRegistry: frozenset({"status", "verified_at"}),
    DepositIntent: frozenset({"state", "tx_hash", "updated_at"}),
    ChainTransaction: frozenset(
        {
            "sender", "to_address", "decoded_method", "decoded_amount_base_units",
            "success", "confirmations", "finality_satisfied", "reorged", "updated_at",
        }
    ),
    DepositReconciliation: frozenset(),
    WithdrawalReadinessCheck: frozenset(),
    WithdrawalIntent: frozenset({"state", "updated_at"}),
    CreationFeeEvent: frozenset(),
    RefundObligation: frozenset({"status", "refund_tx_hash", "updated_at"}),
    FeeLedgerEntry: frozenset(),
    HwmState: frozenset(),
    RealizationEvent: frozenset(),
    FeeEvent: frozenset({"obligation_state", "updated_at"}),
    FeeCollectionAttempt: frozenset(),
    FeeCorrection: frozenset(),
    EligibilityDecision: frozenset(),
    WalletScreeningDecision: frozenset(),
    EmailVerification: frozenset({"status", "verified_at", "attempts", "updated_at"}),
    PushSubscription: frozenset({"status", "last_tested_at", "revoked_at", "updated_at"}),
    NotificationEvent: frozenset({"final_status", "updated_at"}),
    NotificationDeliveryAttempt: frozenset(),
    # Plan 5 — explicit ownership / subaccount bindings (append-only; only the
    # lifecycle status field moves).
    LiveAgentOwnershipBinding: frozenset({"transfer_state", "updated_at"}),
    LiveAgentSubaccountBinding: frozenset({"status", "provisioning_evidence", "updated_at"}),
    LiveBacktest: frozenset({"status", "result_json", "updated_at"}),
    # Plan 7 Phase 3A — trade proposals. Content is frozen at creation; only the
    # lifecycle markers move. The transition log is fully append-only.
    TradeProposal: frozenset(
        {
            "state",
            "approval_mode",
            "approved_by",
            "risk_decision_id",
            "last_reason_code",
            "venue_order_id",
            "cumulative_filled_qty",
            "remaining_qty",
            "approved_at",
            "rejected_at",
            "cancelled_at",
            "expired_at",
            "submitted_at",
            "reconciled_at",
            "resolved_at",
            "updated_at",
        }
    ),
    ProposalTransition: frozenset(),
    # Plan 7 Phase 3B — strategy evaluation. A run and its signals are historical
    # facts; only the run's proposal linkage/count is filled in during the same
    # evaluation transaction, so the run stays effectively append-only.
    StrategyRun: frozenset(),
    StrategySignal: frozenset(),
    # Plan 7 Phase 3C/3E — risk decisions and reconciliation runs are immutable
    # facts. (WorkerHeartbeat is intentionally mutable and NOT registered.)
    RiskDecision: frozenset(),
    ReconciliationRun: frozenset(),
}


# Fully frozen, read-only archive: the paper/shadow trading estate. These rows
# are kept for audit but must never take another write of any kind -- no
# inserts, no edits, no deletes. Reads are unaffected. The tables are NOT
# dropped; only application (ORM) writes are refused, at flush time.
ARCHIVED_MODELS: tuple[type, ...] = (
    PaperVault,
    PaperVaultSnapshot,
)
_ARCHIVED_SET: frozenset[type] = frozenset(ARCHIVED_MODELS)


def _is_archived(obj: object) -> bool:
    return type(obj) in _ARCHIVED_SET


def _whitelist_for(obj: object) -> frozenset[str] | None:
    """Return the mutable-field whitelist for ``obj``'s model, or ``None``."""
    return IMMUTABLE_MODELS.get(type(obj))


def _changed_fields(obj: object, whitelist: frozenset[str]) -> tuple[str, ...]:
    """Return genuinely-changed, non-whitelisted attribute names of ``obj``."""
    changed: list[str] = []
    state = sa_inspect(obj)
    for attr in state.attrs:
        if attr.key in whitelist:
            continue
        history = attr.history
        if not history.has_changes():
            continue
        # ``has_changes`` is True even for a set-to-same-value; only flag a
        # value that actually differs so a no-op re-assignment is not an error.
        old = history.deleted[0] if history.deleted else None
        new = history.added[0] if history.added else None
        if old != new:
            changed.append(attr.key)
    return tuple(changed)


def _before_flush(session: Session, flush_context: object, instances: object) -> None:
    # Archived records refuse every write: a pending insert is caught here
    # before it can reach the database.
    for obj in session.new:
        if _is_archived(obj):
            raise ArchivedRecordError(type(obj), "insert")

    for obj in session.dirty:
        if _is_archived(obj):
            if not session.is_modified(obj, include_collections=False):
                continue
            # Any genuine change to an archived row is refused (empty whitelist).
            if _changed_fields(obj, frozenset()):
                raise ArchivedRecordError(type(obj), "update")
            continue
        whitelist = _whitelist_for(obj)
        if whitelist is None:
            continue
        if not session.is_modified(obj, include_collections=False):
            continue
        changed = _changed_fields(obj, whitelist)
        if changed:
            raise ImmutableRecordError(type(obj), changed)

    for obj in session.deleted:
        if _is_archived(obj):
            raise ArchivedRecordError(type(obj), "delete")
        if _whitelist_for(obj) is not None:
            raise ImmutableRecordError(type(obj), deleted=True)


_REGISTERED = False


def register_immutability_guard() -> None:
    """Install the ``before_flush`` guard once; safe to call repeatedly."""
    global _REGISTERED
    if _REGISTERED:
        return
    if not event.contains(Session, "before_flush", _before_flush):
        event.listen(Session, "before_flush", _before_flush)
    _REGISTERED = True


# Activate on import: importing the models package imports this module, so any
# code that touches the live-agent models has the guard installed.
register_immutability_guard()
