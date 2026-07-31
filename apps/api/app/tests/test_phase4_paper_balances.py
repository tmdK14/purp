"""Paper USDC balances are archived, read-only.

Live-trading Plan 1 froze the paper estate. The ``paper_balances`` and
``paper_balance_entries`` tables are retained for audit but take no further
write: the mutating helpers (``credit`` / ``debit`` / ``admin_grant``) refuse
with a typed ``EXECUTION_DISABLED`` before touching the database, the initial
grant is retired to a no-op, and only reads remain. These tests pin the
refusals and the read-only behavior; the ledger-mutation, grant-sequence and
idempotency permutations they replaced tested a removed path.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from fastapi.testclient import TestClient

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AuditEvent, UserSession
from app.services.auth import _hash
from app.v1.errors import ErrorCode, V1Error
from app.v1.models import PaperBalance, PaperBalanceEntry, User
from app.v1.vaults import paper_balances


INVESTOR = "0x" + "a1" * 20
INVESTOR_TOKEN = "paper-balance-token"


@pytest.fixture()
def engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def session(engine):
    with Session(engine) as session:
        yield session


@pytest.fixture()
def user(session):
    row = User(wallet_address=INVESTOR)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


@pytest.fixture()
def client(engine, user):
    with Session(engine) as session:
        session.add(
            UserSession(
                address=INVESTOR,
                token_hash=_hash(INVESTOR_TOKEN),
                scopes="account:read,account:trade",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )
        session.commit()

    def override():
        with Session(engine) as inner:
            yield inner

    import app.main as main_module

    main_module._mutation_windows.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.user_id = user.id
    yield value
    app.dependency_overrides.clear()


def entries_of(session, user_id: int) -> list[PaperBalanceEntry]:
    return list(
        session.exec(
            select(PaperBalanceEntry).where(PaperBalanceEntry.user_id == user_id)
        ).all()
    )


# --- the archival read-only surface ----------------------------------------


def test_initial_grant_is_retired_to_a_read_only_zero(session, user):
    """The one-time grant is gone: ``ensure_initial_grant`` seeds nothing and
    returns a transient zero-balance row, twice."""
    first = paper_balances.ensure_initial_grant(session, user.id)
    second = paper_balances.ensure_initial_grant(session, user.id)
    session.commit()
    assert Decimal(first.balance) == Decimal("0")
    assert Decimal(second.balance) == Decimal("0")
    # No row and no ledger entry were ever created.
    assert session.exec(select(PaperBalance)).all() == []
    assert entries_of(session, user.id) == []


def test_get_balance_grants_nothing(session, user):
    balance = paper_balances.get_balance(session, user.id)
    session.commit()
    assert Decimal(balance.balance) == Decimal("0")
    assert session.exec(select(PaperBalance)).all() == []


# --- every mutation is refused with a typed error --------------------------


def test_credit_is_refused(session, user):
    with pytest.raises(V1Error) as caught:
        paper_balances.credit(
            session, user_id=user.id, amount=Decimal("100"),
            entry_type="withdrawal_credit", idempotency_key="c1",
        )
    assert caught.value.code == ErrorCode.EXECUTION_DISABLED
    assert caught.value.status_code == 409
    session.commit()
    assert entries_of(session, user.id) == []


def test_debit_is_refused(session, user):
    with pytest.raises(V1Error) as caught:
        paper_balances.debit(
            session, user_id=user.id, amount=Decimal("100"),
            entry_type="deposit_debit", idempotency_key="d1",
        )
    assert caught.value.code == ErrorCode.EXECUTION_DISABLED
    session.commit()
    assert entries_of(session, user.id) == []


def test_admin_grant_is_refused_and_writes_no_ledger_or_audit(session, user):
    with pytest.raises(V1Error) as caught:
        paper_balances.admin_grant(
            session,
            user_id=user.id,
            amount=Decimal("250"),
            idempotency_key="grant-1",
            note="promo",
            actor="admin",
        )
    assert caught.value.code == ErrorCode.EXECUTION_DISABLED
    session.commit()
    assert entries_of(session, user.id) == []
    assert (
        session.exec(
            select(AuditEvent).where(AuditEvent.action == "paper_balance.grant")
        ).all()
        == []
    )


# --- HTTP endpoints --------------------------------------------------------


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {INVESTOR_TOKEN}"}


def test_read_endpoint_reports_a_read_only_zero(client):
    response = client.get("/v1/paper-balance", headers=auth())
    assert response.status_code == 200
    body = response.json()
    assert body["balance"] == "0.000000000000000000"
    assert body["currency"] == "PAPER_USDC"
    # The initial grant is retired: no grant is ever applied.
    assert body["initial_granted"] is False
    again = client.get("/v1/paper-balance", headers=auth())
    assert again.json()["balance"] == "0.000000000000000000"


def test_read_endpoint_requires_auth(client):
    assert client.get("/v1/paper-balance").status_code == 401


def test_admin_grant_endpoint_is_disabled(client, monkeypatch):
    """A wallet session is denied with the generic admin-auth failure; a valid
    admin credential now meets the archival refusal rather than granting."""
    monkeypatch.setattr(settings, "admin_token", "phase4-admin-token")
    denied = client.post(
        "/v1/admin/paper-grants",
        headers={**auth(), "Idempotency-Key": "grant-http-1"},
        json={"user_id": client.user_id, "amount": "50", "note": ""},
    )
    assert denied.status_code == 401

    refused = client.post(
        "/v1/admin/paper-grants",
        headers={"X-Admin-Token": "phase4-admin-token", "Idempotency-Key": "grant-http-1"},
        json={"user_id": client.user_id, "amount": "50", "note": ""},
    )
    assert refused.status_code == 409
    assert refused.json()["code"] == "EXECUTION_DISABLED"


def test_admin_grant_endpoint_still_validates_before_refusing(client, monkeypatch):
    """Unknown user and malformed amount are caught before the archival refusal,
    so the endpoint never leaks the disabled state as a 404/422 confusion."""
    monkeypatch.setattr(settings, "admin_token", "phase4-admin-token")
    headers = {"X-Admin-Token": "phase4-admin-token", "Idempotency-Key": "grant-http-2"}
    missing = client.post(
        "/v1/admin/paper-grants", headers=headers,
        json={"user_id": 99999, "amount": "50", "note": ""},
    )
    assert missing.status_code == 404
    bad = client.post(
        "/v1/admin/paper-grants", headers=headers,
        json={"user_id": client.user_id, "amount": "1e5", "note": ""},
    )
    assert bad.status_code == 422


def test_no_endpoint_accepts_a_client_balance(client):
    """The response model is the only shape; there is no balance-setting input."""
    from app.v1.schemas import PaperGrantRequest

    assert set(PaperGrantRequest.model_fields) == {"user_id", "amount", "note"}


def test_read_endpoint_sets_private_no_store(client):
    """An authenticated balance must never be served from a shared cache."""
    response = client.get("/v1/paper-balance", headers=auth())
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
