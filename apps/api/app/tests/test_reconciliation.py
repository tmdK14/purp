"""Venue position reconciliation, across both venues.

Reconciliation is what makes "the venue agrees with us" a checked fact rather
than an assumption. Before this existed for Lighter, enabling that venue for
live trading would have traded with no comparison at all — `detect_drift`
returns an empty list when nothing has ever reconciled, which reads identically
to agreement.

No test here reaches a network. The adapters are stubbed.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import AgentTradingAccount, PositionReconciliation, utcnow
from app.services import reconciliation


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def make_account(session, **kwargs) -> AgentTradingAccount:
    defaults = dict(
        name="acct", venue_slug="hyperliquid", owner_address="0x" + "a" * 40,
        key_ref="PURP_EXECUTION_KEY_TEST", max_notional_usd=10_000.0,
        max_leverage=3.0, max_daily_loss_usd=500.0,
    )
    defaults.update(kwargs)
    account = AgentTradingAccount(**defaults)
    session.add(account)
    session.commit()
    session.refresh(account)
    return account


STATE = {
    "account_value_usd": 10_000.0,
    "total_notional_usd": 3_000.0,
    "positions": [{"coin": "ETH", "signed_size": 1.0, "notional_usd": 3_000.0}],
}


def test_records_positions_in_the_shape_detect_drift_consumes(session):
    """The two halves must agree on one vocabulary or drift is undetectable."""
    from app.services import agent_live

    account = make_account(session)
    reconciliation.record_reconciliation(session, account, STATE)
    session.commit()

    row = session.exec(select(PositionReconciliation)).first()
    details = json.loads(row.details_json)
    assert details["positions"][0]["coin"] == "ETH"
    assert row.position_count == 1
    assert row.total_notional_usd == 3_000.0

    # And detect_drift can actually read it back.
    from app.models import AgentDeployment, StrategyAgent

    agent = StrategyAgent(owner_address=account.owner_address, goal_text="g")
    session.add(agent)
    session.commit()
    session.refresh(agent)
    deployment = AgentDeployment(
        agent_id=agent.id, route_version_id=1, spec_hash="h",
        owner_address=account.owner_address, mode="live", trading_account_id=account.id,
    )
    session.add(deployment)
    session.commit()
    session.refresh(deployment)

    drifts = agent_live.detect_drift(session, deployment)
    assert len(drifts) == 1 and drifts[0].coin == "ETH"


def test_daily_loss_breach_engages_the_kill_switch(session):
    """A breach found by a scheduled pass must stop trading with nobody watching."""
    account = make_account(session, max_daily_loss_usd=100.0)

    reconciliation.record_reconciliation(session, account, {**STATE, "account_value_usd": 10_000.0})
    session.commit()
    assert account.kill_switch is False

    result = reconciliation.record_reconciliation(
        session, account, {**STATE, "account_value_usd": 9_800.0}
    )
    session.commit()
    session.refresh(account)

    assert result.daily_loss_usd == pytest.approx(200.0)
    assert result.drift_status == "daily_loss_breached"
    assert account.kill_switch is True


def test_loss_baseline_is_todays_first_reconciliation(session):
    """Otherwise 'daily' quietly becomes 'since the account was created'."""
    account = make_account(session, max_daily_loss_usd=100.0)

    stale = PositionReconciliation(
        account_id=account.id, account_value_usd=50_000.0, total_notional_usd=0.0,
        position_count=0, details_json=json.dumps({"positions": []}),
        timestamp=utcnow() - timedelta(days=3),
    )
    session.add(stale)
    session.commit()

    result = reconciliation.record_reconciliation(
        session, account, {**STATE, "account_value_usd": 10_000.0}
    )
    session.commit()
    # Measured against today (no prior today), not against the 50k three days ago.
    assert result.daily_loss_usd == 0.0
    assert result.drift_status == "within_policy"


@pytest.mark.asyncio
async def test_lighter_without_an_account_index_refuses(session):
    """Guessing would reconcile against somebody else's Lighter account."""
    account = make_account(session, venue_slug="lighter", venue_account_index=None)
    with pytest.raises(reconciliation.ReconciliationUnavailable) as exc:
        await reconciliation.fetch_account_state(account)
    assert "venue_account_index" in str(exc.value)


@pytest.mark.asyncio
async def test_unsupported_venue_refuses(session):
    account = make_account(session, venue_slug="binance")
    with pytest.raises(reconciliation.ReconciliationUnavailable):
        await reconciliation.fetch_account_state(account)


def test_accounts_never_reconciled_are_due(session):
    account = make_account(session)
    due = reconciliation.accounts_needing_reconciliation(session, max_age_seconds=900)
    assert [a.id for a in due] == [account.id]


def test_recently_reconciled_accounts_are_not_due(session):
    account = make_account(session)
    reconciliation.record_reconciliation(session, account, STATE)
    session.commit()
    assert reconciliation.accounts_needing_reconciliation(session, max_age_seconds=900) == []


def test_stale_accounts_become_due_again(session):
    account = make_account(session)
    result = reconciliation.record_reconciliation(session, account, STATE)
    result.record.timestamp = utcnow() - timedelta(hours=2)
    session.add(result.record)
    session.commit()

    due = reconciliation.accounts_needing_reconciliation(session, max_age_seconds=900)
    assert [a.id for a in due] == [account.id]


def test_inactive_accounts_are_skipped(session):
    make_account(session, status="disabled")
    assert reconciliation.accounts_needing_reconciliation(session, max_age_seconds=900) == []


def test_kill_switched_accounts_are_still_reconciled(session):
    """They still hold positions, and deciding whether to re-enable needs numbers."""
    account = make_account(session, kill_switch=True)
    due = reconciliation.accounts_needing_reconciliation(session, max_age_seconds=900)
    assert [a.id for a in due] == [account.id]


@pytest.mark.asyncio
async def test_one_venue_failing_does_not_block_the_others(session, monkeypatch):
    """A Lighter outage must not leave Hyperliquid accounts unreconciled."""
    good = make_account(session, venue_slug="hyperliquid")
    bad = make_account(session, venue_slug="lighter", venue_account_index=None)

    async def fake_fetch(account):
        if account.venue_slug == "lighter":
            raise reconciliation.ReconciliationUnavailable("lighter is down")
        return STATE

    monkeypatch.setattr(reconciliation, "fetch_account_state", fake_fetch)
    result = await reconciliation.reconcile_due_accounts(session, max_age_seconds=900)

    assert result["reconciled"] == 1
    assert len(result["failures"]) == 1
    rows = session.exec(select(PositionReconciliation)).all()
    assert [r.account_id for r in rows] == [good.id]
    assert bad.id not in {r.account_id for r in rows}
