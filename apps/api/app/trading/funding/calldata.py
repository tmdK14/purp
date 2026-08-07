"""Closed funding call-builder + minimal ABI encoding (Plan 4).

There is deliberately **no generic contract-call builder**. Only two call kinds
are representable — an ERC-20 ``approve`` to the ZkLighter spender, and a
``deposit`` into the verified ZkLighter contract — and only ``address`` /
``uint256`` argument types are allowed. Unknown kinds, unknown argument types,
and arbitrary calldata are structurally rejected. This mirrors the Plan 3 closed
signer union: the funding surface cannot express a transfer, withdrawal, or any
other contract interaction.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256

# Standard ERC-20 approve(address,uint256) selector.
ERC20_APPROVE_SELECTOR = "0x095ea7b3"

_ALLOWED_ARG_TYPES = frozenset({"address", "uint256"})


class FundingCallError(ValueError):
    """Raised when a funding call is malformed or not on the closed allowlist."""


def _clean_hex_address(addr: str) -> bytes:
    if not isinstance(addr, str) or not addr.startswith("0x"):
        raise FundingCallError(f"address must be 0x-hex, got {addr!r}")
    raw = bytes.fromhex(addr[2:])
    if len(raw) != 20:
        raise FundingCallError(f"address must be 20 bytes, got {len(raw)}")
    return raw


def _encode_arg(arg_type: str, value: object) -> bytes:
    if arg_type == "address":
        return b"\x00" * 12 + _clean_hex_address(value)  # type: ignore[arg-type]
    if arg_type == "uint256":
        if not isinstance(value, int) or isinstance(value, bool):
            raise FundingCallError("uint256 value must be a non-bool int (base units)")
        if value < 0 or value >= (1 << 256):
            raise FundingCallError("uint256 value out of range")
        return value.to_bytes(32, "big")
    raise FundingCallError(f"unsupported abi arg type {arg_type!r}")


def _selector_bytes(selector: str) -> bytes:
    if not isinstance(selector, str) or not selector.startswith("0x"):
        raise FundingCallError(f"selector must be 0x-hex, got {selector!r}")
    raw = bytes.fromhex(selector[2:])
    if len(raw) != 4:
        raise FundingCallError(f"selector must be 4 bytes, got {len(raw)}")
    return raw


@dataclass(frozen=True, slots=True)
class DepositAbi:
    """A *verified* deposit ABI descriptor (from the contract registry evidence).

    Closed: only ``address``/``uint256`` argument types are permitted. This is
    provided from verified evidence, never from arbitrary user input.
    """

    method: str
    selector: str
    arg_types: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.method:
            raise FundingCallError("deposit method required")
        _selector_bytes(self.selector)
        for t in self.arg_types:
            if t not in _ALLOWED_ARG_TYPES:
                raise FundingCallError(f"deposit arg type {t!r} not allowed")


@dataclass(frozen=True, slots=True)
class FundingCall:
    """An encoded, unsigned funding call ready for the user's wallet to sign."""

    kind: str  # "approve" | "deposit" (closed)
    to: str
    selector: str
    calldata: str  # 0x-hex

    _KINDS = frozenset({"approve", "deposit"})

    def __post_init__(self) -> None:
        if self.kind not in self._KINDS:
            raise FundingCallError(f"funding call kind {self.kind!r} not on the allowlist")


def build_approve_call(*, token_address: str, spender: str, amount_base_units: int) -> FundingCall:
    """ERC-20 ``approve(spender, amount)`` to the ZkLighter spender."""
    data = (
        _selector_bytes(ERC20_APPROVE_SELECTOR)
        + _encode_arg("address", spender)
        + _encode_arg("uint256", amount_base_units)
    )
    return FundingCall(
        kind="approve", to=token_address, selector=ERC20_APPROVE_SELECTOR,
        calldata="0x" + data.hex(),
    )


def build_deposit_call(
    *, zklighter_address: str, abi: DepositAbi, arg_values: tuple[object, ...]
) -> FundingCall:
    """``deposit(...)`` into the verified ZkLighter contract, using the verified
    ABI descriptor. Argument count must match the descriptor exactly."""
    if len(arg_values) != len(abi.arg_types):
        raise FundingCallError("deposit argument count does not match the verified ABI")
    data = _selector_bytes(abi.selector)
    for t, v in zip(abi.arg_types, arg_values):
        data += _encode_arg(t, v)
    return FundingCall(
        kind="deposit", to=zklighter_address, selector=abi.selector,
        calldata="0x" + data.hex(),
    )


def calldata_hash(calls: tuple[FundingCall, ...]) -> str:
    """Deterministic hash binding the exact approve+deposit calldata to an intent."""
    h = sha256()
    for c in calls:
        h.update(c.kind.encode())
        h.update(c.to.lower().encode())
        h.update(c.calldata.lower().encode())
        h.update(b"|")
    return h.hexdigest()
