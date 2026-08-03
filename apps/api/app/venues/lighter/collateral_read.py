"""Read-only collateral / deposit reads + a deposit-intent PREVIEW (Plan 6A §6).

Everything here is READ-ONLY. It connects the registration/funding flow to the real
read paths so an operator can inspect the on-chain + venue state required before a
deposit, and can render a SANITIZED deposit-intent preview. It NEVER builds, signs, or
submits an approve/deposit transaction — deposit execution stays with the Plan 4
funding path behind the verified-registry gate.

Transports are injected:

* an :class:`EvmRpcProbe` (JSON-RPC ``eth_getBalance`` / ``eth_call``) for native ETH
  gas and ERC-20 ``balanceOf`` / ``allowance`` on the Robinhood-Chain testnet L1, and
* a :class:`~app.venues.lighter.client.LighterReadClient` for the venue reads
  (``account`` collateral, ``deposit/latest``, ``apikeys``).

Both are driven by mocked httpx in the offline tests. The verified public facts (USDG
token / ZkLighter deposit contract / decimals / chain id) are encoded as constants.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional, Protocol, runtime_checkable

import httpx

from app.venues.chain_config import robinhood_chain
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.errors import LighterError

# --------------------------------------------------------------------------- #
# Verified public facts (Plan 6A). Addresses/decimals only — never a credential.
# --------------------------------------------------------------------------- #
USDG_TOKEN_ADDRESS = "0x581f62c0901d4dce2553cb6140dBb4CeE533d834"
USDG_DECIMALS = 6
USDG_SYMBOL = "USDG"
ZKLIGHTER_DEPOSIT_ADDRESS = "0x8413Cd5B9856B6D156A8A1066D778885FeaE38F8"
USDG_FAUCET_ADDRESS = "0xE831a22E1b09D2F25dae664BAe2EA45F8e257dd0"
RH_TESTNET_L1_CHAIN_ID = 46630

# ERC-20 view selectors (function signature keccak256, first 4 bytes).
_BALANCE_OF_SELECTOR = "0x70a08231"  # balanceOf(address)
_ALLOWANCE_SELECTOR = "0xdd62ed3e"  # allowance(address,address)

# AppErr codes meaning "no api key / not registered" — treated as an empty slot list.
_APIKEY_ABSENT_CODES = frozenset({21108, 21109, 21110})

_FORBIDDEN_KEY_TOKENS = (
    "private",
    "secret",
    "seed",
    "mnemonic",
    "privkey",
    "priv_key",
    "privatekey",
    "export",
)


# --------------------------------------------------------------------------- #
# Injected EVM RPC probe
# --------------------------------------------------------------------------- #
@runtime_checkable
class EvmRpcProbe(Protocol):
    """Minimal read-only JSON-RPC probe. No signing, no sending."""

    async def get_balance(self, address: str) -> int:
        """Native gas-token balance in wei (``eth_getBalance``)."""
        ...

    async def call(self, *, to: str, data: str) -> str:
        """``eth_call`` returning the 0x-hex result (latest block)."""
        ...


class HttpxEvmRpcProbe:
    """Production :class:`EvmRpcProbe` over the Robinhood-Chain testnet JSON-RPC.

    The ``httpx.AsyncClient`` is injected so tests drive it with an
    ``httpx.MockTransport`` — no network. Read-only: only ``eth_getBalance`` /
    ``eth_call`` are ever issued.
    """

    def __init__(self, *, http: httpx.AsyncClient, rpc_url: Optional[str] = None) -> None:
        self._http = http
        self._rpc_url = (rpc_url or robinhood_chain("testnet").rpc_url).rstrip("/")

    async def _rpc(self, method: str, params: list[Any]) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        response = await self._http.post(self._rpc_url, json=payload)
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict) or "error" in body and body["error"]:
            raise EvmRpcError(f"json-rpc error for {method}: {body!r}")
        if "result" not in body:
            raise EvmRpcError(f"json-rpc response for {method} has no result")
        return body["result"]

    async def get_balance(self, address: str) -> int:
        result = await self._rpc("eth_getBalance", [address, "latest"])
        return _hex_to_int(result)

    async def call(self, *, to: str, data: str) -> str:
        return await self._rpc("eth_call", [{"to": to, "data": data}, "latest"])


class EvmRpcError(Exception):
    """A read-only JSON-RPC probe failed (transport or node error)."""


# --------------------------------------------------------------------------- #
# Read adapters
# --------------------------------------------------------------------------- #
@runtime_checkable
class _ReadAuthLike(Protocol):
    def read_token(self, *, account_index: int, api_key_index: int) -> str: ...


@dataclass(frozen=True, slots=True)
class LatestDepositView:
    """Sanitized view of the venue's latest deposit for an account."""

    status: Optional[str]
    step: Optional[str]
    amount: Optional[str]
    tx_hash_masked: Optional[str]


