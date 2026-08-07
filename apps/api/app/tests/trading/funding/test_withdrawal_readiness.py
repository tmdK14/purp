"""Plan 4 withdrawal-readiness: typed reasons, fail-safe fee policy."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401
from app.trading.models.funding import WithdrawalReadinessCheck
from app.trading.funding.withdrawal_readiness import (
    FeeBlockPolicy,
    WithdrawalReadinessInput,
    evaluate_withdrawal_readiness,
    record_readiness,
)

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


def _all_ready(**kw) -> WithdrawalReadinessInput:
    base = dict(
        agent_halted=True, position_flat=True, no_active_orders=True,
        no_unknown_orders=True, reconciliation_clean_recent=True,
        signer_policy_disabled=True, no_emergency_exit_in_progress=True,
        no_unresolved_incident=True, ownership_correct=True,
        eligibility_permits_withdrawal=True, has_unresolved_fee_obligation=False,
    )
    base.update(kw)
    return WithdrawalReadinessInput(**base)


def test_all_conditions_met_is_ready():
    res = evaluate_withdrawal_readiness(_all_ready())
    assert res.ready is True
    assert res.requires_manual_review is False
    assert {r.condition_code for r in res.reasons} >= {
        "AGENT_HALTED", "POSITION_FLAT", "NO_UNKNOWN_ORDERS",
        "SIGNER_POLICY_DISABLED", "OWNERSHIP_CORRECT", "NO_UNRESOLVED_FEE",
    }


@pytest.mark.parametrize("field,code", [
    ("agent_halted", "AGENT_HALTED"),
    ("position_flat", "POSITION_FLAT"),
    ("no_active_orders", "NO_ACTIVE_ORDERS"),
    ("no_unknown_orders", "NO_UNKNOWN_ORDERS"),
    ("reconciliation_clean_recent", "RECONCILIATION_CLEAN_RECENT"),
    ("signer_policy_disabled", "SIGNER_POLICY_DISABLED"),
    ("no_emergency_exit_in_progress", "NO_EMERGENCY_EXIT_IN_PROGRESS"),
    ("no_unresolved_incident", "NO_UNRESOLVED_INCIDENT"),
    ("ownership_correct", "OWNERSHIP_CORRECT"),
    ("eligibility_permits_withdrawal", "ELIGIBILITY_PERMITS_WITHDRAWAL"),
])
def test_each_blocker_is_individually_visible(field, code):
    res = evaluate_withdrawal_readiness(_all_ready(**{field: False}))
    assert res.ready is False
    blocking = [r for r in res.reasons if r.condition_code == code]
    assert blocking and blocking[0].ok is False


def test_fee_obligation_defaults_to_manual_review_not_seizure():
    res = evaluate_withdrawal_readiness(_all_ready(has_unresolved_fee_obligation=True))
    assert res.ready is False
    assert res.requires_manual_review is True
    fee = [r for r in res.reasons if r.condition_code == "NO_UNRESOLVED_FEE"][0]
    assert fee.ok is False and fee.manual_review is True


def test_fee_policy_allow_does_not_block():
    res = evaluate_withdrawal_readiness(
        _all_ready(has_unresolved_fee_obligation=True), fee_block_policy=FeeBlockPolicy.ALLOW
    )
    assert res.ready is True and res.requires_manual_review is False


def test_fee_policy_block_blocks_without_manual_flag():
    res = evaluate_withdrawal_readiness(
        _all_ready(has_unresolved_fee_obligation=True), fee_block_policy=FeeBlockPolicy.BLOCK
    )
    assert res.ready is False and res.requires_manual_review is False


def test_record_readiness_persists_each_reason():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        res = evaluate_withdrawal_readiness(_all_ready(position_flat=False))
        record_readiness(
            s, environment="mainnet", live_agent_id=1, subaccount_index=0,
            result=res, evidence_ref="rec-1", now=NOW,
        )
        rows = s.exec(select(WithdrawalReadinessCheck)).all()
        assert len(rows) == len(res.reasons)
        assert any(r.condition_code == "POSITION_FLAT" and r.ready is False for r in rows)
