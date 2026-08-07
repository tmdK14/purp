"""Tests for the non-executing /v1/live/portfolio read model (Plan 7).

Verifies owner-scoped aggregation, cross-owner isolation, honest null states
(no fabricated balance/PnL, no paper fallback), simulated-vs-unavailable vault
labelling, real-event activity projection, and the non-executing invariants
(submission disabled, execution unavailable, funding read-only readiness).
"""
from __future__ import annotations

from decimal import Decimal

from app.models import StrategyAgent
from app.trading.models.allocation import AllocationPreference
from app.trading.models.fees import FeeEvent
from app.trading.models.live_agent import LiveAgent
from app.models import AgentActivityEvent
from app.tests.trading.live._harness import Harness
from app.v1.live.routes_portfolio import router
from app.v1.models import Vault

OWNER = "0xowner"
OTHER = "0xother"


def _h() -> Harness:
    return Harness(router)


def _sa_id(h: Harness, la_id: int) -> int:
    return int(h.session.get(LiveAgent, la_id).agent_id)


# --------------------------------------------------------------------------- #
# Overview
# --------------------------------------------------------------------------- #
def test_overview_empty_owner_has_honest_null_balance():
    h = _h()
    h.seed_user(address=OWNER)
    r = h.client(as_address=OWNER).get("/v1/live/portfolio")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["agent_count"] == 0
    assert b["vault_count"] == 0
    # No venue balance snapshot exists -> null + explicit status, never a paper balance.
    assert b["balance_available"] is None
    assert b["balance_collateral"] is None
    assert b["balance_total_asset_value"] is None
    assert b["balance_status"] == "no_balance_snapshot"
    # Non-executing invariants.
    assert b["submission_disabled"] is True
    assert b["execution_available"] is False
    assert b["funding_ready"] is False
    assert b["withdrawal_ready"] is False
    assert b["funding_status"] == "Funding setup is not enabled in this environment"


def test_overview_counts_agent_and_configured_allocation():
    h = _h()
    uid = h.seed_user(address=OWNER)
    la = h.seed_agent(owner_user_id=uid, owner_address=OWNER, environment="mainnet")
    sa_id = _sa_id(h, la)
    h.session.add(
        AllocationPreference(
            user_id=uid, environment="mainnet", target_type="AGENT",
            target_id=sa_id, allocation_pct=Decimal("25"),
        )
    )
    h.session.commit()
    b = h.client(as_address=OWNER).get("/v1/live/portfolio").json()
    assert b["agent_count"] == 1
    assert b["allocation_count"] == 1
    # active is always False in this phase.
    assert b["active_allocation_count"] == 0
    assert Decimal(b["configured_allocation_pct"]) == Decimal("25")


def test_overview_cross_owner_isolation():
    h = _h()
    uid = h.seed_user(address=OWNER)
    h.seed_user(address=OTHER)
    h.seed_agent(owner_user_id=uid, owner_address=OWNER)
    # The non-owner sees none of the owner's agents.
    b = h.client(as_address=OTHER).get("/v1/live/portfolio").json()
    assert b["agent_count"] == 0


# --------------------------------------------------------------------------- #
# Summary
# --------------------------------------------------------------------------- #
def test_summary_pnl_is_null_not_fabricated():
    h = _h()
    uid = h.seed_user(address=OWNER)
    h.seed_agent(owner_user_id=uid, owner_address=OWNER)
    b = h.client(as_address=OWNER).get("/v1/live/portfolio/summary").json()
    assert b["realized_pnl"] is None
    assert b["unrealized_pnl"] is None
    assert b["current_exposure"] is None
    assert b["pnl_status"] == "unavailable_no_execution_data"
    assert b["data_status"] == "config_only"


# --------------------------------------------------------------------------- #
# Vault positions
# --------------------------------------------------------------------------- #
def test_vaults_unavailable_when_no_vault_row():
    h = _h()
    uid = h.seed_user(address=OWNER)
    h.seed_agent(owner_user_id=uid, owner_address=OWNER)
    rows = h.client(as_address=OWNER).get("/v1/live/portfolio/vaults").json()
    assert len(rows) == 1
    row = rows[0]
    assert row["vault_id"] is None
    assert row["data_label"] == "unavailable"
    # Execution is disabled -> surfaced as a blocker; never fabricated shares.
    assert row["execution_enabled"] is False
    assert "execution_disabled" in row["blockers"]
    assert "shares" not in row