@dataclass(frozen=True, slots=True)
class ApiKeySlotView:
    """A registered api-key slot (public metadata only)."""

    api_key_index: int
    public_key: Optional[str]


class LighterCollateralReads:
    """Read-only collateral / deposit reads for a Lighter account (Plan 6A §6)."""

    def __init__(
        self,
        *,
        rpc: EvmRpcProbe,
        read_client: LighterReadClient,
        read_auth: Optional[_ReadAuthLike] = None,
        read_api_key_index: int = 2,
    ) -> None:
        self._rpc = rpc
        self._client = read_client
        self._read_auth = read_auth
        self._read_api_key_index = read_api_key_index

    def _token(self, account_index: int) -> Optional[str]:
        if self._read_auth is None:
            return None
        return self._read_auth.read_token(
            account_index=account_index, api_key_index=self._read_api_key_index
        )

    # -- on-chain (L1) reads ------------------------------------------------- #
    async def native_eth_gas_balance(self, owner: str) -> int:
        """Native ETH gas balance (wei) of ``owner`` via ``eth_getBalance``."""
        return await self._rpc.get_balance(owner)

    async def usdg_wallet_balance(self, owner: str) -> int:
        """ERC-20 ``balanceOf(owner)`` on the USDG token (base units, 6 decimals)."""
        data = _BALANCE_OF_SELECTOR + _encode_address(owner)
        result = await self._rpc.call(to=USDG_TOKEN_ADDRESS, data=data)
        return _hex_to_int(result)

    async def usdg_allowance(
        self, owner: str, *, spender: str = ZKLIGHTER_DEPOSIT_ADDRESS
    ) -> int:
        """ERC-20 ``allowance(owner, spender)`` on USDG; spender defaults to ZkLighter."""
        data = _ALLOWANCE_SELECTOR + _encode_address(owner) + _encode_address(spender)
        result = await self._rpc.call(to=USDG_TOKEN_ADDRESS, data=data)
        return _hex_to_int(result)

    # -- venue reads --------------------------------------------------------- #
    async def lighter_account_collateral(self, account_index: int) -> Decimal:
        """Collateral for ``account_index`` via ``account?by=index`` (Decimal)."""
        body = await self._client.get(
            "account",
            params={"by": "index", "value": account_index},
            auth_token=self._token(account_index),
        )
        accounts = body.get("accounts")
        if not accounts:
            raise LighterError(
                f"account response for {account_index} has no 'accounts' entry"
            )
        raw = accounts[0].get("collateral")
        return Decimal(str(raw)) if raw is not None else Decimal(0)

    async def latest_deposit(self, account_index: int) -> LatestDepositView:
        """Latest deposit status/step for ``account_index`` via ``deposit/latest``."""
        body = await self._client.get(
            "deposit/latest",
            params={"account_index": account_index},
            auth_token=self._token(account_index),
        )
        row = body.get("deposit") or body
        tx_hash = row.get("tx_hash") or row.get("l1_tx_hash")
        return LatestDepositView(
            status=_opt_str(row.get("status")),
            step=_opt_str(row.get("step")),
            amount=_opt_str(row.get("amount")),
            tx_hash_masked=mask_hex(tx_hash) if tx_hash else None,
        )

    async def registered_api_key_slots(self, account_index: int) -> list[ApiKeySlotView]:
        """Registered api-key slots for ``account_index`` via ``apikeys``."""
        try:
            body = await self._client.get(
                "apikeys",
                params={"account_index": account_index},
                auth_token=self._token(account_index),
            )
        except LighterError as exc:
            if _apperr_code(exc) in _APIKEY_ABSENT_CODES:
                return []
            raise
        rows = body.get("api_keys") or body.get("apikeys") or []
        slots: list[ApiKeySlotView] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            idx = row.get("api_key_index")
            if idx is None:
                continue
            pk = row.get("public_key") or row.get("pubkey")
            slots.append(ApiKeySlotView(api_key_index=int(idx), public_key=_opt_str(pk)))
        return slots


