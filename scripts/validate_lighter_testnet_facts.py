"""Offline validator for the committed Lighter testnet protocol-facts artifact.

Read-only, network-free, deterministic. Loads ``config/lighter-testnet-facts.json``
(schema ``purp-lighter-testnet-facts/v1``) and runs a fixed set of structural and
cryptographic invariants over it. Nothing here mutates the artifact or performs any
I/O beyond reading the JSON file.

The only cryptography used is Ethereum keccak-256 (Keccak[c=512] with the original
pad10*1 / 0x01 domain suffix), implemented inline in pure Python. This is NOT the
NIST SHA3-256 function (that uses a 0x06 suffix and produces different digests). No
third-party or stdlib hashing module is used for it; it is self-verified against
known vectors at import time.

CLI::

    python scripts/validate_lighter_testnet_facts.py [--path config/lighter-testnet-facts.json]

Prints one ``[PASS]``/``[FAIL]`` line per check, then ``RESULT: VALID`` (exit 0) or
``RESULT: INVALID`` (exit 1).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

# --------------------------------------------------------------------------- #
# Pure-Python Ethereum keccak-256 (Keccak-f[1600], rate 136 bytes, 0x01 suffix).
# --------------------------------------------------------------------------- #
_KECCAK_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
]
# Rotation offsets indexed ROT[x][y].
_KECCAK_ROT = [
    [0, 36, 3, 41, 18],
    [1, 44, 10, 45, 2],
    [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56],
    [27, 20, 39, 8, 14],
]
_MASK64 = (1 << 64) - 1


def _rotl64(value: int, shift: int) -> int:
    return ((value << shift) | (value >> (64 - shift))) & _MASK64


def _keccak_f1600(state: list[int]) -> None:
    """In-place Keccak-f[1600] permutation over 25 little-endian 64-bit lanes."""
    for rnd in range(24):
        # Theta.
        c = [state[x] ^ state[x + 5] ^ state[x + 10] ^ state[x + 15] ^ state[x + 20]
             for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rotl64(c[(x + 1) % 5], 1) for x in range(5)]
        for x in range(5):
            for y in range(5):
                state[x + 5 * y] ^= d[x]
        # Rho + Pi.
        b = [0] * 25
        for x in range(5):
            for y in range(5):
                b[y + 5 * ((2 * x + 3 * y) % 5)] = _rotl64(state[x + 5 * y], _KECCAK_ROT[x][y])
        # Chi.
        for x in range(5):
            for y in range(5):
                state[x + 5 * y] = b[x + 5 * y] ^ ((~b[(x + 1) % 5 + 5 * y]) & b[(x + 2) % 5 + 5 * y])
        # Iota.
        state[0] ^= _KECCAK_RC[rnd]


def keccak256(message: bytes) -> bytes:
    """Ethereum keccak-256 digest of ``message`` (32 bytes)."""
    rate = 136  # bytes: (1600 - 512) / 8
    padded = bytearray(message)
    padded.append(0x01)  # original Keccak domain/pad start bit.
    while len(padded) % rate != 0:
        padded.append(0x00)
    padded[-1] ^= 0x80  # final bit of pad10*1.

    state = [0] * 25
    for offset in range(0, len(padded), rate):
        block = padded[offset:offset + rate]
        for i in range(rate // 8):
            state[i] ^= int.from_bytes(block[i * 8:i * 8 + 8], "little")
        _keccak_f1600(state)

    out = bytearray()
    while len(out) < 32:
        for i in range(rate // 8):
            out += state[i].to_bytes(8, "little")
            if len(out) >= 32:
                break
        if len(out) < 32:
            _keccak_f1600(state)
    return bytes(out[:32])


def _self_test_keccak() -> None:
    """Fail fast at import if the keccak implementation is wrong."""
    empty = keccak256(b"").hex()
    if empty != "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470":
        raise RuntimeError(f"keccak256 self-test failed for empty input: {empty}")
    approve = keccak256(b"approve(address,uint256)")[:4].hex()
    if approve != "095ea7b3":
        raise RuntimeError(f"keccak256 self-test failed for approve selector: {approve}")


_self_test_keccak()

# --------------------------------------------------------------------------- #
# Validation checks.
# --------------------------------------------------------------------------- #
DEFAULT_PATH = "config/lighter-testnet-facts.json"

_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_ZERO_ADDRESS = "0x" + "0" * 40
_SELECTOR_RE = re.compile(r"^0x[0-9a-fA-F]{8}$")
_PLACEHOLDER_SELECTOR = "0x00000000"
_CONTRACT_KEYS = ("collateral_token", "deposit_contract", "faucet_contract")
_ALLOWED_SOURCE_HOSTS = (
    "api.rh-testnet.lighter.xyz",
    "rh-testnet.lighter.xyz",
    "testnet.chain.robinhood.com",
)

Check = tuple[str, bool, str]


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _check_schema_version(data: dict) -> Check:
    got = data.get("schema")
    ok = got == "purp-lighter-testnet-facts/v1"
    return ("schema_version", ok, f"schema={got!r}")


def _check_chain_ids_numeric(data: dict) -> Check:
    networks = data.get("networks", {})
    bad = []
    for name, net in networks.items():
        cid = net.get("chain_id")
        if not isinstance(cid, int) or isinstance(cid, bool):
            bad.append(f"{name}.chain_id={cid!r} not int")
    expected = {"lighter_signing_domain": 300, "robinhood_l1": 46630}
    for name, want in expected.items():
        got = networks.get(name, {}).get("chain_id")
        if got != want:
            bad.append(f"{name}.chain_id={got!r} != {want}")
    ok = not bad
    detail = "all chain_ids int; signing_domain=300, robinhood_l1=46630" if ok else "; ".join(bad)
    return ("chain_ids_numeric", ok, detail)


def _check_urls_https(data: dict) -> Check:
    bad = []
    api = data.get("lighter_api", {})
    base = api.get("testnet_base_url", "")
    ws = api.get("testnet_ws_url", "")
    if not isinstance(base, str) or not base.startswith("https://"):
        bad.append(f"testnet_base_url={base!r}")
    if not isinstance(ws, str) or not ws.startswith("wss://"):
        bad.append(f"testnet_ws_url={ws!r}")
    for name, net in data.get("networks", {}).items():
        rpc = net.get("rpc_url")
        if rpc is not None and not (isinstance(rpc, str) and rpc.startswith("https://")):
            bad.append(f"{name}.rpc_url={rpc!r}")
    ok = not bad
    detail = "base https, ws wss, all rpc_url https" if ok else "; ".join(bad)
    return ("urls_https", ok, detail)


def _check_no_zero_addresses(data: dict) -> Check:
    bad = []
    for key in _CONTRACT_KEYS:
        addr = data.get(key, {}).get("address")
        if not isinstance(addr, str) or not _ADDRESS_RE.match(addr):
            bad.append(f"{key}.address={addr!r} not a 20-byte hex address")
        elif addr.lower() == _ZERO_ADDRESS:
            bad.append(f"{key}.address is the zero address")
    ok = not bad
    detail = "all contract addresses valid & non-zero" if ok else "; ".join(bad)
    return ("no_zero_addresses", ok, detail)


def _check_no_placeholder_selectors(data: dict) -> Check:
    bad = []
    for entry in data.get("erc20_selectors", []):
        sel = entry.get("selector")
        if sel == _PLACEHOLDER_SELECTOR:
            bad.append(f"erc20_selectors[{entry.get('name')}]=placeholder")
    dep = data.get("deposit_contract", {}).get("deposit_selector", None)
    if dep is not None:
        if not (isinstance(dep, str) and _SELECTOR_RE.match(dep)):
            bad.append(f"deposit_selector={dep!r} not a valid 4-byte hex")
        elif dep == _PLACEHOLDER_SELECTOR:
            bad.append("deposit_selector is the 0x00000000 placeholder")
    ok = not bad
    detail = "no placeholder selectors; deposit_selector null" if ok else "; ".join(bad)
    return ("no_placeholder_selectors", ok, detail)


def _check_contract_bytecode_evidence(data: dict) -> Check:
    bad = []
    for key in _CONTRACT_KEYS:
        contract = data.get(key, {})
        evidence = contract.get("bytecode_evidence")
        if not isinstance(evidence, list) or not evidence:
            bad.append(f"{key}.bytecode_evidence empty/missing")
            continue
        if contract.get("verified") is True:
            has_present = any(e.get("result") == "present" for e in evidence)
            if not has_present:
                bad.append(f"{key} verified but no 'present' bytecode_evidence")
    ok = not bad
    detail = "all contracts have bytecode_evidence; verified imply present" if ok else "; ".join(bad)
    return ("contract_bytecode_evidence", ok, detail)


def _check_selectors_reproduce(data: dict) -> Check:
    bad = []
    for entry in data.get("erc20_selectors", []):
        sig = entry.get("signature", "")
        sel = entry.get("selector", "")
        computed = "0x" + keccak256(sig.encode()).hex()[:8]
        if computed != sel:
            bad.append(f"{entry.get('name')}: {sig} -> {computed} != {sel}")
    ok = not bad
    detail = "all selectors == keccak256(signature)[:4]" if ok else "; ".join(bad)
    return ("selectors_reproduce", ok, detail)


def _check_sources_official_domains(data: dict) -> Check:
    bad = []
    for src in data.get("primary_sources", []):
        url = src.get("url")
        if not url:
            continue
        host = _host(url)
        if not any(host == h or host.endswith("." + h) or host.endswith(h)
                   for h in _ALLOWED_SOURCE_HOSTS):
            bad.append(f"source {src.get('id')} host={host!r}")
    base_host = _host(data.get("lighter_api", {}).get("testnet_base_url", ""))
    if base_host != "api.rh-testnet.lighter.xyz":
        bad.append(f"lighter_api base host={base_host!r} != api.rh-testnet.lighter.xyz")
    ok = not bad
    detail = "all source hosts official; base host api.rh-testnet.lighter.xyz" if ok else "; ".join(bad)
    return ("sources_official_domains", ok, detail)


def _check_unresolved_not_verified(data: dict) -> Check:
    bad = []
    settlement = data.get("networks", {}).get("lighter_l1_settlement", {})
    if settlement.get("verified") is not False:
        bad.append(f"lighter_l1_settlement.verified={settlement.get('verified')!r}")
    for key in _CONTRACT_KEYS:
        if data.get(key, {}).get("verified") is not False:
            bad.append(f"{key}.verified={data.get(key, {}).get('verified')!r}")
    if data.get("deposit_contract", {}).get("deposit_selector", "x") is not None:
        bad.append("deposit_contract.deposit_selector is not null")
    ok = not bad
    detail = "unresolved facts not marked verified; deposit_selector null" if ok else "; ".join(bad)
    return ("unresolved_not_verified", ok, detail)


def _check_registration_shape(data: dict) -> Check:
    reg = data.get("api_key_registration", {})
    bad = []
    if reg.get("is_evm_transaction") is not False:
        bad.append(f"is_evm_transaction={reg.get('is_evm_transaction')!r}")
    if reg.get("is_lighter_native_signed_request") is not True:
        bad.append(f"is_lighter_native_signed_request={reg.get('is_lighter_native_signed_request')!r}")
    if reg.get("requires_gas") is not False:
        bad.append(f"requires_gas={reg.get('requires_gas')!r}")
    ok = not bad
    detail = "native signed request, not EVM tx, no gas" if ok else "; ".join(bad)
    return ("registration_shape", ok, detail)


_CHECKS: tuple[Callable[[dict], Check], ...] = (
    _check_schema_version,
    _check_chain_ids_numeric,
    _check_urls_https,
    _check_no_zero_addresses,
    _check_no_placeholder_selectors,
    _check_contract_bytecode_evidence,
    _check_selectors_reproduce,
    _check_sources_official_domains,
    _check_unresolved_not_verified,
    _check_registration_shape,
)


def validate(data: dict) -> list[Check]:
    """Run every check over ``data`` and return ``(name, ok, detail)`` tuples."""
    return [check(data) for check in _CHECKS]


def _load(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the Lighter testnet protocol-facts artifact (offline).")
    parser.add_argument("--path", default=DEFAULT_PATH, help="Path to the facts JSON (default: %(default)s).")
    args = parser.parse_args(argv)

    data = _load(args.path)
    results = validate(data)
    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    valid = all(ok for _, ok, _ in results)
    print(f"RESULT: {'VALID' if valid else 'INVALID'}")
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
