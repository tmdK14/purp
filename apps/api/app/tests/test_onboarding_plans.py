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
    assert result["mutation"] is False
    # CCTP reality: NO testnet USDC faucet; source chains are mainnet.
    assert result["testnet_usdc_faucet"] is None
    assert result["supported_source_chains_are_mainnet"] is True
    assert result["owner_usdc_balance"] == "unverified"
    # No obsolete direct-contract artifacts leak into the payload.
    dumped = json.dumps(result)
    assert plans.ZKLIGHTER_DEPOSIT_ADDRESS not in dumped
    assert "0x00000000" not in dumped


def test_faucet_status_with_injected_probe_reports_coarse_balance():
    def probe(address: str) -> dict:
        return {"usdc": Decimal("0")}

    result = plans.faucet_status(
        environment="testnet",
        owner_address="0xAbC0000000000000000000000000000000000123",
        rpc_probe=probe,
    )
    # Coarse bucket only — never a precise holding, and never a claim.
    assert result["owner_usdc_balance"] == "zero"
    assert result["faucet"] == "FAUCET_ACTION_REQUIRED"


def test_faucet_status_testnet_only():
    with pytest.raises(OnboardingError):
        plans.faucet_status(environment="mainnet")


# --------------------------------------------------------------------------- #
# Approval plan (bounded; not executable)
# --------------------------------------------------------------------------- #
def test_approval_plan_reports_no_cctp_allowance():
    plan = plans.approval_plan(environment="testnet", amount_usdg=Decimal("10"))
    assert plan["classification"] == "NO_APPROVAL_REQUIRED_CCTP"
    assert plan["amount_usdc"] == "10"
    assert plan["unlimited"] is False
    # Under CCTP there is no ZkLighter approve: no spender, no selector.
    assert plan["spender"] is None
    assert plan["selector"] is None
    assert plan["executable"] is False
    # No obsolete direct-contract artifacts (ERC-20 approve selector, ZkLighter).
    dumped = json.dumps(plan)
    assert "0x095ea7b3" not in dumped
    assert plans.ZKLIGHTER_DEPOSIT_ADDRESS not in dumped
    assert "0x00000000" not in dumped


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
_FAKE_NETWORKS = [
    {"name": "Base", "chain_id": "8453"},
    {"name": "Arbitrum One", "chain_id": "42161"},
    {"name": "Avalanche C-Chain", "chain_id": "43114"},
]


def test_deposit_plan_uses_cctp_bridge_not_direct_contract():
    plan = plans.deposit_plan(
        environment="testnet",
        amount_usdc=Decimal("10"),
        networks_port=lambda: _FAKE_NETWORKS,
    )
    # CCTP bridge: NO direct-contract selector at all.
    assert "selector" not in plan
    assert plan["classification"] == "BRIDGE_PATH_VERIFIED"
    assert plan["amount_usdc"] == "10"
    assert plan["executable"] is False
    assert plan["minimum_amount"] == "UNRESOLVED"
    dumped = json.dumps(plan)
    # No obsolete direct-contract artifacts.
    assert plans.ZKLIGHTER_DEPOSIT_ADDRESS not in dumped
    assert "0x00000000" not in dumped
    assert str(plans.RH_TESTNET_L1_CHAIN_ID) not in dumped


def test_deposit_plan_over_cap_rejected():
    with pytest.raises(OnboardingError):
        plans.deposit_plan(environment="testnet", amount_usdc=Decimal("51"))


def test_deposit_plan_testnet_only():
    with pytest.raises(OnboardingError):
        plans.deposit_plan(environment="mainnet", amount_usdc=Decimal("10"))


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
