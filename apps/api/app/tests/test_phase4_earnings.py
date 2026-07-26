"""Developer earnings APIs: simulated amounts, owner tenancy, reversal netting."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.tests.test_phase4_deposits import world  # noqa: F401
from app.tests.test_phase4_fees import NOW, configure, settle, vault_state
from app.v1.models import FeeAccrual
from app.v1.money import q


OWNER = "0x" + "c3" * 20
OWNER_TOKEN = "phase4-earnings-owner"


@pytest.fixture()
def owner_auth(world):
    from app.models import UserSession
    from app.services.auth import _hash

    with Session(world.engine) as session:
        session.add(
            UserSession(
                address=OWNER,
                token_hash=_hash(OWNER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=NOW + timedelta(days=365),
            )
        )
        session.commit()
    return {"Authorization": f"Bearer {OWNER_TOKEN}"}


def test_summary_after_settlement(world, owner_auth):
    configure(world, cash="1100")
    settle(world, key="fee:1")

    response = world.get(
        f"/v1/agents/{world.ids['agent_id']}/earnings", headers=owner_auth
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["simulated"] is True
    assert body["currency"] == "PAPER_USDC"
    assert body["settled"]["gross"] == "20.000000000000000000"
    assert body["settled"]["developer"] == "18.000000000000000000"
    assert body["settled"]["protocol"] == "2.000000000000000000"
    assert body["high_water_mark"] == "1.080000000000000000"
    # Nothing further is pending at the post-settlement price.
    assert body["pending_accrual"]["gross"] == "0.000000000000000000"


def test_summary_nets_out_a_reversal(world, owner_auth, monkeypatch):
    configure(world, cash="1100")
    accrual, _ = settle(world, key="fee:1")
    monkeypatch.setattr(settings, "admin_token", "phase4-admin-token")
    reversed_ = world.post(
        f"/v1/admin/fee-accruals/{accrual.id}/reverse",
        headers={"X-Admin-Token": "phase4-admin-token", "Idempotency-Key": "phase4-rev-1"},
        json={"reason": "test"},
    )
    assert reversed_.status_code == 200, reversed_.text

    body = world.get(
        f"/v1/agents/{world.ids['agent_id']}/earnings", headers=owner_auth
    ).json()
    assert body["settled"]["gross"] == "0.000000000000000000"
    assert body["settled"]["developer"] == "0.000000000000000000"
    assert body["settled"]["protocol"] == "0.000000000000000000"
    assert body["high_water_mark"] == "1.000000000000000000"


def test_pending_accrual_tracks_live_nav(world, owner_auth):
    configure(world, cash="1100")  # 20 gross pending, nothing settled
    body = world.get(
        f"/v1/agents/{world.ids['agent_id']}/earnings", headers=owner_auth
    ).json()
    assert body["pending_accrual"]["gross"] == "20.000000000000000000"
    assert body["pending_accrual"]["developer"] == "18.000000000000000000"
    assert body["pending_accrual"]["protocol"] == "2.000000000000000000"
    assert body["eligible_profit"] == "100.000000000000000000"
    assert body["settled"]["gross"] == "0.000000000000000000"


def test_periods_lists_settlements_and_reversals(world, owner_auth, monkeypatch):
    configure(world, cash="1100")
    accrual, _ = settle(world, key="fee:1")
    monkeypatch.setattr(settings, "admin_token", "phase4-admin-token")
    world.post(
        f"/v1/admin/fee-accruals/{accrual.id}/reverse",
        headers={"X-Admin-Token": "phase4-admin-token", "Idempotency-Key": "phase4-rev-2"},
        json={"reason": "test"},
    )
    response = world.get(
        f"/v1/agents/{world.ids['agent_id']}/earnings/periods", headers=owner_auth
    )
    assert response.status_code == 200
    body = response.json()
    statuses = [item["status"] for item in body["items"]]
    assert statuses == ["reversal", "settled"]
    assert body["next_cursor"] is None


def test_a_stranger_gets_404(world):
    from app.tests.test_phase4_deposits import auth

    configure(world, cash="1100")
    response = world.get(
        f"/v1/agents/{world.ids['agent_id']}/earnings", headers=auth()
    )
    assert response.status_code == 404