# --------------------------------------------------------------------------- #
# Deposit-intent PREVIEW (sanitized; no execution)
# --------------------------------------------------------------------------- #
def build_deposit_intent_preview(
    *,
    environment: str,
    amount: object,
    owner_account: str,
    lighter_account_index: int,
    token_address: str = USDG_TOKEN_ADDRESS,
    deposit_contract: str = ZKLIGHTER_DEPOSIT_ADDRESS,
    allowance_target: str = ZKLIGHTER_DEPOSIT_ADDRESS,
) -> dict:
    """Return ONLY a sanitized deposit-intent preview.

    Every address is masked; there is no private key, no calldata, and nothing is
    executed. The allowance target is the ZkLighter deposit contract (the ERC-20
    ``approve`` spender), matching the Plan 4 funding calls.
    """
    if environment != "testnet":
        raise ValueError(
            f"deposit-intent preview is testnet-only; refused environment {environment!r}"
        )
    preview = {
        "environment": environment,
        "token_symbol": USDG_SYMBOL,
        "token_address_masked": mask_hex(token_address),
        "deposit_contract_masked": mask_hex(deposit_contract),
        "amount": str(amount),
        "decimals": USDG_DECIMALS,
        "expected_allowance_target_masked": mask_hex(allowance_target),
        "owner_account_masked": mask_hex(owner_account),
        "lighter_account_index": lighter_account_index,
    }
    _assert_no_private_material(preview, label="deposit-intent-preview")
    return preview


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def mask_hex(value: object) -> str:
    """Non-reversible preview of an address / hash (``0x581f62…d834``)."""
    if not isinstance(value, str) or not value:
        return "…"
    if value.startswith("0x") and len(value) > 12:
        return f"{value[:6]}…{value[-4:]}"
    if len(value) > 8:
        return f"{value[:4]}…{value[-4:]}"
    return "…"


def _encode_address(addr: str) -> str:
    """ABI-encode a 20-byte address as a 32-byte word (hex, no 0x)."""
    if not isinstance(addr, str) or not addr.startswith("0x"):
        raise ValueError(f"address must be 0x-hex, got {addr!r}")
    raw = bytes.fromhex(addr[2:])
    if len(raw) != 20:
        raise ValueError(f"address must be 20 bytes, got {len(raw)}")
    return (b"\x00" * 12 + raw).hex()


def _hex_to_int(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value, 16) if value.startswith("0x") else int(value)
    raise EvmRpcError(f"expected a hex-quantity, got {value!r}")


def _opt_str(value: Any) -> Optional[str]:
    return None if value is None else str(value)


def _apperr_code(exc: Exception) -> Optional[int]:
    code = getattr(exc, "code", None)
    if code is not None:
        try:
            return int(code)
        except (TypeError, ValueError):
            pass
    text = str(exc)
    if text.startswith("[") and "]" in text:
        try:
            return int(text[1 : text.index("]")])
        except ValueError:
            return None
    return None


def _assert_no_private_material(obj: Any, *, label: str) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            lowered = str(key).lower()
            for token in _FORBIDDEN_KEY_TOKENS:
                if token in lowered:
                    raise ValueError(
                        f"private key material is not permitted in {label!r} "
                        f"(offending field {key!r})"
                    )
            _assert_no_private_material(value, label=label)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _assert_no_private_material(item, label=label)


__all__ = [
    "USDG_TOKEN_ADDRESS",
    "USDG_DECIMALS",
    "USDG_SYMBOL",
    "ZKLIGHTER_DEPOSIT_ADDRESS",
    "USDG_FAUCET_ADDRESS",
    "RH_TESTNET_L1_CHAIN_ID",
    "EvmRpcProbe",
    "HttpxEvmRpcProbe",
    "EvmRpcError",
    "LighterCollateralReads",
    "LatestDepositView",
    "ApiKeySlotView",
    "build_deposit_intent_preview",
    "mask_hex",
]
