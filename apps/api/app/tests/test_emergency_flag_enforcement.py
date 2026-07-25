"""Task 7A: emergency flag enforcement foundation.

Proves, with real operations, that a GLOBAL DB override of the three
emergency flags (``paper_deposits_enabled``, ``paper_withdrawals_enabled``,
``paper_trading_enabled``) is actually enforced by the real gates -- not just
readable via the resolver -- and that:

* a DB override can only DISABLE an env-enabled flag, never force-enable one
  the environment has disabled;
* re-enabling clears the override rather than persisting ``enabled=True``;
* a resolver failure fails the state-changing operation closed, with no
  partial financial / execution mutation;
* the paper-trading chokepoint blocks ``open``/``increase`` while still
  letting ``reduce``/``close`` flow.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlmodel import Session, select

import app.v1.vaults.deposits as deposit_service
import app.v1.vaults.withdrawals as withdrawal_service
import app.v1.runtime_routes as runtime_routes
from app.config import settings
from app.v1.feature_flags import (
    FeatureFlag,
    emergency_flag_state,
    set_emergency_flag_disabled,
    set_feature_override,
)
from app.v1.models import (
    NavSnapshot,
    Order,
    PaperBalance,
    PaperBalanceEntry,
    RiskDecision,
    TradeIntent,
    Vault,
    VaultAccount,
    VaultTransaction,
)
from app.v1.money import q

from app.tests.test_phase4_deposits import (  # noqa: F401 - world is a fixture
    auth,
    deposit,
    grant,
    quote,
    vault_row,
    world,
)
from app.tests.test_phase4_withdrawals import (  # noqa: F401
    balance_amount,
    withdraw,
    wquote,
)
from app.tests.test_phase3_trade_intents import _intent, client  # noqa: F401


# --- deposits ---------------------------------------------------------------


def _no_deposit_mutation(client_) -> None:
    with Session(client_.engine) as session:
        assert session.exec(select(VaultTransaction)).all() == []
        assert session.exec(select(NavSnapshot)).all() == []


def test_global_deposit_disable_rejects_a_real_deposit_with_no_mutation(world):
    grant(world)
    with Session(world.engine) as session:
        set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=True,
            actor_id="admin",
            idempotency_key="disable-deposits-1",
        )
    balance_before = balance_amount(world)

    response = deposit(world, amount="1000", key="d1")

    assert response.status_code == 409
    assert response.json()["code"] == "DEPOSITS_DISABLED"
    _no_deposit_mutation(world)
    assert balance_amount(world) == balance_before
    with Session(world.engine) as session:
        assert session.exec(select(VaultAccount)).all() == []
    vault = vault_row(world)
    assert q(vault.total_shares) == Decimal("0")


def test_reenabling_deposits_clears_the_override_and_restores_env_baseline(world):
    grant(world)
    with Session(world.engine) as session:
        set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=True,
            actor_id="admin",
            idempotency_key="disable-deposits-2",
        )
    assert deposit(world, amount="1000", key="d1").status_code == 409

    with Session(world.engine) as session:
        state = set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=False,
            actor_id="admin",
            idempotency_key="enable-deposits-2",
        )
        assert state.global_override is None
        assert state.effective is True
        # The row is gone, not flipped to enabled=True.
        from app.v1.models import FeatureFlagOverride

        assert (
            session.exec(
                select(FeatureFlagOverride).where(
                    FeatureFlagOverride.flag_name == FeatureFlag.PAPER_DEPOSITS.value,
                    FeatureFlagOverride.subject_type == "global",
                )
            ).first()
            is None
        )

    response = deposit(world, amount="1000", key="d2")
    assert response.status_code == 201


def test_env_disabled_deposit_cannot_be_force_enabled_through_the_db(world, monkeypatch):
    grant(world)
    monkeypatch.setattr(settings, "paper_deposits_enabled", False)
    with Session(world.engine) as session:
        # Attempt to force-enable directly at the row level (not through the
        # write helper, which refuses to ever persist enabled=True).
        set_feature_override(
            session,
            flag=FeatureFlag.PAPER_DEPOSITS,
            subject_type="global",
            subject_id="*",
            enabled=True,
            actor_id="admin",
            idempotency_key="force-enable-deposits",
        )
        state = emergency_flag_state(session, FeatureFlag.PAPER_DEPOSITS, config=settings)
        assert state.env_baseline is False
        assert state.global_override is True
        assert state.effective is False

    response = deposit(world, amount="1000", key="d1")
    assert response.status_code == 409
    assert response.json()["code"] == "DEPOSITS_DISABLED"
    _no_deposit_mutation(world)


# --- withdrawals --------------------------------------------------------


def test_global_withdrawal_disable_rejects_a_real_withdrawal_with_no_mutation(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    with Session(world.engine) as session:
        set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_WITHDRAWALS,
            disabled=True,
            actor_id="admin",
            idempotency_key="disable-withdrawals-1",
        )
    balance_before = balance_amount(world)
    vault_before = vault_row(world)

    response = withdraw(world, shares="500", key="w1")

    assert response.status_code == 409
    assert response.json()["code"] == "WITHDRAWALS_DISABLED"
    assert balance_amount(world) == balance_before
    vault_after = vault_row(world)
    assert q(vault_after.total_shares) == q(vault_before.total_shares)
    assert q(vault_after.cash_balance) == q(vault_before.cash_balance)
    with Session(world.engine) as session:
        assert (
            session.exec(
                select(PaperBalanceEntry).where(
                    PaperBalanceEntry.entry_type == "withdrawal_credit"
                )
            ).all()
            == []
        )
        assert (
            session.exec(
                select(NavSnapshot).where(NavSnapshot.trigger == "withdrawal")
            ).all()
            == []
        )


# --- resolver / gate agreement ------------------------------------------


def test_resolver_effective_matches_the_real_deposit_gate(world):
    grant(world)
    with Session(world.engine) as session:
        state = emergency_flag_state(session, FeatureFlag.PAPER_DEPOSITS, config=settings)
    response = deposit(world, amount="1000", key="d1")
    assert state.effective is (response.status_code == 201)

    with Session(world.engine) as session:
        set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=True,
            actor_id="admin",
            idempotency_key="resolver-agree-dep",
        )
        state = emergency_flag_state(session, FeatureFlag.PAPER_DEPOSITS, config=settings)
    response = deposit(world, amount="1000", key="d2")
    assert state.effective is False
    assert response.status_code == 409


def test_resolver_effective_matches_the_real_withdrawal_gate(world):
    grant(world)
    deposit(world, amount="1000", key="d1")
    with Session(world.engine) as session:
        set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_WITHDRAWALS,
            disabled=True,
            actor_id="admin",
            idempotency_key="resolver-agree-wd",
        )
        state = emergency_flag_state(session, FeatureFlag.PAPER_WITHDRAWALS, config=settings)
    response = withdraw(world, shares="100", key="w1")
    assert state.effective is False
    assert response.status_code == 409


# --- fail-closed on resolver failure -------------------------------------


def test_deposit_resolver_failure_fails_closed_with_no_mutation(world, monkeypatch):
    grant(world)

    def _raise(*args, **kwargs):
        raise RuntimeError("simulated resolver failure")

    monkeypatch.setattr(deposit_service, "emergency_flag_state", _raise)
    balance_before = balance_amount(world)

    with pytest.raises(RuntimeError):
        deposit(world, amount="1000", key="d1")

    _no_deposit_mutation(world)
    assert balance_amount(world) == balance_before


def test_withdrawal_resolver_failure_fails_closed_with_no_mutation(world, monkeypatch):
    grant(world)
    deposit(world, amount="1000", key="d1")
    balance_before = balance_amount(world)
    vault_before = vault_row(world)

    def _raise(*args, **kwargs):
        raise RuntimeError("simulated resolver failure")

    monkeypatch.setattr(withdrawal_service, "emergency_flag_state", _raise)

    with pytest.raises(RuntimeError):
        withdraw(world, shares="500", key="w1")

    assert balance_amount(world) == balance_before
    vault_after = vault_row(world)
    assert q(vault_after.total_shares) == q(vault_before.total_shares)
    assert q(vault_after.cash_balance) == q(vault_before.cash_balance)


# --- write helper idempotency --------------------------------------------


def test_set_emergency_flag_disabled_is_idempotent(world):
    with Session(world.engine) as session:
        first = set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=True,
            actor_id="admin",
            idempotency_key="idem-disable-1",
        )
        second = set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=True,
            actor_id="admin",
            idempotency_key="idem-disable-1",
        )
        assert first.effective is False
        assert second.effective is False

        third = set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=False,
            actor_id="admin",
            idempotency_key="idem-enable-1",
        )
        fourth = set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_DEPOSITS,
            disabled=False,
            actor_id="admin",
            idempotency_key="idem-enable-1",
        )
        assert third.global_override is None
        assert fourth.global_override is None


def test_emergency_flag_state_rejects_non_emergency_flags(world):
    with Session(world.engine) as session:
        with pytest.raises(ValueError):
            emergency_flag_state(session, FeatureFlag.AGENT_CREATION, config=settings)
    with Session(world.engine) as session:
        with pytest.raises(ValueError):
            set_emergency_flag_disabled(
                session,
                FeatureFlag.AGENT_CREATION,
                disabled=True,
                actor_id="admin",
                idempotency_key="bad-flag",
            )


# --- paper trading chokepoint --------------------------------------------


def _disable_trading(client_) -> None:
    with Session(client_.engine) as session:
        set_emergency_flag_disabled(
            session,
            FeatureFlag.PAPER_TRADING,
            disabled=True,
            actor_id="admin",
            idempotency_key="disable-trading-1",
        )


def test_global_paper_trading_disable_rejects_open_and_increase(client):
    _disable_trading(client)

    open_response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("open-blocked"),
        json=_intent(action="open"),
    )
    assert open_response.status_code == 409
    assert open_response.json()["code"] == "PAPER_TRADING_DISABLED"
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []

    increase_response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("increase-blocked"),
        json=_intent(action="increase"),
    )
    assert increase_response.status_code == 409
    assert increase_response.json()["code"] == "PAPER_TRADING_DISABLED"
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []


def test_reduce_and_close_still_succeed_while_paper_trading_is_disabled(client):
    # Open a position first, while trading is still enabled.
    opened = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("open-first"),
        json=_intent(action="open", notional_usd="100"),
    )
    assert opened.status_code == 201, opened.text

    _disable_trading(client)

    reduce_payload = {
        k: v
        for k, v in _intent(
            action="reduce", client_intent_id="ci-reduce", quantity="0.2"
        ).items()
        if k != "notional_usd"
    }
    reduce_response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("reduce-allowed"),
        json=reduce_payload,
    )
    assert reduce_response.status_code == 201, reduce_response.text

    close_payload = {
        k: v
        for k, v in _intent(action="close", client_intent_id="ci-close").items()
        if k != "notional_usd"
    }
    close_response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("close-allowed"),
        json=close_payload,
    )
    assert close_response.status_code == 201, close_response.text


def test_resolver_effective_matches_the_real_trading_gate(client):
    with Session(client.engine) as session:
        state = emergency_flag_state(session, FeatureFlag.PAPER_TRADING, config=settings)
    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("resolver-agree-open"),
        json=_intent(action="open"),
    )
    assert state.effective is True
    assert response.status_code in (201, 422)  # 422 would be a risk rejection, not a flag block

    _disable_trading(client)
    with Session(client.engine) as session:
        state = emergency_flag_state(session, FeatureFlag.PAPER_TRADING, config=settings)
    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("resolver-agree-open-2"),
        json=_intent(action="open", client_intent_id="ci-2"),
    )
    assert state.effective is False
    assert response.status_code == 409
    assert response.json()["code"] == "PAPER_TRADING_DISABLED"


def test_trading_resolver_failure_fails_closed_with_no_execution(client, monkeypatch):
    def _raise(*args, **kwargs):
        raise RuntimeError("simulated resolver failure")

    monkeypatch.setattr(runtime_routes, "emergency_flag_state", _raise)

    with pytest.raises(RuntimeError):
        client.post(
            "/v1/runtime/trade-intents",
            headers=client.runtime_headers("resolver-fail-open"),
            json=_intent(action="open"),
        )
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []
        assert session.exec(select(Order)).all() == []
        assert session.exec(select(RiskDecision)).all() == []
