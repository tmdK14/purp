"""Network-free tests for the Plan 6A live-testnet readiness probe.

Every test injects a FAKE probe with canned responses; no test performs any
network I/O. The endpoint-profile module functions are monkeypatched so the
suite does not depend on the (branch-specific) ``app.venues.lighter`` package
being importable in the current checkout.

The canonical implementation ships in the API image at
``apps/api/scripts/check_live_testnet_readiness.py``; the repo-root
``scripts/check_live_testnet_readiness.py`` is a thin delegating shim. These
tests import the CANONICAL module directly so monkeypatching targets the real
implementation, plus one test asserts the shim re-exports it and still runs.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# Import the CANONICAL implementation directly (apps/api/scripts on sys.path).
_REPO_ROOT = Path(__file__).resolve().parents[2]
_IMPL_DIR = _REPO_ROOT / "apps" / "api" / "scripts"
if str(_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(_IMPL_DIR))

import check_live_testnet_readiness as mod  # noqa: E402

OWNER = "0x1234567890abcdef1234567890abcdef12345678"
FAKE_PRIVATE_KEY = "0x" + "b" * 64  # 32-byte secret-looking blob.
SOURCE_SHA = "a" * 40
NATIVE_OK = "e18ff6bad3b49c4fc17c2a9bbf0fba8430f6be84bcc4abbe35a2e2f4641963f9"


# ---------------------------------------------------------------------------
# Canonical canned payloads.
# ---------------------------------------------------------------------------
def signer_v2(**overrides):
    """Canonical signer ``/readiness`` v2 response."""
    body = {
        "schema_version": 2,
        "service": "purp-lighter-signer",
        "ready": True,
        "reason": "ok",
        "submission_enabled": True,
        "venue_facts_verified": True,
        "api_key_configured": True,
        "account_index_configured": True,
        "api_key_index_configured": True,
        "sdk_distribution": "lighter-sdk",
        "sdk_version": "1.1.2",
        "native_signer_loaded": True,
        "native_signer_sha256": NATIVE_OK,
        "environment_profile": "robinhood_testnet",
        "signing_domain_chain_id": 300,
        "build": {"source_git_sha": SOURCE_SHA},
        "build_tree_match": True,
        "has_public_domain": False,
    }
    body.update(overrides)
    return body


def worker_ok(**overrides):
    body = {
        "status": "ok",
        "heartbeat_age_seconds": 5.0,
        "loops": {"execution": {}},
        "source_git_sha": SOURCE_SHA,
        "submission_enabled": False,
    }
    body.update(overrides)
    return body


def execution_ok(**overrides):
    body = {
        "active_halt_count": 0,
        "unknown_venue_order_count": 0,
        "pending_registration_count": 0,
        "submitted_unreconciled_count": 0,
    }
    body.update(overrides)
    return body


def build_ok(**overrides):
    body = {
        "build": {"source_git_sha": SOURCE_SHA},
        "runtime_tree_sha256": "d" * 64,
        "runtime_tree_file_count": 3,
        "tree_match": True,
    }
    body.update(overrides)
    return body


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
        signer_readiness=None,
        api_health=(200, {"status": "ok"}),
        worker=None,
        execution=None,
        build=None,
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
        self.signer_readiness = signer_readiness or (200, signer_v2())
        self.api_health = api_health
        self.worker = worker or (200, worker_ok())
        self.execution = execution or (200, execution_ok())
        self.build = build or (200, build_ok())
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
        elif "/health/worker" in url:
            code, body = self.worker
        elif "/health/execution" in url:
            code, body = self.execution
        elif "/health/build" in url:
            code, body = self.build
        elif "/account" in url:
            code, body = self.account
        elif "/health" in url:
            code, body = self.signer_health if "signer" in url else self.api_health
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
        worker_health_url="http://worker.internal/health/worker",
    )
    base.update(overrides)
    return mod.ReadinessConfig(**base)


@pytest.fixture()
def all_pass_env(monkeypatch):
    """Pin the local-only no-paper check for the happy path."""
    monkeypatch.setattr(
        mod, "_no_paper_check",
        lambda: mod.Check("no_paper_scan", mod.PASS, "0 active violations in 483 files"),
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
# Happy path (28 checks, canonical contracts consumed).
# ---------------------------------------------------------------------------
def test_all_pass_ready_and_exit_zero(capsys, all_pass_env):
    ok, checks = mod.run_readiness(FakeProbe(), all_pass_config())
    assert ok is True, _by_name(checks)
    assert len(checks) == 28
    assert all(c.status == mod.PASS for c in checks), _by_name(checks)
    names = set(_by_name(checks))
    for expected in (
        "signer_api_key", "sdk_version", "native_signer", "worker_health",
        "no_unknown_execution_command", "no_paper_scan", "emergency_halt",
        "no_unreconciled_submitted_order", "no_pending_registration_command",
        "build_provenance",
    ):
        assert expected in names, expected

    code = mod.print_report(checks)
    assert code == 0
    out = capsys.readouterr().out
    assert "RESULT: READY" in out
    assert OWNER not in out
    assert "0x1234...5678" in out


def test_canonical_signer_fields_consumed(all_pass_env):
    ok, checks = mod.run_readiness(FakeProbe(), all_pass_config())
    by = _by_name(checks)
    assert by["signer_api_key"].status == mod.PASS
    assert by["sdk_version"].status == mod.PASS
    assert by["native_signer"].status == mod.PASS
    assert ok is True


# ---------------------------------------------------------------------------
# Fail-closed on missing canonical signer fields.
# ---------------------------------------------------------------------------
def test_old_shape_signer_fails_closed_not_unknown(all_pass_env):
    # An old-shape response lacking the canonical sdk / native-signer /
    # api_key_configured fields must FAIL (fail closed), never UNKNOWN.
    old = {"ready": True, "submission_enabled": True, "venue_facts_verified": True}
    probe = FakeProbe(signer_readiness=(200, old))
    ok, checks = mod.run_readiness(probe, all_pass_config())
    by = _by_name(checks)
    assert by["signer_api_key"].status == mod.FAIL
    assert by["sdk_version"].status == mod.FAIL
    assert by["native_signer"].status == mod.FAIL
    assert ok is False


def test_signer_api_key_not_configured_fails(all_pass_env):
    probe = FakeProbe(signer_readiness=(200, signer_v2(api_key_configured=False)))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["signer_api_key"].status == mod.FAIL
    assert "not configured" in checks["signer_api_key"].reason


def test_signer_probe_error_is_unknown(all_pass_env):
    class Boom(FakeProbe):
        def get(self, url, params=None):
            if "/readiness" in url:
                raise RuntimeError("unreachable")
            return super().get(url, params)

    checks = _by_name(mod.run_readiness(Boom(), all_pass_config())[1])
    # Unreachable signer != bad contract -> UNKNOWN, not FAIL.
    assert checks["signer_api_key"].status == mod.UNKNOWN


def test_native_signer_hash_mismatch_fails(all_pass_env):
    probe = FakeProbe(signer_readiness=(200, signer_v2(native_signer_sha256="0x" + "0" * 64)))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["native_signer"].status == mod.FAIL


def test_native_signer_not_loaded_fails(all_pass_env):
    probe = FakeProbe(signer_readiness=(200, signer_v2(native_signer_loaded=False)))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["native_signer"].status == mod.FAIL


def test_sdk_version_mismatch_fails(all_pass_env):
    probe = FakeProbe(signer_readiness=(200, signer_v2(sdk_version="1.1.1")))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["sdk_version"].status == mod.FAIL


def test_sdk_local_fallback_when_no_signer(all_pass_env, monkeypatch):
    # With no signer configured, #15 falls back to the local importlib metadata.
    monkeypatch.setattr(mod, "_installed_sdk_version", lambda: mod.LIGHTER_SDK_VERSION)
    cfg = all_pass_config(signer_base_url=None)
    checks = _by_name(mod.run_readiness(FakeProbe(), cfg)[1])
    assert checks["sdk_version"].status == mod.PASS


# ---------------------------------------------------------------------------
# Worker health (fresh heartbeat).
# ---------------------------------------------------------------------------
def test_worker_fresh_heartbeat_passes(all_pass_env):
    probe = FakeProbe(worker=(200, worker_ok(heartbeat_age_seconds=5.0)))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["worker_health"].status == mod.PASS
    assert "age=5s" in checks["worker_health"].reason


def test_worker_stale_heartbeat_fails(all_pass_env):
    probe = FakeProbe(worker=(503, {"status": "stale_heartbeat"}))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["worker_health"].status == mod.FAIL
    assert "stale_heartbeat" in checks["worker_health"].reason


def test_worker_missing_heartbeat_fails(all_pass_env):
    probe = FakeProbe(worker=(503, {"status": "missing_heartbeat"}))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["worker_health"].status == mod.FAIL
    assert "missing_heartbeat" in checks["worker_health"].reason


def test_worker_old_heartbeat_age_fails(all_pass_env):
    probe = FakeProbe(worker=(200, worker_ok(heartbeat_age_seconds=999)))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["worker_health"].status == mod.FAIL


# ---------------------------------------------------------------------------
# Execution safety counts (#23, #25, #26, #27).
# ---------------------------------------------------------------------------
def test_execution_counts_all_zero_pass(all_pass_env):
    checks = _by_name(mod.run_readiness(FakeProbe(), all_pass_config())[1])
    assert checks["no_unknown_execution_command"].status == mod.PASS
    assert checks["emergency_halt"].status == mod.PASS
    assert checks["no_unreconciled_submitted_order"].status == mod.PASS
    assert checks["no_pending_registration_command"].status == mod.PASS


@pytest.mark.parametrize(
    "field,check_name",
    [
        ("unknown_venue_order_count", "no_unknown_execution_command"),
        ("active_halt_count", "emergency_halt"),
        ("submitted_unreconciled_count", "no_unreconciled_submitted_order"),
        ("pending_registration_count", "no_pending_registration_command"),
    ],
)
def test_execution_count_nonzero_fails(all_pass_env, field, check_name):
    probe = FakeProbe(execution=(200, execution_ok(**{field: 1})))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks[check_name].status == mod.FAIL


def test_execution_503_fails(all_pass_env):
    probe = FakeProbe(execution=(503, {"detail": "db down"}))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["emergency_halt"].status == mod.FAIL
    assert checks["no_unreconciled_submitted_order"].status == mod.FAIL
    assert checks["no_pending_registration_command"].status == mod.FAIL
    # #23 fails when counts are unavailable (reachable but not a 200 body).
    assert checks["no_unknown_execution_command"].status == mod.FAIL


# ---------------------------------------------------------------------------
# Build provenance (#28).
# ---------------------------------------------------------------------------
def test_build_provenance_pass(all_pass_env):
    checks = _by_name(mod.run_readiness(FakeProbe(), all_pass_config())[1])
    prov = checks["build_provenance"]
    assert prov.status == mod.PASS
    assert SOURCE_SHA[:8] in prov.reason


def test_build_provenance_signer_sha_mismatch_fails(all_pass_env):
    probe = FakeProbe(signer_readiness=(200, signer_v2(build={"source_git_sha": "c" * 40})))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["build_provenance"].status == mod.FAIL


def test_build_provenance_worker_sha_mismatch_fails(all_pass_env):
    probe = FakeProbe(worker=(200, worker_ok(source_git_sha="e" * 40)))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["build_provenance"].status == mod.FAIL


def test_build_provenance_api_placeholder_fails(all_pass_env):
    probe = FakeProbe(build=(200, {"build": None, "tree_match": False}))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["build_provenance"].status == mod.FAIL


def test_build_provenance_missing_build_key_fails(all_pass_env):
    probe = FakeProbe(build=(200, {"tree_match": True}))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["build_provenance"].status == mod.FAIL


def test_build_provenance_tree_match_false_fails(all_pass_env):
    probe = FakeProbe(build=(200, build_ok(tree_match=False)))
    checks = _by_name(mod.run_readiness(probe, all_pass_config())[1])
    assert checks["build_provenance"].status == mod.FAIL


def test_build_provenance_unknown_without_urls(all_pass_env):
    cfg = all_pass_config(api_base_url=None, signer_base_url=None)
    checks = _by_name(mod.run_readiness(FakeProbe(), cfg)[1])
    assert checks["build_provenance"].status == mod.UNKNOWN


# ---------------------------------------------------------------------------
# No-paper attestation mode (#24 path b).
# ---------------------------------------------------------------------------
def _write_attestation_tree(tmp_path, **field_overrides):
    from app.ops.artifact_hash import tree_sha256

    api_root = tmp_path / "apps" / "api"
    app_dir = api_root / "app" / "ops"
    app_dir.mkdir(parents=True)
    (api_root / "app" / "service.py").write_text("VALUE = 1\n", encoding="utf-8")
    (app_dir / "child.py").write_text("OTHER = 2\n", encoding="utf-8")
    tree, count = tree_sha256(api_root)
    assert count > 0
    data = {
        "schema": "purp-build-info/v1",
        "service_root": "apps/api",
        "source_git_sha": SOURCE_SHA,
        "build_timestamp_utc": "2026-08-05T00:00:00Z",
        "tree_sha256": tree,
        "migration_head": "rev_head",
        "no_paper_active_violations": 0,
        "no_paper_files_scanned": 5,
        "scanner_sha256": "b" * 64,
    }
    data.update(field_overrides)
    info = api_root / "build_info.json"
    info.write_text(json.dumps(data), encoding="utf-8")
    return info


def test_no_paper_attestation_pass(tmp_path):
    info = _write_attestation_tree(tmp_path)
    assert mod._no_paper_attestation(info).status == mod.PASS


def test_no_paper_attestation_tree_mismatch_fails(tmp_path):
    info = _write_attestation_tree(tmp_path, tree_sha256="0" * 64)
    check = mod._no_paper_attestation(info)
    assert check.status == mod.FAIL
    assert "mismatch" in check.reason


def test_no_paper_attestation_placeholder_nulls_fail(tmp_path):
    info = _write_attestation_tree(
        tmp_path, tree_sha256=None, no_paper_active_violations=None, no_paper_files_scanned=None
    )
    assert mod._no_paper_attestation(info).status == mod.FAIL


def test_no_paper_attestation_missing_file_fails(tmp_path):
    missing = tmp_path / "apps" / "api" / "build_info.json"
    assert mod._no_paper_attestation(missing).status == mod.FAIL


# ---------------------------------------------------------------------------
# Config / env alias.
# ---------------------------------------------------------------------------
def test_signer_url_env_alias_is_honored(monkeypatch):
    # The deployed API carries PURP_SIGNER_URL (not PURP_SIGNER_BASE_URL).
    monkeypatch.setattr(mod, "_get_settings", lambda: None)
    for name in ("PURP_SIGNER_BASE_URL", "SIGNER_BASE_URL", "LIGHTER_SIGNER_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PURP_SIGNER_URL", "http://signer.internal")
    cfg = mod.load_config()
    assert cfg.signer_base_url == "http://signer.internal"


# ---------------------------------------------------------------------------
# Credential-free run: NOT-READY, never raises.
# ---------------------------------------------------------------------------
def test_credential_free_not_ready_never_errors(capsys, all_pass_env):
    ok, checks = mod.run_readiness(FakeProbe(), mod.ReadinessConfig())
    assert ok is False
    code = mod.print_report(checks)
    assert code != 0
    assert "RESULT: NOT-READY" in capsys.readouterr().out


def test_no_credentials_is_not_ready(capsys, all_pass_env):
    ok, checks = mod.run_readiness(FakeProbe(), mod.ReadinessConfig())
    assert ok is False
    assert mod.print_report(checks) != 0
    assert "RESULT: NOT-READY" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Critical failures -> NOT-READY + nonzero exit.
# ---------------------------------------------------------------------------
def test_wrong_chain_id_fails(capsys, all_pass_env):
    ok, checks = mod.run_readiness(FakeProbe(chain_id_hex="0x1"), all_pass_config())
    assert ok is False
    assert _by_name(checks)["robinhood_chain_id"].status == mod.FAIL
    assert mod.print_report(checks) != 0
    assert "RESULT: NOT-READY" in capsys.readouterr().out


def test_apikey_not_registered_fails(all_pass_env):
    probe = FakeProbe(apikeys=(200, {"code": mod.APIKEY_NOT_FOUND_CODE}))
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    check = _by_name(checks)["api_key_registered"]
    assert check.status == mod.FAIL
    assert "21109" in check.reason


def test_zero_collateral_fails(all_pass_env):
    probe = FakeProbe(account=(200, {"code": 200, "accounts": [{"collateral": "0"}]}))
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    assert _by_name(checks)["collateral_balance"].status == mod.FAIL


def test_signer_not_ready_fails(all_pass_env):
    probe = FakeProbe(
        signer_readiness=(200, signer_v2(submission_enabled=False, venue_facts_verified=False))
    )
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    assert _by_name(checks)["signer_readiness"].status == mod.FAIL


def test_missing_owner_wallet_fails(all_pass_env):
    cfg = all_pass_config(owner_address=None)
    ok, checks = mod.run_readiness(FakeProbe(), cfg)
    assert ok is False
    by = _by_name(checks)
    assert by["owner_wallet"].status == mod.FAIL
    assert by["account_index"].status == mod.FAIL
    assert by["gas_balance"].status == mod.FAIL


def test_missing_api_key_index_fails(all_pass_env):
    cfg = all_pass_config(api_key_index=None)
    ok, checks = mod.run_readiness(FakeProbe(), cfg)
    assert ok is False
    assert _by_name(checks)["api_key_slot"].status == mod.FAIL


def test_public_signer_domain_fails(all_pass_env):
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


# ---------------------------------------------------------------------------
# UNKNOWN counts as not-ready.
# ---------------------------------------------------------------------------
def test_unknown_states_are_not_ready(capsys, all_pass_env):
    cfg = all_pass_config(signer_base_url=None)
    ok, checks = mod.run_readiness(FakeProbe(), cfg)
    assert ok is False
    statuses = {c.name: c.status for c in checks}
    assert statuses["signer_health"] == mod.UNKNOWN
    assert statuses["signer_readiness"] == mod.UNKNOWN
    assert any(c.status == mod.UNKNOWN for c in checks)
    assert mod.print_report(checks) != 0
    assert "RESULT: NOT-READY" in capsys.readouterr().out


def test_probe_exception_degrades_to_unknown(all_pass_env):
    probe = FakeProbe(chain_id_error=RuntimeError("boom"))
    ok, checks = mod.run_readiness(probe, all_pass_config())
    assert ok is False
    assert _by_name(checks)["robinhood_chain_id"].status == mod.UNKNOWN


# ---------------------------------------------------------------------------
# Shim re-exports the canonical module and still runs as a script.
# ---------------------------------------------------------------------------
def test_shim_reexports_public_api():
    shim_path = _REPO_ROOT / "scripts" / "check_live_testnet_readiness.py"
    spec = importlib.util.spec_from_file_location("_shim_under_test", shim_path)
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    assert callable(shim.main)
    assert callable(shim.run_readiness)
    assert hasattr(shim, "ReadinessConfig")
    assert hasattr(shim, "Check")


def test_shim_runs_as_script_not_ready_no_traceback():
    shim_path = _REPO_ROOT / "scripts" / "check_live_testnet_readiness.py"
    env = {**os.environ, "PURP_READINESS_NO_NETWORK": "1"}
    result = subprocess.run(
        [sys.executable, str(shim_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert result.returncode == 1
    assert "RESULT: NOT-READY" in result.stdout
    assert "Traceback" not in result.stderr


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
    assert "b" * 64 not in out
    assert FAKE_PRIVATE_KEY not in out
    assert "0x<redacted>" in out
    assert OWNER not in out
    assert mod.ZKLIGHTER_DEPOSIT not in out
    assert "0x1234...5678" in out
    assert "0x8413...38F8" in out
    assert "RESULT: READY" in out


def test_scrub_is_idempotent_on_masked_values():
    masked = mod.mask_address(OWNER)
    assert mod.scrub(masked) == masked
