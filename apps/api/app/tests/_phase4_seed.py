"""Shared vault-accounting seed helpers for the phase-4 test cluster.

The V1 paper-balance investor runtime (deposit/withdrawal/portfolio endpoints
and the ``paper_balances`` ledger service) was removed from the product. The
retained vault-accounting engine -- NAV, shares, returns, fees, earnings and the
accounting jobs/invariants -- still needs *funded vault state* to exercise, so
these helpers reproduce exactly the vault rows a completed deposit/withdrawal
used to leave behind (``VaultTransaction`` + ``VaultAccount`` shares + vault
cash/total-shares + a NAV snapshot), reusing the production NAV/share math.

They touch NO removed surface: no paper-balance ledger, no deposit/withdrawal
service, and no unmounted investor endpoint. This module is a helper (no
``test_`` prefix), so pytest never collects it as a test file.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app.config import settings  # noqa: F401 - imported for parity with callers
from app.database import get_session
from app.main import app
from app.models import StrategyAgent, UserSession
from app.services.auth import _hash
from app.v1.models import User, Vault, VaultAccount, VaultTransaction
from app.v1.money import add, div, mul, q, sub
from app.v1.vaults.nav import compute_nav, record_snapshot, require_available
from app.v1.vaults.shares import payout_for_shares, shares_for_deposit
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
            status="restricted_live",
        )
        session.add(agent)
        session.flush()
        vault = Vault(
            agent_id=agent.id,
            name="Deposit Vault",
            mode="restricted_live",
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


def grant(client, amount="10000"):
    """No-op: the paper-balance ledger was removed, and the ``deposit`` seed
    below no longer debits any balance. Retained so existing callers that seeded
    "funds to model" keep a stable signature."""
    return None


def deposit(client, amount="1000", key="dep-1", vault_id=None, **_ignored):
    """Seed the vault state a completed pre-freeze deposit produced.

    Mirrors the retained NAV/share math (the removed deposit *service* did the
    same arithmetic) but writes only vault-accounting rows; no paper-balance
    ledger is touched.
    """
    vault_id = vault_id or client.ids["vault_id"]
    user_id = client.ids["user_id"]
    amount = q(Decimal(amount))
    with Session(client.engine) as session:
        vault = session.exec(select(Vault).where(Vault.id == vault_id)).one()
        result = require_available(compute_nav(session, vault, now=NOW))
        if q(result.total_shares) == 0 and q(vault.high_water_mark) != q(Decimal(1)):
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

        record_snapshot(session, vault, now=NOW, trigger="deposit")
        session.commit()


def withdraw(client, *, shares=None, withdraw_all=False, key="w1", vault_id=None):
    """Seed the vault state a completed pre-freeze withdrawal produced."""
    vault_id = vault_id or client.ids["vault_id"]
    user_id = client.ids["user_id"]
    with Session(client.engine) as session:
        vault = session.exec(select(Vault).where(Vault.id == vault_id)).one()
        account = session.exec(
            select(VaultAccount).where(
                VaultAccount.vault_id == vault_id, VaultAccount.user_id == user_id
            )
        ).one()
        result = require_available(compute_nav(session, vault, now=NOW))
        burn = q(account.share_balance) if withdraw_all else q(Decimal(shares))
        payout = payout_for_shares(burn, result.net_asset_value, result.total_shares)

        transaction = VaultTransaction(
            vault_id=vault_id,
            user_id=user_id,
            transaction_type="withdraw",
            asset="USDC",
            asset_amount=payout,
            share_amount=burn,
            share_price=result.share_price,
            status="completed",
            idempotency_key=key,
            metadata_={"paper": True, "withdraw_all": withdraw_all},
            completed_at=NOW,
        )
        session.add(transaction)
        session.flush()

        account.share_balance = q(sub(q(account.share_balance), burn))
        account.total_withdrawn = q(add(q(account.total_withdrawn), payout))
        vault.total_shares = q(sub(q(vault.total_shares), burn))
        vault.cash_balance = q(sub(q(vault.cash_balance), payout))
        session.add(account)
        session.add(vault)
        session.flush()

        record_snapshot(session, vault, now=NOW, trigger="withdrawal")
        session.commit()


def vault_row(client) -> Vault:
    with Session(client.engine) as session:
        return session.exec(select(Vault)).one()
