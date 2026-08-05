"""Unit tests for the read-only funding/approval/deposit/faucet planning module.

Every planning function is non-mutating and *honest*: on verified facts none of
the funding steps are executable (empty bytecode on chain 46630, unverified
deposit selector, manual faucet). These tests pin that posture and the bounded,
exact-decimal amount caps. No network is touched — the faucet read probe is
injected.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from app.onboarding import plans
from app.onboarding.service import OnboardingError


# --------------------------------------------------------------------------- #
# Faucet status (never claims an asset)
# --------------------------------------------------------------------------- #
def test_faucet_status_reports_action_required_and_never_claims():
    result = plans.faucet_status(environment="testnet")
    assert result["faucet"] == "FAUCET_ACTION_REQUIRED"
    assert result["chain_id"] == 46630
    assert result["mutation"] is False
    assert "manual" in result["note"].lower()
    # No unmasked contract address leaks into the payload.
    dumped = json.dumps(result)
    assert plans.USDG_TOKEN_ADDRESS not in dumped
    assert plans.ZKLIGHTER_DEPOSIT_ADDRESS not in dumped
    # Without a probe, balances are honestly unverified.
    assert result["owner_eth_balance"] == "unverified"
    assert result["owner_usdg_balance"] == "unverified"


def test_faucet_status_with_injected_probe_reports_coarse_balances():
    def probe(address: str) -> dict:
        return {"eth": Decimal("0.5"), "usdg": Decimal("0")}

    result = plans.faucet_status(
        environment="testnet",
        owner_address="0xAbC0000000000000000000000000000000000123",
        rpc_probe=probe,
    )
    # Coarse buckets only — never a precise holding, and never a claim.
    assert result["owner_eth_balance"] == "nonzero"
    assert result["owner_usdg_balance"] == "zero"
    assert result["faucet"] == "FAUCET_ACTION_REQUIRED"


def test_faucet_status_testnet_only():
    with pytest.raises(OnboardingError):
        plans.faucet_status(environment="mainnet")


# --------------------------------------------------------------------------- #
# Approval plan (bounded; not executable)
# --------------------------------------------------------------------------- #
def test_approval_plan_defaults_to_bounded_allowance():
    plan = plans.approval_plan(environment="testnet", amount_usdg=Decimal("10"))
    assert plan["amount_usdg"] == "10"
    assert plan["unlimited"] is False
    assert plan["selector"] == "0x095ea7b3"
    assert plan["decimals"] == 6
    assert plan["executable"] is False
    assert "no bytecode" in plan["blocked_reason"]
    # Masked spender/token, never the full address.
    assert plans.USDG_TOKEN_ADDRESS not in json.dumps(plan)


def test_approval_plan_unlimited_rejected():
    with pytest.raises(OnboardingError):
        plans.approval_plan(
            environment="testnet", amount_usdg=Decimal("10"), unlimited=True
        )


def test_approval_plan_over_cap_rejected():
    with pytest.raises(OnboardingError):
        plans.approval_plan(environment="testnet", amount_usdg=Decimal("51"))


def test_approval_plan_non_positive_rejected():
    with pytest.raises(OnboardingError):
        plans.approval_plan(environment="testnet", amount_usdg=Decimal("0"))


def test_approval_plan_rejects_float():
    with pytest.raises(OnboardingError):
        plans.approval_plan(environment="testnet", amount_usdg=10.0)


def test_approval_plan_testnet_only():
    with pytest.raises(OnboardingError):
        plans.approval_plan(environment="mainnet", amount_usdg=Decimal("10"))


# --------------------------------------------------------------------------- #
# Deposit plan (selector unverified; not executable)
# --------------------------------------------------------------------------- #
def test_deposit_plan_reports_blocked_and_null_selector():
    plan = plans.deposit_plan(environment="testnet", amount_usdg=Decimal("10"))
    assert plan["selector"] is None
    assert plan["decimals"] == 6
    assert plan["amount_usdg"] == "10"
    assert plan["executable"] is False
    reason = plan["blocked_reason"].lower()
    assert "unverified" in reason and "bytecode" in reason
    assert plans.ZKLIGHTER_DEPOSIT_ADDRESS not in json.dumps(plan)


def test_deposit_plan_over_cap_rejected():
    with pytest.raises(OnboardingError):
        plans.deposit_plan(environment="testnet", amount_usdg=Decimal("51"))


def test_deposit_plan_testnet_only():
    with pytest.raises(OnboardingError):
        plans.deposit_plan(environment="mainnet", amount_usdg=Decimal("10"))


# --------------------------------------------------------------------------- #
# Plan hash
# --------------------------------------------------------------------------- #
def test_prepared_plan_hash_is_deterministic():
    plan = plans.approval_plan(environment="testnet", amount_usdg=Decimal("10"))
    h1 = plans.prepared_plan_hash(plan)
    h2 = plans.prepared_plan_hash(
        plans.approval_plan(environment="testnet", amount_usdg=Decimal("10"))
    )
    assert h1 == h2
    assert len(h1) == 64
    # A different amount produces a different hash.
    other = plans.prepared_plan_hash(
        plans.approval_plan(environment="testnet", amount_usdg=Decimal("11"))
    )
    assert other != h1
