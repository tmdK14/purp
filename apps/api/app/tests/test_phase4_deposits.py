"""Deposit quote and transactional deposit.

Every rejection in the validation order has a test; the happy path asserts the
exact hand-computed mint, exactly one paper-balance debit, and one ``deposit``
NAV snapshot. Idempotency: the same key can never debit twice.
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
from app.models import StrategyAgent, UserSession
from app.services import queries
from app.services.auth import _hash
from app.v1.models import (
    NavSnapshot,
    PaperBalanceEntry,
    User,
    Vault,
    VaultAccount,
    VaultTransaction,
)
from app.v1.money import q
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
    monkeypatch.setattr(settings, "paper_deposits_enabled", True)
    monkeypatch.setattr(settings, "paper_withdrawals_enabled", True)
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


def grant(client, amount="10000"):
    with Session(client.engine) as session:
        from app.v1.vaults import paper_balances

        paper_balances.credit(
            session, user_id=client.ids["user_id"], amount=Decimal(amount),
            entry_type="admin_grant", idempotency_key=f"seed-{amount}",
        )
        session.commit()


def quote(client, amount="1000", vault_id=None):
    return client.post(
        f"/v1/vaults/{vault_id or client.ids['vault_id']}/deposit/quote",
        headers=auth(),
        json={"amount": amount},
    )


def deposit(client, amount="1000", key="dep-1", vault_id=None, **extra):
    return client.post(
        f"/v1/vaults/{vault_id or client.ids['vault_id']}/deposits",
        headers=auth({"Idempotency-Key": f"phase4-{key}"}),
        json={"amount": amount, **extra},
    )


def vault_row(client) -> Vault:
    with Session(client.engine) as session:
        return session.exec(select(Vault)).one()


def account_row(client) -> VaultAccount | None:
    with Session(client.engine) as session:
        return session.exec(select(VaultAccount)).first()


# --- quote -----------------------------------------------------------------


def test_quote_for_the_first_deposit(world):
    grant(world)
    response = quote(world, amount="1000")
    assert response.status_code == 200
    body = response.json()
    assert body["amount"] == "1000.000000000000000000"
    assert body["share_price"] == "1.000000000000000000"
    assert body["estimated_shares"] == "1000.000000000000000000"
    assert body["vault_mode"] == "paper"
    assert "simulated" in body["risk_acknowledgement"].lower()
    assert body["quote_expires_at"] is not None


def test_quote_changes_nothing(world):
    grant(world)
    quote(world, amount="1000")
    with Session(world.engine) as session:
        assert session.exec(select(VaultTransaction)).all() == []
        assert session.exec(select(NavSnapshot)).all() == []
    assert q(vault_row(world).total_shares) == Decimal("0")


# --- validation order ------------------------------------------------------


def test_unauthenticated_is_401(world):
    response = world.post(
        f"/v1/vaults/{world.ids['vault_id']}/deposit/quote", json={"amount": "100"}
    )
    assert response.status_code == 401


def test_unknown_vault_is_404(world):
    grant(world)
    assert quote(world, vault_id=99999).status_code == 404


def test_flag_off_is_deposits_disabled(world, monkeypatch):
    grant(world)
    monkeypatch.setattr(settings, "paper_deposits_enabled", False)
    response = quote(world)
    assert response.status_code == 409
    assert response.json()["code"] == "DEPOSITS_DISABLED"


def test_vault_flag_off_is_deposits_disabled(world):
    grant(world)
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.deposits_enabled = False
        session.add(vault)
        session.commit()
    response = quote(world)
    assert response.status_code == 409
    assert response.json()["code"] == "DEPOSITS_DISABLED"


def test_inactive_vault_is_deposits_disabled(world):
    grant(world)
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.status = "paused"
        session.add(vault)
        session.commit()
    assert quote(world).json()["code"] == "DEPOSITS_DISABLED"


def test_archived_agent_is_deposits_disabled(world):
    grant(world)
    with Session(world.engine) as session:
        agent = session.exec(select(StrategyAgent)).one()
        agent.status = "archived"
        session.add(agent)
        session.commit()
    assert quote(world).json()["code"] == "DEPOSITS_DISABLED"


def test_below_minimum_is_rejected(world):
    grant(world)
    response = quote(world, amount="9.99")
    assert response.status_code == 409
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_nonpositive_and_malformed_amounts_are_rejected(world):
    grant(world)
    assert quote(world, amount="0").status_code in (409, 422)
    assert quote(world, amount="-5").status_code in (409, 422)
    assert quote(world, amount="1e3").status_code in (409, 422)


def test_per_user_maximum_is_enforced(world):
    grant(world, amount="20000")
    assert deposit(world, amount="4000", key="d1").status_code == 201
    response = quote(world, amount="1500")
    assert response.status_code == 409
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_capacity_is_enforced(world):
    grant(world, amount="20000")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.capacity = q(Decimal("1500"))
        session.add(vault)
        session.commit()
    assert deposit(world, amount="1000", key="d1").status_code == 201
    response = deposit(world, amount="1000", key="d2")
    assert response.status_code == 409
    assert response.json()["code"] == "CAPACITY_EXCEEDED"


def test_insufficient_paper_balance_is_rejected(world):
    grant(world, amount="500")
    response = deposit(world, amount="1000", key="d1")
    assert response.status_code == 409
    assert response.json()["code"] == "INSUFFICIENT_BALANCE"


def test_stale_market_makes_the_deposit_unavailable(world, monkeypatch):
    grant(world)
    assert deposit(world, amount="1000", key="d1").status_code == 201
    # Open a position so NAV needs a mark, then stale the market.
    with Session(world.engine) as session:
        from app.tests.test_phase4_nav import make_position

        vault = session.exec(select(Vault)).one()
        make_position(session, vault)
        session.commit()
    install_market(monkeypatch, market_row(stale=True))
    response = deposit(world, amount="100", key="d2")
    assert response.status_code == 409
    assert response.json()["code"] == "NAV_UNAVAILABLE"


# --- the deposit itself ----------------------------------------------------


def test_first_deposit_mints_at_one_and_debits_once(world):
    grant(world)
    response = deposit(world, amount="1000", key="d1")
    assert response.status_code == 201
    body = response.json()
    assert body["share_amount"] == "1000.000000000000000000"
    assert body["share_price"] == "1.000000000000000000"
    assert body["status"] == "completed"

    vault = vault_row(world)
    assert q(vault.total_shares) == Decimal("1000")
    assert q(vault.cash_balance) == Decimal("1000")
    account = account_row(world)
    assert q(account.share_balance) == Decimal("1000")
    assert q(account.total_deposited) == Decimal("1000")

    with Session(world.engine) as session:
        debits = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "deposit_debit"
            )
        ).all()
        assert len(debits) == 1
        assert q(debits[0].amount) == Decimal("-1000")
        snapshots = session.exec(select(NavSnapshot)).all()
        assert [row.trigger for row in snapshots] == ["deposit"]
        assert q(snapshots[0].net_assets) == Decimal("1000")


def test_second_deposit_at_a_higher_price(world):
    grant(world, amount="20000")
    deposit(world, amount="1000", key="d1")
    # The vault gains 80: cash 1080 over 1000 shares -> price 1.08.
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.cash_balance = q(Decimal("1080"))
        session.add(vault)
        session.commit()
    response = deposit(world, amount="540", key="d2")
    assert response.status_code == 201
    body = response.json()
    assert body["share_amount"] == "500.000000000000000000"
    assert body["share_price"] == "1.080000000000000000"
    vault = vault_row(world)
    assert q(vault.total_shares) == Decimal("1500")
    assert q(vault.cash_balance) == Decimal("1620")


def test_duplicate_key_replays_without_a_second_debit(world):
    grant(world)
    first = deposit(world, amount="1000", key="d1")
    second = deposit(world, amount="1000", key="d1")
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["replayed"] is True

    with Session(world.engine) as session:
        transactions = session.exec(select(VaultTransaction)).all()
        assert len(transactions) == 1
        debits = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "deposit_debit"
            )
        ).all()
        assert len(debits) == 1
    assert q(vault_row(world).total_shares) == Decimal("1000")


def test_quote_tolerance_rejects_a_moved_price(world):
    grant(world, amount="20000")
    deposit(world, amount="1000", key="d1")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.cash_balance = q(Decimal("1080"))  # price is now 1.08
        session.add(vault)
        session.commit()
    response = deposit(
        world, amount="540", key="d2", quoted_share_price="1.000000000000000000"
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "QUOTE_TOLERANCE_EXCEEDED"
    assert body["details"]["current_share_price"] == "1.080000000000000000"


def test_quote_within_tolerance_proceeds(world):
    grant(world, amount="20000")
    deposit(world, amount="1000", key="d1")
    response = deposit(
        world, amount="540", key="d2", quoted_share_price="1.000000000000000000"
    )
    assert response.status_code == 201


# --- repair group 4: payload conflicts and vault-scoped ledger keys ---------


def test_same_key_with_a_different_amount_is_a_conflict(world):
    grant(world)
    first = deposit(world, amount="1000", key="pc-1")
    assert first.status_code == 201
    changed = deposit(world, amount="999", key="pc-1")
    assert changed.status_code == 409
    assert changed.json()["code"] == "IDEMPOTENCY_CONFLICT"
    # Nothing new was written: one transaction, one debit, shares unchanged.
    with Session(world.engine) as session:
        assert len(session.exec(select(VaultTransaction)).all()) == 1
        debits = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "deposit_debit"
            )
        ).all()
        assert len(debits) == 1
    assert q(vault_row(world).total_shares) == Decimal("1000")


def test_same_key_same_payload_still_replays(world):
    grant(world)
    first = deposit(world, amount="1000", key="pc-2")
    replay = deposit(world, amount="1000", key="pc-2")
    assert first.status_code == 201
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True


def test_the_same_key_on_another_vault_is_a_fresh_deposit(world):
    """Key uniqueness is per vault; reuse elsewhere must not be misreported
    as a replay of an operation that never happened there."""
    from app.models import StrategyAgent

    grant(world)
    with Session(world.engine) as session:
        agent = StrategyAgent(
            owner_address="0x" + "d4" * 20, owner_wallet_address="0x" + "d4" * 20,
            name="Second Cat", slug="second-cat", status="paper",
        )
        session.add(agent)
        session.flush()
        second = Vault(
            agent_id=agent.id, name="Second Vault", mode="paper", status="active",
            deposits_enabled=True, withdrawals_enabled=True,
        )
        session.add(second)
        session.flush()
        agent.vault_id = second.id
        session.add(agent)
        session.commit()
        second_id = second.id

    first = deposit(world, amount="300", key="cross-1")
    other = deposit(world, amount="300", key="cross-1", vault_id=second_id)
    assert first.status_code == 201
    assert other.status_code == 201, other.text
    with Session(world.engine) as session:
        debits = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "deposit_debit"
            )
        ).all()
        assert len(debits) == 2
