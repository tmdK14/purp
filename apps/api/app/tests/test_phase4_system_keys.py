"""Reserved ``sys:`` idempotency namespace and guarded system inserts.

Repair group 1 (review finding I-2): system-generated vault-transaction keys
live in the reserved ``sys:`` namespace; clients can never claim any key in
it, so a developer cannot squat a settlement, crystallization, or reversal
key and permanently 500 an admin remediation path.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.tests._phase4_seed import auth, deposit, grant, world  # noqa: F401
from app.tests.test_phase4_fees import NOW, PERIOD_START, configure, settle, vault_state
from app.v1.errors import ErrorCode, V1Error
from app.v1.models import FeeAccrual, VaultTransaction
from app.v1.money import q
from app.v1.vaults import fees
from app.v1.vaults.system_keys import (
    SYSTEM_KEY_PREFIX,
    fee_settlement_key,
    fee_reversal_key,
    is_system_key,
)


# --- the canonical helper ---------------------------------------------------


def test_system_keys_all_carry_the_reserved_prefix():
    assert SYSTEM_KEY_PREFIX == "sys:"
    assert fee_settlement_key("fee:0") == "sys:fee:fee:0"
    assert fee_reversal_key(17) == "sys:reversal:17"
    assert is_system_key("sys:anything")
    assert is_system_key("SYS:anything")  # case-insensitive: no smuggling
    assert not is_system_key("fee:0")
    assert not is_system_key("ordinary-key")


# --- clients can never claim the namespace (422 before any mutation) --------


@pytest.mark.parametrize(
    "hostile_key",
    [
        "sys:fee:fee:0",           # a future job settlement key
        "sys:reversal:1",          # a reversal key
        "sys:flow:1:whatever",     # a flow-crystallization key
        "sys:anything-future",     # the whole namespace, not just known shapes
        "SYS:fee:fee:0",           # case variant
    ],
)
def test_client_cannot_claim_a_system_key(hostile_key):
    """The shared ``_idempotency_key`` request guard (applied by every
    state-changing V1 route) rejects any client-supplied key in the reserved
    ``sys:`` namespace with a typed 422 before any handler runs."""
    from app.v1.routes import _idempotency_key

    with pytest.raises(V1Error) as caught:
        _idempotency_key(hostile_key)
    assert caught.value.status_code == 422
    assert caught.value.code == ErrorCode.VALIDATION_ERROR


def test_normal_client_keys_pass_the_reservation_guard():
    """The ``sys:`` reservation must not over-reject ordinary keys: a normal key
    passes the guard unchanged and is handed to the route."""
    from app.v1.routes import _idempotency_key

    for key in ("ordinary-key-1", "system-adjacent", "sys-without-colon-8chars"):
        assert _idempotency_key(key) == key


# --- settlement and reversal write only sys:-prefixed transaction keys ------


def test_settlement_and_reversal_transactions_use_the_namespace(world):
    configure(world, cash="1100")
    accrual, _ = settle(world, key="fee:1")
    with Session(world.engine) as session:
        row = session.get(FeeAccrual, accrual.id)
        fees.reverse_settlement(
            session, accrual=row, reason="repair test", now=NOW, actor="admin"
        )
        session.commit()
        keys = session.exec(
            select(VaultTransaction.idempotency_key).where(
                VaultTransaction.transaction_type.in_(  # type: ignore[attr-defined]
                    ("performance_fee", "performance_fee_reversal")
                )
            )
        ).all()
        assert keys != []
        assert all(key.startswith("sys:") for key in keys)


# --- retries stay idempotent ------------------------------------------------


def test_settlement_retry_still_replays(world):
    configure(world, cash="1100")
    first, replayed_first = settle(world, key="fee:1")
    second, replayed_second = settle(world, key="fee:1")
    assert replayed_first is False
    assert replayed_second is True
    assert second.id == first.id
    assert q(vault_state(world).cash_balance) == Decimal("1080")


def test_reversal_retry_is_refused_typed_not_500(world):
    configure(world, cash="1100")
    accrual, _ = settle(world, key="fee:1")
    with Session(world.engine) as session:
        row = session.get(FeeAccrual, accrual.id)
        fees.reverse_settlement(
            session, accrual=row, reason="first", now=NOW, actor="admin"
        )
        session.commit()
    with Session(world.engine) as session:
        row = session.get(FeeAccrual, accrual.id)
        with pytest.raises(V1Error) as caught:
            fees.reverse_settlement(
                session, accrual=row, reason="second", now=NOW, actor="admin"
            )
        assert caught.value.status_code == 409


# --- a forced system-key collision is a typed 409, never a 500 --------------


def test_system_key_collision_is_a_typed_conflict(world):
    """Force the exact defect from the review: a pre-existing transaction row
    already holds the settlement's system key. The settlement must surface a
    typed 409 conflict, not an unhandled IntegrityError."""
    configure(world, cash="1100")
    with Session(world.engine) as session:
        # Plant a colliding completed row directly (simulating any historical
        # or racing writer that got the key first). The unique index includes
        # user_id, so the row must belong to the developer the settlement
        # transaction is attributed to.
        from app.v1.services import get_or_create_user

        developer = get_or_create_user(session, "0x" + "c3" * 20)
        session.add(
            VaultTransaction(
                vault_id=world.ids["vault_id"],
                user_id=developer.id,
                transaction_type="deposit",
                asset="USDC",
                asset_amount=q(Decimal("1")),
                status="completed",
                idempotency_key=fee_settlement_key("fee:9"),
                metadata_={"paper": True},
            )
        )
        session.commit()
    with Session(world.engine) as session:
        from app.v1.models import Vault

        vault = session.exec(select(Vault)).one()
        with pytest.raises(V1Error) as caught:
            fees.settle_fees(
                session, vault=vault, period_start=PERIOD_START, period_end=NOW,
                period_key="fee:9", now=NOW,
            )
        assert caught.value.status_code == 409
        assert caught.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
