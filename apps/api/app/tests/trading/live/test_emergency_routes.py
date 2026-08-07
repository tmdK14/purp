"""Plan 5 emergency / recovery / timeline / incident routes.

Covers the safety invariants: UNKNOWN executions are shown as unknown (never
FAILED); the agent is never HALTED while exposure remains; automatic recovery is
rejected for manual-only incident classes; recovery never locally resumes the
agent; credential revocation is REVOCATION_PENDING and never REVOKED; the
pending-user-action flag; the timeline flags UNKNOWN executions; cross-agent
access is not found; and a command without an Idempotency-Key is a 422.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.tests.trading.live._harness import Harness
from app.trading.models.execution import OrderIntent, ReconciliationIncident, VenueOrder
from app.trading.models.signer import EmergencyExitAttempt, HaltIncident
from app.v1.live.routes_emergency import router

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


@pytest.fixture()
def h():
    return Harness(router)


def _seed_unknown_order(h, agent_id: int, *, coid: int = 7) -> int:
    """Create an intent + its 1:1 venue order stuck in UNKNOWN."""
    intent = OrderIntent(
        live_agent_id=agent_id, venue_account_index=1, strategy_version_id=1,
        mandate_version_id=1, effective_risk_authorization_id=1, market="ETH",
        market_id=1, side="buy", quantity=Decimal("1"), limit_price=Decimal("10"),
        client_order_index=coid, order_expiry_ms=1000, idempotency_key=f"oi-{coid}",
        environment="mainnet",
    )
    h.session.add(intent)
    h.session.commit()
    h.session.refresh(intent)
    order = VenueOrder(
        order_intent_id=intent.id, live_agent_id=agent_id, venue_account_index=1,
        client_order_index=coid, state="UNKNOWN", submitted_at=NOW,
    )
    h.session.add(order)
    h.session.commit()
    h.session.refresh(order)
    return order.id


# --------------------------------------------------------------------------- #
# UNKNOWN order presentation
# --------------------------------------------------------------------------- #
def test_unknown_order_is_shown_as_unknown_not_failed(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", subaccount_index=1)
    _seed_unknown_order(h, aid)
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/orders/unknown")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["state"] == "UNKNOWN"
    assert rows[0]["presentation"] == "EXECUTION_OUTCOME_UNKNOWN"
    # Never downgraded to a definitive failure.
    assert rows[0]["state"] != "FAILED"


# --------------------------------------------------------------------------- #
# Emergency status: never HALTED while exposure remains
# --------------------------------------------------------------------------- #
def test_emergency_status_not_halted_while_exposure_remains(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", state="HALTED",
                       subaccount_index=1)
    h.session.add(EmergencyExitAttempt(
        live_agent_id=aid, attempt_number=1, resulting_position=Decimal("5"),
        selected_slippage_bps=Decimal("50"), max_slippage_bps=Decimal("100"),
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/emergency-status")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] != "HALTED"
    assert body["state"] == "EMERGENCY_EXIT_INCOMPLETE"
    assert Decimal(body["remaining_exposure"]) > 0


def test_emergency_status_clean_reports_agent_state(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", state="ACTIVE",
                       subaccount_index=1)
    c = h.client(as_address="0xowner")
    body = c.get(f"/v1/live/agents/{aid}/emergency-status").json()
    assert body["state"] == "ACTIVE"
    assert Decimal(body["remaining_exposure"]) == 0


# --------------------------------------------------------------------------- #
# Recovery gating
# --------------------------------------------------------------------------- #
def test_recovery_manual_only_rejects_automatic(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", state="HALTED",
                       subaccount_index=1)
    h.session.add(HaltIncident(
        live_agent_id=aid, trigger="CREDENTIAL_COMPROMISE", severity="critical",
        requires_manual_recovery=True,
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/recovery")
    assert r.json()["manual_only"] is True
    assert r.json()["stability_seconds_required"] == 300
    rp = c.post(f"/v1/live/agents/{aid}/recovery", json={"mode": "automatic"},
                headers={"Idempotency-Key": "rec-automatic-1"})
    assert rp.status_code == 409
    assert rp.json()["detail"]["code"] == "MANUAL_RECOVERY_REQUIRED"


def test_recovery_request_does_not_resume_agent(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", state="HALTED",
                       subaccount_index=1)
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/recovery", json={"mode": "automatic"},
               headers={"Idempotency-Key": "rec-resume-1"})
    assert r.status_code == 200 and r.json()["ok"] is True
    from app.trading.models.live_agent import LiveAgent
    la = h.session.get(LiveAgent, aid)
    h.session.refresh(la)
    assert la.state == "HALTED"  # never locally resumed to ACTIVE


def test_recovery_request_is_idempotent(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", state="HALTED",
                       subaccount_index=1)
    c = h.client(as_address="0xowner")
    hdr = {"Idempotency-Key": "rec-idem-1"}
    r1 = c.post(f"/v1/live/agents/{aid}/recovery", json={"mode": "manual"}, headers=hdr)
    r2 = c.post(f"/v1/live/agents/{aid}/recovery", json={"mode": "manual"}, headers=hdr)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["operation_reference"] == r2.json()["operation_reference"]
    from app.trading.models.signer import RecoveryDecision
    from sqlmodel import select
    assert len(h.session.exec(select(RecoveryDecision)).all()) == 1


def test_recovery_missing_idempotency_key_is_422(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", state="HALTED",
                       subaccount_index=1)
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/recovery", json={"mode": "manual"})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "VALIDATION_ERROR"


# --------------------------------------------------------------------------- #
# Credential revocation
# --------------------------------------------------------------------------- #
def test_revocation_request_returns_pending_never_revoked(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", subaccount_index=1)
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/credentials/revocation",
               headers={"Idempotency-Key": "revoke-1"})
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "REVOCATION_PENDING"
    assert body["state"] != "REVOKED"
    assert body["venue_confirmed"] is False
    assert body["user_action_required"] is True


def test_revocation_status_reports_pending_user_action(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", subaccount_index=1)
    c = h.client(as_address="0xowner")
    c.post(f"/v1/live/agents/{aid}/credentials/revocation",
           headers={"Idempotency-Key": "revoke-2"})
    r = c.get(f"/v1/live/agents/{aid}/credentials/revocation")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "REVOCATION_PENDING"
    assert body["user_action_required"] is True
    assert body["venue_confirmed"] is False


def test_revocation_ack_clears_user_action_still_not_revoked(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", subaccount_index=1)
    c = h.client(as_address="0xowner")
    c.post(f"/v1/live/agents/{aid}/credentials/revocation",
           headers={"Idempotency-Key": "revoke-3"})
    r = c.post(f"/v1/live/agents/{aid}/credentials/revocation/ack",
               headers={"Idempotency-Key": "revoke-ack-3"})
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "REVOCATION_PENDING"  # still not REVOKED
    assert body["user_action_required"] is False
    assert body["venue_confirmed"] is False


def test_revocation_missing_idempotency_key_is_422(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", subaccount_index=1)
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/credentials/revocation")
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "VALIDATION_ERROR"


# --------------------------------------------------------------------------- #
# Timeline
# --------------------------------------------------------------------------- #
def test_timeline_marks_unknown_execution(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", subaccount_index=1)
    _seed_unknown_order(h, aid)
    h.session.add(HaltIncident(
        live_agent_id=aid, trigger="UNKNOWN_EXECUTION", severity="critical",
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/timeline")
    assert r.status_code == 200
    events = r.json()["events"]
    order_events = [e for e in events if e["event_type"] == "order"]
    assert len(order_events) == 1
    assert order_events[0]["unknown_execution"] is True
    # The halt event is present and ordered alongside the order event.
    assert any(e["event_type"] == "halt" for e in events)


# --------------------------------------------------------------------------- #
# Reconciliation incidents read
# --------------------------------------------------------------------------- #
def test_reconciliation_incidents_projected(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", subaccount_index=1)
    h.session.add(ReconciliationIncident(
        live_agent_id=aid, venue_account_index=1, reason="UNKNOWN_ORDER",
        severity="critical", detected_at=NOW,
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/incidents/reconciliation")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["kind"] == "reconciliation"
    assert rows[0]["reason"] == "UNKNOWN_ORDER"
    assert rows[0]["resolved"] is False


# --------------------------------------------------------------------------- #
# Halt progress read
# --------------------------------------------------------------------------- #
def test_halt_progress_reports_unresolved(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", state="HALTED",
                       subaccount_index=1)
    h.session.add(HaltIncident(
        live_agent_id=aid, trigger="USER_KILL_SWITCH", severity="critical",
        resolved=False,
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/halt/progress")
    assert r.status_code == 200
    body = r.json()
    assert body["resolved"] is False
    assert body["state"] == "HALTED"


# --------------------------------------------------------------------------- #
# Cross-agent isolation
# --------------------------------------------------------------------------- #
def test_cross_agent_is_not_found(h):
    h.seed_user(address="0xowner")
    c = h.client(as_address="0xowner")
    # An agent id the caller has no binding to (does not exist) -> AGENT_NOT_FOUND.
    r = c.get("/v1/live/agents/9999/emergency-status")
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "AGENT_NOT_FOUND"
