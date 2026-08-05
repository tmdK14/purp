"""Read-only funding/approval/deposit/faucet planning (Plan 6A hardening).

Every function here is *read-only and non-mutating*: it returns a sanitized,
honest description of what a funding step *would* be, and reports — on verified
facts — that none of it is currently executable:

* The USDG token (``0x581f62…``) and the ZkLighter deposit contract
  (``0x8413Cd…``) both have EMPTY bytecode on chain ``46630``, so a real
  ``approve`` / ``deposit`` is NOT EXECUTABLE.
* The ZkLighter deposit function selector is UNVERIFIED in-repo (only a
  ``0x00000000`` placeholder exists), so a deposit selector is reported ``null``.
* The Robinhood testnet USDG faucet is a manual operator/web action; there is no
  claim endpoint in-repo, so faucet status is always ``FAUCET_ACTION_REQUIRED``.

Nothing here builds signed calldata, submits a transaction, or claims that any
asset is held. Amounts are exact ``Decimal`` (never floats) and bounded by a
hard onboarding cap.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Callable, Optional

from app.onboarding.service import OnboardingError, TESTNET, mask_address

# --------------------------------------------------------------------------- #
# Constants — verified facts (Plan 6A). Never widened here.
# --------------------------------------------------------------------------- #
#: Robinhood-Chain testnet L1 EVM chain id (deposit/approve would target this).
RH_TESTNET_L1_CHAIN_ID = 46630
#: USDG collateral token (6dp). EMPTY bytecode on chain 46630 (verified).
USDG_TOKEN_ADDRESS = "0x581f62c0901d4dce2553cb6140dBb4CeE533d834"
#: ZkLighter deposit contract. EMPTY bytecode on chain 46630 (verified).
ZKLIGHTER_DEPOSIT_ADDRESS = "0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8"
#: Robinhood testnet USDG faucet (manual web/operator action; no in-repo claim).
USDG_FAUCET_ADDRESS = "0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0"
#: USDG has 6 decimals (verified).
USDG_DECIMALS = 6
#: Standard ERC-20 ``approve(address,uint256)`` selector (verified/known).
ERC20_APPROVE_SELECTOR = "0x095ea7b3"
#: Hard onboarding cap on any single approval/deposit plan (exact decimal).
MAX_ONBOARDING_USDG = Decimal("50")


def _assert_testnet(environment: str) -> None:
    if environment != TESTNET:
        raise OnboardingError(
            f"funding planning is testnet-only; refused environment "
            f"{environment!r} (mainnet is blocked)"
        )


def _as_bounded_amount(amount_usdg: Any) -> Decimal:
    """Coerce to an exact, positive ``Decimal`` USDG amount (never float)."""
    if isinstance(amount_usdg, float):
        # Reject float inputs outright: exact decimals only.
        raise OnboardingError("amount_usdg must be an exact decimal, not a float")
    try:
        amount = Decimal(str(amount_usdg))
    except (ArithmeticError, ValueError, TypeError):
        raise OnboardingError("amount_usdg is not a valid decimal") from None
    if amount <= 0:
        raise OnboardingError("amount_usdg must be > 0")
    return amount


def _coarse_balance(amount: Optional[Decimal]) -> str:
    """Coarse, non-precise balance bucket — never the exact holding."""
    if amount is None:
        return "unverified"
    if amount <= 0:
        return "zero"
    return "nonzero"


# --------------------------------------------------------------------------- #
# Faucet status (read-only; never claims an asset)
# --------------------------------------------------------------------------- #
def faucet_status(
    *,
    environment: str,
    owner_address: Optional[str] = None,
    rpc_probe: Optional[Callable[[str], dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Report the manual USDG faucet posture. Never claims/holds an asset.

    If an injected ``rpc_probe`` and an ``owner_address`` are supplied, coarse
    (bucketed, non-precise) eth/usdg balances are reported; otherwise both are
    ``unverified``. ``faucet`` is always ``FAUCET_ACTION_REQUIRED`` because the
    faucet is a manual operator/web action with no in-repo claim endpoint.
    """
    _assert_testnet(environment)

    eth_balance = "unverified"
    usdg_balance = "unverified"
    if rpc_probe is not None and owner_address:
        probed = rpc_probe(owner_address) or {}
        eth_balance = _coarse_balance(probed.get("eth"))
        usdg_balance = _coarse_balance(probed.get("usdg"))

    return {
        "chain_id": RH_TESTNET_L1_CHAIN_ID,
        "usdg_token": mask_address(USDG_TOKEN_ADDRESS),
        "deposit_contract": mask_address(ZKLIGHTER_DEPOSIT_ADDRESS),
        "faucet_contract": mask_address(USDG_FAUCET_ADDRESS),
        "owner_address_masked": mask_address(owner_address)
        if owner_address
        else None,
        "owner_eth_balance": eth_balance,
        "owner_usdg_balance": usdg_balance,
        "faucet": "FAUCET_ACTION_REQUIRED",
        "note": (
            "Robinhood testnet faucet is a manual operator/web action; no claim "
            "endpoint exists in-repo."
        ),
        "mutation": False,
    }


