"""Phase 3A: deterministic proposal identity + collision tests (pure, no DB).

Covers:
* same canonical inputs -> identical, stable proposal_id and client_order_id;
* client_order_id validates and stays within the length bound;
* many distinct inputs -> all-unique ids (no collisions);
* float financial inputs are rejected at construction.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.trading.execution.proposal_identity import (
    CLIENT_ORDER_ID_MAX_LEN,
    CanonicalProposalInputs,
    InvalidClientOrderId,
    canonical_payload_hash,
    canonical_proposal_dict,
    compute_client_order_id,
    compute_proposal_id,
    idempotency_key_fingerprint,
    validate_client_order_id,
)


def _inputs(**overrides) -> CanonicalProposalInputs:
    base = dict(
        environment="mainnet",
        agent_id=1,
        strategy_version_id=1,
        strategy_run_id="run-1",
        market_snapshot_id="snap-1",
        market_id=1,
        side="buy",
        order_type="LIMIT",
        time_in_force="GOOD_TILL_TIME",
        reduce_only=False,
        quantity=Decimal("1.5"),
        price=Decimal("100"),
        stop_price=None,
        take_profit_price=None,
    )
    base.update(overrides)
    return CanonicalProposalInputs(**base)


def test_same_inputs_identical_proposal_id_and_client_order_id():
    a = _inputs()
    b = _inputs()
    assert compute_proposal_id(a) == compute_proposal_id(b)
    assert compute_client_order_id(a) == compute_client_order_id(b)


def test_ids_are_stable_across_repeated_calls():
    a = _inputs()
    pid = compute_proposal_id(a)
    coid = compute_client_order_id(a)
    for _ in range(10):
        assert compute_proposal_id(a) == pid
        assert compute_client_order_id(a) == coid


def test_proposal_id_prefix():
    assert compute_proposal_id(_inputs()).startswith("prop_")


def test_client_order_id_validates_and_within_bound():
    coid = compute_client_order_id(_inputs())
    assert validate_client_order_id(coid) == coid
    assert len(coid) <= CLIENT_ORDER_ID_MAX_LEN


def test_environment_must_be_known():
    with pytest.raises(ValueError):
        _inputs(environment="devnet")


@pytest.mark.parametrize(
    "field",
    ["quantity", "price", "stop_price", "take_profit_price"],
)
def test_float_financial_inputs_rejected(field):
    with pytest.raises(TypeError):
        _inputs(**{field: 1.5})


def test_none_run_and_snapshot_allowed_and_distinct_from_set():
    none_inputs = _inputs(strategy_run_id=None, market_snapshot_id=None)
    set_inputs = _inputs(strategy_run_id="run-x", market_snapshot_id="snap-x")
    assert compute_proposal_id(none_inputs) != compute_proposal_id(set_inputs)
    # None normalizes to "" in the canonical dict.
    d = canonical_proposal_dict(none_inputs)
    assert d["strategy_run_id"] == ""
    assert d["market_snapshot_id"] == ""


def test_distinct_inputs_produce_unique_ids_no_collisions():
    sides = ("buy", "sell")
    pids: set[str] = set()
    coids: set[str] = set()
    count = 0
    for run in range(10):
        for snap in range(5):
            for market in range(5):
                for side in sides:
                    q = Decimal(count % 7 + 1) + Decimal("0.5")
                    price = Decimal(100 + (count % 11))
                    inp = _inputs(
                        strategy_run_id=f"run-{run}",
                        market_snapshot_id=f"snap-{snap}",
                        market_id=market,
                        side=side,
                        quantity=q,
                        price=price,
                    )
                    pids.add(compute_proposal_id(inp))
                    coids.add(compute_client_order_id(inp))
                    count += 1
    assert count == 500
    assert len(pids) == 500
    assert len(coids) == 500


def test_varying_each_field_changes_proposal_id():
    base = _inputs()
    base_id = compute_proposal_id(base)
    variations = [
        _inputs(agent_id=2),
        _inputs(strategy_version_id=2),
        _inputs(strategy_run_id="run-2"),
        _inputs(market_snapshot_id="snap-2"),
        _inputs(market_id=2),
        _inputs(side="sell"),
        _inputs(order_type="MARKET"),
        _inputs(time_in_force="IMMEDIATE_OR_CANCEL"),
        _inputs(reduce_only=True),
        _inputs(quantity=Decimal("2.5")),
        _inputs(price=Decimal("101")),
        _inputs(stop_price=Decimal("99")),
        _inputs(take_profit_price=Decimal("120")),
        _inputs(environment="testnet"),
    ]
    for v in variations:
        assert compute_proposal_id(v) != base_id


def test_canonical_payload_hash_is_stable_and_content_sensitive():
    a = canonical_proposal_dict(_inputs())
    b = canonical_proposal_dict(_inputs())
    assert canonical_payload_hash(a) == canonical_payload_hash(b)
    c = canonical_proposal_dict(_inputs(quantity=Decimal("9.9")))
    assert canonical_payload_hash(a) != canonical_payload_hash(c)


def test_idempotency_key_fingerprint_is_non_reversible_and_stable():
    key = "idem-key-abc-123"
    fp = idempotency_key_fingerprint(key)
    assert fp == idempotency_key_fingerprint(key)
    assert fp != key
    assert key not in fp
    assert idempotency_key_fingerprint("other") != fp


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "p7-m-a1-rxxxx",  # too few segments
        "x7-m-a1-rxxxx-core",  # wrong prefix
        "p7-z-a1-rxxxx-abcd",  # unknown env code
        "p7-m-1-rxxxx-abcd",  # agent segment lacks 'a'
        "p7-m-a1-xxxx-abcd",  # run segment lacks 'r'
        "p7-m-a1-rxxxx-ABCD",  # core has uppercase (not base32-lower)
        "p7-m-a1-rxxxx-01!@",  # core has invalid chars
    ],
)
def test_validate_client_order_id_rejects_malformed(bad):
    with pytest.raises(InvalidClientOrderId):
        validate_client_order_id(bad)


def test_validate_rejects_overlong():
    with pytest.raises(InvalidClientOrderId):
        validate_client_order_id("p7-m-a1-r" + "a" * CLIENT_ORDER_ID_MAX_LEN)
