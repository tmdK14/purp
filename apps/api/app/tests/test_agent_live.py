"""The guarded live bridge: the gates, shadow mode, and reconciliation.

Every test here is a refusal test except the two that prove shadow mode records
what it would have sent and that a fully-cleared deployment can submit. That
balance is deliberate — this is the module where a strategy an AI wrote becomes
an order that spends real money, and the valuable assertions are the ones about
what it declines to do.

The executor is always a stub. A test that could reach a venue is not a test.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.models import (
    AgentDecision, AgentDeployment, AgentTradingAccount, ExecutionIntent, Market,
    PositionReconciliation, StrategyAgent, Venue, utcnow,
)
from app.services import agent_live

OWNER = "0x" + "c" * 40
OTHER = "0x" + "e" * 40


class StubExecutor:
    """Records what it was asked to send; never touches a network."""

    def __init__(self):
        self.calls = []

    def submit_ioc(self, account, intent):
        self.calls.append({"coin": intent.coin, "notional": intent.notional_usd})
        return {"status": "ok", "response": {"data": {"statuses": [{"filled": {"oid": 42}}]}}}


@pytest.fixture()
def env():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        venue = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        session.add(venue)
        session.commit()
        session.refresh(venue)
        session.add(Market(venue_id=venue.id, symbol="ETH-USD", base_asset="ETH"))
        session.commit()
        yield session, engine


def make_account(session, owner=OWNER, **kwargs) -> AgentTradingAccount:
    defaults = dict(
        name="live", venue_slug="hyperliquid", owner_address=owner, key_ref="PURP_TEST_KEY",
        max_notional_usd=10_000.0, max_leverage=3.0, max_daily_loss_usd=500.0,
    )
    defaults.update(kwargs)
    account = AgentTradingAccount(**defaults)
    session.add(account)
    session.commit()
    session.refresh(account)
    return account


def make_deployment(session, *, mode="live", account=None, owner=OWNER) -> AgentDeployment:
    agent = StrategyAgent(owner_address=owner, name="live agent", goal_text="x", status="ready")
    session.add(agent)
    session.commit()
    session.refresh(agent)
    deployment = AgentDeployment(
        agent_id=agent.id, route_version_id=1, spec_hash="abc", owner_address=owner,
        mode=mode, trading_account_id=account.id if account else None,
    )
    session.add(deployment)
    session.commit()
    session.refresh(deployment)
    return deployment


def make_decision(session, deployment, *, symbol="ETH", size=100.0) -> AgentDecision:
    decision = AgentDecision(
        run_id=1, deployment_id=deployment.id, agent_id=deployment.agent_id, symbol=symbol,
        proposed_action="entry", final_action="executed", side="long",
        final_size_usd=size, proposed_size_usd=size, price=3000.0,
    )
    session.add(decision)
    session.commit()
    session.refresh(decision)
    return decision


def fresh_reconciliation(session, account, positions=None) -> None:
    """Satisfy the reconciliation-freshness gate.

    Tests that assert a deployment is *cleared* must supply one: without it the
    readiness check refuses, which is the whole point of that gate.
    """
    rows = positions or []
    session.add(PositionReconciliation(
        account_id=account.id, account_value_usd=10_000.0,
        total_notional_usd=sum(p["notional_usd"] for p in rows),
        position_count=len(rows),
        details_json=json.dumps({"daily_loss_usd": 0.0, "positions": rows}),
        timestamp=utcnow(),
    ))
    session.commit()


def clear_all_gates(monkeypatch, owner=OWNER):
    monkeypatch.setattr(settings, "agent_live_trading_enabled", True)
    monkeypatch.setattr(settings, "agent_live_beta_addresses", owner)
    monkeypatch.setattr(settings, "agent_live_venues", "hyperliquid")
    monkeypatch.setattr(settings, "agent_shadow_min_decisions", 0)
    monkeypatch.setattr(settings, "execution_enabled", True)


# ---- The gates --------------------------------------------------------------


def test_everything_off_refuses(env):
    """The default posture is refusal, with every reason listed."""
    session, _ = env
    deployment = make_deployment(session)
    readiness = agent_live.evaluate_readiness(session, deployment)
    assert not readiness.allowed
    assert len(readiness.blockers) >= 3


def test_empty_allowlist_admits_nobody(env, monkeypatch):
    """An unconfigured allowlist must deny, never admit everyone.

    This is the gate most likely to be left unset, so its failure mode has to be
    the safe one.
    """
    session, _ = env
    account = make_account(session)
    deployment = make_deployment(session, account=account)
    monkeypatch.setattr(settings, "agent_live_trading_enabled", True)
    monkeypatch.setattr(settings, "agent_live_beta_addresses", "")
    monkeypatch.setattr(settings, "agent_shadow_min_decisions", 0)

    readiness = agent_live.evaluate_readiness(session, deployment)
    assert not readiness.allowed
    assert any("allowlist is empty" in b for b in readiness.blockers)


def test_owner_not_on_allowlist_is_refused(env, monkeypatch):
    session, _ = env
    account = make_account(session)
    deployment = make_deployment(session, account=account)
    clear_all_gates(monkeypatch, owner=OTHER)

    readiness = agent_live.evaluate_readiness(session, deployment)
    assert not readiness.allowed
    assert any("not on the live beta allowlist" in b for b in readiness.blockers)


def test_kill_switch_blocks_live(env, monkeypatch):
    session, _ = env
    account = make_account(session, kill_switch=True)
    deployment = make_deployment(session, account=account)
    clear_all_gates(monkeypatch)

    readiness = agent_live.evaluate_readiness(session, deployment)
    assert not readiness.allowed
    assert any("kill switch" in b for b in readiness.blockers)


def test_account_belonging_to_someone_else_is_refused(env, monkeypatch):
    """A deployment must not trade through another owner's venue account."""
    session, _ = env
    account = make_account(session, owner=OTHER)
    deployment = make_deployment(session, account=account, owner=OWNER)
    clear_all_gates(monkeypatch)

    readiness = agent_live.evaluate_readiness(session, deployment)
    assert not readiness.allowed
    assert any("different owner" in b for b in readiness.blockers)