# --------------------------------------------------------------------------- #
# Approval plan (read-only; bounded allowance; not executable)
# --------------------------------------------------------------------------- #
def approval_plan(
    *,
    environment: str,
    amount_usdg: Any,
    spender: str = ZKLIGHTER_DEPOSIT_ADDRESS,
    unlimited: bool = False,
) -> dict[str, Any]:
    """Describe a *bounded* ERC-20 approval. Never builds/submits calldata.

    Unlimited approval is prohibited. The allowance defaults to the requested
    amount, which must be ``> 0`` and ``<= MAX_ONBOARDING_USDG``. On verified
    facts the USDG token has no bytecode on chain 46630, so ``executable`` is
    ``False`` with a ``blocked_reason``.
    """
    _assert_testnet(environment)
    if unlimited:
        raise OnboardingError("unlimited approval prohibited")
    amount = _as_bounded_amount(amount_usdg)
    if amount > MAX_ONBOARDING_USDG:
        raise OnboardingError(
            f"amount_usdg exceeds MAX_ONBOARDING_USDG cap ({MAX_ONBOARDING_USDG})"
        )

    return {
        "chain_id": RH_TESTNET_L1_CHAIN_ID,
        "token": mask_address(USDG_TOKEN_ADDRESS),
        "spender": mask_address(spender),
        "selector": ERC20_APPROVE_SELECTOR,
        "amount_usdg": str(amount),
        "decimals": USDG_DECIMALS,
        "unlimited": False,
        "executable": False,
        "blocked_reason": (
            "USDG token has no bytecode on chain 46630 (not executable on "
            "verified facts)"
        ),
        "mutation": False,
    }


# --------------------------------------------------------------------------- #
# Deposit plan (read-only; selector unverified; not executable)
# --------------------------------------------------------------------------- #
def deposit_plan(
    *,
    environment: str,
    amount_usdg: Any,
    cap: Decimal = MAX_ONBOARDING_USDG,
) -> dict[str, Any]:
    """Describe a ZkLighter deposit. Never builds/submits calldata.

    The deposit selector/ABI is UNVERIFIED in-repo (only a ``0x00000000``
    placeholder exists) and the deposit contract has no bytecode on chain 46630,
    so ``selector`` is ``null`` and ``executable`` is ``False`` with a
    ``blocked_reason``. The amount must be ``> 0`` and ``<= cap``.
    """
    _assert_testnet(environment)
    amount = _as_bounded_amount(amount_usdg)
    if amount > cap:
        raise OnboardingError(f"amount_usdg exceeds cap ({cap})")

    return {
        "chain_id": RH_TESTNET_L1_CHAIN_ID,
        "destination": mask_address(ZKLIGHTER_DEPOSIT_ADDRESS),
        "selector": None,
        "decimals": USDG_DECIMALS,
        "amount_usdg": str(amount),
        "executable": False,
        "blocked_reason": (
            "deposit selector/ABI UNVERIFIED in-repo and deposit contract has no "
            "bytecode on chain 46630"
        ),
        "mutation": False,
    }


# --------------------------------------------------------------------------- #
# Deterministic plan hash (sanitized fields only)
# --------------------------------------------------------------------------- #
def prepared_plan_hash(plan: dict[str, Any]) -> str:
    """Deterministic sha256 over the sanitized plan (canonical JSON, sorted keys).

    Only the sanitized fields the plan already exposes are hashed; there is no
    address, secret, or calldata in a plan, so the hash binds an intent without
    ever handling sensitive material.
    """
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = [
    "RH_TESTNET_L1_CHAIN_ID",
    "USDG_TOKEN_ADDRESS",
    "ZKLIGHTER_DEPOSIT_ADDRESS",
    "USDG_FAUCET_ADDRESS",
    "USDG_DECIMALS",
    "ERC20_APPROVE_SELECTOR",
    "MAX_ONBOARDING_USDG",
    "faucet_status",
    "approval_plan",
    "deposit_plan",
    "prepared_plan_hash",
]