def test_vaults_simulated_label_and_allocation_reflected():
    h = _h()
    uid = h.seed_user(address=OWNER)
    la = h.seed_agent(owner_user_id=uid, owner_address=OWNER, environment="mainnet")
    sa_id = _sa_id(h, la)
    h.session.add(
        Vault(
            agent_id=sa_id, name="Alpha Vault", status="active",
            net_asset_value=Decimal("100"), share_price=Decimal("1"),
        )
    )
    h.session.add(
        AllocationPreference(
            user_id=uid, environment="mainnet", target_type="AGENT",
            target_id=sa_id, allocation_pct=Decimal("10"),
        )
    )
    h.session.commit()
    row = h.client(as_address=OWNER).get("/v1/live/portfolio/vaults").json()[0]
    assert row["data_label"] == "simulated"
    assert row["vault_name"] == "Alpha Vault"
    assert Decimal(row["simulated_net_asset_value"]) == Decimal("100")
    assert Decimal(row["configured_allocation_pct"]) == Decimal("10")
    assert row["allocation_active"] is False
    # No real venue exposure while non-submitting.
    assert row["current_exposure"] is None
    assert "Allocation is configured but not active" in row["blockers"]


# --------------------------------------------------------------------------- #
# Activity
# --------------------------------------------------------------------------- #
def test_activity_projects_real_events_amount_only_on_fees():
    h = _h()
    uid = h.seed_user(address=OWNER)
    la = h.seed_agent(owner_user_id=uid, owner_address=OWNER, environment="mainnet")
    sa_id = _sa_id(h, la)
    h.session.add(
        AgentActivityEvent(agent_id=sa_id, kind="lifecycle", summary="created", severity="info")
    )
    h.session.add(
        FeeEvent(
            environment="mainnet", live_agent_id=la, subaccount_index=0,
            realization_event_id=1, cumulative_performance=Decimal("0"),
            hwm_prev=Decimal("1"), hwm_new=Decimal("1"), fee_eligible_profit=Decimal("10"),
            performance_fee=Decimal("1.5"), accounting_ruleset_version="v1",
        )
    )
    h.session.commit()
    b = h.client(as_address=OWNER).get("/v1/live/portfolio/activity").json()
    items = b["items"]
    kinds = {it["kind"] for it in items}
    assert "fee" in kinds
    assert "lifecycle" in kinds
    fee = next(it for it in items if it["kind"] == "fee")
    assert Decimal(fee["amount"]) == Decimal("1.5")
    life = next(it for it in items if it["kind"] == "lifecycle")
    # Non-monetary events never carry a fabricated amount.
    assert life["amount"] is None
    # Newest first.
    ts = [it["timestamp"] for it in items]
    assert ts == sorted(ts, reverse=True)


def test_activity_cross_owner_isolation():
    h = _h()
    uid = h.seed_user(address=OWNER)
    h.seed_user(address=OTHER)
    la = h.seed_agent(owner_user_id=uid, owner_address=OWNER)
    sa_id = _sa_id(h, la)
    h.session.add(AgentActivityEvent(agent_id=sa_id, kind="lifecycle", summary="x"))
    h.session.commit()
    b = h.client(as_address=OTHER).get("/v1/live/portfolio/activity").json()
    assert b["items"] == []


# --------------------------------------------------------------------------- #
# Validation / invariants
# --------------------------------------------------------------------------- #
def test_environment_validation_rejects_unknown():
    h = _h()
    h.seed_user(address=OWNER)
    r = h.client(as_address=OWNER).get("/v1/live/portfolio?environment=prod")
    assert r.status_code != 200


def test_all_portfolio_routes_are_get_only():
    # A read model must never expose a mutation verb.
    for route in router.routes:
        methods = set(getattr(route, "methods", set()))
        assert methods <= {"GET", "HEAD", "OPTIONS"}, (route.path, methods)
