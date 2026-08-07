"""Network-free tests for the Lighter testnet protocol-facts validator.

The suite exercises the REAL committed artifact (``config/lighter-testnet-facts.json``)
plus targeted single-field mutations of a deep copy. No test performs any network I/O
and none mutates the on-disk artifact.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

# Make the script importable regardless of the pytest working directory.
_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import validate_lighter_testnet_facts as mod  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FACTS_PATH = _REPO_ROOT / "config" / "lighter-testnet-facts.json"


@pytest.fixture()
def real_data() -> dict:
    with open(_FACTS_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _result_for(results, name):
    for entry in results:
        if entry[0] == name:
            return entry
    raise AssertionError(f"check {name!r} not present in results: {[r[0] for r in results]}")


# --------------------------------------------------------------------------- #
# The real committed artifact must validate.
# --------------------------------------------------------------------------- #
def test_real_artifact_main_exit_zero():
    assert mod.main(["--path", str(_FACTS_PATH)]) == 0


def test_real_artifact_default_path_main_exit_zero(monkeypatch):
    monkeypatch.chdir(_REPO_ROOT)
    assert mod.main([]) == 0


def test_real_artifact_every_check_passes(real_data):
    results = mod.validate(real_data)
    failing = [(name, detail) for name, ok, detail in results if not ok]
    assert failing == [], f"unexpected failures: {failing}"


# --------------------------------------------------------------------------- #
# keccak-256 known-answer vectors (Ethereum, NOT NIST SHA3-256).
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "message, expected",
    [
        (b"", "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"),
    ],
)
def test_keccak_full_digest_vectors(message, expected):
    assert mod.keccak256(message).hex() == expected


@pytest.mark.parametrize(
    "signature, selector",
    [
        (b"approve(address,uint256)", "095ea7b3"),
        (b"balanceOf(address)", "70a08231"),
        (b"allowance(address,address)", "dd62ed3e"),
    ],
)
def test_keccak_selector_vectors(signature, selector):
    assert mod.keccak256(signature)[:4].hex() == selector


# --------------------------------------------------------------------------- #
# Targeted single-field mutations: break exactly one thing, assert the named
# check fails. Each mutation deep-copies the real data first.
# --------------------------------------------------------------------------- #
def test_mutation_verified_contract_without_present_bytecode_fails_check6(real_data):
    data = copy.deepcopy(real_data)
    data["collateral_token"]["verified"] = True  # evidence has only absent/unverifiable.
    name, ok, _ = _result_for(mod.validate(data), "contract_bytecode_evidence")
    assert ok is False


def test_mutation_wrong_selector_fails_check7(real_data):
    data = copy.deepcopy(real_data)
    data["erc20_selectors"][0]["selector"] = "0xdeadbeef"
    name, ok, _ = _result_for(mod.validate(data), "selectors_reproduce")
    assert ok is False


def test_mutation_placeholder_deposit_selector_fails_check5(real_data):
    data = copy.deepcopy(real_data)
    data["deposit_contract"]["deposit_selector"] = "0x00000000"
    name, ok, _ = _result_for(mod.validate(data), "no_placeholder_selectors")
    assert ok is False


def test_mutation_zero_address_fails_check4(real_data):
    data = copy.deepcopy(real_data)
    data["deposit_contract"]["address"] = "0x" + "0" * 40
    name, ok, _ = _result_for(mod.validate(data), "no_zero_addresses")
    assert ok is False


def test_mutation_non_wss_ws_url_fails_check3(real_data):
    data = copy.deepcopy(real_data)
    data["lighter_api"]["testnet_ws_url"] = "http://x"
    name, ok, _ = _result_for(mod.validate(data), "urls_https")
    assert ok is False


def test_mutation_foreign_source_host_fails_check8(real_data):
    data = copy.deepcopy(real_data)
    data["primary_sources"][0]["url"] = "https://evil.example.com/api/v1"
    name, ok, _ = _result_for(mod.validate(data), "sources_official_domains")
    assert ok is False


def test_mutation_settlement_verified_fails_check9(real_data):
    data = copy.deepcopy(real_data)
    data["networks"]["lighter_l1_settlement"]["verified"] = True
    name, ok, _ = _result_for(mod.validate(data), "unresolved_not_verified")
    assert ok is False


def test_mutation_wrong_signing_chain_id_fails_check2(real_data):
    data = copy.deepcopy(real_data)
    data["networks"]["lighter_signing_domain"]["chain_id"] = 301
    name, ok, _ = _result_for(mod.validate(data), "chain_ids_numeric")
    assert ok is False


# --------------------------------------------------------------------------- #
# An invalid mutated artifact written to disk makes the CLI exit non-zero.
# --------------------------------------------------------------------------- #
def test_invalid_artifact_on_disk_main_exit_one(real_data, tmp_path):
    data = copy.deepcopy(real_data)
    data["schema"] = "wrong/schema"
    data["erc20_selectors"][0]["selector"] = "0x00000000"
    path = tmp_path / "broken-facts.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert mod.main(["--path", str(path)]) == 1
