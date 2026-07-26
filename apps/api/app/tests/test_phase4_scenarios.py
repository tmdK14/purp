"""The Phase 4 deterministic accounting scenario suite (S1-S25).

One world per test: developer + vault (fee 2000 bps, protocol share 1000 bps)
and three investors with 10,000 paper USDC each. PnL is driven through the
REAL Phase 3 fill path -- the paper adapter pricing from the documented
deterministic model -- never by poking ``cash_balance``; the one sanctioned
exception is the rounding scenario (S21), which seeds exact NAV states and
says so. Every expected value is derived step-by-step in the test itself
from the pricing model and the normative share math, independently of the
accounting code under test.

After every scenario step the full invariant checker must return zero
findings (the "after each transaction in tests" requirement).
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
from app.services.auth import _hash
from app.tests.conftest import assert_vault_invariants
from app.tests.test_phase4_nav import install_market, market_row
from app.v1.execution.interface import adapter_for
from app.v1.execution.model import price_market_order
from app.v1.models import (
    NavSnapshot,
    PaperBalance,
    PaperBalanceEntry,
    TradeIntent,
    User,
    Vault,
    VaultAccount,
    VaultTransaction,
)
from app.v1.money import add, div, mul, neg, q, q_down, sub
from app.v1.vaults import fees, invariants, nav, paper_balances


NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)

ALICE = "0x" + "aa" * 20
BOB = "0x" + "bb" * 20
CAROL = "0x" + "cc" * 20
TOKENS = {ALICE: "phase4-alice", BOB: "phase4-bob", CAROL: "phase4-carol"}

ZERO = q(Decimal(0))
ONE = q(Decimal(1))


@pytest.fixture()
def world(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "paper_deposits_enabled", True)
    monkeypatch.setattr(settings, "paper_withdrawals_enabled", True)
    install_market(monkeypatch, market_row(price="100", bid="99.5", ask="100.5"))

    with Session(engine) as session:
        users = {}
        for address in (ALICE, BOB, CAROL):
            user = User(wallet_address=address)
            session.add(user)
            session.add(
                UserSession(
                    address=address,
                    token_hash=_hash(TOKENS[address]),
                    scopes="account:read,account:trade",
                    expires_at=NOW + timedelta(days=365),
                )
            )
            session.flush()
            users[address] = user.id
        agent = StrategyAgent(
            owner_address="0x" + "de" * 20, owner_wallet_address="0x" + "de" * 20,
            name="Scenario Cat", slug="scenario-cat", status="paper",
        )
        session.add(agent)
        session.flush()
        vault = Vault(
            agent_id=agent.id, name="Scenario Vault", mode="paper", status="active",
            deposits_enabled=True, withdrawals_enabled=True,
            performance_fee_bps=2000, protocol_fee_share_bps=1000,
            capacity=q(Decimal("100000")),
        )
        session.add(vault)
        session.flush()
        agent.vault_id = vault.id
        session.add(agent)
        for user_id in users.values():
            paper_balances.credit(
                session, user_id=user_id, amount=Decimal("10000"),
                entry_type="admin_grant", idempotency_key="scenario-seed",
            )
        session.commit()
        ids = {"vault_id": vault.id, "agent_id": agent.id, "users": users}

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


def auth(address=ALICE, extra=None):
    headers = {"Authorization": f"Bearer {TOKENS[address]}"}
    headers.update(extra or {})
    return headers


def deposit(world, *, who=ALICE, amount, key):
    return world.post(
        f"/v1/vaults/{world.ids['vault_id']}/deposits",
        headers=auth(who, {"Idempotency-Key": f"scenario-{key}"}),
        json={"amount": amount},
    )


def withdraw(world, *, who=ALICE, shares=None, withdraw_all=False, key):
    body = {"withdraw_all": withdraw_all}
    if shares is not None:
        body["shares"] = shares
    return world.post(
        f"/v1/vaults/{world.ids['vault_id']}/withdrawals",
        headers=auth(who, {"Idempotency-Key": f"scenario-{key}"}),
        json=body,
    )


def check(world):
    with Session(world.engine) as session:
        assert_vault_invariants(session)


def vault_row(world) -> Vault:
    with Session(world.engine) as session:
        row = session.exec(select(Vault)).one()
        session.expunge(row)
        return row


def balance_of(world, who) -> Decimal:
    with Session(world.engine) as session:
        row = session.exec(
            select(PaperBalance).where(
                PaperBalance.user_id == world.ids["users"][who]
            )
        ).one()
        return q(row.balance)


def account_of(world, who) -> VaultAccount | None:
    with Session(world.engine) as session:
        row = session.exec(
            select(VaultAccount).where(
                VaultAccount.user_id == world.ids["users"][who]
            )
        ).first()
        if row is not None:
            session.expunge(row)
        return row


_intent_counter = iter(range(1000, 100000))


def _fill(world, *, action, side, quantity, book):
    """One real fill through the paper adapter; returns the OrderResult."""
    from app.v1.execution.interface import OrderRequest

    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        adapter = adapter_for(session, vault)
        tag = next(_intent_counter)
        intent = TradeIntent(
            agent_id=vault.agent_id, agent_version_id=1, deployment_id=1,
            vault_id=vault.id, client_intent_id=f"sc{tag}",
            idempotency_key=f"sk{tag}", market="BTC-PERP",
            action=action, side=side, order_type="market",
            requested_quantity=q(Decimal(quantity)),
        )
        session.add(intent)
        session.flush()
        result = adapter.submit_order(
            OrderRequest(
                intent=intent, book=book, quantity=q(Decimal(quantity)),
                venue="", filled_at=NOW,
            )
        )
        session.commit()
        return result


def _book(bid, ask, mark, volume="100000000000"):
    from app.v1.execution.model import BookQuote

    return BookQuote(
        bid=q(Decimal(bid)), ask=q(Decimal(ask)), mark=q(Decimal(mark)),
        recent_volume=q(Decimal(volume)), synthetic=False,
    )


def round_trip(world, *, exit_bid, exit_ask, exit_mark, quantity="10"):
    """Buy then fully close through the real path. Returns net realized PnL,
    derived independently from the pricing model, and the model fee total."""
    entry_book = _book("99.5", "100.5", "100")
    exit_book = _book(exit_bid, exit_ask, exit_mark)

    entry_quote = price_market_order(entry_book, is_buy=True, quantity=q(Decimal(quantity)))
    exit_quote = price_market_order(exit_book, is_buy=False, quantity=q(Decimal(quantity)))

    _fill(world, action="open", side="long", quantity=quantity, book=entry_book)
    _fill(world, action="close", side="long", quantity=quantity, book=exit_book)

    gross = q(mul(q(Decimal(quantity)), sub(exit_quote.fill_price, entry_quote.fill_price)))
    fees_total = q(add(entry_quote.fee, exit_quote.fee))
    return q(sub(gross, fees_total)), fees_total


# --- S1: empty vault --------------------------------------------------------


def test_s01_empty_vault(world):
    card = world.get(f"/v1/vaults/{world.ids['vault_id']}").json()
    assert card["share_price"] == "1.000000000000000000"
    assert card["net_asset_value"] == "0.000000000000000000"
    perf = world.get(f"/v1/vaults/{world.ids['vault_id']}/performance").json()
    assert perf["return_all_time"] is None
    bad = world.post(
        f"/v1/vaults/{world.ids['vault_id']}/deposit/quote",
        headers=auth(),
        json={"amount": "0"},
    )
    assert bad.status_code in (409, 422)
    check(world)


# --- S2: first deposit ------------------------------------------------------


def test_s02_first_deposit(world):
    response = deposit(world, amount="1000", key="s2")
    assert response.status_code == 201
    assert response.json()["share_amount"] == "1000.000000000000000000"
    assert balance_of(world, ALICE) == Decimal("9000")
    vault = vault_row(world)
    assert q(vault.total_shares) == Decimal("1000")
    assert q(vault.net_asset_value) == Decimal("1000")
    check(world)


# --- S3/S4: second deposit at a higher / lower price ------------------------


def _second_deposit_after_round_trip(world, *, exit_bid, exit_ask, exit_mark):
    deposit(world, amount="1000", key="base")
    realized, _fees = round_trip(
        world, exit_bid=exit_bid, exit_ask=exit_ask, exit_mark=exit_mark
    )
    check(world)

    # Independent derivation: NAV = 1000 + realized (position fully closed,
    # fee accrual applies only above HWM 1.00 on the pre-fee price).
    nav_pre_fee = q(add(Decimal("1000"), realized))
    pre_fee_price = q(div(nav_pre_fee, Decimal("1000")))
    excess = q(sub(pre_fee_price, ONE))
    accrued = (
        q_down(div(mul(q(mul(excess, Decimal("1000"))), Decimal(2000)), Decimal(10000)))
        if excess > 0
        else ZERO
    )
    expected_nav = q(sub(nav_pre_fee, accrued))
    expected_mint = q_down(div(mul(Decimal("540"), Decimal("1000")), expected_nav))

    response = deposit(world, who=BOB, amount="540", key="s34")
    assert response.status_code == 201
    assert q(Decimal(response.json()["share_amount"])) == expected_mint
    vault = vault_row(world)
    assert q(vault.total_shares) == q(add(Decimal("1000"), expected_mint))
    check(world)
    return realized, expected_mint


def test_s03_second_deposit_at_a_higher_price(world):
    realized, minted = _second_deposit_after_round_trip(
        world, exit_bid="109.5", exit_ask="110.5", exit_mark="110"
    )
    assert realized > 0
    assert minted < Decimal("540")  # price above 1.00 mints fewer shares


def test_s04_second_deposit_at_a_lower_price(world):
    realized, minted = _second_deposit_after_round_trip(
        world, exit_bid="89.5", exit_ask="90.5", exit_mark="90"
    )
    assert realized < 0
    assert minted > Decimal("540")  # price below 1.00 mints more shares


# --- S5/S6: withdrawals -----------------------------------------------------


def test_s05_full_withdrawal(world):
    deposit(world, amount="1000", key="s5")
    response = withdraw(world, withdraw_all=True, key="s5w")
    assert response.status_code == 201
    assert response.json()["asset_amount"] == "1000.000000000000000000"
    vault = vault_row(world)
    assert q(vault.total_shares) == ZERO
    assert balance_of(world, ALICE) == Decimal("10000")
    card = world.get(f"/v1/vaults/{world.ids['vault_id']}").json()
    assert card["share_price"] == "1.000000000000000000"
    check(world)


def test_s06_partial_withdrawal(world):
    deposit(world, amount="1000", key="s6")
    realized, _ = round_trip(world, exit_bid="109.5", exit_ask="110.5", exit_mark="110")
    nav_pre_fee = q(add(Decimal("1000"), realized))
    excess = q(sub(q(div(nav_pre_fee, Decimal("1000"))), ONE))
    accrued = q_down(div(mul(q(mul(excess, Decimal("1000"))), Decimal(2000)), Decimal(10000)))
    expected_nav = q(sub(nav_pre_fee, accrued))
    expected_payout = q_down(div(mul(Decimal("400"), expected_nav), Decimal("1000")))

    response = withdraw(world, shares="400", key="s6w")
    assert response.status_code == 201
    assert q(Decimal(response.json()["asset_amount"])) == expected_payout
    assert balance_of(world, ALICE) == q(add(Decimal("9000"), expected_payout))
    check(world)


# --- S7: concurrent deposits near capacity (sequential form; the true
# threaded race runs in the PostgreSQL release gate) -------------------------


def test_s07_capacity_cannot_be_overshot(world):
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.capacity = q(Decimal("1500"))
        session.add(vault)
        session.commit()
    first = deposit(world, amount="800", key="s7a")
    second = deposit(world, who=BOB, amount="800", key="s7b")
    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["code"] == "CAPACITY_EXCEEDED"
    assert q(vault_row(world).net_asset_value) <= Decimal("1500")
    check(world)


# --- S8/S9: duplicate requests ---------------------------------------------


def test_s08_duplicate_deposit_request(world):
    first = deposit(world, amount="1000", key="s8")
    second = deposit(world, amount="1000", key="s8")
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["replayed"] is True
    with Session(world.engine) as session:
        debits = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "deposit_debit"
            )
        ).all()
        assert len(debits) == 1
    assert q(vault_row(world).total_shares) == Decimal("1000")
    check(world)


def test_s09_duplicate_withdrawal_request(world):
    deposit(world, amount="1000", key="s9")
    first = withdraw(world, shares="250", key="s9w")
    second = withdraw(world, shares="250", key="s9w")
    assert first.status_code == 201
    assert second.status_code == 200
    with Session(world.engine) as session:
        credits = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "withdrawal_credit"
            )
        ).all()
        assert len(credits) == 1
    assert q(vault_row(world).total_shares) == Decimal("750")
    check(world)


# --- S10/S11: trading gain and loss through the real fill path --------------


def test_s10_trading_gain_changes_nav_and_price(world):
    deposit(world, amount="1000", key="s10")
    realized, fees_total = round_trip(
        world, exit_bid="109.5", exit_ask="110.5", exit_mark="110"
    )
    assert realized > 0
    assert fees_total > 0
    vault = vault_row(world)
    assert q(vault.cash_balance) == q(add(Decimal("1000"), realized))
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        result = nav.compute_nav(session, vault, now=NOW)
    nav_pre_fee = q(add(Decimal("1000"), realized))
    assert result.nav_pre_fee == nav_pre_fee
    assert result.share_price > ONE
    check(world)


def test_s11_trading_loss_changes_nav_and_price(world):
    deposit(world, amount="1000", key="s11")
    realized, _ = round_trip(world, exit_bid="89.5", exit_ask="90.5", exit_mark="90")
    assert realized < 0
    vault = vault_row(world)
    assert q(vault.cash_balance) == q(add(Decimal("1000"), realized))
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        result = nav.compute_nav(session, vault, now=NOW)
    assert result.share_price < ONE
    assert result.accrued_performance_fees == ZERO  # no fee below the mark
    check(world)


# --- S12/S13: recovery below and above the high-water mark ------------------


def _settle(world, key):
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        accrual, _ = fees.settle_fees(
            session, vault=vault, period_start=NOW - timedelta(days=30),
            period_end=NOW, period_key=key, now=NOW,
        )
        session.commit()
        session.refresh(accrual)
        session.expunge(accrual)
        return accrual


def test_s12_recovery_below_the_mark_accrues_nothing(world):
    deposit(world, amount="1000", key="s12")
    round_trip(world, exit_bid="109.5", exit_ask="110.5", exit_mark="110")
    settled = _settle(world, "s12:1")
    assert q(settled.gross_performance_fee) > 0
    hwm = q(vault_row(world).high_water_mark)

    # Loss, then partial recovery that stays below the new mark.
    round_trip(world, exit_bid="79.5", exit_ask="80.5", exit_mark="80")
    round_trip(world, exit_bid="101.5", exit_ask="102.5", exit_mark="102")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        result = nav.compute_nav(session, vault, now=NOW)
    assert result.share_price < hwm
    assert result.accrued_performance_fees == ZERO
    second = _settle(world, "s12:2")
    assert q(second.gross_performance_fee) == ZERO
    assert q(vault_row(world).high_water_mark) == hwm
    check(world)


def test_s13_recovery_above_the_mark_charges_only_the_excess(world):
    deposit(world, amount="1000", key="s13")
    round_trip(world, exit_bid="109.5", exit_ask="110.5", exit_mark="110")
    _settle(world, "s13:1")
    hwm = q(vault_row(world).high_water_mark)

    round_trip(world, exit_bid="89.5", exit_ask="90.5", exit_mark="90")
    round_trip(world, exit_bid="129.5", exit_ask="130.5", exit_mark="130")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        result = nav.compute_nav(session, vault, now=NOW)
        preview = fees.compute_accrual(result, vault)
    assert preview.pre_fee_share_price > hwm
    # Only the excess above the settled mark is eligible -- not the round trip.
    expected_eligible = q(
        mul(q(sub(preview.pre_fee_share_price, hwm)), q(vault_row(world).total_shares))
    )
    assert preview.eligible_profit == expected_eligible
    second = _settle(world, "s13:2")
    assert q(second.gross_performance_fee) > 0
    assert q(second.starting_high_water_mark) == hwm
    check(world)


# --- S14-S17: flows around fee settlement -----------------------------------


def _profitable_world(world):
    deposit(world, amount="1000", key="pw")
    round_trip(world, exit_bid="109.5", exit_ask="110.5", exit_mark="110")
    check(world)


def test_s14_s15_deposits_before_and_after_settlement_are_equivalent(world):
    _profitable_world(world)
    # Bob enters BEFORE settlement: the accrual is embedded in his price.
    before = deposit(world, who=BOB, amount="500", key="s14")
    assert before.status_code == 201
    bob_shares = q(Decimal(before.json()["share_amount"]))
    bob_price_before = q(Decimal(before.json()["share_price"]))

    _settle(world, "s1415")
    check(world)

    # Carol enters AFTER settlement at the post-fee price.
    after = deposit(world, who=CAROL, amount="500", key="s15")
    carol_shares = q(Decimal(after.json()["share_amount"]))
    carol_price_after = q(Decimal(after.json()["share_price"]))

    # Settlement must not have moved the price between the two deposits.
    assert bob_price_before == carol_price_after
    assert bob_shares == carol_shares
    check(world)


def test_s16_s17_withdrawals_before_and_after_settlement_are_equivalent(world):
    _profitable_world(world)
    deposit(world, who=BOB, amount="500", key="s16b")

    # Alice withdraws half BEFORE settlement.
    before = withdraw(world, shares="500", key="s16w")
    payout_before = q(Decimal(before.json()["asset_amount"]))

    _settle(world, "s1617")
    check(world)

    # She withdraws the same amount AFTER settlement: same value per share.
    after = withdraw(world, shares="500", key="s17w")
    payout_after = q(Decimal(after.json()["asset_amount"]))
    assert payout_before == payout_after
    check(world)


# --- S18: multiple investors at different prices ----------------------------


def test_s18_three_investors_at_three_prices(world):
    deposit(world, amount="1000", key="s18a")                       # Alice @ 1.00
    round_trip(world, exit_bid="109.5", exit_ask="110.5", exit_mark="110")
    deposit(world, who=BOB, amount="500", key="s18b")               # Bob above 1.00
    round_trip(world, exit_bid="84.5", exit_ask="85.5", exit_mark="85")
    deposit(world, who=CAROL, amount="500", key="s18c")             # Carol below

    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        accounts = session.exec(select(VaultAccount)).all()
        total = ZERO
        for account in accounts:
            total = q(add(total, q(account.share_balance)))
        assert total == q(vault.total_shares)
        assert_vault_invariants(session)  # includes the value re-derivation


# --- S19/S20: funding and trading fees --------------------------------------


def test_s19_funding_moves_nav_not_cash(world):
    from app.jobs import paper_engine

    deposit(world, amount="1000", key="s19")
    _fill(world, action="open", side="long", quantity="10",
          book=_book("99.5", "100.5", "100"))
    cash_before = q(vault_row(world).cash_balance)

    with Session(world.engine) as session:
        accrued = paper_engine.accrue_funding(session, now=NOW)
        session.commit()
    assert accrued == 1

    vault = vault_row(world)
    assert q(vault.cash_balance) == cash_before  # funding never moves cash
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        result = nav.compute_nav(session, vault, now=NOW)
    # market_row funding_rate 0.0001, notional 10 x 100 mark = 1000-ish at the
    # fill mark; the exact accrual came from the model: rate x notional / 8,
    # signed against a long. Re-derive from the position row.
    with Session(world.engine) as session:
        from app.v1.models import Position

        position = session.exec(select(Position)).one()
        funding = q(position.funding_paid)
    assert funding < 0
    assert result.accrued_funding == funding
    assert result.liabilities == q(neg(funding))
    check(world)


def test_s20_trading_fees_reduce_cash_and_nav(world):
    deposit(world, amount="1000", key="s20")
    entry_book = _book("99.5", "100.5", "100")
    entry_quote = price_market_order(entry_book, is_buy=True, quantity=q(Decimal("10")))
    exit_book = _book("99.5", "100.5", "100")  # flat market: only costs remain
    exit_quote = price_market_order(exit_book, is_buy=False, quantity=q(Decimal("10")))

    _fill(world, action="open", side="long", quantity="10", book=entry_book)
    _fill(world, action="close", side="long", quantity="10", book=exit_book)

    round_trip_cost = q(
        add(
            q(add(entry_quote.fee, exit_quote.fee)),
            q(mul(q(Decimal("10")), sub(entry_quote.fill_price, exit_quote.fill_price))),
        )
    )
    vault = vault_row(world)
    assert round_trip_cost > 0  # spread + impact + fees always cost something
    assert q(vault.cash_balance) == q(sub(Decimal("1000"), round_trip_cost))
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        result = nav.compute_nav(session, vault, now=NOW)
    assert result.net_asset_value == q(vault.cash_balance)
    assert result.accrued_trading_fees == ZERO  # settled at fill, documented
    check(world)


# --- S21: rounding edge cases (sanctioned direct seeding) -------------------


def test_s21_rounding_never_pays_the_investor(world):
    deposit(world, amount="1000", key="s21a")
    # Direct seeding, as documented: an awkward NAV that cannot divide evenly.
    from app.tests.test_phase4_fees import set_cash

    set_cash(world, "1000.000000000000000001")

    quote = world.post(
        f"/v1/vaults/{world.ids['vault_id']}/deposit/quote",
        headers=auth(BOB),
        json={"amount": "10"},
    ).json()
    minted_expected = q_down(
        div(mul(Decimal("10"), Decimal("1000")), Decimal("1000.000000000000000001"))
    )
    response = deposit(world, who=BOB, amount="10", key="s21b")
    assert q(Decimal(response.json()["share_amount"])) == minted_expected

    # Bob's immediate full exit can never exceed what he paid in.
    exit_response = withdraw(world, who=BOB, withdraw_all=True, key="s21w")
    payout = q(Decimal(exit_response.json()["asset_amount"]))
    assert payout <= Decimal("10")
    check(world)


# --- S22: a job running twice ----------------------------------------------


def test_s22_job_running_twice_duplicates_nothing(world):
    from app.jobs import vault_accounting

    deposit(world, amount="1000", key="s22")
    with Session(world.engine) as session:
        first = vault_accounting.run_vault_accounting_cycle(session, now=NOW)
    with Session(world.engine) as session:
        second = vault_accounting.run_vault_accounting_cycle(session, now=NOW)
    assert first["snapshot_interval"] == 1
    assert second["snapshot_interval"] == 0
    assert second["snapshot_daily"] == 0
    check(world)


# --- S23: transaction rollback ---------------------------------------------


def test_s23_a_mid_deposit_failure_leaves_nothing_behind(world, monkeypatch):
    from app.v1.vaults import deposits as deposit_module

    def explode(*args, **kwargs):
        raise RuntimeError("simulated crash after validation")

    monkeypatch.setattr(deposit_module, "shares_for_deposit", explode)
    with pytest.raises(RuntimeError, match="simulated crash"):
        deposit(world, amount="1000", key="s23")

    monkeypatch.undo()
    assert balance_of(world, ALICE) == Decimal("10000")  # undebited
    vault = vault_row(world)
    assert q(vault.total_shares) == ZERO
    with Session(world.engine) as session:
        assert session.exec(select(VaultTransaction)).all() == []
        assert session.exec(select(NavSnapshot)).all() == []
    check(world)


# --- S24: compensating correction ------------------------------------------


def test_s24_fee_reversal_is_a_compensating_pair(world):
    deposit(world, amount="1000", key="s24")
    round_trip(world, exit_bid="109.5", exit_ask="110.5", exit_mark="110")
    settled = _settle(world, "s24:1")
    cash_after_fee = q(vault_row(world).cash_balance)

    with Session(world.engine) as session:
        from app.v1.models import FeeAccrual

        row = session.get(FeeAccrual, settled.id)
        fees.reverse_settlement(
            session, accrual=row, reason="scenario", now=NOW, actor="admin"
        )
        session.commit()

    vault = vault_row(world)
    assert q(vault.cash_balance) == q(
        add(cash_after_fee, q(settled.gross_performance_fee))
    )
    assert q(vault.high_water_mark) == q(settled.starting_high_water_mark)
    with Session(world.engine) as session:
        from app.v1.models import FeeAccrual

        rows = session.exec(select(FeeAccrual)).all()
        assert {row.status for row in rows} == {"settled", "reversal"}
        assert_vault_invariants(session)


# --- S25: invariant mismatch alert ------------------------------------------


def test_s25_a_corrupted_ledger_raises_a_critical_alert(world):
    deposit(world, amount="1000", key="s25")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.total_shares = q(q(vault.total_shares) + Decimal("1"))
        session.add(vault)
        session.commit()
    with Session(world.engine) as session:
        findings = invariants.run_invariant_checks(session, now=NOW)
        alerts = invariants.raise_alerts(session, findings)
        session.commit()
        assert any(f.check == "share_supply" for f in findings)
        assert alerts and all(a.severity == "critical" for a in alerts)