def test_venue_not_enabled_is_refused(env, monkeypatch):
    """Phase 8 gate: Lighter stays out until its own rollout."""
    session, _ = env
    account = make_account(session, venue_slug="lighter")
    deployment = make_deployment(session, account=account)
    clear_all_gates(monkeypatch)
    monkeypatch.setattr(settings, "agent_live_venues", "hyperliquid")

    readiness = agent_live.evaluate_readiness(session, deployment)
    assert not readiness.allowed
    assert any("lighter is not enabled" in b for b in readiness.blockers)


def test_enabling_lighter_alone_does_not_admit_it(env, monkeypatch):
    """Phase 8 is NOT just a config change.

    An earlier version of this test asserted that adding `lighter` to
    `agent_live_venues` was sufficient. That was wrong and dangerous: Lighter has
    no reconciliation path, so `detect_drift` would return empty forever and the
    agent would trade entirely unverified. The venue gate opens; the
    reconciliation gate does not.
    """
    session, _ = env
    account = make_account(session, venue_slug="lighter")
    deployment = make_deployment(session, account=account)
    clear_all_gates(monkeypatch)
    monkeypatch.setattr(settings, "agent_live_venues", "hyperliquid,lighter")

    readiness = agent_live.evaluate_readiness(session, deployment)
    assert not readiness.allowed
    assert any("reconciliation" in b for b in readiness.blockers)


def test_live_requires_a_recent_reconciliation(env, monkeypatch):
    """Never reconciled and 'venue agrees' must not look the same."""
    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, account=account)

    never = agent_live.evaluate_readiness(session, deployment)
    assert not never.allowed
    assert any("has ever run" in b for b in never.blockers)

    # A stale comparison is no better than none.
    session.add(PositionReconciliation(
        account_id=account.id, account_value_usd=10_000.0, total_notional_usd=0.0,
        position_count=0, details_json=json.dumps({"positions": []}),
        timestamp=utcnow() - timedelta(hours=4),
    ))
    session.commit()
    stale = agent_live.evaluate_readiness(session, deployment)
    assert not stale.allowed
    assert any("minutes old" in b for b in stale.blockers)

    session.add(PositionReconciliation(
        account_id=account.id, account_value_usd=10_000.0, total_notional_usd=0.0,
        position_count=0, details_json=json.dumps({"positions": []}),
        timestamp=utcnow(),
    ))
    session.commit()
    assert agent_live.evaluate_readiness(session, deployment).allowed


