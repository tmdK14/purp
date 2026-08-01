"""Eligibility decisioning & action mapping (Plan 4, Decision A2).

The action mapping is a **pure, policy-driven** function: an
:class:`EligibilityDecision`'s ``state`` + ``reason_code`` map to an
:class:`EligibilityAction` — a frozen set of booleans plus a flatten predicate.
The mapping never hardcodes provider strings; which rejection reasons are
"sanctions class" vs "declaration class", and which reasons carry an explicit
flatten rule, are carried by a versioned :class:`EligibilityPolicy`.

Key invariants (Decision A2):

* An APPROVED decision is only useful while it is *current* (not expired):
  :func:`is_current_approved`.
* A flatten is **never** authorized on a label alone. ``flatten_permitted_if``
  returns True only when a reason-linked policy rule is present *and*
  authoritative exposure, safe venue/market data, and normal emergency-control
  limits are all confirmed by the caller.
* UNKNOWN / EXPIRED / PROVIDER_UNAVAILABLE / MANUAL_REVIEW fail closed for
  activation but preserve risk-reducing & emergency actions and never flatten.

No floats anywhere in the decision logic.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from sqlmodel import Session, select

from app.trading.models.compliance import EligibilityDecision


class EligibilityState(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"
    MANUAL_REVIEW = "MANUAL_REVIEW"
    EXPIRED = "EXPIRED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"


class ReasonCode(str, Enum):
    """Canonical rejection reason codes.

    Reason codes — not free-form labels — drive the action mapping. The policy
    classifies each code; an unrecognised code is treated as the most
    conservative (hard-block) class.
    """

    SANCTIONS = "SANCTIONS"
    LEGAL_PROHIBITION = "LEGAL_PROHIBITION"
    VENUE_INELIGIBLE = "VENUE_INELIGIBLE"
    JURISDICTION = "JURISDICTION"
    AGE = "AGE"


@dataclass(frozen=True, slots=True)
class EligibilityPolicy:
    """Versioned classification policy for the action mapping.

    * ``sanctions_class_reasons`` — rejections that block *everything* new and
      disable the normal signer policy (sanctions / legal prohibition / venue
      ineligibility).
    * ``declaration_class_reasons`` — age/jurisdiction declaration
      inconsistencies: block new exposure & activation but permit reduce-only
      exit and withdrawal-readiness.
    * ``flatten_reasons`` — the subset of reasons that carry an *explicit*
      flatten rule. Membership here is necessary (never sufficient) for a
      flatten to be permitted.
    """

    version: int
    sanctions_class_reasons: frozenset[str] = frozenset(
        {ReasonCode.SANCTIONS, ReasonCode.LEGAL_PROHIBITION, ReasonCode.VENUE_INELIGIBLE}
    )
    declaration_class_reasons: frozenset[str] = frozenset(
        {ReasonCode.JURISDICTION, ReasonCode.AGE}
    )
    flatten_reasons: frozenset[str] = frozenset()

    def is_sanctions_class(self, reason_code: Optional[str]) -> bool:
        return reason_code in self.sanctions_class_reasons

    def is_declaration_class(self, reason_code: Optional[str]) -> bool:
        return reason_code in self.declaration_class_reasons

    def has_flatten_rule(self, reason_code: Optional[str]) -> bool:
        return reason_code in self.flatten_reasons


def default_policy(version: int = 1) -> EligibilityPolicy:
    """The default classification. ``flatten_reasons`` is empty by default: a
    flatten rule must be explicitly enabled per reason."""

    return EligibilityPolicy(version=version)


@dataclass(frozen=True, slots=True)
class EligibilityAction:
    """The action set an eligibility decision authorizes/forbids.

    Booleans are expressed so that ``True`` on a ``block_*`` field forbids the
    action and ``True`` on an ``allow_*`` field permits it. ``block_new_exposure``
    means "do not *increase* exposure" (reduce-only is governed separately).
    """

    policy_version: int
    satisfies_activation: bool
    block_new_activation: bool
    block_reactivation: bool
    block_additional_risk: bool
    block_new_exposure: bool
    disable_signer_policy: bool
    allow_risk_reducing: bool
    allow_emergency: bool
    allow_reduce_only_exit: bool
    allow_withdrawal_readiness: bool
    requires_manual_review: bool
    requires_manual_recovery: bool
    # Necessary-but-not-sufficient precondition for a flatten: an explicit
    # reason-linked policy rule exists. Never authorizes a flatten on its own.
    flatten_reason_rule: bool = False

    def flatten_permitted_if(
        self,
        *,
        authoritative_exposure: bool,
        safe_venue_data: bool,
        emergency_controls_normal: bool,
    ) -> bool:
        """Return True only when EVERY flatten precondition holds.

        A flatten is authorized only when a reason-linked policy rule exists AND
        exposure is authoritative AND venue/market data is safe AND emergency
        controls are within normal limits. It is never authorized on the
        rejection label alone.
        """

        return (
            self.flatten_reason_rule
            and authoritative_exposure
            and safe_venue_data
            and emergency_controls_normal
        )

    # Alias — same predicate, "flatten_permitted" reads naturally at call sites.
    flatten_permitted = flatten_permitted_if


def _approved_action(policy: EligibilityPolicy) -> EligibilityAction:
    return EligibilityAction(
        policy_version=policy.version,
        satisfies_activation=True,
        block_new_activation=False,
        block_reactivation=False,
        block_additional_risk=False,
        block_new_exposure=False,
        disable_signer_policy=False,
        allow_risk_reducing=True,
        allow_emergency=True,
        allow_reduce_only_exit=True,
        allow_withdrawal_readiness=True,
        requires_manual_review=False,
        requires_manual_recovery=False,
        flatten_reason_rule=False,
    )


def _sanctions_reject_action(
    policy: EligibilityPolicy, reason_code: Optional[str]
) -> EligibilityAction:
    # Hard block: block everything new, disable normal signer policy, permit
    # only risk-reducing & emergency actions. Always manual review + recovery.
    return EligibilityAction(
        policy_version=policy.version,
        satisfies_activation=False,
        block_new_activation=True,
        block_reactivation=True,
        block_additional_risk=True,
        block_new_exposure=True,
        disable_signer_policy=True,
        allow_risk_reducing=True,
        allow_emergency=True,
        allow_reduce_only_exit=True,
        allow_withdrawal_readiness=False,
        requires_manual_review=True,
        requires_manual_recovery=True,
        # A flatten rule must be explicitly linked to this reason in policy;
        # the predicate still requires the runtime safety flags.
        flatten_reason_rule=policy.has_flatten_rule(reason_code),
    )


def _declaration_reject_action(policy: EligibilityPolicy) -> EligibilityAction:
    # Age/jurisdiction inconsistency: block activation/reactivation/additional
    # risk and do not increase exposure, but permit reduce-only exit and
    # withdrawal-readiness. Never flatten.
    return EligibilityAction(
        policy_version=policy.version,
        satisfies_activation=False,
        block_new_activation=True,
        block_reactivation=True,
        block_additional_risk=True,
        block_new_exposure=True,
        disable_signer_policy=False,
        allow_risk_reducing=True,
        allow_emergency=True,
        allow_reduce_only_exit=True,
        allow_withdrawal_readiness=True,
        requires_manual_review=True,
        requires_manual_recovery=False,
        flatten_reason_rule=False,
    )


def _fail_closed_action(
    policy: EligibilityPolicy, *, requires_manual_review: bool
) -> EligibilityAction:
    # UNKNOWN / EXPIRED / PROVIDER_UNAVAILABLE / MANUAL_REVIEW: fail closed for
    # activation, block new exposure (the prior approval is no longer current),
    # preserve risk-reducing & emergency actions, never flatten.
    return EligibilityAction(
        policy_version=policy.version,
        satisfies_activation=False,
        block_new_activation=True,
        block_reactivation=True,
        block_additional_risk=True,
        block_new_exposure=True,
        disable_signer_policy=False,
        allow_risk_reducing=True,
        allow_emergency=True,
        allow_reduce_only_exit=True,
        allow_withdrawal_readiness=True,
        requires_manual_review=requires_manual_review,
        requires_manual_recovery=False,
        flatten_reason_rule=False,  # never flatten on unavailable/expired
    )


def eligibility_action(
    *,
    state: str,
    reason_code: Optional[str] = None,
    policy: EligibilityPolicy,
) -> EligibilityAction:
    """Pure map from (state, reason_code) to an :class:`EligibilityAction`.

    Driven entirely by ``policy``; no provider strings are inspected. A REJECTED
    decision whose reason is not recognised by the policy is treated as the most
    conservative (sanctions-class hard block).
    """

    # Normalize to the canonical string value (accepts str or enum member).
    state = EligibilityState(state).value

    if state == EligibilityState.APPROVED:
        return _approved_action(policy)

    if state == EligibilityState.REJECTED:
        if policy.is_declaration_class(reason_code):
            return _declaration_reject_action(policy)
        # Sanctions class or any unrecognised reason -> most conservative.
        return _sanctions_reject_action(policy, reason_code)

    if state == EligibilityState.MANUAL_REVIEW:
        return _fail_closed_action(policy, requires_manual_review=True)

    # UNKNOWN / EXPIRED / PROVIDER_UNAVAILABLE.
    return _fail_closed_action(policy, requires_manual_review=False)


def _as_aware(dt: datetime) -> datetime:
    """Treat a naive timestamp as UTC (SQLite round-trips drop tzinfo)."""

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def is_current_approved(decision: EligibilityDecision, now: datetime) -> bool:
    """True only if ``decision`` is APPROVED and not past ``expires_at``.

    An expired APPROVED decision is *not* current — the caller should treat it
    as EXPIRED (fail closed).
    """

    if decision.state != EligibilityState.APPROVED:
        return False
    if decision.expires_at is None:
        return True
    return _as_aware(decision.expires_at) > _as_aware(now)


class EligibilityService:
    """Records append-only :class:`EligibilityDecision` rows and answers the
    current eligibility state for a user/environment."""

    def record_decision(
        self,
        session: Session,
        *,
        environment: str,
        user_id: int,
        state: str,
        provider: str,
        provider_event_id: str,
        eligibility_policy_version: int,
        reason_code: Optional[str] = None,
        live_agent_id: Optional[int] = None,
        provider_evidence_ref: Optional[str] = None,
        expires_at: Optional[datetime] = None,
    ) -> EligibilityDecision:
        """Idempotent by ``(provider, provider_event_id)``.

        Returns the existing row when the same provider event was already
        recorded; the append-only table is never duplicated.
        """

        existing = session.exec(
            select(EligibilityDecision).where(
                EligibilityDecision.provider == provider,
                EligibilityDecision.provider_event_id == provider_event_id,
            )
        ).first()
        if existing is not None:
            return existing

        row = EligibilityDecision(
            environment=environment,
            user_id=user_id,
            live_agent_id=live_agent_id,
            state=EligibilityState(state).value,
            reason_code=reason_code,
            eligibility_policy_version=eligibility_policy_version,
            provider=provider,
            provider_event_id=provider_event_id,
            provider_evidence_ref=provider_evidence_ref,
            expires_at=expires_at,
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return row

    def latest_decision(
        self, session: Session, *, user_id: int, environment: str
    ) -> Optional[EligibilityDecision]:
        return session.exec(
            select(EligibilityDecision)
            .where(
                EligibilityDecision.user_id == user_id,
                EligibilityDecision.environment == environment,
            )
            .order_by(
                EligibilityDecision.created_at.desc(),  # type: ignore[attr-defined]
                EligibilityDecision.id.desc(),  # type: ignore[attr-defined]
            )
        ).first()

    def current_state(
        self, session: Session, *, user_id: int, environment: str, now: datetime
    ) -> EligibilityState:
        """The effective current state.

        No decision on record -> UNKNOWN (fail closed). An APPROVED decision
        that has expired collapses to EXPIRED.
        """

        latest = self.latest_decision(
            session, user_id=user_id, environment=environment
        )
        if latest is None:
            return EligibilityState.UNKNOWN
        if latest.state == EligibilityState.APPROVED and not is_current_approved(
            latest, now
        ):
            return EligibilityState.EXPIRED
        return EligibilityState(latest.state)


__all__ = [
    "EligibilityState",
    "ReasonCode",
    "EligibilityPolicy",
    "default_policy",
    "EligibilityAction",
    "eligibility_action",
    "is_current_approved",
    "EligibilityService",
]
