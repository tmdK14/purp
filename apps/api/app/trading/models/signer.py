"""Signer, halt, emergency, and recovery persistence (Plan 3).

Immutable / append-only where a record is a fact (lifecycle events, signing
requests, signer decisions, risk evaluations, quorum observations, emergency
attempts, recovery observations/decisions, signing-domain verifications), and
narrowly-mutable where a record carries operational status (signer policy,
wrapped credential, halt incident, revocation record).

Hard invariants:
- Decimal (``NUMERIC(38, 18)``) for every money / quantity / slippage /
  position field; floats rejected at the domain boundary.
- NO plaintext credential material, DEK, auth token, signed transaction, or raw
  ``tx_info`` is representable: the wrapped-credential row stores only
  ciphertext / encrypted DEK / nonce / KMS key name / context hash, and the
  signer-decision row has no signed-transaction column.
- one active signer policy per (agent, environment); unique policy and
  credential versions; unique signing-request id and replay nonce; environment
  is CHECK-constrained to ``testnet``/``mainnet``.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import CheckConstraint, Column, Index, JSON, LargeBinary, UniqueConstraint
from sqlalchemy import text as sa_text
from sqlmodel import Field, SQLModel

from app.v1.models import decimal_field, utcnow

_ENV_CHECK = "environment IN ('testnet','mainnet')"

_CREDENTIAL_STATES = (
    "GENERATED", "WRAPPED", "REGISTRATION_PENDING", "REGISTERED",
    "POLICY_ACTIVE", "POLICY_DISABLED", "REVOCATION_PENDING", "REVOKED",
    "REPLACED", "ERROR",
)
_CRED_STATE_LIST = ", ".join(f"'{s}'" for s in _CREDENTIAL_STATES)


def _reject_floats(model_name: str, fields: tuple[str, ...], data: dict) -> None:
    for name in fields:
        if isinstance(data.get(name), float):
            raise TypeError(
                f"{model_name}.{name} must be a Decimal, not float "
                f"({data[name]!r}); floats are forbidden for exact-decimal fields"
            )


# --------------------------------------------------------------------------- #
# Signer policy + wrapped credential (mutable status)
# --------------------------------------------------------------------------- #
class SignerPolicy(SQLModel, table=True):
    __tablename__ = "live_signer_policies"
    __table_args__ = (
        UniqueConstraint(
            "live_agent_id", "environment", "policy_version",
            name="uq_signer_policy_version",
        ),
        # One ACTIVE policy per (agent, environment). Disabling is terminal for
        # a version; reactivation requires a new version.
        Index(
            "uq_active_signer_policy", "live_agent_id", "environment",
            unique=True,
            sqlite_where=sa_text("status='active'"),
            postgresql_where=sa_text("status='active'"),
        ),
        CheckConstraint(_ENV_CHECK, name="ck_signer_policy_environment"),
        CheckConstraint("status IN ('active','disabled')", name="ck_signer_policy_status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    environment: str
    policy_version: int
    status: str = "active"
    created_at: datetime = Field(default_factory=utcnow)
    disabled_at: Optional[datetime] = None


class WrappedCredentialRef(SQLModel, table=True):
    __tablename__ = "live_wrapped_credentials"
    __table_args__ = (
        UniqueConstraint(
            "live_agent_id", "environment", "credential_version",
            name="uq_wrapped_credential_version",
        ),
        CheckConstraint(_ENV_CHECK, name="ck_wrapped_credential_environment"),
        CheckConstraint(
            "status IN ('wrapped','active','revoked','replaced')",
            name="ck_wrapped_credential_status",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    environment: str
    credential_version: int
    credential_ciphertext: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    encrypted_dek: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    nonce: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    kms_key_name: str
    context_hash: str
    status: str = "wrapped"
    created_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- #
# Append-only facts
# --------------------------------------------------------------------------- #
class CredentialLifecycleEvent(SQLModel, table=True):
    __tablename__ = "live_credential_lifecycle_events"
    __table_args__ = (
        CheckConstraint(
            f"to_state IN ({_CRED_STATE_LIST})", name="ck_credential_lifecycle_to_state"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    credential_version: int
    from_state: str = ""
    to_state: str
    actor: str
    detail_json: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utcnow)


class SigningRequestRecord(SQLModel, table=True):
    __tablename__ = "live_signing_requests"
    __table_args__ = (
        Index("uq_signing_request_id", "request_id", unique=True),
        UniqueConstraint(
            "live_agent_id", "environment", "replay_nonce",
            name="uq_signing_replay_nonce",
        ),
        CheckConstraint(_ENV_CHECK, name="ck_signing_request_environment"),
        CheckConstraint(
            "kind IN ('create_limit_ioc_order','cancel_order','cancel_all_orders')",
            name="ck_signing_request_kind",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    request_id: str
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    subaccount_index: int
    environment: str
    kind: str
    request_hash: str
    replay_nonce: str
    fencing_generation: int
    policy_version: int
    mandate_version: int
    effective_risk_version: int
    ruleset_version: str
    created_at: datetime = Field(default_factory=utcnow)


class SignerDecisionRecord(SQLModel, table=True):
    __tablename__ = "live_signer_decisions"
    __table_args__ = (
        Index("uq_signer_decision_request", "request_id", unique=True),
        CheckConstraint(
            "decision IN ('SIGNED','REJECTED')", name="ck_signer_decision_value"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    request_id: str
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    decision: str
    reject_code: Optional[str] = None
    venue_tx_hash: Optional[str] = None
    client_order_index: Optional[int] = None
    acknowledgement_state: Optional[str] = None
    policy_version: int
    ruleset_version: str
    audit_ref: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class RiskEvaluationRecord(SQLModel, table=True):
    __tablename__ = "live_risk_evaluations"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('ALLOW','REJECT')", name="ck_risk_evaluation_decision"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    strategy_version: int
    mandate_version: int
    effective_risk_version: int
    platform_policy_version: str
    venue_metadata_version: str
    ruleset_version: str
    reconciliation_ref: str = ""
    input_hash: str
    decision: str
    reject_code: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)


class HaltIncident(SQLModel, table=True):
    __tablename__ = "live_halt_incidents"
    __table_args__ = (
        CheckConstraint(
            "severity IN ('info','warning','critical')", name="ck_halt_incident_severity"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    trigger: str
    severity: str
    bypass_grace: bool = False
    requires_manual_recovery: bool = False
    detail_json: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    resolved: bool = False
    resolved_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class HealthQuorumObservation(SQLModel, table=True):
    __tablename__ = "live_health_quorum_observations"
    __table_args__ = (
        CheckConstraint(_ENV_CHECK, name="ck_health_quorum_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str
    path: str
    provider_group: str
    healthy: bool
    critical: bool = False
    observer_identity: str
    observed_at: datetime = Field(default_factory=utcnow, index=True)
    created_at: datetime = Field(default_factory=utcnow)


_EMERGENCY_DECIMALS = (
    "reconciled_position_before", "normal_slippage_bps", "selected_slippage_bps",
    "max_slippage_bps", "limit_price", "requested_qty", "filled_qty",
    "cancelled_remainder", "resulting_position",
)


class EmergencyExitAttempt(SQLModel, table=True):
    __tablename__ = "live_emergency_exit_attempts"

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    attempt_number: int
    reconciled_position_before: Decimal = decimal_field("0")
    normal_slippage_bps: Decimal = decimal_field("0")
    selected_slippage_bps: Decimal = decimal_field("0")
    max_slippage_bps: Decimal = decimal_field("0")
    limit_price: Decimal = decimal_field("0")
    requested_qty: Decimal = decimal_field("0")
    filled_qty: Decimal = decimal_field("0")
    cancelled_remainder: Decimal = decimal_field("0")
    resulting_position: Decimal = decimal_field("0")
    order_book_ms: int = 0
    venue_result: str = ""
    retry_delay_ms: int = 0
    ruleset_version: str = ""
    created_at: datetime = Field(default_factory=utcnow)

    def __init__(self, **data: object) -> None:
        _reject_floats("EmergencyExitAttempt", _EMERGENCY_DECIMALS, data)
        super().__init__(**data)


class RecoveryObservation(SQLModel, table=True):
    __tablename__ = "live_recovery_observations"

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    healthy: bool
    gate_json: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    observed_at: datetime = Field(default_factory=utcnow, index=True)
    created_at: datetime = Field(default_factory=utcnow)


class RecoveryDecision(SQLModel, table=True):
    __tablename__ = "live_recovery_decisions"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('manual','automatic')", name="ck_recovery_decision_mode"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    mode: str
    can_resume: bool
    reason: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class RevocationRecord(SQLModel, table=True):
    __tablename__ = "live_revocation_records"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','complete')", name="ck_revocation_status"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id", index=True)
    credential_version: int
    ordering_step: int = 0
    status: str = "pending"
    venue_confirmed: bool = False
    user_action_required: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class SigningDomainVerification(SQLModel, table=True):
    """Proof that a signing domain / chain id was verified for an environment.

    The signer refuses to sign unless a matching, verified record exists for its
    environment + SDK + configuration versions (the SDK URL heuristic is never
    authoritative). Mainnet requires its own record.
    """

    __tablename__ = "live_signing_domain_verifications"
    __table_args__ = (
        UniqueConstraint(
            "environment", "sdk_version", "config_version",
            name="uq_signing_domain_ver",
        ),
        CheckConstraint(_ENV_CHECK, name="ck_signing_domain_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str
    sdk_version: str
    configured_signing_domain: str
    configured_chain_id: int
    config_version: str
    verified_at: datetime
    sanitized_venue_result: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    evidence_hash: str
    verifier_identity: str
    created_at: datetime = Field(default_factory=utcnow)
