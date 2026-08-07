"""Plan 3 signer/halt/emergency/recovery persistence guarantees."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
import sqlalchemy
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401  registers tables + immutability guard
from app.tests.trading.execution._support import seed_live_agent
from app.trading.models.immutability import ImmutableRecordError
from app.trading.models.signer import (
    CredentialLifecycleEvent,
    EmergencyExitAttempt,
    HaltIncident,
    RiskEvaluationRecord,
    SignerDecisionRecord,
    SignerPolicy,
    SigningRequestRecord,
    WrappedCredentialRef,
)

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def test_lifecycle_event_is_append_only(session):
    ctx = seed_live_agent(session)
    ev = CredentialLifecycleEvent(
        live_agent_id=ctx.live_agent_id, credential_version=1,
        from_state="GENERATED", to_state="WRAPPED", actor="signer",
    )
    session.add(ev)
    session.commit()
    ev.actor = "tamper"
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_signer_decision_has_no_signed_tx_field():
    fields = set(SignerDecisionRecord.model_fields)
    assert fields.isdisjoint({"signed_tx", "tx_info", "private_key", "dek"})


def test_wrapped_credential_stores_no_plaintext():
    fields = set(WrappedCredentialRef.model_fields)
    assert {"credential_ciphertext", "encrypted_dek", "nonce", "context_hash"} <= fields
    assert fields.isdisjoint({"private_key", "plaintext", "dek", "raw"})


def test_one_active_signer_policy_per_agent_env(session):
    ctx = seed_live_agent(session)
    session.add(SignerPolicy(live_agent_id=ctx.live_agent_id, environment="testnet",
                             policy_version=1, status="active"))
    session.commit()
    # A second ACTIVE policy for the same (agent, environment) is refused.
    session.add(SignerPolicy(live_agent_id=ctx.live_agent_id, environment="testnet",
                             policy_version=2, status="active"))
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        session.commit()
    session.rollback()
    # But disabling v1 and adding a new active v2 is allowed.
    p1 = session.exec(sqlalchemy.select(SignerPolicy)).scalar_one()
    p1.status = "disabled"
    p1.disabled_at = NOW
    session.add(p1)
    session.commit()
    session.add(SignerPolicy(live_agent_id=ctx.live_agent_id, environment="testnet",
                             policy_version=2, status="active"))
    session.commit()


def test_signing_request_id_and_replay_nonce_unique(session):
    ctx = seed_live_agent(session)

    def _req(request_id, nonce):
        return SigningRequestRecord(
            request_id=request_id, live_agent_id=ctx.live_agent_id, subaccount_index=11,
            environment="testnet", kind="create_limit_ioc_order", request_hash="h",
            replay_nonce=nonce, fencing_generation=1, policy_version=1,
            mandate_version=1, effective_risk_version=1, ruleset_version="1.1.0",
        )

    session.add(_req("r1", "n1"))
    session.commit()
    session.add(_req("r1", "n2"))  # duplicate request_id
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        session.commit()
    session.rollback()
    session.add(_req("r2", "n1"))  # duplicate replay nonce for same agent+env
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        session.commit()


def test_environment_check_rejects_paper(session):
    ctx = seed_live_agent(session)
    session.add(SignerPolicy(live_agent_id=ctx.live_agent_id, environment="restricted_live",
                             policy_version=1, status="active"))
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        session.commit()


def test_emergency_attempt_decimals_and_float_rejection(session):
    ctx = seed_live_agent(session)
    a = EmergencyExitAttempt(
        live_agent_id=ctx.live_agent_id, attempt_number=0,
        reconciled_position_before=Decimal("0.5"), selected_slippage_bps=Decimal("60"),
        max_slippage_bps=Decimal("150"), limit_price=Decimal("1990.00"),
        requested_qty=Decimal("0.5"), filled_qty=Decimal("0.2"),
        cancelled_remainder=Decimal("0.3"), resulting_position=Decimal("0.3"),
        order_book_ms=1, venue_result="partial", retry_delay_ms=100, ruleset_version="1.1.0",
    )
    session.add(a)
    session.commit()
    session.refresh(a)
    assert a.limit_price == Decimal("1990.00")
    with pytest.raises(TypeError):
        EmergencyExitAttempt(live_agent_id=ctx.live_agent_id, attempt_number=1,
                             limit_price=1990.0)  # float rejected


def test_halt_incident_resolution_is_mutable_but_trigger_frozen(session):
    ctx = seed_live_agent(session)
    h = HaltIncident(live_agent_id=ctx.live_agent_id, trigger="daily_loss_breach",
                     severity="critical", bypass_grace=False, requires_manual_recovery=True)
    session.add(h)
    session.commit()
    h.resolved = True
    h.resolved_at = NOW
    session.add(h)
    session.commit()  # allowed
    h.trigger = "changed"
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_risk_evaluation_is_immutable(session):
    ctx = seed_live_agent(session)
    r = RiskEvaluationRecord(
        live_agent_id=ctx.live_agent_id, strategy_version=1, mandate_version=1,
        effective_risk_version=1, platform_policy_version="p1", venue_metadata_version="v1",
        ruleset_version="1.1.0", input_hash="h", decision="ALLOW",
    )
    session.add(r)
    session.commit()
    session.delete(r)
    with pytest.raises(ImmutableRecordError):
        session.flush()
