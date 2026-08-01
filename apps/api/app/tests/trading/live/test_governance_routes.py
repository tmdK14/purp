"""Plan 5 governance routes: strategy versions, two-step risk, provisioning."""
from __future__ import annotations

import pytest

from app.tests.trading.live._harness import Harness
from app.v1.live.routes_governance import router


@pytest.fixture()
def h():
    return Harness(router)


def _owner(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", environment="testnet")
    return uid, aid, h.client(as_address="0xowner")


_MANDATE = {
    "max_leverage": "3", "max_position_notional_per_market": "1000",
    "max_total_deployed_margin": "5000", "max_single_order_notional": "500",
    "daily_loss_halt": "200", "max_drawdown": "300",
    "normal_slippage_bps": "10", "max_emergency_slippage_bps": "50",
}


def test_create_and_activate_strategy_version(h):
    uid, aid, c = _owner(h)
    r = c.post(f"/v1/live/agents/{aid}/strategy-versions",
               json={"version_label": "v1", "strategy_config": {"x": 1}},
               headers={"Idempotency-Key": "sv-123456"})
    assert r.status_code == 201
    vid = r.json()["id"]
    r2 = c.post(f"/v1/live/agents/{aid}/strategy-versions/{vid}/activate",
                headers={"Idempotency-Key": "sva-123456"})
    assert r2.status_code == 200
    from app.trading.models.live_agent import LiveAgent
    assert h.session.get(LiveAgent, aid).active_strategy_version_id == vid


def test_higher_mandate_alone_does_not_increase_effective_risk(h):
    uid, aid, c = _owner(h)
    # Create + deploy a base mandate (effective = 5000).
    m1 = c.post(f"/v1/live/agents/{aid}/mandates", json=_MANDATE,
                headers={"Idempotency-Key": "m1-123456"}).json()
    c.post(f"/v1/live/agents/{aid}/risk-authorizations",
           json={"mandate_version_id": m1["id"], "additional_deployed_margin": "0"},
           headers={"Idempotency-Key": "ra1-12345"})
    # Approve a HIGHER mandate (effective must NOT change until deployed).
    higher = {**_MANDATE, "max_total_deployed_margin": "9000"}
    m2 = c.post(f"/v1/live/agents/{aid}/mandates", json=higher,
                headers={"Idempotency-Key": "m2-123456"}).json()
    eff = c.get(f"/v1/live/agents/{aid}/effective-risk").json()
    assert eff["approved_limit"] == "9000.000000000000000000"
    assert eff["effective_limit"] == "5000.000000000000000000"  # not increased
    assert eff["additional_awaiting_authorization"] == "4000.000000000000000000"
    # Now explicitly authorize deployment -> effective rises to approved.
    c.post(f"/v1/live/agents/{aid}/risk-authorizations",
           json={"mandate_version_id": m2["id"], "additional_deployed_margin": "4000"},
           headers={"Idempotency-Key": "ra2-12345"})
    eff2 = c.get(f"/v1/live/agents/{aid}/effective-risk").json()
    assert eff2["effective_limit"] == "9000.000000000000000000"
    assert eff2["additional_awaiting_authorization"] == "0.000000000000000000"


def test_provisioning_binds_subaccount_but_never_activates_signer(h):
    uid, aid, c = _owner(h)
    r = c.post(f"/v1/live/agents/{aid}/provisioning", headers={"Idempotency-Key": "prov-12345"})
    assert r.status_code == 202
    body = r.json()
    assert body["subaccount_bound"] is True
    assert body["signer_policy_status"] == "disabled"  # never active in Plan 5
    assert body["credential_registered"] is False


def test_governance_cross_owner_denied(h):
    uid, aid, _ = _owner(h)
    h.seed_user(address="0xattacker")
    c = h.client(as_address="0xattacker")
    r = c.post(f"/v1/live/agents/{aid}/mandates", json=_MANDATE,
               headers={"Idempotency-Key": "m-777777"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "AGENT_ACCESS_DENIED"


def test_mandate_requires_idempotency_key(h):
    uid, aid, c = _owner(h)
    r = c.post(f"/v1/live/agents/{aid}/mandates", json=_MANDATE)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_backtest_is_labeled_historical_and_non_predictive(h):
    uid, aid, c = _owner(h)
    r = c.post(f"/v1/live/agents/{aid}/backtests",
               json={"strategy_version_id": 1, "market": "BTC", "start": "2026-01-01T00:00:00Z",
                     "end": "2026-02-01T00:00:00Z"},
               headers={"Idempotency-Key": "bt-123456"})
    assert r.status_code == 201
    body = r.json()
    # Mandatory truthful labeling — never expected/predicted performance.
    assert body["is_historical"] is True and body["based_on_past_data"] is True
    assert body["not_live_execution"] is True and body["not_a_prediction"] is True
    assert body["not_a_guarantee"] is True
    bid = body["id"]
    got = c.get(f"/v1/live/agents/{aid}/backtests/{bid}").json()
    assert got["id"] == bid and got["is_historical"] is True
