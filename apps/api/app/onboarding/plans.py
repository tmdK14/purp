"""Read-only funding/approval/deposit/faucet planning (Plan 6A hardening).

Every function here is *read-only and non-mutating*: it returns a sanitized,
honest description of what a funding step *would* be, and reports — on verified
facts — that none of it is currently executable.

The real Robinhood/Lighter *testnet* funding path is **Circle CCTP**, not a
direct on-chain ``approve``/``deposit`` against a ZkLighter contract:

* Supported *source* chains come from ``GET /api/v1/deposit/networks`` and are
  **mainnet** chain ids (Arbitrum One ``42161``, Base ``8453``, Avalanche
  C-Chain ``43114``). A real CCTP deposit therefore consumes **real mainnet
  USDC**, which is forbidden under the testnet-only / no-real-funds mandate.
* The deposit itself is a USDC transfer to a per-deposit *intent address* minted
  by ``POST /api/v1/createIntentAddress``. This module only ever **describes**
  that request (:func:`app.onboarding.bridge.intent_address_payload`); it is
  never transmitted.
* Reconciliation is ``GET /api/v1/deposit/latest?l1_address=<owner>``
  (``code 29404`` when none), consulted read-only via an injected port.
* There is **no testnet USDC faucet**: the minimum deposit amount, the per-chain
  source USDC contract, and the token decimals are all **UNRESOLVED**.

Nothing here builds signed calldata, submits a transaction, performs any
``POST``, or claims that any asset is held. Amounts are exact ``Decimal`` (never
floats) and bounded by a hard onboarding cap.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Optional

from app.onboarding import bridge
from app.onboarding.bridge import (
    BridgeDepositStatePort,
    BridgeNetworksPort,
    CREATE_INTENT_PATH,
    DEPOSIT_LATEST_PATH,
    SOURCE_TOKEN,
)
from app.onboarding.service import OnboardingError, TESTNET, mask_address

# --------------------------------------------------------------------------- #
# Constants — verified facts (Plan 6A). Never widened here.
# --------------------------------------------------------------------------- #
#: Robinhood-Chain testnet L1 EVM chain id (the ZkLighter L1). Retained as a
#: negative-space guard: it must NEVER appear in a CCTP bridge plan.
RH_TESTNET_L1_CHAIN_ID = 46630
#: USDG collateral token (6dp). EMPTY bytecode on chain 46630 — legacy fact,
#: retained only so tests can assert it never leaks into a plan.
USDG_TOKEN_ADDRESS = "0x581f62c0901d4dce2553cb6140dBb4CeE533d834"
#: Legacy ZkLighter deposit contract. Retained only as a negative-space guard:
#: the CCTP path has no such contract and it must NEVER appear in a plan.
ZKLIGHTER_DEPOSIT_ADDRESS = "0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8"
#: Legacy USDG faucet address. Retained only as a negative-space guard.
USDG_FAUCET_ADDRESS = "0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0"
#: Standard ERC-20 ``approve(address,uint256)`` selector (known constant).
ERC20_APPROVE_SELECTOR = "0x095ea7b3"
#: Hard onboarding cap on any single approval/deposit plan (exact decimal).
MAX_ONBOARDING_USDG = Decimal("50")
#: How long a prepared bridge plan description remains fresh.
PLAN_EXPIRY_MINUTES = 15

#: Facts that are genuinely UNRESOLVED for the CCTP path — never guessed.
CCTP_UNRESOLVED_FACTS = (
    "minimum deposit amount is UNRESOLVED (not confirmed by the bridge API)",
    "per-chain source USDC contract address is UNRESOLVED",
    "token decimals are UNRESOLVED (6 is Circle convention, not API-confirmed)",
    "there is NO testnet USDC faucet (CCTP bridges from REAL mainnet USDC)",
)


def _assert_testnet(environment: str) -> None:
    if environment != TESTNET:
        raise OnboardingError(
            f"funding planning is testnet-only; refused environment "
            f"{environment!r} (mainnet is blocked)"
        )


def _as_bounded_amount(amount_usdg: Any) -> Decimal:
    """Coerce to an exact, positive ``Decimal`` amount (never float)."""
    if isinstance(amount_usdg, float):
        # Reject float inputs outright: exact decimals only.
        raise OnboardingError("amount must be an exact decimal, not a float")
    try:
        amount = Decimal(str(amount_usdg))
    except (ArithmeticError, ValueError, TypeError):
        raise OnboardingError("amount is not a valid decimal") from None
    if amount <= 0:
        raise OnboardingError("amount must be > 0")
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
    """Report the (non-existent) USDC faucet posture. Never claims an asset.

    There is **no testnet USDC faucet**: CCTP funding bridges **real mainnet
    USDC** from a supported source chain (Arbitrum ``42161`` / Base ``8453`` /
    Avalanche ``43114``), which is forbidden under the testnet-only /
    no-real-funds mandate. ``faucet`` is always ``FAUCET_ACTION_REQUIRED``
    because there is no in-repo claim endpoint. If an injected ``rpc_probe`` and
    an ``owner_address`` are supplied, a coarse (bucketed, non-precise) balance
    is reported; otherwise it is ``unverified``.
    """
    _assert_testnet(environment)

    usdc_balance = "unverified"
    if rpc_probe is not None and owner_address:
        probed = rpc_probe(owner_address) or {}
        usdc_balance = _coarse_balance(probed.get("usdc", probed.get("usdg")))

    return {
        "source_token": SOURCE_TOKEN,
        "supported_source_chains_are_mainnet": True,
        "testnet_usdc_faucet": None,
        "owner_address_masked": mask_address(owner_address)
        if owner_address
        else None,
        "owner_usdc_balance": usdc_balance,
        "faucet": "FAUCET_ACTION_REQUIRED",
        "note": (
            "There is NO testnet USDC faucet. CCTP funding bridges REAL mainnet "
            "USDC from a supported source chain (Arbitrum 42161 / Base 8453 / "
            "Avalanche 43114); a real deposit consumes real mainnet USDC and is "
            "forbidden under the testnet-only / no-real-funds mandate. No in-repo "
            "claim endpoint exists."
        ),
        "mutation": False,
    }


# --------------------------------------------------------------------------- #
# Approval plan (read-only; no CCTP allowance; not executable)
# --------------------------------------------------------------------------- #
def approval_plan(
    *,
    environment: str,
    amount_usdg: Any,
    unlimited: bool = False,
) -> dict[str, Any]:
    """Describe the (absent) approval step. Never builds/submits calldata.

    Under Circle CCTP there is **no ZkLighter ``approve``/allowance**: a deposit
    is a plain USDC transfer to the intent address returned by
    ``createIntentAddress``. So there is no spender to authorize — ``spender``
    and ``selector`` are ``null``, ``executable`` is ``False``, and no legacy
    ZkLighter deposit contract, ``0x00000000`` placeholder, chain ``46630``
    contract, or unverified spender is ever proposed. Unlimited approval is
    prohibited; the amount must be ``> 0`` and ``<= MAX_ONBOARDING_USDG``.
    """
    _assert_testnet(environment)
    if unlimited:
        raise OnboardingError("unlimited approval prohibited")
    amount = _as_bounded_amount(amount_usdg)
    if amount > MAX_ONBOARDING_USDG:
        raise OnboardingError(
            f"amount exceeds MAX_ONBOARDING_USDG cap ({MAX_ONBOARDING_USDG})"
        )

    return {
        "classification": "NO_APPROVAL_REQUIRED_CCTP",
        "source_token": SOURCE_TOKEN,
        "spender": None,
        "selector": None,
        "amount_usdc": str(amount),
        "unlimited": False,
        "executable": False,
        "blocked_reason": (
            "Under Circle CCTP funding is a USDC transfer to the intent address "
            "returned by createIntentAddress; there is no ZkLighter approve or "
            "allowance to grant. The per-chain source USDC contract is "
            "UNRESOLVED, so no spender is proposed."
        ),
        "mutation": False,
    }


# --------------------------------------------------------------------------- #
# Deposit plan (read-only; CCTP bridge; not executable — real mainnet funds)
# --------------------------------------------------------------------------- #
def deposit_plan(
    *,
    environment: str,
    amount_usdc: Any = None,
    source_chain_id: Any = None,
    owner_source_address: Optional[str] = None,
    networks_port: Optional[BridgeNetworksPort] = None,
    deposit_state_port: Optional[BridgeDepositStatePort] = None,
    cap: Decimal = MAX_ONBOARDING_USDG,
    amount_usdg: Any = None,
) -> dict[str, Any]:
    """Describe a Circle CCTP bridge deposit. Never POSTs; never executable.

    The plan documents the ``createIntentAddress`` request that *would* be made
    and the ``deposit/latest`` reconciliation endpoint, but is always
    ``executable=False`` with a ``blocked_reason`` because the CCTP source
    chains are **mainnet** — a real deposit consumes **real mainnet USDC**,
    which is forbidden — and the minimum amount / source USDC contract /
    decimals are unresolved.

    ``amount_usdc`` is the canonical amount parameter; ``amount_usdg`` is a
    back-compat alias for the existing CLI. Only chains returned by the injected
    ``networks_port`` (default: the httpx bridge) are accepted; an unknown
    ``source_chain_id`` is refused. The network is only touched by the default
    ports — tests inject fakes.
    """
    _assert_testnet(environment)

    raw_amount = amount_usdc if amount_usdc is not None else amount_usdg
    if raw_amount is None:
        raise OnboardingError("amount_usdc is required")
    amount = _as_bounded_amount(raw_amount)
    if amount > cap:
        raise OnboardingError(f"amount_usdc exceeds cap ({cap})")

    # Fetch the supported source chains from the bridge (read-only). Only
    # API-returned networks are ever accepted.
    networks_fn = networks_port or bridge.default_networks_port()
    supported = networks_fn() or []
    supported_ids = {str(entry.get("chain_id")) for entry in supported}

    selected_source_chain: Optional[str] = None
    if source_chain_id is not None:
        candidate = str(source_chain_id)
        if candidate not in supported_ids:
            raise OnboardingError(
                f"source_chain_id {candidate!r} is not an API-returned bridge "
                f"network (supported: {sorted(supported_ids)})"
            )
        selected_source_chain = candidate

    owner_masked = mask_address(owner_source_address) if owner_source_address else None

    # Reconciliation state (read-only) — coarse/sanitized, never raw addresses.
    if owner_source_address and deposit_state_port is not None:
        current_deposit_state = bridge.classify_deposit_state(
            deposit_state_port(owner_source_address)
        )
    elif owner_source_address:
        current_deposit_state = bridge.classify_deposit_state(
            bridge.default_deposit_state_port()(owner_source_address)
        )
    else:
        current_deposit_state = "unverified"

    # The createIntentAddress request that WOULD be sent — described, NOT sent.
    intent_request = bridge.intent_address_payload(
        chain_id=selected_source_chain,
        from_addr=owner_masked,
        amount=str(amount),
    )

    reconciliation_endpoint = (
        f"{DEPOSIT_LATEST_PATH}?l1_address={owner_masked or '<owner_l1_address>'}"
    )

    idempotency_key = hashlib.sha256(
        "|".join(
            [
                environment,
                str(source_chain_id or ""),
                str(amount),
                owner_source_address or "",
            ]
        ).encode("utf-8")
    ).hexdigest()

    expiry_utc = (
        datetime.now(timezone.utc) + timedelta(minutes=PLAN_EXPIRY_MINUTES)
    ).isoformat()

    return {
        "classification": "BRIDGE_PATH_VERIFIED",
        "supported_source_chains": [
            {"name": entry.get("name"), "chain_id": str(entry.get("chain_id"))}
            for entry in supported
        ],
        "selected_source_chain": selected_source_chain,
        "source_token": SOURCE_TOKEN,
        "owner_source_address": owner_masked,
        "amount_usdc": str(amount),
        "intent_address_request": intent_request,
        "minimum_amount": "UNRESOLVED",
        "token_decimals_unverified": True,
        "reconciliation_endpoint": reconciliation_endpoint,
        "current_deposit_state": current_deposit_state,
        "idempotency_key": idempotency_key,
        "expiry_utc": expiry_utc,
        "unresolved_facts": list(CCTP_UNRESOLVED_FACTS),
        "executable": False,
        "blocked_reason": (
            "CCTP source chains are MAINNET (42161/8453/43114); a real deposit "
            "consumes REAL mainnet USDC — forbidden under the testnet-only / "
            "no-real-funds mandate; and minimum/USDC-contract/decimals are "
            "unresolved"
        ),
        "mutation": False,
    }


# --------------------------------------------------------------------------- #
# Deterministic plan hash (sanitized fields only)
# --------------------------------------------------------------------------- #
def prepared_plan_hash(plan: dict[str, Any]) -> str:
    """Deterministic sha256 over the sanitized plan (canonical JSON, sorted keys).

    Only the sanitized fields the plan already exposes are hashed; there is no
    unmasked address, secret, or calldata in a plan, so the hash binds an intent
    without ever handling sensitive material.
    """
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = [
    "RH_TESTNET_L1_CHAIN_ID",
    "USDG_TOKEN_ADDRESS",
    "ZKLIGHTER_DEPOSIT_ADDRESS",
    "USDG_FAUCET_ADDRESS",
    "ERC20_APPROVE_SELECTOR",
    "MAX_ONBOARDING_USDG",
    "CCTP_UNRESOLVED_FACTS",
    "faucet_status",
    "approval_plan",
    "deposit_plan",
    "prepared_plan_hash",
]