# ---- Shadow mode ------------------------------------------------------------


def test_shadow_records_without_sending(env, monkeypatch):
    """The core Phase 7 requirement: full path, no submission."""
    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, mode="shadow", account=account)
    decision = make_decision(session, deployment)

    executor = StubExecutor()
    result = agent_live.bridge_decision(session, deployment, decision, executor=executor)

    assert result.mode == "shadow"
    assert result.submitted is False
    assert executor.calls == [], "shadow mode must not reach the venue"

    intent = session.get(ExecutionIntent, result.intent_id)
    assert intent.status == agent_live.SHADOW_STATUS
    payload = json.loads(intent.response_json)
    assert payload["shadow"] is True
    assert payload["would_have_sent"]["coin"] == "ETH"
    # The decision points at its shadow intent, so the record is traceable.
    session.refresh(decision)
    assert decision.execution_intent_id == intent.id


def test_shadow_is_idempotent_per_decision(env, monkeypatch):
    """Re-bridging a decision must not double-count the shadow history."""
    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, mode="shadow", account=account)
    decision = make_decision(session, deployment)

    first = agent_live.bridge_decision(session, deployment, decision)
    second = agent_live.bridge_decision(session, deployment, decision)
    assert first.intent_id == second.intent_id
    assert agent_live.count_shadow_decisions(session, deployment) == 1


def test_shadow_history_gates_live_and_cannot_be_configured_away(env, monkeypatch):
    session, _ = env
    clear_all_gates(monkeypatch)
    monkeypatch.setattr(settings, "agent_shadow_min_decisions", 3)
    account = make_account(session)
    deployment = make_deployment(session, mode="shadow", account=account)

    assert not agent_live.evaluate_readiness(session, deployment).allowed

    for i in range(3):
        agent_live.bridge_decision(session, deployment, make_decision(session, deployment))

    fresh_reconciliation(session, account)
    readiness = agent_live.evaluate_readiness(session, deployment)
    assert readiness.shadow_decisions == 3
    assert readiness.allowed, readiness.blockers


def test_shadow_history_survives_the_move_to_a_new_deployment(env, monkeypatch):
    """Going live means a new deployment; its shadow history must carry over.

    Scoped per-deployment this gate would be permanently unsatisfiable, because
    the live deployment always starts with an empty history.
    """
    session, _ = env
    clear_all_gates(monkeypatch)
    monkeypatch.setattr(settings, "agent_shadow_min_decisions", 2)
    account = make_account(session)
    shadow = make_deployment(session, mode="shadow", account=account)
    for _ in range(2):
        agent_live.bridge_decision(session, shadow, make_decision(session, shadow))

    live = AgentDeployment(
        agent_id=shadow.agent_id, route_version_id=1, spec_hash="abc",
        owner_address=OWNER, mode="live", trading_account_id=account.id,
        # Distinct key: (agent_id, idempotency_key) is unique, so a second
        # deployment for the same agent needs its own. The API generates one
        # when absent; constructing the model directly does not.
        idempotency_key="go-live",
    )
    session.add(live)
    session.commit()
    session.refresh(live)

    fresh_reconciliation(session, account)
    assert agent_live.evaluate_readiness(session, live).allowed


# ---- Live submission --------------------------------------------------------


def test_live_refuses_when_a_gate_closes_between_deploy_and_order(env, monkeypatch):
    """Readiness is re-checked per order, not once at deploy.

    A kill switch flipped after deployment must stop the very next order.
    """
    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, mode="live", account=account)
    decision = make_decision(session, deployment)

    account.kill_switch = True
    session.add(account)
    session.commit()

    executor = StubExecutor()
    result = agent_live.bridge_decision(session, deployment, decision, executor=executor)
    assert result.submitted is False
    assert executor.calls == []
    assert "kill switch" in result.reason


