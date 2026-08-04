"""Network-free tests for the Plan 6A live-testnet readiness probe.

Every test injects a FAKE probe with canned responses; no test performs any
network I/O. The endpoint-profile module functions are monkeypatched so the
suite does not depend on the (branch-specific) ``app.venues.lighter`` package
being importable in the current checkout.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Make the script importable regardless of the pytest working directory.
_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import check_live_testnet_readiness as mod  # noqa: E402

OWNER = "0x1234567890abcdef1234567890abcdef12345678"
FAKE_PRIVATE_KEY = "0x" + "b" * 64  # 32-byte secret-looking blob.


# ---------------------------------------------------------------------------
# Fake transport.
# ---------------------------------------------------------------------------
class FakeProbe:
    """Canned read-only transport. Route by URL suffix / rpc method."""

    def __init__(
        self,
        *,
        chain_id_hex="0xb626",  # 46630
        balance_hex="0x1",
        order_book=(200, {"code": 200, "order_book_details": []}),
        accounts=(200, {"sub_accounts": [{"index": 7}]}),
        apikeys=(200, {"code": 200, "api_keys": [{"index": 0}]}),
        asset_details=(200, {"code": 200, "assets": [{"symbol": "USDG"}]}),
        account=(200, {"code": 200, "accounts": [{"collateral": "150.0"}]}),
        signer_health=(200, {"status": "ok"}),
        signer_readiness=(
            200,
            {
                "api_key_present": True,
                "submission_enabled": True,
                "venue_facts_verified": True,
                "native_signer_loaded": True,
                "native_signer_sha256": (
                    "e18ff6bad3b49c4fc17c2a9bbf0fba8430f6be84bcc4abbe35a2e2f4641963f9"
                ),
                "has_public_domain": False,
                "unresolved_unknown_count": 0,
            },
        ),
        eth_call_hex="0x64",  # nonzero USDG balance / allowance
        chain_id_error=None,
    ):
        self.eth_call_hex = eth_call_hex
        self.chain_id_hex = chain_id_hex
        self.balance_hex = balance_hex
        self.order_book = order_book
        self.accounts = accounts
        self.apikeys = apikeys
        self.asset_details = asset_details
        self.account = account
        self.signer_health = signer_health
        self.signer_readiness = signer_readiness
        self.chain_id_error = chain_id_error

    def get(self, url, params=None):
        if "/orderBookDetails" in url:
            code, body = self.order_book
        elif "/accountsByL1Address" in url:
            code, body = self.accounts
        elif "/apikeys" in url:
            code, body = self.apikeys
        elif "/assetDetails" in url:
            code, body = self.asset_details
        elif "/readiness" in url:
            code, body = self.signer_readiness
        elif "/health" in url:
            code, body = self.signer_health
        elif "/account" in url:
            code, body = self.account
        else:  # pragma: no cover - guards an unexpected endpoint
            raise ValueError(f"unexpected GET {url}")
        return mod.ProbeResponse(status_code=code, body=body)

    def rpc(self, url, method, params):
        if method == "eth_chainId":
            if self.chain_id_error is not None:
                raise self.chain_id_error
            return self.chain_id_hex
        if method == "eth_getBalance":
            return self.balance_hex
        if method == "eth_call":
            return self.eth_call_hex
        raise ValueError(f"unexpected rpc {method}")  # pragma: no cover


def all_pass_config(**overrides):
    base = dict(
        owner_address=OWNER,
        api_key_index=0,
        signer_base_url="http://signer.local",  # private ``.local`` host
        submission_enabled=True,
        api_base_url="http://api.internal",
        worker_health_url="http://worker.internal/health",
    )
    base.update(overrides)
    return mod.ReadinessConfig(**base)


@pytest.fixture()
def all_pass_env(monkeypatch):
    """Pin the local-only checks (installed SDK, no-paper scan) for the happy path."""
    monkeypatch.setattr(mod, "_installed_sdk_version", lambda: mod.LIGHTER_SDK_VERSION)
    monkeypatch.setattr(mod, "_no_paper_scan_clean", lambda: (True, "no active paper references"))
    monkeypatch.setattr(
        mod, "_halt_state_check",
        lambda: mod.Check("emergency_halt", mod.PASS, "no active halt"),
    )


@pytest.fixture(autouse=True)
def _pin_endpoint_profile(monkeypatch):
    """Pin the endpoint-profile helpers so checks 2 & 3 do not depend on the
    branch-specific ``app.venues.lighter`` module being importable here."""

    class _Profile:
        name = mod.ROBINHOOD_TESTNET_PROFILE_NAME
        api_url = "https://api.rh-testnet.lighter.xyz"
        chain_id = mod.SIGNING_CHAIN_ID

    monkeypatch.setattr(mod, "endpoint_profile", lambda env: _Profile())
    monkeypatch.setattr(mod, "signing_domain_chain_id", lambda env: mod.SIGNING_CHAIN_ID)


def _by_name(checks):
    return {c.name: c for c in checks}


# ---------------------------------------------------------------------------
# Happy path.
# ---------------------------------------------------------------------------
def test_all_pass_ready_and_exit_zero(capsys, all_pass_env):
    ok, checks = mod.run_readiness(FakeProbe(), all_pass_config())
    assert ok is True
    assert len(checks) == 25
    assert all(c.status == mod.PASS for c in checks), _by_name(checks)
    # The expanded fact set is present.
    names = set(_by_name(checks))
    for expected in (
        "sdk_version", "robinhood_testnet_profile", "native_signer",
        "signer_no_public_domain", "api_health", "worker_health",
        "owner_usdg_balance", "usdg_allowance", "no_unknown_execution_command",
        "no_paper_scan",
    ):
        assert expected in names, expected

    code = mod.print_report(checks)
    assert code == 0
    out = capsys.readouterr().out
    assert "RESULT: READY" in out
    # Owner address is never printed in full.
    assert OWNER not in out
    assert "0x1234...5678" in out


def test_sdk_version_mismatch_fails(all_pass_env, monkeypatch):
    monkeypatch.setattr(mod, "_installed_sdk_version", lambda: "1.1.1")
    ok, checks = mod.run_readiness(FakeProbe(), all_pass_config())
    assert ok is False
    assert _by_name(checks)["sdk_version"].status == mod.FAIL


def test_native_signer_hash_mismatch_fails(all_pass_env):
    probe = FakeProbe(signer_readiness=(200, {
        "api_key_present": True, "submission_enabled": True, "venue_facts_verified": True,
        "native_signer_loaded": True, "native_signer_sha256": "0x" + "0" * 64,
        "has_public_domain": False, "unresolved_unknown_count": 0,
    }))
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    assert _by_name(checks)["native_signer"].status == mod.FAIL


def test_public_signer_domain_fails(all_pass_env):
    # A public https domain for the signer must FAIL the no-public-domain check.
    cfg = all_pass_config(signer_base_url="https://signer.example.com")
    ok, checks = mod.run_readiness(FakeProbe(), cfg)
    assert ok is False
    assert _by_name(checks)["signer_no_public_domain"].status == mod.FAIL


def test_zero_usdg_balance_and_allowance_fail(all_pass_env):
    ok, checks = mod.run_readiness(FakeProbe(eth_call_hex="0x0"), all_pass_config())
    assert ok is False
    by = _by_name(checks)
    assert by["owner_usdg_balance"].status == mod.FAIL
    assert by["usdg_allowance"].status == mod.FAIL


def test_unresolved_unknown_command_fails(all_pass_env):
    probe = FakeProbe(signer_readiness=(200, {
        "api_key_present": True, "submission_enabled": True, "venue_facts_verified": True,
        "native_signer_loaded": True,
        "native_signer_sha256": "e18ff6bad3b49c4fc17c2a9bbf0fba8430f6be84bcc4abbe35a2e2f4641963f9",
        "has_public_domain": False, "unresolved_unknown_count": 3,
    }))
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    assert _by_name(checks)["no_unknown_execution_command"].status == mod.FAIL


def test_active_paper_scan_violation_fails(all_pass_env, monkeypatch):
    monkeypatch.setattr(mod, "_no_paper_scan_clean", lambda: (False, "2 active paper violation(s)"))
    ok, checks = mod.run_readiness(FakeProbe(), all_pass_config())
    assert ok is False
    assert _by_name(checks)["no_paper_scan"].status == mod.FAIL


def test_no_credentials_is_not_ready_never_errors(capsys):
    # With an empty config (no credentials) the command must return NOT-READY
    # cleanly -- never raise, never simulate a pass.
    ok, checks = mod.run_readiness(FakeProbe(), mod.ReadinessConfig())
    assert ok is False
    assert mod.print_report(checks) != 0
    assert "RESULT: NOT-READY" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Critical failures -> NOT-READY + nonzero exit.
# ---------------------------------------------------------------------------
def test_wrong_chain_id_fails(capsys):
    ok, checks = mod.run_readiness(
        FakeProbe(chain_id_hex="0x1"), all_pass_config()
    )
    assert ok is False
    assert _by_name(checks)["robinhood_chain_id"].status == mod.FAIL
    assert mod.print_report(checks) != 0
    assert "RESULT: NOT-READY" in capsys.readouterr().out


def test_apikey_not_registered_fails():
    probe = FakeProbe(apikeys=(200, {"code": mod.APIKEY_NOT_FOUND_CODE}))
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    check = _by_name(checks)["api_key_registered"]
    assert check.status == mod.FAIL
    assert "21109" in check.reason
    assert mod.exit_code(ok) != 0


def test_zero_collateral_fails():
    probe = FakeProbe(
        account=(200, {"code": 200, "accounts": [{"collateral": "0"}]})
    )
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    assert _by_name(checks)["collateral_balance"].status == mod.FAIL
    assert mod.exit_code(ok) != 0


def test_signer_not_ready_fails():
    probe = FakeProbe(
        signer_readiness=(
            200,
            {
                "api_key_present": True,
                "submission_enabled": False,
                "venue_facts_verified": False,
            },
        )
    )
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    assert _by_name(checks)["signer_readiness"].status == mod.FAIL
    assert mod.exit_code(ok) != 0


def test_missing_owner_wallet_fails():
    cfg = all_pass_config(owner_address=None)
    ok, checks = mod.run_readiness(FakeProbe(), cfg)
    assert ok is False
    by = _by_name(checks)
    assert by["owner_wallet"].status == mod.FAIL
    assert by["account_index"].status == mod.FAIL
    assert by["gas_balance"].status == mod.FAIL
    assert mod.exit_code(ok) != 0


def test_missing_api_key_index_fails():
    cfg = all_pass_config(api_key_index=None)
    ok, checks = mod.run_readiness(FakeProbe(), cfg)
    assert ok is False
    assert _by_name(checks)["api_key_slot"].status == mod.FAIL


# ---------------------------------------------------------------------------
# UNKNOWN counts as not-ready.
# ---------------------------------------------------------------------------
def test_unknown_states_are_not_ready(capsys):
    # No signer configured -> signer checks are UNKNOWN even though every
    # venue probe passes. UNKNOWN must not be treated as ready.
    cfg = all_pass_config(signer_base_url=None)
    ok, checks = mod.run_readiness(FakeProbe(), cfg)
    assert ok is False
    statuses = {c.name: c.status for c in checks}
    assert statuses["signer_health"] == mod.UNKNOWN
    assert statuses["signer_readiness"] == mod.UNKNOWN
    assert any(c.status == mod.UNKNOWN for c in checks)
    assert mod.print_report(checks) != 0
    assert "RESULT: NOT-READY" in capsys.readouterr().out


def test_probe_exception_degrades_to_unknown():
    probe = FakeProbe(chain_id_error=RuntimeError("boom"))
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    assert _by_name(checks)["robinhood_chain_id"].status == mod.UNKNOWN


def test_emergency_halt_reported_without_db():
    # No DB-free halt-state getter exists, so this is UNKNOWN with a reason.
    _ok, checks = mod.run_readiness(FakeProbe(), all_pass_config(submission_enabled=None))
    halt = _by_name(checks)["emergency_halt"]
    assert halt.status == mod.UNKNOWN
    assert "halt" in halt.reason.lower()


# ---------------------------------------------------------------------------
# Sanitization: no secrets / raw addresses ever reach stdout.
# ---------------------------------------------------------------------------
def test_sanitization_redacts_secrets_and_masks_addresses(capsys):
    checks = [
        mod.Check("owner_wallet", mod.PASS, f"configured {OWNER}"),
        mod.Check("signer_api_key", mod.PASS, f"loaded key {FAKE_PRIVATE_KEY}"),
        mod.Check("collateral_route", mod.PASS, f"deposit {mod.ZKLIGHTER_DEPOSIT}"),
    ]
    mod.print_report(checks)
    out = capsys.readouterr().out

    # A 32-byte private-key-like blob is redacted, not printed.
    assert "b" * 64 not in out
    assert FAKE_PRIVATE_KEY not in out
    assert "0x<redacted>" in out
    # Raw 20-byte addresses are masked to first6...last4.
    assert OWNER not in out
    assert mod.ZKLIGHTER_DEPOSIT not in out
    assert "0x1234...5678" in out
    assert "0x8413...38F8" in out
    assert "RESULT: READY" in out


def test_scrub_is_idempotent_on_masked_values():
    masked = mod.mask_address(OWNER)
    # Re-scrubbing an already-masked value must not further mangle it.
    assert mod.scrub(masked) == masked
