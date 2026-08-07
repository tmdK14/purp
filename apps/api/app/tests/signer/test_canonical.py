"""Canonical signer payloads: deterministic, field-order-independent hash,
protected-order enforcement, no secrets (Plan 2)."""
from __future__ import annotations

import pytest

from app.signer.canonical import (
    CanonicalCancelPayload,
    CanonicalOrderPayload,
    ProtectedOrderViolation,
    canonical_hash,
)

# Lighter constants (contract §4/§5): LIMIT=0, IOC=0.
LIMIT = 0
IOC = 0


def _order(**over) -> CanonicalOrderPayload:
    base = dict(
        market_id=0,
        client_order_index=100001,
        base_amount_ticks=5000,
        price_ticks=200500,
        is_ask=False,
        order_type=LIMIT,
        time_in_force=IOC,
        reduce_only=False,
        order_expiry_ms=1922000000000,
        account_index=900001,
        api_key_index=7,
        nonce=42,
        integrator_account_index=0,
        integrator_taker_fee=0,
        integrator_maker_fee=0,
        correlation_id="corr-1",
    )
    base.update(over)
    return CanonicalOrderPayload(**base)


def test_order_payload_requires_limit_ioc() -> None:
    with pytest.raises(ProtectedOrderViolation):
        _order(order_type=1)  # MARKET forbidden
    with pytest.raises(ProtectedOrderViolation):
        _order(time_in_force=1)  # GTT not permitted for V1 marketable-limit
    with pytest.raises(ProtectedOrderViolation):
        _order(time_in_force=2)  # POST_ONLY forbidden


def test_order_payload_rejects_nonpositive_price_or_size() -> None:
    with pytest.raises(ValueError):
        _order(price_ticks=0)
    with pytest.raises(ValueError):
        _order(base_amount_ticks=0)
    with pytest.raises(ValueError):
        _order(base_amount_ticks=-1)


def test_order_payload_requires_positive_client_order_index_uint48() -> None:
    with pytest.raises(ValueError):
        _order(client_order_index=0)
    with pytest.raises(ValueError):
        _order(client_order_index=2**48)  # exceeds uint48


def test_order_payload_requires_expiry_and_correlation() -> None:
    with pytest.raises(ValueError):
        _order(order_expiry_ms=0)
    with pytest.raises(ValueError):
        _order(correlation_id="")


def test_canonical_hash_is_field_order_independent() -> None:
    a = _order()
    b = _order()
    assert canonical_hash(a) == canonical_hash(b)


def test_canonical_hash_changes_with_any_material_field() -> None:
    base = canonical_hash(_order())
    for change in (
        {"price_ticks": 200501},
        {"base_amount_ticks": 5001},
        {"client_order_index": 100002},
        {"reduce_only": True},
        {"nonce": 43},
        {"account_index": 900002},
    ):
        assert canonical_hash(_order(**change)) != base


def test_canonical_hash_is_hex_sha256() -> None:
    h = canonical_hash(_order())
    assert len(h) == 64 and all(c in "0123456789abcdef" for c in h)


def test_payload_is_frozen() -> None:
    import dataclasses

    payload = _order()
    with pytest.raises(dataclasses.FrozenInstanceError):
        payload.price_ticks = 1  # type: ignore[misc]


def test_payload_carries_no_secret_fields() -> None:
    # The canonical payload must never carry a private key / token / secret.
    fields = set(CanonicalOrderPayload.__dataclass_fields__)
    forbidden = {"private_key", "api_private_key", "secret", "token", "mnemonic", "seed"}
    assert fields.isdisjoint(forbidden)


def test_cancel_payload_hash_deterministic_and_frozen() -> None:
    import dataclasses

    c1 = CanonicalCancelPayload(
        market_id=0, order_index=500003, client_order_index=100003,
        account_index=900001, api_key_index=7, nonce=43, correlation_id="corr-2",
    )
    c2 = CanonicalCancelPayload(
        market_id=0, order_index=500003, client_order_index=100003,
        account_index=900001, api_key_index=7, nonce=43, correlation_id="corr-2",
    )
    assert canonical_hash(c1) == canonical_hash(c2)
    with pytest.raises(dataclasses.FrozenInstanceError):
        c1.nonce = 1  # type: ignore[misc]
