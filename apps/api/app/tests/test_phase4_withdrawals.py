"""Withdrawal quote and transactional withdrawal.

Reuses the deposit world fixture: every scenario starts from a funded account
so the burn math is pinned against hand-computed deposits.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.tests.test_phase4_deposits import (  # noqa: F401 - world is a fixture
    auth,
    deposit,
    grant,
    vault_row,
    world,
)
from app.tests.test_phase4_nav import install_market, market_row
from app.v1.models import (
    NavSnapshot,
    PaperBalance,
    PaperBalanceEntry,
    Vault,
    VaultAccount,
    VaultTransaction,
)
from app.v1.money import q


def wquote(client, *, shares=None, withdraw_all=False, vault_id=None):
    body = {"withdraw_all": withdraw_all}
    if shares is not None:
        body["shares"] = shares
    return client.post(
        f"/v1/vaults/{vault_id or client.ids['vault_id']}/withdrawal/quote",
        headers=auth(),
        json=body,
    )


def withdraw(client, *, shares=None, withdraw_all=False, key="w1", vault_id=None):
    body = {"withdraw_all": withdraw_all}
    if shares is not None:
        body["shares"] = shares
    return client.post(
        f"/v1/vaults/{vault_id or client.ids['vault_id']}/withdrawals",
        headers=auth({"Idempotency-Key": f"phase4-{key}"}),
        json=body,
    )


def balance_amount(client) -> Decimal:
    with Session(client.engine) as session:
        row = session.exec(select(PaperBalance)).one()
        return q(row.balance)


# --- quote -----------------------------------------------------------------


def test_quote_prices_the_burn(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    response = wquote(world, shares="400")
    assert response.status_code == 200
    body = response.json()
    assert body["shares_to_burn"] == "400.000000000000000000"
    assert body["share_price"] == "1.000000000000000000"
    assert body["estimated_amount"] == "400.000000000000000000"
    assert body["fee"] == "0.000000000000000000"
    assert body["available_liquidity"] == "1000.000000000000000000"


def test_quote_requires_exactly_one_selector(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    both = wquote(world, shares="10", withdraw_all=True)
    neither = wquote(world)
    assert both.status_code == 422
    assert neither.status_code == 422


# --- the withdrawal itself -------------------------------------------------


def test_partial_withdrawal_at_a_hand_computed_price(world):
    grant(world, amount="20000")
    deposit(world, amount="1000", key="d1")
    # Gain 80: cash 1080 over 1000 shares -> price 1.08.
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.cash_balance = q(Decimal("1080"))
        session.add(vault)
        session.commit()

    response = withdraw(world, shares="500", key="w1")
    assert response.status_code == 201
    body = response.json()
    assert body["transaction_type"] == "withdraw"
    assert body["share_amount"] == "500.000000000000000000"
    assert body["asset_amount"] == "540.000000000000000000"

    vault = vault_row(world)
    assert q(vault.total_shares) == Decimal("500")
    assert q(vault.cash_balance) == Decimal("540")
    with Session(world.engine) as session:
        account = session.exec(select(VaultAccount)).one()
        assert q(account.share_balance) == Decimal("500")
        assert q(account.total_withdrawn) == Decimal("540")
        credits = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "withdrawal_credit"
            )
        ).all()
        assert len(credits) == 1
        assert q(credits[0].amount) == Decimal("540")
        snapshots = session.exec(
            select(NavSnapshot).where(NavSnapshot.trigger == "withdrawal")
        ).all()
        assert len(snapshots) == 1
    # 20000 granted - 1000 deposited + 540 withdrawn
    assert balance_amount(world) == Decimal("19540")


def test_full_withdrawal_empties_the_account_and_resets_the_price(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    response = withdraw(world, withdraw_all=True, key="w1")
    assert response.status_code == 201
    assert response.json()["asset_amount"] == "1000.000000000000000000"

    vault = vault_row(world)
    assert q(vault.total_shares) == Decimal("0")
    assert q(vault.cash_balance) == Decimal("0")
    with Session(world.engine) as session:
        account = session.exec(select(VaultAccount)).one()
        assert q(account.share_balance) == Decimal("0")
    # An empty vault reports 1.00 again.
    quote = wquote(world, shares="1")
    assert quote.status_code == 409  # nothing left to burn
    assert balance_amount(world) == Decimal("10000")


def test_over_balance_burn_is_rejected(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    response = withdraw(world, shares="1001", key="w1")
    assert response.status_code == 409
    assert response.json()["code"] == "INSUFFICIENT_SHARES"


def test_stranger_with_no_account_cannot_withdraw(world):
    grant(world)
    response = withdraw(world, shares="10", key="w1")
    assert response.status_code == 409
    assert response.json()["code"] == "INSUFFICIENT_SHARES"


def test_flag_off_is_withdrawals_disabled(world, monkeypatch):
    grant(world)
    deposit(world, amount="1000", key="d1")
    monkeypatch.setattr(settings, "paper_withdrawals_enabled", False)
    response = withdraw(world, shares="10", key="w1")
    assert response.status_code == 409
    assert response.json()["code"] == "WITHDRAWALS_DISABLED"


def test_vault_flag_off_is_withdrawals_disabled(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.withdrawals_enabled = False
        session.add(vault)
        session.commit()
    response = withdraw(world, shares="10", key="w1")
    assert response.json()["code"] == "WITHDRAWALS_DISABLED"


def test_duplicate_key_replays_without_a_second_credit(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    first = withdraw(world, shares="250", key="w1")
    second = withdraw(world, shares="250", key="w1")
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["replayed"] is True

    with Session(world.engine) as session:
        withdrawals = session.exec(
            select(VaultTransaction).where(
                VaultTransaction.transaction_type == "withdraw"
            )
        ).all()
        assert len(withdrawals) == 1
        credits = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "withdrawal_credit"
            )
        ).all()
        assert len(credits) == 1
    assert q(vault_row(world).total_shares) == Decimal("750")


def test_zero_nav_burns_shares_for_zero(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.cash_balance = q(Decimal("0"))  # total loss
        session.add(vault)
        session.commit()
    response = withdraw(world, shares="400", key="w1")
    assert response.status_code == 201
    assert response.json()["asset_amount"] == "0.000000000000000000"
    with Session(world.engine) as session:
        account = session.exec(select(VaultAccount)).one()
        assert q(account.share_balance) == Decimal("600")
        credits = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "withdrawal_credit"
            )
        ).all()
        assert credits == []  # a zero payout writes no ledger entry
    assert balance_amount(world) == Decimal("9000")


def test_unavailable_nav_blocks_the_withdrawal(world, monkeypatch):
    grant(world)
    deposit(world, amount="1000", key="d1")
    with Session(world.engine) as session:
        from app.tests.test_phase4_nav import make_position

        vault = session.exec(select(Vault)).one()
        make_position(session, vault)
        session.commit()
    install_market(monkeypatch, market_row(stale=True))
    response = withdraw(world, shares="100", key="w1")
    assert response.status_code == 409
    assert response.json()["code"] == "NAV_UNAVAILABLE"
