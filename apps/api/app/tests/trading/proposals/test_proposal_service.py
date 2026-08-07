"""Phase 3A: proposal domain-service tests (DB-backed).

Covers idempotency, duplicate prevention, expiry, manual/autonomous approval,
the submission hard-block, and audit sanitation.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

# Populate SQLModel metadata + register the immutability guard.
import app.models  # noqa: F401
import app.v1.models  # noqa: F401
import app.trading.models  # noqa: F401

from app.trading.domain.proposal_states import ProposalState
from app.trading.execution import proposal_service as ps
from app.trading.execution.proposal_identity import idempotency_key_fingerprint
from app.trading.execution.proposal_service import (
    ActorType,
    AutonomyContext,
    DuplicateReason,
    ProposalDraft,
    SubmissionDisabledError,
    advance_to_submitting,
    approve_proposal,
    can_autonomously_approve,
    cancel_proposal,
    create_proposal,
    expire_due_proposals,
    list_active_proposals,
    reject_proposal,
)
from app.trading.models.proposals import ProposalTransition, TradeProposal
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.venues.lighter.types import MarketMeta


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #
@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(eng)
    return eng


@pytest.fixture()
def session(engine):
    with Session(engine) as s:
        yield s


@pytest.fixture()
def meta() -> MarketMeta:
    return MarketMeta(
        market_id=1,
        symbol="ETH",
        status="active",
        size_decimals=3,
        price_decimals=2,
        min_base_amount=Decimal("0.001"),
        min_quote_amount=Decimal("1"),
        taker_fee=Decimal("0.001"),
        maker_fee=Decimal("0.001"),
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def make_draft(now: datetime, **overrides) -> ProposalDraft:
    base = dict(
        live_agent_id=1,
        agent_id=1,
        strategy_version_id=1,
        environment="mainnet",
        market="ETH",
        market_id=1,
        side="buy",
        order_type="LIMIT",
        time_in_force="GOOD_TILL_TIME",
        reduce_only=False,
        quantity=Decimal("1.5"),
        price=Decimal("100"),
        stop_price=None,
        take_profit_price=None,
        rationale="because",
        confidence=None,
        generated_at=now,
        expires_at=now + timedelta(hours=1),
        strategy_run_id="run-1",
        market_snapshot_id="snap-1",
        risk_decision_id=None,
        approval_mode="MANUAL",
        correlation_id="corr-1",
    )
    base.update(overrides)
    return ProposalDraft(**base)


def _transitions(session: Session, proposal: TradeProposal) -> list[ProposalTransition]:
    return list(
        session.exec(
            select(ProposalTransition).where(
                ProposalTransition.proposal_pk == proposal.id
            )
        ).all()
    )


def _count_proposals(session: Session) -> int:
    return len(list(session.exec(select(TradeProposal)).all()))


# --------------------------------------------------------------------------- #
# Creation + idempotency
# --------------------------------------------------------------------------- #
def test_create_proposal_creates_proposed(session, meta):
    now = _now()
    res = create_proposal(
        session,
        draft=make_draft(now),
        meta=meta,
        idempotency_key="k1",
        actor_type=ActorType.USER,
        actor_id="u1",
        now=now,
    )
    assert res.created is True
    assert res.duplicate_reason is None
    assert res.proposal.state == ProposalState.PROPOSED.value
    assert res.proposal.proposal_id.startswith("prop_")
    assert res.proposal.prepared_preview_json is not None
    assert res.proposal.prepared_preview_json["submission_disabled"] is True


def test_same_key_same_payload_returns_existing_not_created(session, meta):
    now = _now()
    draft = make_draft(now)
    first = create_proposal(
        session, draft=draft, meta=meta, idempotency_key="k1",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    second = create_proposal(
        session, draft=draft, meta=meta, idempotency_key="k1",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    assert second.created is False
    assert second.duplicate_reason is None
    assert second.proposal.id == first.proposal.id
    assert _count_proposals(session) == 1


def test_same_key_different_payload_raises_conflict(session, meta):
    now = _now()
    create_proposal(
        session, draft=make_draft(now), meta=meta, idempotency_key="k1",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    # Same idempotency key, but a materially different order (different quantity).
    with pytest.raises(LiveApiError) as exc:
        create_proposal(
            session,
            draft=make_draft(now, quantity=Decimal("2.5")),
            meta=meta,
            idempotency_key="k1",
            actor_type=ActorType.USER,
            actor_id="u1",
            now=now,
        )
    assert exc.value.code is LiveErrorCode.IDEMPOTENCY_CONFLICT
    assert _count_proposals(session) == 1


def test_duplicate_same_inputs_different_key_returns_existing(session, meta):
    """Two creates with the SAME canonical inputs but DIFFERENT idempotency keys
    resolve to one logical proposal (duplicate detection)."""
    now = _now()
    draft = make_draft(now)
    first = create_proposal(
        session, draft=draft, meta=meta, idempotency_key="key-a",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    second = create_proposal(
        session, draft=draft, meta=meta, idempotency_key="key-b",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    assert second.created is False
    assert second.duplicate_reason in (
        DuplicateReason.PROPOSAL_DUPLICATE,
        DuplicateReason.CLIENT_ORDER_ID_DUPLICATE,
    )
    assert second.proposal.id == first.proposal.id
    assert _count_proposals(session) == 1


# --------------------------------------------------------------------------- #
# Manual approval
# --------------------------------------------------------------------------- #
def test_manual_approval_transitions_and_records_reason(session, meta):
    now = _now()
    res = create_proposal(
        session, draft=make_draft(now), meta=meta, idempotency_key="k1",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    approved = approve_proposal(session, risk_decision="ALLOW", proposal=res.proposal, actor_type=ActorType.USER,
        actor_id="approver", idempotency_key="k1", now=now,
    )
    assert approved.state == ProposalState.APPROVED.value
    assert approved.approved_by == "approver"
    reasons = [t.reason_code for t in _transitions(session, approved)]
    assert "manual_approval" in reasons


def test_manual_approval_is_idempotent(session, meta):
    now = _now()
    res = create_proposal(
        session, draft=make_draft(now), meta=meta, idempotency_key="k1",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    p = res.proposal
    approve_proposal(session, risk_decision="ALLOW", proposal=p, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k1", now=now)
    approve_proposal(session, risk_decision="ALLOW", proposal=p, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k1", now=now)
    assert p.state == ProposalState.APPROVED.value
    manual = [t for t in _transitions(session, p) if t.reason_code == "manual_approval"]
    assert len(manual) == 1


def test_reject_and_cancel(session, meta):
    now = _now()
    r1 = create_proposal(
        session, draft=make_draft(now), meta=meta, idempotency_key="k1",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    rejected = reject_proposal(
        session, proposal=r1.proposal, actor_type=ActorType.USER,
        actor_id="u1", idempotency_key=None, now=now,
    )
    assert rejected.state == ProposalState.REJECTED.value
    # idempotent
    reject_proposal(session, proposal=rejected, actor_type=ActorType.USER,
                    actor_id="u1", idempotency_key=None, now=now)
    assert rejected.state == ProposalState.REJECTED.value

    r2 = create_proposal(
        session, draft=make_draft(now, strategy_run_id="run-2"), meta=meta,
        idempotency_key="k2", actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    approve_proposal(session, risk_decision="ALLOW", proposal=r2.proposal, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k2", now=now)
    cancelled = cancel_proposal(
        session, proposal=r2.proposal, actor_type=ActorType.USER,
        actor_id="u1", idempotency_key=None, now=now,
    )
    assert cancelled.state == ProposalState.CANCELLED.value


# --------------------------------------------------------------------------- #
# Expiry
# --------------------------------------------------------------------------- #
def test_approve_after_expiry_raises_and_marks_expired(session, meta):
    now = _now()
    res = create_proposal(
        session, draft=make_draft(now, expires_at=now + timedelta(minutes=5)),
        meta=meta, idempotency_key="k1", actor_type=ActorType.USER,
        actor_id="u1", now=now,
    )
    later = now + timedelta(hours=1)
    with pytest.raises(LiveApiError) as exc:
        approve_proposal(session, risk_decision="ALLOW", proposal=res.proposal, actor_type=ActorType.USER,
            actor_id="u1", idempotency_key="k1", now=later,
        )
    assert exc.value.code is LiveErrorCode.PROPOSAL_EXPIRED
    session.refresh(res.proposal)
    assert res.proposal.state == ProposalState.EXPIRED.value


def test_expire_due_proposals_transitions_overdue(session, meta):
    now = _now()
    # One PROPOSED overdue, one APPROVED overdue, one still-fresh.
    overdue_proposed = create_proposal(
        session, draft=make_draft(now, strategy_run_id="r1",
                                  expires_at=now + timedelta(minutes=1)),
        meta=meta, idempotency_key="k1", actor_type=ActorType.USER,
        actor_id="u1", now=now,
    ).proposal

    approved = create_proposal(
        session, draft=make_draft(now, strategy_run_id="r2",
                                  expires_at=now + timedelta(minutes=1)),
        meta=meta, idempotency_key="k2", actor_type=ActorType.USER,
        actor_id="u1", now=now,
    ).proposal
    approve_proposal(session, risk_decision="ALLOW", proposal=approved, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k2", now=now)

    fresh = create_proposal(
        session, draft=make_draft(now, strategy_run_id="r3",
                                  expires_at=now + timedelta(hours=5)),
        meta=meta, idempotency_key="k3", actor_type=ActorType.USER,
        actor_id="u1", now=now,
    ).proposal

    later = now + timedelta(hours=1)
    count = expire_due_proposals(session, now=later)
    assert count == 2
    session.refresh(overdue_proposed)
    session.refresh(approved)
    session.refresh(fresh)
    assert overdue_proposed.state == ProposalState.EXPIRED.value
    assert approved.state == ProposalState.EXPIRED.value
    assert fresh.state == ProposalState.PROPOSED.value


def test_list_active_excludes_expired_and_terminal(session, meta):
    now = _now()
    active = create_proposal(
        session,
        draft=make_draft(now, strategy_run_id="r1",
                         expires_at=now + timedelta(hours=5)),
        meta=meta, idempotency_key="k1", actor_type=ActorType.USER,
        actor_id="u1", now=now,
    ).proposal
    to_expire = create_proposal(
        session, draft=make_draft(now, strategy_run_id="r2",
                                  expires_at=now + timedelta(minutes=1)),
        meta=meta, idempotency_key="k2", actor_type=ActorType.USER,
        actor_id="u1", now=now,
    ).proposal
    rejected = create_proposal(
        session, draft=make_draft(now, strategy_run_id="r3"), meta=meta,
        idempotency_key="k3", actor_type=ActorType.USER, actor_id="u1", now=now,
    ).proposal
    reject_proposal(session, proposal=rejected, actor_type=ActorType.USER,
                    actor_id="u1", idempotency_key=None, now=now)

    expire_due_proposals(session, now=now + timedelta(hours=1))

    active_rows = list_active_proposals(session, live_agent_id=1)
    active_ids = {r.id for r in active_rows}
    assert active.id in active_ids
    assert to_expire.id not in active_ids
    assert rejected.id not in active_ids


# --------------------------------------------------------------------------- #
# Autonomous approval gating
# --------------------------------------------------------------------------- #
def _full_autonomy() -> AutonomyContext:
    return AutonomyContext(
        strategy_allows_autonomy=True,
        risk_decision_allow=True,
        emergency_stop_active=False,
        reconciliation_healthy=True,
        submission_globally_permitted=True,
    )


def test_can_autonomously_approve_all_true():
    ok, reason = can_autonomously_approve(_full_autonomy())
    assert ok is True
    assert reason is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("strategy_allows_autonomy", False),
        ("risk_decision_allow", False),
        ("emergency_stop_active", True),
        ("reconciliation_healthy", False),
        ("submission_globally_permitted", False),
    ],
)
def test_can_autonomously_approve_any_failure_blocks(field, value):
    import dataclasses

    ctx = dataclasses.replace(_full_autonomy(), **{field: value})
    ok, reason = can_autonomously_approve(ctx)
    assert ok is False
    assert reason


def test_autonomous_approval_blocked_without_context(session, meta):
    now = _now()
    res = create_proposal(
        session, draft=make_draft(now, approval_mode="AUTONOMOUS"), meta=meta,
        idempotency_key="k1", actor_type=ActorType.AUTONOMOUS_RUNTIME,
        actor_id="rt", now=now,
    )
    with pytest.raises(LiveApiError) as exc:
        approve_proposal(session, risk_decision="ALLOW", proposal=res.proposal,
            actor_type=ActorType.AUTONOMOUS_RUNTIME, actor_id="rt",
            idempotency_key="k1", now=now,
        )
    assert exc.value.code is LiveErrorCode.AUTONOMY_NOT_ALLOWED


def test_autonomous_approval_blocked_with_partial_context(session, meta):
    import dataclasses

    now = _now()
    res = create_proposal(
        session, draft=make_draft(now, approval_mode="AUTONOMOUS"), meta=meta,
        idempotency_key="k1", actor_type=ActorType.AUTONOMOUS_RUNTIME,
        actor_id="rt", now=now,
    )
    bad = dataclasses.replace(_full_autonomy(), risk_decision_allow=False)
    with pytest.raises(LiveApiError) as exc:
        approve_proposal(session, risk_decision="ALLOW", proposal=res.proposal,
            actor_type=ActorType.AUTONOMOUS_RUNTIME, actor_id="rt",
            idempotency_key="k1", now=now, autonomy=bad,
        )
    assert exc.value.code is LiveErrorCode.AUTONOMY_NOT_ALLOWED


def test_autonomous_approval_succeeds_with_full_context(session, meta):
    now = _now()
    res = create_proposal(
        session, draft=make_draft(now, approval_mode="AUTONOMOUS"), meta=meta,
        idempotency_key="k1", actor_type=ActorType.AUTONOMOUS_RUNTIME,
        actor_id="rt", now=now,
    )
    approved = approve_proposal(session, risk_decision="ALLOW", proposal=res.proposal,
        actor_type=ActorType.AUTONOMOUS_RUNTIME, actor_id="rt",
        idempotency_key="k1", now=now, autonomy=_full_autonomy(),
    )
    assert approved.state == ProposalState.APPROVED.value
    reasons = [t.reason_code for t in _transitions(session, approved)]
    assert "autonomous_approval" in reasons


# --------------------------------------------------------------------------- #
# Submission hard block
# --------------------------------------------------------------------------- #
def test_advance_to_submitting_hard_blocked_when_disabled(session, meta):
    now = _now()
    res = create_proposal(
        session, draft=make_draft(now), meta=meta, idempotency_key="k1",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    approved = approve_proposal(session, risk_decision="ALLOW", proposal=res.proposal, actor_type=ActorType.USER,
        actor_id="u1", idempotency_key="k1", now=now,
    )
    with pytest.raises(SubmissionDisabledError) as exc:
        advance_to_submitting(session, proposal=approved, submission_enabled=False)
    assert exc.value.code is LiveErrorCode.SUBMISSION_DISABLED
    session.refresh(approved)
    # State must be unchanged by the blocked attempt.
    assert approved.state == ProposalState.APPROVED.value


def test_advance_to_submitting_succeeds_when_enabled(session, meta):
    now = _now()
    res = create_proposal(
        session, draft=make_draft(now), meta=meta, idempotency_key="k1",
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    approved = approve_proposal(session, risk_decision="ALLOW", proposal=res.proposal, actor_type=ActorType.USER,
        actor_id="u1", idempotency_key="k1", now=now,
    )
    submitting = advance_to_submitting(
        session, proposal=approved, submission_enabled=True, now=now,
    )
    assert submitting.state == ProposalState.SUBMITTING.value


# --------------------------------------------------------------------------- #
# Audit sanitation
# --------------------------------------------------------------------------- #
def test_transitions_store_fingerprint_never_raw_key(session, meta):
    now = _now()
    key = "super-secret-idem-key"
    res = create_proposal(
        session, draft=make_draft(now), meta=meta, idempotency_key=key,
        actor_type=ActorType.USER, actor_id="u1", now=now,
    )
    approve_proposal(session, risk_decision="ALLOW", proposal=res.proposal, actor_type=ActorType.USER,
        actor_id="u1", idempotency_key=key, now=now,
    )
    expected_fp = idempotency_key_fingerprint(key)
    rows = _transitions(session, res.proposal)
    assert rows
    for t in rows:
        assert t.idempotency_key_fingerprint == expected_fp
        assert t.idempotency_key_fingerprint != key


def test_transition_table_has_no_secret_columns():
    columns = {c.name for c in ProposalTransition.__table__.columns}
    # Raw key / secret material must never be a column on the audit row.
    assert "idempotency_key" not in columns
    for forbidden in ("secret", "token", "signature", "private_key", "api_key"):
        assert forbidden not in columns
    # The sanitized fingerprint IS present.
    assert "idempotency_key_fingerprint" in columns
