"""Unit tests for the read-only Lighter CCTP bridge deposit plan.

The deposit plan is a *description* of a Circle CCTP funding step, not an
executable action: on verified facts it is never executable because the source
chains are mainnet (a real deposit spends real mainnet USDC) and the minimum
amount / source USDC contract / decimals are unresolved.

No network is ever touched and ``createIntentAddress`` is never called: the
``deposit/networks`` and ``deposit/latest`` transports are injected as fakes.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from app.onboarding import plans
from app.onboarding.bridge import (
    CREATE_INTENT_PATH,
    DEPOSIT_LATEST_NONE_CODE,
    DEPOSIT_LATEST_PATH,
)
from app.onboarding.service import OnboardingError

# --------------------------------------------------------------------------- #
# Fake, in-memory transports (never hit the network; never POST).
# --------------------------------------------------------------------------- #
#: Mirrors the verified ``GET /api/v1/deposit/networks`` response (mainnet ids).
FAKE_NETWORKS = [
    {"name": "Arbitrum One", "chain_id": "42161"},
    {"name": "Base", "chain_id": "8453"},
    {"name": "Avalanche C-Chain", "chain_id": "43114"},
]

TEST_OWNER = "0xAbC0000000000000000000000000000000000123"


def fake_networks_port():
    return list(FAKE_NETWORKS)


def fake_none_state_port(l1_address: str):
    # Mirrors the bridge's "no deposit yet" sentinel.
    return {"code": DEPOSIT_LATEST_NONE_CODE}


def fake_pending_state_port(l1_address: str):
    return {"pending": [{"status": "pending"}]}


def _base_plan(**overrides):
    # Always inject fake transports so the network is never touched: the default
    # deposit-state port is the live HttpBridge, which must never be reached.
    kwargs = dict(
        environment="testnet",
        amount_usdc=Decimal("10"),
        networks_port=fake_networks_port,
        deposit_state_port=fake_none_state_port,
    )
    kwargs.update(overrides)
    return plans.deposit_plan(**kwargs)


# --------------------------------------------------------------------------- #
# Negative space: no legacy direct-contract artifacts leak into the plan.
# --------------------------------------------------------------------------- #
def test_deposit_plan_has_no_legacy_direct_contract_artifacts():
    plan = _base_plan(source_chain_id="42161", owner_source_address=TEST_OWNER)
    dumped = json.dumps(plan)
    assert "0x00000000" not in dumped
    assert "46630" not in dumped
    assert str(plans.RH_TESTNET_L1_CHAIN_ID) not in dumped
    assert plans.ZKLIGHTER_DEPOSIT_ADDRESS not in dumped
    assert plans.USDG_TOKEN_ADDRESS not in dumped
    # No non-null selector anywhere (CCTP has no ZkLighter deposit selector).
    assert "selector" not in dumped
    # The intent request is described but explicitly targets createIntentAddress.
    assert plan["intent_address_request"]["endpoint"] == CREATE_INTENT_PATH


def test_deposit_plan_exact_top_level_keys():
    plan = _base_plan()
    assert set(plan.keys()) == {
        "classification",
        "supported_source_chains",
        "selected_source_chain",
        "source_token",
        "owner_source_address",
        "amount_usdc",
        "intent_address_request",
        "minimum_amount",
        "token_decimals_unverified",
        "reconciliation_endpoint",
        "current_deposit_state",
        "idempotency_key",
        "expiry_utc",
        "unresolved_facts",
        "executable",
        "blocked_reason",
        "mutation",
    }
    assert plan["classification"] == "BRIDGE_PATH_VERIFIED"
    assert plan["source_token"] == "USDC"
    assert plan["mutation"] is False


# --------------------------------------------------------------------------- #
# Only API-returned networks are accepted.
# --------------------------------------------------------------------------- #
def test_only_api_returned_networks_accepted():
    # A chain id NOT in the mocked networks is refused.
    with pytest.raises(OnboardingError):
        _base_plan(source_chain_id="999999")


def test_api_returned_network_selected_ok():
    plan = _base_plan(source_chain_id="8453")
    assert plan["selected_source_chain"] == "8453"
    assert {"name": "Base", "chain_id": "8453"} in plan["supported_source_chains"]
    assert plan["intent_address_request"]["chain_id"] == "8453"


def test_no_source_chain_leaves_selection_null():
    plan = _base_plan()
    assert plan["selected_source_chain"] is None
    assert plan["intent_address_request"]["chain_id"] is None


# --------------------------------------------------------------------------- #
# Unknown minimum stays explicit; decimals unverified.
# --------------------------------------------------------------------------- #
def test_minimum_amount_and_decimals_unresolved():
    plan = _base_plan()
    assert plan["minimum_amount"] == "UNRESOLVED"
    assert plan["token_decimals_unverified"] is True
    assert plan["unresolved_facts"]
    joined = " ".join(plan["unresolved_facts"]).lower()
    assert "minimum" in joined
    assert "usdc contract" in joined
    assert "decimals" in joined
    assert "faucet" in joined


# --------------------------------------------------------------------------- #
# Real-USDC / mainnet funding is rejected (never executable).
# --------------------------------------------------------------------------- #
def test_real_mainnet_usdc_funding_rejected():
    plan = _base_plan(source_chain_id="42161")
    assert plan["executable"] is False
    reason = plan["blocked_reason"].lower()
    assert "mainnet" in reason
    assert "real" in reason and "usdc" in reason
    assert plan["mutation"] is False


# --------------------------------------------------------------------------- #
# Amount validation (exact decimals only, bounded).
# --------------------------------------------------------------------------- #
def test_amount_float_rejected():
    with pytest.raises(OnboardingError):
        _base_plan(amount_usdc=10.0)


def test_amount_non_positive_rejected():
    with pytest.raises(OnboardingError):
        _base_plan(amount_usdc=Decimal("0"))


def test_amount_over_cap_rejected():
    with pytest.raises(OnboardingError):
        _base_plan(amount_usdc=Decimal("51"))


def test_amount_required():
    with pytest.raises(OnboardingError):
        plans.deposit_plan(
            environment="testnet", networks_port=fake_networks_port
        )


def test_amount_usdg_backcompat_alias():
    # The existing CLI passes ``amount_usdg=``; it must still work.
    plan = plans.deposit_plan(
        environment="testnet",
        amount_usdg=Decimal("10"),
        networks_port=fake_networks_port,
    )
    assert plan["amount_usdc"] == "10"


# --------------------------------------------------------------------------- #
# Testnet-only gate.
# --------------------------------------------------------------------------- #
def test_deposit_plan_testnet_only():
    with pytest.raises(OnboardingError):
        plans.deposit_plan(
            environment="mainnet",
            amount_usdc=Decimal("10"),
            networks_port=fake_networks_port,
        )


# --------------------------------------------------------------------------- #
# Deterministic idempotency key; owner masked; reconciliation endpoint.
# --------------------------------------------------------------------------- #
def test_idempotency_key_deterministic_for_same_inputs():
    p1 = _base_plan(source_chain_id="42161", owner_source_address=TEST_OWNER)
    p2 = _base_plan(source_chain_id="42161", owner_source_address=TEST_OWNER)
    assert p1["idempotency_key"] == p2["idempotency_key"]
    assert len(p1["idempotency_key"]) == 64
    # Different amount -> different key.
    p3 = _base_plan(
        amount_usdc=Decimal("11"),
        source_chain_id="42161",
        owner_source_address=TEST_OWNER,
    )
    assert p3["idempotency_key"] != p1["idempotency_key"]


def test_owner_address_masked_and_not_leaked():
    plan = _base_plan(owner_source_address=TEST_OWNER)
    assert plan["owner_source_address"] is not None
    assert TEST_OWNER not in json.dumps(plan)
    assert plan["reconciliation_endpoint"].startswith(DEPOSIT_LATEST_PATH)
    assert TEST_OWNER not in plan["reconciliation_endpoint"]


def test_deposit_state_from_injected_port():
    none_plan = _base_plan(
        owner_source_address=TEST_OWNER, deposit_state_port=fake_none_state_port
    )
    assert none_plan["current_deposit_state"] == "none"
    pending_plan = _base_plan(
        owner_source_address=TEST_OWNER, deposit_state_port=fake_pending_state_port
    )
    assert pending_plan["current_deposit_state"] == "pending"
    # No owner -> unverified (and no port is consulted).
    assert _base_plan()["current_deposit_state"] == "unverified"


def test_prepared_plan_hash_works_for_bridge_plan():
    plan = _base_plan(source_chain_id="42161")
    digest = plans.prepared_plan_hash(plan)
    assert len(digest) == 64
    assert digest == plans.prepared_plan_hash(plan)
