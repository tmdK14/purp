"""TDD coverage for Plan 4 wallet screening (Decision A2).

Pins:

* SANCTIONED maps to a sanctions-class REJECTED eligibility contribution.
* CLEAR contributes nothing positive (never grants eligibility on its own).
* Screening decision recording is append-only & idempotent by
  ``(provider, provider_event_id)``.
* The provider production default fails closed (PROVIDER_UNAVAILABLE, never
  CLEAR); a test fixture may return a configured result.
"""
from __future__ import annotations

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401
from app.trading.compliance.eligibility import EligibilityState, ReasonCode
from app.trading.compliance.providers.fixtures import (
    FixtureWalletScreeningProvider,
)
from app.trading.compliance.providers.ports import (
    ProviderScreeningResult,
    UnavailableEligibilityProvider,
    UnavailableWalletScreeningProvider,
)
from app.trading.compliance.wallet_screening import (
    ScreeningResult,
    WalletScreeningService,
    screening_to_eligibility,
)
from app.trading.models.compliance import WalletScreeningDecision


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
# result -> eligibility contribution
# --------------------------------------------------------------------------- #
def test_sanctioned_maps_to_rejected_sanctions():
    contribution = screening_to_eligibility(ScreeningResult.SANCTIONED)
    assert contribution.state == EligibilityState.REJECTED
    assert contribution.reason_code == ReasonCode.SANCTIONS.value


def test_clear_contributes_nothing_positive():
    contribution = screening_to_eligibility(ScreeningResult.CLEAR)
    assert contribution.state is None


def test_flagged_maps_to_manual_review():
    contribution = screening_to_eligibility(ScreeningResult.FLAGGED)
    assert contribution.state == EligibilityState.MANUAL_REVIEW


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (ScreeningResult.UNKNOWN, EligibilityState.UNKNOWN),
        (ScreeningResult.PROVIDER_UNAVAILABLE, EligibilityState.PROVIDER_UNAVAILABLE),
    ],
)
def test_unknown_and_unavailable_fail_closed(result, expected):
    contribution = screening_to_eligibility(result)
    assert contribution.state == expected


# --------------------------------------------------------------------------- #
# provider fail-closed defaults
# --------------------------------------------------------------------------- #
def test_unavailable_screening_provider_fails_closed_never_clear():
    provider = UnavailableWalletScreeningProvider()
    result = provider.screen_wallet(
        user_id=1, environment="mainnet", wallet_address="0xabc"
    )
    assert result.result == ScreeningResult.PROVIDER_UNAVAILABLE
    assert result.result != ScreeningResult.CLEAR


def test_unavailable_eligibility_provider_fails_closed_never_approved():
    provider = UnavailableEligibilityProvider()
    result = provider.check_eligibility(user_id=1, environment="mainnet")
    assert result.state == EligibilityState.PROVIDER_UNAVAILABLE
    assert result.state != EligibilityState.APPROVED


def test_fixture_provider_returns_configured_result():
    configured = ProviderScreeningResult(
        result=ScreeningResult.SANCTIONED,
        provider="test-fixture",
        provider_event_id="evt-x",
        risk_category="OFAC",
    )
    provider = FixtureWalletScreeningProvider(result=configured)
    out = provider.screen_wallet(
        user_id=1, environment="mainnet", wallet_address="0xabc"
    )
    assert out is configured
    assert out.result == ScreeningResult.SANCTIONED


# --------------------------------------------------------------------------- #
# idempotent recording
# --------------------------------------------------------------------------- #
def test_record_decision_idempotent_by_provider_event(session):
    svc = WalletScreeningService()
    first = svc.record_decision(
        session,
        environment="mainnet",
        user_id=3,
        wallet_address="0xdead",
        result=ScreeningResult.SANCTIONED,
        provider="chainalysis",
        provider_event_id="dup",
        screening_policy_version=1,
        risk_category="OFAC",
    )
    again = svc.record_decision(
        session,
        environment="mainnet",
        user_id=3,
        wallet_address="0xdead",
        result=ScreeningResult.CLEAR,  # ignored — same provider event
        provider="chainalysis",
        provider_event_id="dup",
        screening_policy_version=1,
    )
    assert again.id == first.id
    assert again.result == ScreeningResult.SANCTIONED.value
    rows = session.exec(
        select(WalletScreeningDecision).where(
            WalletScreeningDecision.provider == "chainalysis",
            WalletScreeningDecision.provider_event_id == "dup",
        )
    ).all()
    assert len(rows) == 1


def test_latest_decision_returns_most_recent(session):
    svc = WalletScreeningService()
    svc.record_decision(
        session,
        environment="mainnet",
        user_id=5,
        wallet_address="0xbeef",
        result=ScreeningResult.CLEAR,
        provider="chainalysis",
        provider_event_id="e1",
        screening_policy_version=1,
    )
    svc.record_decision(
        session,
        environment="mainnet",
        user_id=5,
        wallet_address="0xbeef",
        result=ScreeningResult.SANCTIONED,
        provider="chainalysis",
        provider_event_id="e2",
        screening_policy_version=1,
    )
    latest = svc.latest_decision(
        session, user_id=5, environment="mainnet", wallet_address="0xbeef"
    )
    assert latest is not None
    assert latest.result == ScreeningResult.SANCTIONED.value