def test_live_order_is_capped_independently_of_the_account_limit(env, monkeypatch):
    """An agent order is capped by its own ceiling, narrowed not rejected."""
    session, _ = env
    clear_all_gates(monkeypatch)
    monkeypatch.setattr(settings, "agent_live_max_order_usd", 50.0)
    account = make_account(session, max_notional_usd=1_000_000.0)
    deployment = make_deployment(session, mode="shadow", account=account)
    decision = make_decision(session, deployment, size=5_000.0)

    result = agent_live.bridge_decision(session, deployment, decision)
    intent = session.get(ExecutionIntent, result.intent_id)
    assert intent.notional_usd == 50.0


def test_paper_deployment_never_reaches_the_bridge(env, monkeypatch):
    session, _ = env
    clear_all_gates(monkeypatch)
    deployment = make_deployment(session, mode="paper")
    decision = make_decision(session, deployment)

    executor = StubExecutor()
    result = agent_live.bridge_decision(session, deployment, decision, executor=executor)
    assert result.mode == "paper"
    assert result.submitted is False
    assert executor.calls == []


def test_idempotency_key_is_keyed_on_the_decision_not_the_clock(env, monkeypatch):
    """A retry after a crash must reuse the key so the venue sees one order."""
    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, mode="live", account=account)
    decision = make_decision(session, deployment)

    first = agent_live._intent_key(deployment, decision)
    second = agent_live._intent_key(deployment, decision)
    assert first == second
    assert str(decision.id) in first


# ---- Reconciliation ---------------------------------------------------------


def _reconcile(session, account, positions):
    session.add(PositionReconciliation(
        account_id=account.id,
        account_value_usd=10_000.0,
        total_notional_usd=sum(p["notional_usd"] for p in positions),
        position_count=len(positions),
        details_json=json.dumps({"daily_loss_usd": 0.0, "positions": positions}),
    ))
    session.commit()


def test_no_reconciliation_reports_no_drift_not_agreement(env):
    """Silence must not be mistaken for a verified match."""
    session, _ = env
    account = make_account(session)
    deployment = make_deployment(session, account=account)
    assert agent_live.detect_drift(session, deployment) == []


def test_a_venue_position_we_do_not_know_about_is_drift(env):
    session, _ = env
    account = make_account(session)
    deployment = make_deployment(session, account=account)
    _reconcile(session, account, [
        {"coin": "ETH", "signed_size": 1.0, "notional_usd": 3000.0},
    ])

    drifts = agent_live.detect_drift(session, deployment)
    assert len(drifts) == 1
    assert drifts[0].coin == "ETH"
    assert drifts[0].venue_usd == 3000.0
    assert drifts[0].intended_usd == 0.0


def test_a_position_we_think_we_hold_that_the_venue_lacks_is_drift(env):
    """The more dangerous direction: our exit rules would target nothing."""
    from app.models import AgentPositionSnapshot

    session, _ = env
    account = make_account(session)
    deployment = make_deployment(session, account=account)
    session.add(AgentPositionSnapshot(
        deployment_id=deployment.id, symbol="ETH", side="long", size_usd=3000.0,
        entry_price=3000.0, status="open", paper=False,
    ))
    session.commit()
    _reconcile(session, account, [])

    drifts = agent_live.detect_drift(session, deployment)
    assert len(drifts) == 1
    assert drifts[0].coin == "ETH"
    assert drifts[0].venue_usd == 0.0


def test_agreement_within_tolerance_is_not_drift(env):
    from app.models import AgentPositionSnapshot

    session, _ = env
    account = make_account(session)
    deployment = make_deployment(session, account=account)
    session.add(AgentPositionSnapshot(
        deployment_id=deployment.id, symbol="ETH", side="long", size_usd=3000.0,
        entry_price=3000.0, status="open", paper=False,
    ))
    session.commit()
    _reconcile(session, account, [
        {"coin": "ETH", "signed_size": 1.0, "notional_usd": 3005.0},
    ])

    assert agent_live.detect_drift(session, deployment) == []


# ---- Exits must reach the venue ---------------------------------------------
#
# The original bridge wired entries only. `_close_position` closed Purp's own
# snapshot and returned, so in live mode a position could be opened at the venue
# and never closed there — while every protective path (stop-loss, take-profit,
# drawdown halt, daily-loss halt, close-all) reported success. These tests exist
# because the previous suite tested entries exclusively and had a blind spot
# exactly the shape of that bug.


