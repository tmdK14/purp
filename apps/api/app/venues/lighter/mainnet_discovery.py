"""Mainnet account + api-key slot discovery (Plan 7, Phase 2) — read-only.

Composes the Phase 1 :class:`MainnetReadAdapter` into the discovery flow the
onboarding pipeline needs on mainnet: resolve whether an L1 owner address has a
Lighter account (and its index) and inspect api-key slots. It is strictly
NON-SUBMITTING: it never signs, generates a key, or registers — it only reads.
Fail-closed to mainnet is inherited from the adapter (which refuses any
testnet/staging base URL).

An owner with no account yields ``AWAITING_LIGHTER_ACCOUNT`` (venue code 21100),
mirroring the testnet onboarding guard, so the same lifecycle gate applies on
mainnet without unlocking any mutation path.
"""
from __future__ import annotations

from dataclasses import dataclass

from .errors import LighterAuthError, LighterBusinessError
from .mainnet_adapter import MainnetReadAdapter

ACCOUNT_NOT_FOUND_CODE = 21100
API_KEY_NOT_FOUND_CODE = 21109

STATUS_RESOLVED = "RESOLVED"
STATUS_AWAITING = "AWAITING_LIGHTER_ACCOUNT"

_ZERO_PUBKEY_CHARS = {"0", "x"}


@dataclass(frozen=True, slots=True)
class MainnetAccountDiscovery:
    l1_address: str
    status: str  # RESOLVED | AWAITING_LIGHTER_ACCOUNT
    account_index: int | None
    sub_account_indices: tuple[int, ...]
    environment: str = "mainnet"


@dataclass(frozen=True, slots=True)
class ApiKeySlotStatus:
    account_index: int
    api_key_index: int
    registered: bool
    public_key: str | None
    environment: str = "mainnet"


def _parse_sub_account_indices(data) -> tuple[int, ...]:
    """Extract sub-account indices from an accountsByL1Address payload."""
    subs = []
    if isinstance(data, dict):
        subs = data.get("sub_accounts") or data.get("accounts") or []
    indices: list[int] = []
    for row in subs:
        if not isinstance(row, dict):
            continue
        raw = row.get("index", row.get("account_index"))
        try:
            indices.append(int(raw))
        except (TypeError, ValueError):
            continue
    return tuple(sorted(set(indices)))


def _is_code(exc: Exception, code: int) -> bool:
    if isinstance(exc, LighterBusinessError):
        return exc.code == code
    # LighterAuthError carries the code only in its message text ("[<code>] ...").
    if isinstance(exc, LighterAuthError):
        return f"[{code}]" in str(exc)
    return False


class MainnetDiscoveryService:
    """Read-only, non-submitting mainnet discovery."""

    def __init__(self, *, adapter: MainnetReadAdapter) -> None:
        self._adapter = adapter

    async def discover_account(self, *, l1_address: str) -> MainnetAccountDiscovery:
        try:
            read = await self._adapter.account_by_l1_address(l1_address=l1_address)
        except (LighterBusinessError, LighterAuthError) as exc:
            if _is_code(exc, ACCOUNT_NOT_FOUND_CODE):
                return MainnetAccountDiscovery(
                    l1_address=l1_address, status=STATUS_AWAITING,
                    account_index=None, sub_account_indices=(),
                )
            raise
        indices = _parse_sub_account_indices(read.data)
        if not indices:
            return MainnetAccountDiscovery(
                l1_address=l1_address, status=STATUS_AWAITING,
                account_index=None, sub_account_indices=(),
            )
        return MainnetAccountDiscovery(
            l1_address=l1_address, status=STATUS_RESOLVED,
            account_index=indices[0], sub_account_indices=indices,
        )

    async def api_key_slot(
        self, *, account_index: int, api_key_index: int
    ) -> ApiKeySlotStatus:
        try:
            read = await self._adapter.api_key_status(
                account_index=account_index, api_key_index=api_key_index
            )
        except (LighterBusinessError, LighterAuthError) as exc:
            if _is_code(exc, API_KEY_NOT_FOUND_CODE):
                return ApiKeySlotStatus(
                    account_index=account_index, api_key_index=api_key_index,
                    registered=False, public_key=None,
                )
            raise
        for row in read.data or []:
            if not isinstance(row, dict):
                continue
            if int(row.get("api_key_index", -1)) != api_key_index:
                continue
            pubkey = str(row.get("public_key") or "")
            # A slot with an all-zero public key is unregistered.
            registered = bool(pubkey) and set(pubkey.lower()) - _ZERO_PUBKEY_CHARS != set()
            return ApiKeySlotStatus(
                account_index=account_index, api_key_index=api_key_index,
                registered=registered, public_key=pubkey if registered else None,
            )
        return ApiKeySlotStatus(
            account_index=account_index, api_key_index=api_key_index,
            registered=False, public_key=None,
        )


__all__ = [
    "MainnetDiscoveryService", "MainnetAccountDiscovery", "ApiKeySlotStatus",
    "STATUS_RESOLVED", "STATUS_AWAITING",
]
