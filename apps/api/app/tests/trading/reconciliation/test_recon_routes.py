"""Plan 7 Phase 3E — reconciliation routes (owner-scoped) + admin runs view.

Owner routes use the shared live Harness with an injected synthetic reconciler;
admin routes use the real app + machine admin token.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.config import settings
from app.database import get_session
from app.main import app
from app.tests.trading.live._harness import Harness
from app.trading.domain.proposal_states import ProposalState
from app.trading.execution import proposal_service as ps
from app.trading.execution.proposal_service import (
    ActorType,
    ProposalDraft,
    advance_to_submitting,
    approve_proposal,
    create_proposal,
)
from app.trading.models.reconciliation import ReconciliationRun
from app.trading.reconciliation.proposal_contract import ProposalReconciliationResult
from app.v1.live.routes_reconciliation import provide_proposal_reconciler, router
from app.venues.lighter.types import MarketMeta

D = Decimal
NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)
ADMIN_TOKEN = "phase3e-admin-token"
AH = {"X-Admin-Token": ADMIN_TOKEN}
IKEY = {"Idempotency-Key": "recon-key-0001"}


class FixedReconciler:
    def __init__(self, state=ProposalState.OPEN):
        self.state = state

    def reconcile(self, request):
        return ProposalReconciliationResult(
            reconciled_state=self.state, fill_quantity=D(0), remaining_quantity=D(0),
            venue_order_status=None, mismatch_reasons=(), freshness_at=NOW,
        )


def _meta() -> MarketMeta:
    return MarketMeta(
        market_id=1, symbol="ETH", status="active", size_decimals=3,
        price_decimals=2, min_base_amount=D("0.001"), min_quote_amount=D("1"),
        taker_fee=D("0.001"), maker_fee=D("0.001"),
    )


@pytest.fixture()
def h():
    return Harness(router)


def _override_reconciler(client, reconciler):
    client.app.dependency_overrides[provide_proposal_reconciler] = lambda: reconciler


def _seed_open(session, agent_id):
    draft = ProposalDraft(
        live_agent_id=agent_id, agent_id=agent_id, strategy_version_id=1,
        environment="mainnet", market="ETH", market_id=1, side="buy",
        order_type="LIMIT", time_in_force="GOOD_TILL_TIME", reduce_only=False,
        quantity=D("1.5"), price=D("100"), stop_price=None, take_profit_price=None,
        rationale="r", confidence=None, generated_at=NOW,
        expires_at=NOW + timedelta(hours=5), strategy_run_id="run-1",
        market_snapshot_id="snap-1", risk_decision_id=None, approval_mode="MANUAL",
        correlation_id="c",
    )
    p = create_proposal(
        session, draft=draft, meta=_meta(), idempotency_key="seed-k1",
        actor_type=ActorType.USER, actor_id="u1", now=NOW,
    ).proposal
    approve_proposal(
        session, proposal=p, actor_type=ActorType.USER, actor_id="u1",
        idempotency_key="seed-k1", now=NOW, risk_decision="ALLOW",
    )
    advance_to_submitting(session, proposal=p, submission_enabled=True, now=NOW)
    ps._apply_transition(
        session, p, ProposalState.OPEN, actor_type=ActorType.SYSTEM, actor_id=None,
        reason_code="test_setup", idempotency_key=None, now=NOW,
    )
    session.commit()
    return p


# --------------------------------------------------------------------------- #
# Trigger route
# --------------------------------------------------------------------------- #
def test_trigger_creates_a_run(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xowner")
    _override_reconciler(c, FixedReconciler())
    r = c.post(f"/v1/live/agents/{aid}/reconciliation/run", headers=IKEY)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recon_run_id"].startswith("recon_")
    assert body["scope"] == "AGENT"


def test_trigger_replay_is_idempotent(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xowner")
    _override_reconciler(c, FixedReconciler())
    first = c.post(f"/v1/live/agents/{aid}/reconciliation/run", headers=IKEY)
    second = c.post(f"/v1/live/agents/{aid}/reconciliation/run", headers=IKEY)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["recon_run_id"] == second.json()["recon_run_id"]


def test_trigger_requires_idempotency_key(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xowner")
    _override_reconciler(c, FixedReconciler())
    r = c.post(f"/v1/live/agents/{aid}/reconciliation/run")
    assert r.status_code == 422


# --------------------------------------------------------------------------- #
# List / detail / health
# --------------------------------------------------------------------------- #
def test_list_runs_paginated(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xowner")
    _override_reconciler(c, FixedReconciler())
    c.post(f"/v1/live/agents/{aid}/reconciliation/run", headers=IKEY)
    r = c.get(f"/v1/live/agents/{aid}/reconciliation/runs?limit=10")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1 and body["limit"] == 10
    assert body["items"][0]["recon_run_id"].startswith("recon_")


def test_run_detail_includes_mismatches(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    _seed_open(h.session, aid)
    c = h.client(as_address="0xowner")
    _override_reconciler(c, FixedReconciler(ProposalState.FILLED))
    created = c.post(f"/v1/live/agents/{aid}/reconciliation/run", headers=IKEY)
    rid = created.json()["recon_run_id"]
    detail = c.get(f"/v1/live/agents/{aid}/reconciliation/runs/{rid}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["mismatches_count"] == 1
    assert body["mismatches"] and body["mismatches"][0]["reconciled_state"] == "FILLED"


def test_run_detail_404_for_missing(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/reconciliation/runs/recon_missing")
    assert r.status_code == 404


def test_health_reports_defaults(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/reconciliation/health")
    assert r.status_code == 200
    body = r.json()
    assert body["health"] == "HEALTHY"
    assert body["worker_status"] is None
    assert body["worker_heartbeat_age_seconds"] is None


# --------------------------------------------------------------------------- #
# Ownership
# --------------------------------------------------------------------------- #
def test_recon_routes_reject_cross_owner(h):
    uid = h.seed_user(address="0xowner")
    h.seed_user(address="0xattacker")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xattacker")
    _override_reconciler(c, FixedReconciler())
    assert c.get(f"/v1/live/agents/{aid}/reconciliation/runs").status_code == 403
    assert c.post(f"/v1/live/agents/{aid}/reconciliation/run", headers=IKEY).status_code == 403


# --------------------------------------------------------------------------- #
# Admin runs view
# --------------------------------------------------------------------------- #
@pytest.fixture()
def admin_client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    with Session(engine) as s:
        s.add(ReconciliationRun(
            recon_run_id="recon_a", scope="AGENT", live_agent_id=1, environment="mainnet",
            health="HEALTHY", started_at=NOW, completed_at=NOW, created_at=NOW,
        ))
        s.add(ReconciliationRun(
            recon_run_id="recon_b", scope="AGENT", live_agent_id=2, environment="testnet",
            health="DEGRADED", started_at=NOW, completed_at=NOW, created_at=NOW,
        ))
        s.commit()

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_admin_recon_runs_denied_without_token(admin_client):
    assert admin_client.get("/v1/admin/reconciliation/runs").status_code in (401, 403)


def test_admin_recon_runs_paginated_and_filtered(admin_client):
    r = admin_client.get("/v1/admin/reconciliation/runs?limit=1", headers=AH)
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 2 and len(r.json()["items"]) == 1
    r2 = admin_client.get("/v1/admin/reconciliation/runs?health=DEGRADED", headers=AH)
    assert all(i["health"] == "DEGRADED" for i in r2.json()["items"])
