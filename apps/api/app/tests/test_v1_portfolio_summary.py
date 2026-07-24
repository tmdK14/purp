"""``GET /v1/portfolio`` summary aggregates (A9): server-computed, exact.

Every expected number below is hand-computed in the test itself from the
seeded rows using the same formulas documented in
``app/v1/vaults/portfolio.py`` -- no float, exact ``Decimal`` string
equality throughout. The three-vault scenario (two priced, one unpriced,
one with a partial withdrawal history and a settled performance fee) is
built directly from ``VaultAccount``/``NavSnapshot``/``FeeAccrual`` rows,
mirroring the seeding style already used by ``test_v1_public_stats.py``,
so the test is pinned to the accounting model rather than to the deposit/
withdrawal HTTP flow (already covered elsewhere).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.database import get_session
from app.main import app
from app.models import StrategyAgent, UserSession
from app.services.auth import _hash
from app.v1.models import FeeAccrual, NavSnapshot, User, Vault, VaultAccount
from app.v1.money import q


NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
INVESTOR = "0x" + "d4" * 20
TOKEN = "phase5a-summary-token"
_agent_counter = count(1)


@pytest.fixture()
def engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def client(engine):
    def override():
        with Session(engine) as inner:
            yield inner

    app.dependency_overrides[get_session] = override
    test_client = TestClient(app)
    test_client.engine = engine
    yield test_client
    app.dependency_overrides.clear()


def auth() -> dict:
    return {"Authorization": f"Bearer {TOKEN}"}


def _user(session: Session) -> User:
    user = User(wallet_address=INVESTOR)
    session.add(user)
    session.add(
        UserSession(
            address=INVESTOR,
            token_hash=_hash(TOKEN),
            scopes="account:read",
            expires_at=NOW + timedelta(days=365),
        )
    )
    session.flush()
    return user


def _vault(session: Session, *, name: str, share_price="1", status="active") -> Vault:
    agent = StrategyAgent(
        owner_address="0x" + "e5" * 20,
        owner_wallet_address="0x" + "e5" * 20,
        name=f"Cat {name}",
        slug=f"cat-{name.lower().replace(' ', '-')}-{next(_agent_counter)}",
        status="paper",
    )
    session.add(agent)
    session.flush()
    vault = Vault(
        agent_id=agent.id,
        name=name,
        mode="paper",
        status=status,
        deposits_enabled=True,
        withdrawals_enabled=True,
        share_price=q(Decimal(share_price)),
    )
    session.add(vault)
    session.flush()
    return vault


def _account(
    session: Session,
    *,
    vault: Vault,
    user: User,
    shares: str,
    total_deposited: str,
    total_withdrawn: str = "0",
    average_entry_share_price: str = "1",
) -> VaultAccount:
    account = VaultAccount(
        vault_id=vault.id,
        user_id=user.id,
        share_balance=q(Decimal(shares)),
        total_deposited=q(Decimal(total_deposited)),
        total_withdrawn=q(Decimal(total_withdrawn)),
        average_entry_share_price=q(Decimal(average_entry_share_price)),
    )
    session.add(account)
    session.flush()
    return account


def _unavailable_snapshot(session: Session, vault: Vault) -> None:
    session.add(
        NavSnapshot(
            vault_id=vault.id,
            timestamp=NOW,
            trigger="manual",
            status="unavailable",
        )
    )
    session.flush()


def _fee_accrual(
    session: Session, vault: Vault, *, gross_fee: str, total_shares: str
) -> FeeAccrual:
    row = FeeAccrual(
        vault_id=vault.id,
        agent_id=vault.agent_id,
        period_start=NOW - timedelta(days=30),
        period_end=NOW,
        gross_performance_fee=q(Decimal(gross_fee)),
        developer_fee=q(Decimal(gross_fee)),
        protocol_fee=q(Decimal("0")),
        total_shares=q(Decimal(total_shares)),
        status="settled",
        settled_at=NOW,
    )
    session.add(row)
    session.flush()
    return row


# --- the three-vault scenario ------------------------------------------
#
# Vault A (priced, held): one deposit of 1000 at share_price 1.0 (1000
# shares, avg cost 1.0), then a partial withdrawal of 200 shares once the
# vault had appreciated to 1.5 -- payout 300, leaving 800 shares. Current
# price is still 1.5.
#   cost_basis_remaining = 800 * 1.0            = 800
#   realized_pnl         = 300 + 800 - 1000      = 100
#   value                = 800 * 1.5             = 1200
#   unrealized_pnl       = 1200 - 800             = 400
# A settled performance fee of 50 landed after the withdrawal, when 800
# shares (all the investor's) were outstanding -- fees_paid_estimate = 50.
#
# Vault B (priced, held): two deposits, no withdrawal.
#   deposit 600 @ 1.0 -> 600 shares, avg 1.0
#   deposit 600 @ 1.5 -> +400 shares (600/1.5), avg (600+600)/1000 = 1.2
#   total_deposited = 1200, shares = 1000, cost_basis_remaining = 1200
#   current price 1.8 -> value = 1800, unrealized_pnl = 600, realized_pnl = 0
#
# Vault C (unpriced, held): one deposit of 500 @ 1.0, never withdrawn, no
# priced NAV snapshot (latest snapshot status = 'unavailable').
#   total_deposited = 500, cost_basis_remaining = 500, realized_pnl = 0
#   value = None (unpriced)
#
# Portfolio-level:
#   total_deposited = 1000 + 1200 + 500 = 2700          (always known)
#   realized_pnl    = 100 + 0 + 0       = 100            (always known)
#   held_vault_count = 3, unpriced_vault_count = 1 (vault C is HELD and
#   unpriced) -> current_value / profit / return_fraction / unrealized_pnl
#   are all null, never a partial (understating) sum.
#   fees_paid_estimate = 50 (vault A only)


def _seed_three_vault_scenario(session: Session) -> dict:
    user = _user(session)

    vault_a = _vault(session, name="Vault A", share_price="1.5")
    _account(
        session,
        vault=vault_a,
        user=user,
        shares="800",
        total_deposited="1000",
        total_withdrawn="300",
        average_entry_share_price="1",
    )
    _fee_accrual(session, vault_a, gross_fee="50", total_shares="800")

    vault_b = _vault(session, name="Vault B", share_price="1.8")
    _account(
        session,
        vault=vault_b,
        user=user,
        shares="1000",
        total_deposited="1200",
        total_withdrawn="0",
        average_entry_share_price="1.2",
    )

    vault_c = _vault(session, name="Vault C", share_price="1")
    _account(
        session,
        vault=vault_c,
        user=user,
        shares="500",
        total_deposited="500",
        total_withdrawn="0",
        average_entry_share_price="1",
    )
    _unavailable_snapshot(session, vault_c)

    session.commit()
    return {"vault_a": vault_a.id, "vault_b": vault_b.id, "vault_c": vault_c.id}


def test_summary_nulls_the_value_side_when_any_held_vault_is_unpriced(client):
    with Session(client.engine) as session:
        _seed_three_vault_scenario(session)

    response = client.get("/v1/portfolio", headers=auth())
    assert response.status_code == 200
    summary = response.json()["summary"]

    assert summary["total_deposited"] == "2700.000000000000000000"
    assert summary["realized_pnl"] == "100.000000000000000000"
    assert summary["fees_paid_estimate"] == "50.000000000000000000"
    assert summary["held_vault_count"] == 3
    assert summary["unpriced_vault_count"] == 1

    # unavailable is never zero: nothing that depends on a live price is
    # silently reported as a partial sum.
    assert summary["current_value"] is None
    assert summary["profit"] is None
    assert summary["return_fraction"] is None
    assert summary["unrealized_pnl"] is None


def test_summary_computes_the_value_side_when_every_held_vault_is_priced(client):
    with Session(client.engine) as session:
        user = _user(session)

        vault_a = _vault(session, name="Vault A", share_price="1.5")
        _account(
            session,
            vault=vault_a,
            user=user,
            shares="800",
            total_deposited="1000",
            total_withdrawn="300",
            average_entry_share_price="1",
        )
        _fee_accrual(session, vault_a, gross_fee="50", total_shares="800")

        vault_b = _vault(session, name="Vault B", share_price="1.8")
        _account(
            session,
            vault=vault_b,
            user=user,
            shares="1000",
            total_deposited="1200",
            total_withdrawn="0",
            average_entry_share_price="1.2",
        )
        session.commit()

    response = client.get("/v1/portfolio", headers=auth())
    assert response.status_code == 200
    summary = response.json()["summary"]

    # current_value = 800*1.5 + 1000*1.8 = 1200 + 1800 = 3000
    assert summary["current_value"] == "3000.000000000000000000"
    # unrealized = current_value - cost_basis_remaining(800*1 + 1000*1.2=2000)
    assert summary["unrealized_pnl"] == "1000.000000000000000000"
    # realized: vault A 100, vault B 0
    assert summary["realized_pnl"] == "100.000000000000000000"
    # profit = current_value + total_withdrawn(300) - total_deposited(2200)
    assert summary["profit"] == "1100.000000000000000000"
    # identity: profit == realized_pnl + unrealized_pnl
    assert Decimal(summary["profit"]) == Decimal(summary["realized_pnl"]) + Decimal(
        summary["unrealized_pnl"]
    )
    # return_fraction = profit / total_deposited = 1100 / 2200 = 0.5
    assert summary["return_fraction"] == "0.500000000000000000"
    assert summary["total_deposited"] == "2200.000000000000000000"
    assert summary["fees_paid_estimate"] == "50.000000000000000000"
    assert summary["held_vault_count"] == 2
    assert summary["unpriced_vault_count"] == 0


def test_summary_is_all_null_with_no_positions(client):
    with Session(client.engine) as session:
        _user(session)
        session.commit()

    response = client.get("/v1/portfolio", headers=auth())
    assert response.status_code == 200
    body = response.json()
    assert body["vaults"] == []
    summary = body["summary"]

    for field in (
        "total_deposited",
        "current_value",
        "profit",
        "return_fraction",
        "realized_pnl",
        "unrealized_pnl",
    ):
        assert summary[field] is None, field
    assert summary["fees_paid_estimate"] == "0.000000000000000000"
    assert summary["held_vault_count"] == 0
    assert summary["unpriced_vault_count"] == 0


def test_summary_ignores_a_fully_exited_vault_for_unpriced_gating(client):
    """A shares==0 row that happens to be unpriced must not null the summary."""
    with Session(client.engine) as session:
        user = _user(session)

        vault_a = _vault(session, name="Vault A", share_price="1.5")
        _account(
            session,
            vault=vault_a,
            user=user,
            shares="800",
            total_deposited="1000",
            total_withdrawn="300",
            average_entry_share_price="1",
        )

        # Fully exited, and its latest snapshot happens to be unavailable --
        # since shares == 0, it must not gate current_value to null.
        vault_exited = _vault(session, name="Exited Vault", share_price="1")
        _account(
            session,
            vault=vault_exited,
            user=user,
            shares="0",
            total_deposited="500",
            total_withdrawn="600",
            average_entry_share_price="1",
        )
        _unavailable_snapshot(session, vault_exited)
        session.commit()

    response = client.get("/v1/portfolio", headers=auth())
    assert response.status_code == 200
    summary = response.json()["summary"]

    assert summary["held_vault_count"] == 1
    assert summary["unpriced_vault_count"] == 0
    assert summary["current_value"] == "1200.000000000000000000"
    # exited vault realized_pnl = 600 + 0*1 - 500 = 100; vault A = 100
    assert summary["realized_pnl"] == "200.000000000000000000"


def test_portfolio_still_caches_never(client):
    with Session(client.engine) as session:
        _seed_three_vault_scenario(session)
    response = client.get("/v1/portfolio", headers=auth())
    assert response.headers["cache-control"] == "private, no-store"


def test_portfolio_requires_auth(client):
    assert client.get("/v1/portfolio").status_code == 401
