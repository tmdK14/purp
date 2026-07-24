"""The high-water-mark fee engine.

Hand-computed base case: shares 1000, HWM 1.00, cash 1100, no positions,
fee 2000 bps, protocol share 1000 bps.

    pre-fee price 1.10 -> eligible 100 -> gross 20 -> developer 18 / protocol 2
    accrued fee is already in NAV: NAV 1080, price 1.08
    settlement: cash 1100 -> 1080, accrued -> 0, NAV 1080, price 1.08 UNCHANGED
    new high-water mark 1.08
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.tests.conftest import assert_vault_invariants
from app.tests.test_phase4_deposits import auth, deposit, grant, world  # noqa: F401
from app.tests.test_phase4_nav import install_market, market_row
from app.v1.errors import ErrorCode, V1Error
from app.v1.models import FeeAccrual, NavSnapshot, Vault, VaultTransaction
from app.v1.money import q
from app.v1.vaults import fees, nav


NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
PERIOD_START = NOW - timedelta(days=30)


def set_cash(world, cash: str):
    """Move vault cash to ``cash`` honestly: via settled PnL on a closed position.

    ``_check_vault_cash`` derives cash from deposits/withdrawals/fees plus
    settled realized PnL, so a synthetic gain must be backed by a position row
    the way a real fill's settlement would back it.
    """
    from app.v1.models import Position

    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        fee_flows = Decimal("0")
        for transaction in session.exec(select(VaultTransaction)).all():
            if transaction.transaction_type == "deposit":
                fee_flows += Decimal(str(transaction.asset_amount))
            elif transaction.transaction_type == "withdraw":
                fee_flows -= Decimal(str(transaction.asset_amount))
            elif transaction.transaction_type == "performance_fee":
                fee_flows -= Decimal(str(transaction.asset_amount))
            elif transaction.transaction_type == "performance_fee_reversal":
                fee_flows += Decimal(str(transaction.asset_amount))
        realized = q(Decimal(cash) - fee_flows)
        position = session.exec(
            select(Position).where(Position.market == "SYN-PERP")
        ).first()
        if position is None:
            position = Position(
                vault_id=vault.id, agent_id=vault.agent_id, market="SYN-PERP",
                side="long", quantity=q(Decimal("0")), entry_price=q(Decimal("100")),
                mark_price=q(Decimal("100")), notional=q(Decimal("0")),
                status="closed",
            )
        position.realized_pnl = realized
        session.add(position)
        vault.cash_balance = q(Decimal(cash))
        session.add(vault)
        session.commit()


def configure(world, *, fee_bps=2000, protocol_bps=1000, cash=None):
    """Fund the vault through a real deposit, then set fee terms and cash."""
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.performance_fee_bps = fee_bps
        vault.protocol_fee_share_bps = protocol_bps
        session.add(vault)
        session.commit()
    grant(world, amount="20000")
    deposit(world, amount="1000", key="fee-d1")
    if cash is not None:
        set_cash(world, cash)


def settle(world, key="fee:1"):
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        accrual, replayed = fees.settle_fees(
            session, vault=vault, period_start=PERIOD_START, period_end=NOW,
            period_key=key, now=NOW,
        )
        session.commit()
        session.refresh(accrual)
        session.expunge(accrual)
        return accrual, replayed


def vault_state(world) -> Vault:
    with Session(world.engine) as session:
        row = session.exec(select(Vault)).one()
        session.expunge(row)
        return row


# --- the hand-computed settlement ------------------------------------------


def test_settlement_hand_computed(world):
    configure(world, cash="1100")

    result_before = None
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        result_before = nav.compute_nav(session, vault, now=NOW)
    assert result_before.nav_pre_fee == Decimal("1100")
    assert result_before.accrued_performance_fees == Decimal("20")
    assert result_before.net_asset_value == Decimal("1080")
    assert result_before.share_price == Decimal("1.08")

    accrual, replayed = settle(world)
    assert replayed is False
    assert q(accrual.eligible_profit) == Decimal("100")
    assert q(accrual.gross_performance_fee) == Decimal("20")
    assert q(accrual.developer_fee) == Decimal("18")
    assert q(accrual.protocol_fee) == Decimal("2")
    assert q(accrual.new_high_water_mark) == Decimal("1.08")
    assert accrual.status == "settled"

    vault = vault_state(world)
    assert q(vault.cash_balance) == Decimal("1080")
    assert q(vault.high_water_mark) == Decimal("1.08")

    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        result_after = nav.compute_nav(session, vault, now=NOW)
        assert result_after.accrued_performance_fees == Decimal("0")
        assert result_after.net_asset_value == Decimal("1080")
        # THE property: settlement never moves the share price.
        assert result_after.share_price == result_before.share_price

        snapshots = session.exec(
            select(NavSnapshot).where(NavSnapshot.period_key == "fee:1")
        ).all()
        prices = {row.trigger: q(row.share_price) for row in snapshots}
        assert prices["fee_settlement_before"] == prices["fee_settlement_after"]

        fee_txns = session.exec(
            select(VaultTransaction).where(
                VaultTransaction.transaction_type == "performance_fee"
            )
        ).all()
        assert len(fee_txns) == 1
        assert q(fee_txns[0].asset_amount) == Decimal("20")

        assert_vault_invariants(session)


def test_below_hwm_settles_zero_and_keeps_the_mark(world):
    configure(world, cash="900")  # price 0.90, below HWM 1.00
    accrual, _ = settle(world)
    assert q(accrual.gross_performance_fee) == Decimal("0")
    assert q(accrual.eligible_profit) == Decimal("0")
    assert accrual.status == "settled"
    vault = vault_state(world)
    assert q(vault.high_water_mark) == Decimal("1")
    assert q(vault.cash_balance) == Decimal("900")
    with Session(world.engine) as session:
        assert session.exec(
            select(VaultTransaction).where(
                VaultTransaction.transaction_type == "performance_fee"
            )
        ).all() == []


def test_recovery_below_then_above_the_mark(world):
    configure(world, cash="1100")
    settle(world, key="fee:1")  # HWM -> 1.08

    # Loss to 0.972, then partial recovery to 1.026: still below 1.08.
    set_cash(world, "1026")
    accrual, _ = settle(world, key="fee:2")
    assert q(accrual.gross_performance_fee) == Decimal("0")
    assert q(vault_state(world).high_water_mark) == Decimal("1.08")

    # Recovery above: cash 1116 -> pre-fee price 1.116; eligible 0.036/share.
    set_cash(world, "1116")
    accrual, _ = settle(world, key="fee:3")
    # 0.036 x 1000 x 20% = 7.2 gross; developer 6.48, protocol 0.72
    assert q(accrual.eligible_profit) == Decimal("36")
    assert q(accrual.gross_performance_fee) == Decimal("7.2")
    assert q(accrual.developer_fee) == Decimal("6.48")
    assert q(accrual.protocol_fee) == Decimal("0.72")
    vault = vault_state(world)
    assert q(vault.cash_balance) == Decimal("1108.8")
    # New HWM = post-fee price = 1108.8 / 1000
    assert q(vault.high_water_mark) == Decimal("1.1088")


def test_settling_the_same_period_twice_charges_once(world):
    configure(world, cash="1100")
    first, replayed_first = settle(world, key="fee:1")
    second, replayed_second = settle(world, key="fee:1")
    assert replayed_first is False
    assert replayed_second is True
    assert second.id == first.id
    assert q(vault_state(world).cash_balance) == Decimal("1080")
    with Session(world.engine) as session:
        assert len(session.exec(select(FeeAccrual)).all()) == 1


def test_reversal_restores_cash_and_the_mark(world):
    configure(world, cash="1100")
    accrual, _ = settle(world, key="fee:1")

    with Session(world.engine) as session:
        row = session.get(FeeAccrual, accrual.id)
        reversal = fees.reverse_settlement(
            session, accrual=row, reason="pricing defect", now=NOW, actor="admin"
        )
        session.commit()
        session.refresh(reversal)
        assert q(reversal.gross_performance_fee) == Decimal("-20")
        assert reversal.reversal_of_id == accrual.id
        assert reversal.status == "reversal"

    vault = vault_state(world)
    assert q(vault.cash_balance) == Decimal("1100")
    assert q(vault.high_water_mark) == Decimal("1")

    with Session(world.engine) as session:
        rows = session.exec(select(FeeAccrual)).all()
        assert {row.status for row in rows} == {"settled", "reversal"}
        credits = session.exec(
            select(VaultTransaction).where(
                VaultTransaction.transaction_type == "performance_fee_reversal"
            )
        ).all()
        assert len(credits) == 1
        assert_vault_invariants(session)

        # A second reversal is refused.
        row = session.get(FeeAccrual, accrual.id)
        with pytest.raises(V1Error) as caught:
            fees.reverse_settlement(
                session, accrual=row, reason="again", now=NOW, actor="admin"
            )
        assert caught.value.code == ErrorCode.VALIDATION_ERROR


def test_no_fee_accrues_per_trade(world):
    """Profitable activity accrues nothing until a settlement period runs."""
    configure(world, cash="1100")
    with Session(world.engine) as session:
        assert session.exec(select(FeeAccrual)).all() == []


def test_fee_config_is_locked_while_investors_hold_shares(world):
    configure(world)
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        with pytest.raises(V1Error) as caught:
            fees.validate_fee_config(
                vault, performance_fee_bps=1500, protocol_fee_share_bps=1000
            )
        assert caught.value.code == ErrorCode.FEE_LOCKED
        # Restating identical terms is allowed (idempotent no-op).
        fees.validate_fee_config(
            vault, performance_fee_bps=2000, protocol_fee_share_bps=1000
        )


def test_fee_config_changes_freely_without_investors(world):
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        fees.validate_fee_config(
            vault, performance_fee_bps=1500, protocol_fee_share_bps=500
        )
        with pytest.raises(V1Error):
            fees.validate_fee_config(
                vault,
                performance_fee_bps=settings.v1_max_performance_fee_bps + 1,
                protocol_fee_share_bps=0,
            )


def test_owner_fee_endpoint_sets_and_locks(world):
    from app.models import UserSession
    from app.services.auth import _hash

    owner_token = "phase4-owner-token"
    with Session(world.engine) as session:
        session.add(
            UserSession(
                address="0x" + "c3" * 20,
                token_hash=_hash(owner_token),
                scopes="account:read,account:trade",
                expires_at=NOW + timedelta(days=365),
            )
        )
        session.commit()
    headers = {
        "Authorization": f"Bearer {owner_token}",
        "Idempotency-Key": "phase4-feecfg-1",
    }
    ok = world.patch(
        f"/v1/vaults/{world.ids['vault_id']}/fees",
        headers=headers,
        json={"performance_fee_bps": 2000, "protocol_fee_share_bps": 1000},
    )
    assert ok.status_code == 200
    assert ok.json()["performance_fee_bps"] == 2000

    grant(world)
    deposit(world, amount="1000", key="cfg-d1")
    locked = world.patch(
        f"/v1/vaults/{world.ids['vault_id']}/fees",
        headers=headers,
        json={"performance_fee_bps": 1000, "protocol_fee_share_bps": 1000},
    )
    assert locked.status_code == 409
    assert locked.json()["code"] == "FEE_LOCKED"


def test_admin_settle_and_reverse_endpoints(world, monkeypatch):
    configure(world, cash="1100")
    monkeypatch.setattr(settings, "admin_token", "phase4-admin-token")
    headers = {
        "X-Admin-Token": "phase4-admin-token",
        "Idempotency-Key": "phase4-settle-1",
    }
    settled = world.post(
        f"/v1/admin/vaults/{world.ids['vault_id']}/fees/settle",
        headers=headers,
        json={
            "period_key": "fee:http:1",
            "period_start": PERIOD_START.isoformat(),
            "period_end": NOW.isoformat(),
        },
    )
    assert settled.status_code == 200, settled.text
    body = settled.json()
    assert body["gross_performance_fee"] == "20.000000000000000000"
    assert body["replayed"] is False

    again = world.post(
        f"/v1/admin/vaults/{world.ids['vault_id']}/fees/settle",
        headers=headers,
        json={
            "period_key": "fee:http:1",
            "period_start": PERIOD_START.isoformat(),
            "period_end": NOW.isoformat(),
        },
    )
    assert again.json()["replayed"] is True

    reversed_ = world.post(
        f"/v1/admin/fee-accruals/{body['id']}/reverse",
        headers=headers,
        json={"reason": "test reversal"},
    )
    assert reversed_.status_code == 200, reversed_.text
    assert reversed_.json()["gross_performance_fee"] == "-20.000000000000000000"
    assert q(vault_state(world).cash_balance) == Decimal("1100")


def test_a_new_investor_generation_resets_the_high_water_mark(world):
    """Hand-computed generation restart (repair group 3).

    Gen 1: 1000 in, profit to 1100, settle (fee 20, HWM 1.08, cash 1080),
    full withdrawal pays 1080 and empties the vault. Gen 2: 1000 in at 1.00
    must reset the mark to 1.00; profit to 1050 (price 1.05, BELOW the old
    1.08 mark) accrues 0.05 x 1000 x 20% = 10 and settles exactly that.
    """
    from app.tests.test_phase4_withdrawals import withdraw

    configure(world, cash="1100")
    settle(world, key="fee:1")
    assert q(vault_state(world).high_water_mark) == Decimal("1.08")

    exit_response = withdraw(world, withdraw_all=True, key="gen-exit")
    assert exit_response.status_code == 201
    assert exit_response.json()["asset_amount"] == "1080.000000000000000000"
    assert q(vault_state(world).total_shares) == Decimal("0")

    rejoin = deposit(world, amount="1000", key="gen2-d1")
    assert rejoin.status_code == 201
    assert rejoin.json()["share_amount"] == "1000.000000000000000000"
    # The new generation starts at 1.00: the old mark must not carry over.
    assert q(vault_state(world).high_water_mark) == Decimal("1")

    set_cash(world, "1050")  # price 1.05, below the previous generation's 1.08
    accrual, _ = settle(world, key="fee:2")
    assert q(accrual.starting_high_water_mark) == Decimal("1")
    assert q(accrual.eligible_profit) == Decimal("50")
    assert q(accrual.gross_performance_fee) == Decimal("10")
    vault = vault_state(world)
    assert q(vault.cash_balance) == Decimal("1040")
    assert q(vault.high_water_mark) == Decimal("1.04")
    with Session(world.engine) as session:
        assert_vault_invariants(session)
