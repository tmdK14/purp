"""Ledger-backed paper USDC balances: grants, debits, credits, idempotency.

The ledger is authoritative: after every sequence the cached row must equal
the sum of its entries, and no path may drive a balance negative or apply the
same mutation twice.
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
def deposits_enabled(monkeypatch):
    monkeypatch.setattr(settings, "paper_deposits_enabled", True)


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


def entries_sum(session, user_id: int) -> Decimal:
    rows = session.exec(
        select(PaperBalanceEntry.amount).where(PaperBalanceEntry.user_id == user_id)
    ).all()
    total = Decimal(0)
    for amount in rows:
        total += Decimal(amount)
    return total


def balance_of(session, user_id: int) -> Decimal:
    row = session.exec(
        select(PaperBalance).where(PaperBalance.user_id == user_id)
    ).one()
    return Decimal(row.balance)


# --- initial grant ---------------------------------------------------------


def test_initial_grant_applies_exactly_once(session, user, deposits_enabled):
    first = paper_balances.ensure_initial_grant(session, user.id)
    second = paper_balances.ensure_initial_grant(session, user.id)
    session.commit()
    assert Decimal(first.balance) == Decimal("10000")
    assert Decimal(second.balance) == Decimal("10000")
    entries = session.exec(
        select(PaperBalanceEntry).where(
            PaperBalanceEntry.user_id == user.id,
            PaperBalanceEntry.entry_type == "initial_grant",
        )
    ).all()
    assert len(entries) == 1
    assert balance_of(session, user.id) == entries_sum(session, user.id)


def test_initial_grant_is_suppressed_while_deposits_are_off(session, user, monkeypatch):
    monkeypatch.setattr(settings, "paper_deposits_enabled", False)
    balance = paper_balances.ensure_initial_grant(session, user.id)
    session.commit()
    assert Decimal(balance.balance) == Decimal("0")
    assert entries_sum(session, user.id) == Decimal("0")


def test_get_balance_grants_nothing(session, user, deposits_enabled):
    balance = paper_balances.get_balance(session, user.id)
    session.commit()
    assert Decimal(balance.balance) == Decimal("0")


# --- debits and credits ----------------------------------------------------


def test_debit_below_zero_is_rejected_and_leaves_no_entry(session, user, deposits_enabled):
    paper_balances.ensure_initial_grant(session, user.id)
    with pytest.raises(V1Error) as caught:
        paper_balances.debit(
            session,
            user_id=user.id,
            amount=Decimal("10001"),
            entry_type="deposit_debit",
            idempotency_key="over",
        )
    assert caught.value.code == ErrorCode.INSUFFICIENT_BALANCE
    session.commit()
    assert balance_of(session, user.id) == Decimal("10000")
    debits = session.exec(
        select(PaperBalanceEntry).where(
            PaperBalanceEntry.user_id == user.id,
            PaperBalanceEntry.entry_type == "deposit_debit",
        )
    ).all()
    assert debits == []


def test_duplicate_debit_key_replays_without_a_second_debit(session, user, deposits_enabled):
    paper_balances.ensure_initial_grant(session, user.id)
    paper_balances.debit(
        session,
        user_id=user.id,
        amount=Decimal("100"),
        entry_type="deposit_debit",
        idempotency_key="dep-1",
    )
    with pytest.raises(V1Error) as caught:
        paper_balances.debit(
            session,
            user_id=user.id,
            amount=Decimal("100"),
            entry_type="deposit_debit",
            idempotency_key="dep-1",
        )
    assert caught.value.code == ErrorCode.IDEMPOTENCY_REPLAY
    session.commit()
    assert balance_of(session, user.id) == Decimal("9900")


def test_credit_and_debit_amounts_must_be_positive(session, user):
    for amount in (Decimal("0"), Decimal("-5")):
        with pytest.raises(V1Error):
            paper_balances.credit(
                session, user_id=user.id, amount=amount,
                entry_type="admin_grant", idempotency_key=f"c{amount}",
            )
        with pytest.raises(V1Error):
            paper_balances.debit(
                session, user_id=user.id, amount=amount,
                entry_type="deposit_debit", idempotency_key=f"d{amount}",
            )


def test_ledger_and_cache_agree_after_a_sequence(session, user, deposits_enabled):
    paper_balances.ensure_initial_grant(session, user.id)
    paper_balances.debit(
        session, user_id=user.id, amount=Decimal("123.456789012345678901"),
        entry_type="deposit_debit", idempotency_key="s1",
    )
    paper_balances.credit(
        session, user_id=user.id, amount=Decimal("23.5"),
        entry_type="withdrawal_credit", idempotency_key="s2",
    )
    paper_balances.debit(
        session, user_id=user.id, amount=Decimal("1"),
        entry_type="deposit_debit", idempotency_key="s3",
    )
    session.commit()
    assert balance_of(session, user.id) == entries_sum(session, user.id)
    # 10000 - 123.456789012345678901 + 23.5 - 1, quantized at 18 dp
    assert balance_of(session, user.id) == Decimal("9899.043210987654321099")


# --- admin grants ----------------------------------------------------------


def test_admin_grant_writes_ledger_and_audit(session, user):
    entry = paper_balances.admin_grant(
        session,
        user_id=user.id,
        amount=Decimal("250"),
        idempotency_key="grant-1",
        note="promo",
        actor="admin",
    )
    session.commit()
    assert Decimal(entry.balance_after) == Decimal("250")
    audit = session.exec(
        select(AuditEvent).where(AuditEvent.action == "paper_balance.grant")
    ).all()
    assert len(audit) == 1
    assert audit[0].resource_id == str(entry.id)


# --- HTTP endpoints --------------------------------------------------------


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {INVESTOR_TOKEN}"}


def test_read_endpoint_applies_the_initial_grant(client, deposits_enabled):
    response = client.get("/v1/paper-balance", headers=auth())
    assert response.status_code == 200
    body = response.json()
    assert body["balance"] == "10000.000000000000000000"
    assert body["currency"] == "PAPER_USDC"
    assert body["initial_granted"] is True
    # A second read must not grant again.
    again = client.get("/v1/paper-balance", headers=auth())
    assert again.json()["balance"] == "10000.000000000000000000"


def test_read_endpoint_requires_auth(client):
    assert client.get("/v1/paper-balance").status_code == 401


def test_admin_grant_endpoint_requires_admin(client, monkeypatch):
    """A wallet session is denied with the generic, non-revealing admin-auth
    failure (Phase 6 WS2 Task 3: `require_admin_principal` replaces the
    retired `Principal(is_admin=True)` check)."""
    monkeypatch.setattr(settings, "admin_token", "phase4-admin-token")
    denied = client.post(
        "/v1/admin/paper-grants",
        headers={**auth(), "Idempotency-Key": "grant-http-1"},
        json={"user_id": client.user_id, "amount": "50", "note": ""},
    )
    assert denied.status_code == 401

    granted = client.post(
        "/v1/admin/paper-grants",
        headers={"X-Admin-Token": "phase4-admin-token", "Idempotency-Key": "grant-http-1"},
        json={"user_id": client.user_id, "amount": "50", "note": ""},
    )
    assert granted.status_code == 200
    assert granted.json()["balance_after"] == "50.000000000000000000"

    replayed = client.post(
        "/v1/admin/paper-grants",
        headers={"X-Admin-Token": "phase4-admin-token", "Idempotency-Key": "grant-http-1"},
        json={"user_id": client.user_id, "amount": "50", "note": ""},
    )
    assert replayed.status_code == 200
    assert replayed.json()["replayed"] is True
    assert replayed.json()["balance_after"] == "50.000000000000000000"


def test_admin_grant_endpoint_rejects_unknown_user_and_bad_amounts(client, monkeypatch):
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


def test_read_endpoint_sets_private_no_store(client, deposits_enabled):
    """An authenticated balance must never be served from a shared cache."""
    response = client.get("/v1/paper-balance", headers=auth())
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
