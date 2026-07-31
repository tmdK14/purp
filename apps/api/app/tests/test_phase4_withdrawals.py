"""Withdrawal endpoint refusal, plus the shared withdrawal seed helper.

Live-trading Plan 1 archived the paper estate: ``POST /v1/vaults/{id}/withdrawals``
refuses with ``WITHDRAWALS_DISABLED`` and the paper balance ledger is read-only.
The transactional withdrawal *flow* (share burn, payout, credit) was removed, so
its permutations were deleted.

``withdraw`` remains as a seed helper: it reproduces the funded state a completed
pre-freeze withdrawal produced -- reusing the production burn/payout math and the
``withdrawal`` snapshot -- writing the archived paper credit with a Core statement
the flush guard never sees. Retained-mechanism tests (invariants) import it.
"""
from __future__ import annotations

from datetime import timezone
from decimal import Decimal

from sqlmodel import Session, select

from app.tests.test_phase4_deposits import (  # noqa: F401 - world/auth are fixtures
    NOW,
    _core_paper_entry,
    auth,
    deposit,
    grant,
    vault_row,
    world,
)
from app.v1.models import Vault, VaultAccount, VaultTransaction
from app.v1.money import add, q, sub
from app.v1.vaults.nav import compute_nav, record_snapshot, require_available
from app.v1.vaults.shares import payout_for_shares


def withdraw(client, *, shares=None, withdraw_all=False, key="w1", vault_id=None):
    """Seed the funded state a completed pre-freeze paper withdrawal produced.

    Mirrors ``app.v1.vaults.withdrawals.execute_withdrawal``; the paper credit
    is a Core write and the disabled endpoint is never called.
    """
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

        if payout > 0:
            _core_paper_entry(
                session,
                user_id,
                entry_type="withdrawal_credit",
                amount=q(payout),
                key=f"{vault_id}:{key}",
                reference_type="vault_transaction",
                reference_id=transaction.id,
            )

        record_snapshot(session, vault, now=NOW, trigger="withdrawal")
        session.commit()


# --------------------------------------------------------------------------- #
# The endpoint is disabled: one refusal test is enough
# --------------------------------------------------------------------------- #


def test_withdrawal_endpoint_is_disabled(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    response = world.post(
        f"/v1/vaults/{world.ids['vault_id']}/withdrawals",
        headers=auth({"Idempotency-Key": "phase4-wdisabled-1"}),
        json={"withdraw_all": True},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "WITHDRAWALS_DISABLED"
    # The refusal burns nothing: the seeded shares are untouched.
    assert q(vault_row(world).total_shares) == Decimal("1000")
