"""TDD coverage for Plan 4 eligibility action mapping & service (Decision A2).

Pins the pure mapping guarantees:

* APPROVED (current) satisfies the eligibility portion of activation.
* Sanctions-class REJECTED blocks everything new, disables the normal signer
  policy, permits only risk-reducing & emergency actions, and never flattens on
  the label alone — ``flatten_permitted_if`` is True only when a reason-linked
  policy rule AND authoritative exposure AND safe data are all set.
* Age/jurisdiction REJECTED permits reduce-only exit & withdrawal-readiness but
  blocks new exposure and activation; never flattens.
* UNKNOWN / EXPIRED / PROVIDER_UNAVAILABLE / MANUAL_REVIEW fail closed for
  activation, preserve risk-reducing & emergency actions, and never flatten.
* An expired APPROVED decision is not current.
* Decision recording is append-only and idempotent by
  ``(provider, provider_event_id)``.

DB tests use the repo-standard in-memory SQLite engine.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

# Importing the app models registers the compliance tables in shared metadata.
import app.trading.models  # noqa: F401
from app.trading.compliance.eligibility import (
    EligibilityPolicy,
    EligibilityService,
    EligibilityState,
    ReasonCode,
    default_policy,
    eligibility_action,
    is_current_approved,
)
from app.trading.models.compliance import EligibilityDecision


def _now() -> datetime:
    return datetime.now(timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as value:
        yield value


# --------------------------------------------------------------------------- #
# APPROVED satisfies activation
# --------------------------------------------------------------------------- #
def test_approved_satisfies_activation_and_blocks_nothing():
    action = eligibility_action(state=EligibilityState.APPROVED, policy=default_policy())
    assert action.satisfies_activation is True
    assert action.block_new_activation is False
    assert action.block_reactivation is False
    assert action.block_additional_risk is False
    assert action.block_new_exposure is False
    assert action.disable_signer_policy is False
    assert action.requires_manual_review is False
    # Never flatten an approved decision, even with all runtime flags set.
    assert (
        action.flatten_permitted_if(
            authoritative_exposure=True,
            safe_venue_data=True,
            emergency_controls_normal=True,
        )
        is False
    )


# --------------------------------------------------------------------------- #
# Sanctions-class REJECTED: hard block, emergency/risk-reducing only, no auto-flatten
# --------------------------------------------------------------------------- #
def test_sanctions_reject_hard_blocks_and_only_emergency_risk_reducing():
    action = eligibility_action(
        state=EligibilityState.REJECTED,
        reason_code=ReasonCode.SANCTIONS,
        policy=default_policy(),
    )
    assert action.satisfies_activation is False
    assert action.block_new_exposure is True
    assert action.block_reactivation is True
    assert action.block_additional_risk is True
    assert action.block_new_activation is True
    assert action.disable_signer_policy is True
    assert action.allow_risk_reducing is True
    assert action.allow_emergency is True
    assert action.requires_manual_review is True
    assert action.requires_manual_recovery is True
    # Withdrawal-readiness is NOT permitted for a sanctioned rejection.
    assert action.allow_withdrawal_readiness is False


def test_sanctions_reject_no_flatten_on_label_alone_even_with_safe_flags():
    # Default policy carries NO flatten rule for the sanctions reason.
    action = eligibility_action(
        state=EligibilityState.REJECTED,
        reason_code=ReasonCode.SANCTIONS,
        policy=default_policy(),
    )
    assert action.flatten_reason_rule is False
    assert (
        action.flatten_permitted_if(
            authoritative_exposure=True,
            safe_venue_data=True,
            emergency_controls_normal=True,
        )
        is False
    )


def test_sanctions_reject_flatten_only_when_rule_and_all_flags_set():
    # A policy that links an explicit flatten rule to the sanctions reason.
    policy = EligibilityPolicy(
        version=7,
        flatten_reasons=frozenset({ReasonCode.SANCTIONS}),
    )
    action = eligibility_action(
        state=EligibilityState.REJECTED,
        reason_code=ReasonCode.SANCTIONS,
        policy=policy,
    )
    assert action.flatten_reason_rule is True
    # Rule present but any missing runtime flag -> still no flatten.
    assert (
        action.flatten_permitted_if(
            authoritative_exposure=False,
            safe_venue_data=True,
            emergency_controls_normal=True,
        )
        is False
    )
    assert (
        action.flatten_permitted_if(
            authoritative_exposure=True,
            safe_venue_data=False,
            emergency_controls_normal=True,
        )
        is False
    )
    assert (
        action.flatten_permitted_if(
            authoritative_exposure=True,
            safe_venue_data=True,
            emergency_controls_normal=False,
        )
        is False
    )
    # Only when rule + ALL flags hold is a flatten permitted.
    assert (
        action.flatten_permitted_if(
            authoritative_exposure=True,
            safe_venue_data=True,
            emergency_controls_normal=True,
        )
        is True
    )


def test_flatten_permitted_alias_matches_predicate():
    policy = EligibilityPolicy(version=1, flatten_reasons=frozenset({ReasonCode.SANCTIONS}))
    action = eligibility_action(
        state=EligibilityState.REJECTED, reason_code=ReasonCode.SANCTIONS, policy=policy
    )
    assert action.flatten_permitted(
        authoritative_exposure=True,
        safe_venue_data=True,
        emergency_controls_normal=True,
    ) is True


def test_unrecognised_reject_reason_defaults_to_hard_block():
    action = eligibility_action(
        state=EligibilityState.REJECTED,
        reason_code="SOME_GENERIC_LABEL",
        policy=default_policy(),
    )
    # Most conservative: hard block, no flatten on a generic label.
    assert action.disable_signer_policy is True
    assert action.block_new_exposure is True
    assert action.flatten_reason_rule is False
    assert (
        action.flatten_permitted_if(
            authoritative_exposure=True,
            safe_venue_data=True,
            emergency_controls_normal=True,
        )
        is False
    )


# --------------------------------------------------------------------------- #
# Age/jurisdiction REJECTED: allow reduce-only & withdrawal, block new exposure
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("reason", [ReasonCode.AGE, ReasonCode.JURISDICTION])
def test_declaration_reject_allows_reduce_only_and_withdrawal(reason):
    action = eligibility_action(
        state=EligibilityState.REJECTED, reason_code=reason, policy=default_policy()
    )
    assert action.satisfies_activation is False
    assert action.block_new_activation is True
    assert action.block_reactivation is True
    assert action.block_additional_risk is True
    assert action.block_new_exposure is True  # do not increase exposure
    assert action.allow_reduce_only_exit is True
    assert action.allow_withdrawal_readiness is True
    assert action.disable_signer_policy is False
    assert action.requires_manual_review is True
    # No flatten for a declaration inconsistency.
    assert (
        action.flatten_permitted_if(
            authoritative_exposure=True,
            safe_venue_data=True,
            emergency_controls_normal=True,
        )
        is False
    )


# --------------------------------------------------------------------------- #
# UNKNOWN / EXPIRED / PROVIDER_UNAVAILABLE / MANUAL_REVIEW: fail closed, no flatten
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "state",
    [
        EligibilityState.UNKNOWN,
        EligibilityState.EXPIRED,
        EligibilityState.PROVIDER_UNAVAILABLE,
        EligibilityState.MANUAL_REVIEW,
    ],
)
def test_non_terminal_states_fail_closed_but_do_not_flatten(state):
    action = eligibility_action(state=state, policy=default_policy())
    assert action.satisfies_activation is False
    assert action.block_new_activation is True
    assert action.block_reactivation is True
    assert action.block_additional_risk is True
    assert action.block_new_exposure is True
    # Risk-reducing & emergency actions are preserved.
    assert action.allow_risk_reducing is True
    assert action.allow_emergency is True
    # Never flatten solely because a provider is unavailable / a decision expired.
    assert action.flatten_reason_rule is False
    assert (
        action.flatten_permitted_if(
            authoritative_exposure=True,
            safe_venue_data=True,
            emergency_controls_normal=True,
        )
        is False
    )


def test_manual_review_requires_manual_review_flag():
    action = eligibility_action(
        state=EligibilityState.MANUAL_REVIEW, policy=default_policy()
    )
    assert action.requires_manual_review is True


# --------------------------------------------------------------------------- #
# Expired APPROVED is not current
# --------------------------------------------------------------------------- #
def test_expired_approved_is_not_current():
    now = _now()
    fresh = EligibilityDecision(
        environment="mainnet",
        user_id=1,
        state=EligibilityState.APPROVED.value,
        eligibility_policy_version=1,
        provider="p",
        provider_event_id="e-fresh",
        expires_at=now + timedelta(hours=1),
    )
    stale = EligibilityDecision(
        environment="mainnet",
        user_id=1,
        state=EligibilityState.APPROVED.value,
        eligibility_policy_version=1,
        provider="p",
        provider_event_id="e-stale",
        expires_at=now - timedelta(seconds=1),
    )
    assert is_current_approved(fresh, now) is True
    assert is_current_approved(stale, now) is False


def test_non_approved_is_never_current():
    now = _now()
    rejected = EligibilityDecision(
        environment="mainnet",
        user_id=1,
        state=EligibilityState.REJECTED.value,
        eligibility_policy_version=1,
        provider="p",
        provider_event_id="e-rej",
        expires_at=now + timedelta(hours=1),
    )
    assert is_current_approved(rejected, now) is False


# --------------------------------------------------------------------------- #
# Service: current_state + idempotent recording
# --------------------------------------------------------------------------- #
def test_current_state_unknown_when_no_decisions(session):
    svc = EligibilityService()
    assert (
        svc.current_state(session, user_id=42, environment="mainnet", now=_now())
        == EligibilityState.UNKNOWN
    )


def test_current_state_returns_latest_and_expires_approved(session):
    svc = EligibilityService()
    now = _now()
    svc.record_decision(
        session,
        environment="mainnet",
        user_id=7,
        state=EligibilityState.APPROVED,
        provider="acme",
        provider_event_id="evt-1",
        eligibility_policy_version=1,
        expires_at=now + timedelta(hours=1),
    )
    assert (
        svc.current_state(session, user_id=7, environment="mainnet", now=now)
        == EligibilityState.APPROVED
    )
    # After expiry the current state collapses to EXPIRED (fail closed).
    later = now + timedelta(hours=2)
    assert (
        svc.current_state(session, user_id=7, environment="mainnet", now=later)
        == EligibilityState.EXPIRED
    )


def test_record_decision_idempotent_by_provider_event(session):
    svc = EligibilityService()
    first = svc.record_decision(
        session,
        environment="mainnet",
        user_id=9,
        state=EligibilityState.REJECTED,
        reason_code=ReasonCode.SANCTIONS,
        provider="acme",
        provider_event_id="dup-evt",
        eligibility_policy_version=1,
    )
    again = svc.record_decision(
        session,
        environment="mainnet",
        user_id=9,
        state=EligibilityState.APPROVED,  # ignored — same provider event
        provider="acme",
        provider_event_id="dup-evt",
        eligibility_policy_version=1,
    )
    assert again.id == first.id
    assert again.state == EligibilityState.REJECTED.value
    rows = session.exec(
        select(EligibilityDecision).where(
            EligibilityDecision.provider == "acme",
            EligibilityDecision.provider_event_id == "dup-evt",
        )
    ).all()
    assert len(rows) == 1
