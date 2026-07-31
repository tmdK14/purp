"""Deposit endpoint refusal, plus the shared paper-accounting seed helpers.

Live-trading Plan 1 archived the paper estate: the ``POST /v1/vaults/{id}/deposits``
endpoint refuses with ``DEPOSITS_DISABLED`` and the paper balance ledger is
read-only (ORM writes to :class:`PaperBalance` / :class:`PaperBalanceEntry` are
refused by the archival flush guard). The transactional deposit *flow* is gone,
so its mint/idempotency/validation permutations were deleted.

What remains here is (a) one refusal test pinning the disabled endpoint and
(b) the ``world`` fixture and ``grant`` / ``deposit`` seed helpers that the rest
of the phase-4 cluster imports. The seeders reproduce the *pre-freeze* funded
state a retained-mechanism test needs (fee settlement, invariants, accounting
jobs) by reusing the production NAV/share math and writing the archived paper
rows with Core ``insert()`` / ``update()`` on the connection -- statements the
flush guard never observes, exactly mirroring rows written before the freeze.
They re-enable nothing: no application code path can reach them.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, insert as sa_insert, update as sa_update
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from fastapi.testclient import TestClient

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import StrategyAgent, UserSession
from app.services.auth import _hash
from app.v1.models import (
    PaperBalance,
    PaperBalanceEntry,
    User,
    Vault,
    VaultAccount,
    VaultTransaction,
)
from app.v1.money import add, div, mul, neg, q
from app.v1.vaults.nav import compute_nav, record_snapshot, require_available
from app.v1.vaults.shares import shares_for_deposit
from app.tests.test_phase4_nav import install_market, market_row


INVESTOR = "0x" + "b2" * 20
TOKEN = "phase4-deposit-token"
NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def world(monkeypatch):
    """Engine + seeded investor, agent, vault; flags on; fresh market."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    install_market(monkeypatch, market_row(price="100"))

    with Session(engine) as session:
        user = User(wallet_address=INVESTOR)
        session.add(user)
        session.add(
            UserSession(
                address=INVESTOR,
                token_hash=_hash(TOKEN),
                scopes="account:read,account:trade",
                expires_at=NOW + timedelta(days=365),
            )
        )
        session.flush()
        agent = StrategyAgent(
            owner_address="0x" + "c3" * 20,
            owner_wallet_address="0x" + "c3" * 20,
            name="Deposit Cat",
            slug="deposit-cat",
            status="paper",
        )
        session.add(agent)
        session.flush()
        vault = Vault(
            agent_id=agent.id,
            name="Deposit Vault",
            mode="paper",
            status="active",
            deposits_enabled=True,
            withdrawals_enabled=True,
            minimum_deposit=q(Decimal("10")),
            maximum_deposit_per_user=q(Decimal("5000")),
            capacity=q(Decimal("100000")),
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        session.commit()
        ids = {"user_id": user.id, "vault_id": vault.id, "agent_id": agent.id}

    def override():
        with Session(engine) as inner:
            yield inner

    import app.main as main_module

    main_module._mutation_windows.clear()
    app.dependency_overrides[get_session] = override
    client = TestClient(app)
    client.engine = engine
    client.ids = ids
    yield client
    app.dependency_overrides.clear()
    engine.dispose()


def auth(extra: dict | None = None) -> dict:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    headers.update(extra or {})
    return headers


# --------------------------------------------------------------------------- #
# Archival seed helpers (Core writes bypass the ORM flush guard)
# --------------------------------------------------------------------------- #


def _core_paper_entry(
    session: Session,
    user_id: int,
    *,
    entry_type: str,
    amount: Decimal,
    key: str,
    reference_type: str = "",
    reference_id: int | None = None,
) -> None:
    """Append one archived paper-ledger entry and roll the cached balance.

    Written with Core ``insert()`` / ``update()`` on the connection so the
    ``before_flush`` archival guard -- which only sees ORM unit-of-work
    writes -- never observes it, mirroring a row written before the freeze.
    """
    connection = session.connection()
    existing = session.exec(
        select(PaperBalance).where(PaperBalance.user_id == user_id)
    ).first()
    previous = q(existing.balance) if existing is not None else q(Decimal(0))
    new_balance = q(add(previous, amount))
    now = datetime.now(timezone.utc)
    if existing is None:
        connection.execute(
            sa_insert(PaperBalance.__table__).values(
                user_id=user_id, balance=new_balance, created_at=now, updated_at=now
            )
        )
    else:
        connection.execute(
            sa_update(PaperBalance.__table__)
            .where(PaperBalance.__table__.c.user_id == user_id)
            .values(balance=new_balance, updated_at=now)
        )
    connection.execute(
        sa_insert(PaperBalanceEntry.__table__).values(
            user_id=user_id,
            entry_type=entry_type,
            amount=amount,
            balance_after=new_balance,
            reference_type=reference_type,
            reference_id=reference_id,
            idempotency_key=key,
            note="",
            created_at=now,
        )
    )
    session.expire_all()


def grant(client, amount="10000"):
    """Seed a pre-freeze paper grant so downstream deposits have funds to model."""
    with Session(client.engine) as session:
        _core_paper_entry(
            session,
            client.ids["user_id"],
            entry_type="admin_grant",
            amount=q(Decimal(amount)),
            key=f"seed-grant-{amount}",
        )
        session.commit()


def deposit(client, amount="1000", key="dep-1", vault_id=None, **_ignored):
    """Seed the funded state a completed pre-freeze paper deposit produced.

    Mirrors ``app.v1.vaults.deposits.execute_deposit`` -- same NAV/share math
    and the same ``deposit`` snapshot -- but the paper debit is a Core write
    and the disabled endpoint is never called. Returns nothing: the deposit
    flow's response contract was removed with the flow.
    """
    vault_id = vault_id or client.ids["vault_id"]
    user_id = client.ids["user_id"]
    amount = q(Decimal(amount))
    with Session(client.engine) as session:
        vault = session.exec(select(Vault).where(Vault.id == vault_id)).one()
        result = require_available(compute_nav(session, vault, now=NOW))
        if q(result.total_shares) == 0 and q(vault.high_water_mark) != q(Decimal(1)):
            # A first mint into an empty vault opens a new economic generation at
            # price 1.00, resetting the mark -- mirrors ``execute_deposit``.
            vault.high_water_mark = q(Decimal(1))
            session.add(vault)
        minted = shares_for_deposit(amount, result.net_asset_value, result.total_shares)

        account = session.exec(
            select(VaultAccount).where(
                VaultAccount.vault_id == vault_id, VaultAccount.user_id == user_id
            )
        ).first()
        if account is None:
            account = VaultAccount(vault_id=vault_id, user_id=user_id)
            session.add(account)
            session.flush()

        transaction = VaultTransaction(
            vault_id=vault_id,
            user_id=user_id,
            transaction_type="deposit",
            asset="USDC",
            asset_amount=amount,
            share_amount=minted,
            share_price=result.share_price,
            status="completed",
            idempotency_key=key,
            metadata_={"paper": True},
            completed_at=NOW,
        )
        session.add(transaction)
        session.flush()

        vault.cash_balance = q(add(q(vault.cash_balance), amount))
        vault.total_shares = q(add(q(vault.total_shares), minted))
        previous_shares = q(account.share_balance)
        account.share_balance = q(add(previous_shares, minted))
        account.total_deposited = q(add(q(account.total_deposited), amount))
        total_cost = q(
            add(q(mul(q(account.average_entry_share_price), previous_shares)), amount)
        )
        if q(account.share_balance) > 0:
            account.average_entry_share_price = q(div(total_cost, q(account.share_balance)))
        session.add(vault)
        session.add(account)
        session.flush()

        _core_paper_entry(
            session,
            user_id,
            entry_type="deposit_debit",
            amount=q(neg(amount)),
            key=f"{vault_id}:{key}",
            reference_type="vault_transaction",
            reference_id=transaction.id,
        )

        record_snapshot(session, vault, now=NOW, trigger="deposit")
        session.commit()


def vault_row(client) -> Vault:
    with Session(client.engine) as session:
        return session.exec(select(Vault)).one()


# --------------------------------------------------------------------------- #
# The endpoint is disabled: one refusal test is enough
# --------------------------------------------------------------------------- #


def test_deposit_endpoint_is_disabled(world):
    grant(world)
    response = world.post(
        f"/v1/vaults/{world.ids['vault_id']}/deposits",
        headers=auth({"Idempotency-Key": "phase4-disabled-1"}),
        json={"amount": "1000"},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "DEPOSITS_DISABLED"
    # The refusal writes nothing: no vault transaction, no minted shares.
    with Session(world.engine) as session:
        assert session.exec(select(VaultTransaction)).all() == []
    assert q(vault_row(world).total_shares) == Decimal("0")


def test_unauthenticated_deposit_quote_is_401(world):
    response = world.post(
        f"/v1/vaults/{world.ids['vault_id']}/deposit/quote", json={"amount": "100"}
    )
    assert response.status_code == 401