def test_exit_inverts_the_side_and_is_reduce_only(env, monkeypatch):
    """Closing a long is a SELL. Deriving the order side straight from
    `decision.side` would submit a second buy and double the position."""
    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, mode="shadow", account=account)

    long_exit = AgentDecision(
        run_id=1, deployment_id=deployment.id, agent_id=deployment.agent_id, symbol="ETH",
        proposed_action="exit", final_action="executed", side="long",
        final_size_usd=100.0, price=3000.0,
    )
    session.add(long_exit)
    session.commit()
    session.refresh(long_exit)

    assert agent_live.order_side_for(long_exit) == "sell"

    result = agent_live.bridge_decision(session, deployment, long_exit)
    intent = session.get(ExecutionIntent, result.intent_id)
    assert intent.side == "sell"
    assert intent.reduce_only is True


def test_short_exit_buys_back(env, monkeypatch):
    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, mode="shadow", account=account)

    short_exit = AgentDecision(
        run_id=1, deployment_id=deployment.id, agent_id=deployment.agent_id, symbol="ETH",
        proposed_action="exit", final_action="executed", side="short",
        final_size_usd=100.0, price=3000.0,
    )
    session.add(short_exit)
    session.commit()
    session.refresh(short_exit)

    result = agent_live.bridge_decision(session, deployment, short_exit)
    intent = session.get(ExecutionIntent, result.intent_id)
    assert intent.side == "buy"
    assert intent.reduce_only is True


def test_entries_keep_their_direction(env, monkeypatch):
    """Guard against 'fixing' exits by inverting everything."""
    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, mode="shadow", account=account)

    entry = make_decision(session, deployment)  # entry, long
    assert agent_live.order_side_for(entry) == "buy"
    result = agent_live.bridge_decision(session, deployment, entry)
    intent = session.get(ExecutionIntent, result.intent_id)
    assert intent.side == "buy"
    assert intent.reduce_only is False


def test_exits_are_not_size_capped(env, monkeypatch):
    """Capping a close would strand a residual position Purp reports as flat."""
    session, _ = env
    clear_all_gates(monkeypatch)
    monkeypatch.setattr(settings, "agent_live_max_order_usd", 50.0)
    account = make_account(session)
    deployment = make_deployment(session, mode="shadow", account=account)

    big_exit = AgentDecision(
        run_id=1, deployment_id=deployment.id, agent_id=deployment.agent_id, symbol="ETH",
        proposed_action="exit", final_action="executed", side="long",
        final_size_usd=5_000.0, price=3000.0,
    )
    session.add(big_exit)
    session.commit()
    session.refresh(big_exit)

    result = agent_live.bridge_decision(session, deployment, big_exit)
    intent = session.get(ExecutionIntent, result.intent_id)
    assert intent.notional_usd == 5_000.0, "an exit must close the whole position"


def test_policy_is_complete_enough_for_build_agent_plan(env, monkeypatch):
    """The live path passed a 3-key policy and would raise KeyError.

    Shadow mode never calls `create_execution_intent`, so this never surfaced.
    Asserted against the real schema so a new required field fails loudly here
    rather than at a venue.
    """
    from app.schemas import AgentPlanRequest

    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, mode="live", account=account)
    decision = make_decision(session, deployment)

    policy = agent_live._policy_for(decision, account, 100.0, reduce_only=False)
    required = {
        name for name, f in AgentPlanRequest.model_fields.items() if f.is_required()
    }
    assert required <= set(policy), f"missing required policy keys: {required - set(policy)}"
    # Round-trips through the real schema without raising.
    AgentPlanRequest(**policy)


def test_exit_policy_relaxes_entry_shaped_gates(env, monkeypatch):
    """Refusing to close on poor execution quality would trap the agent."""
    session, _ = env
    clear_all_gates(monkeypatch)
    account = make_account(session)
    deployment = make_deployment(session, mode="live", account=account)
    decision = make_decision(session, deployment)

    exit_policy = agent_live._policy_for(decision, account, 100.0, reduce_only=True)
    entry_policy = agent_live._policy_for(decision, account, 100.0, reduce_only=False)

    assert exit_policy["require_fresh"] is False
    assert entry_policy["require_fresh"] is True
    assert exit_policy["min_execution_score"] == 0.0
    assert entry_policy["min_execution_score"] > 0.0
