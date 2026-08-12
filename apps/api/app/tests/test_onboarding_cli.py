"""Tests for the private operator onboarding CLI (Plan 6A, staging-only).

Drive ``onboarding_ctl.main(argv)`` directly and assert the fail-closed gates:
the deployment must be ``staging``, the operator token must match, a
private-key-shaped argument is refused, a mutating subcommand needs
``--confirm``, and a read-only ``status`` prints an honest NOT-ready JSON. The
operator token is never echoed.

The CLI is a standalone script (``apps/api/scripts/onboarding_ctl.py``), so it
is loaded by path with ``importlib``; ``app`` is importable because pytest
prepends ``apps/api`` to ``sys.path`` for the package tests.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

# Register every table + the immutability guard before create_all.
import app.models  # noqa: F401
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401

_TOKEN = "op-secret-token-1234567890"

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "onboarding_ctl.py"
)


def _load_cli():
    spec = importlib.util.spec_from_file_location("onboarding_ctl", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def cli(monkeypatch):
    module = _load_cli()
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(module, "engine", engine)
    # settings is a shared singleton; monkeypatch restores it after the test.
    monkeypatch.setattr(module.settings, "environment", "staging")
    monkeypatch.setattr(module.settings, "admin_token", _TOKEN)
    return module


def test_unauthorized_operator_token_exits_4(cli, capsys):
    rc = cli.main(
        ["status", "--operator-token", "wrong-token", "--agent-id", "1"]
    )
    assert rc == 4
    out = capsys.readouterr().out
    # The real token must never be echoed.
    assert _TOKEN not in out
    assert "wrong-token" not in out


def test_staging_gate_exits_3(cli, capsys, monkeypatch):
    monkeypatch.setattr(cli.settings, "environment", "development")
    rc = cli.main(
        ["status", "--operator-token", _TOKEN, "--agent-id", "1"]
    )
    assert rc == 3
    assert "requires staging" in capsys.readouterr().out


def test_unarmed_production_is_refused(cli, capsys, monkeypatch):
    """Production alone is NOT enough: without full mainnet-registration arming
    the CLI refuses exactly as a development deployment does."""
    monkeypatch.setattr(cli.settings, "environment", "production")
    monkeypatch.setattr(cli.settings, "lighter_environment", "testnet")
    monkeypatch.setattr(cli.settings, "mainnet_registration_enabled", False)
    rc = cli.main(["status", "--operator-token", _TOKEN, "--agent-id", "1"])
    assert rc == 3
    out = capsys.readouterr().out
    assert "requires staging" in out
    # The refusal explains WHY, using arming state only (no secrets).
    assert "mainnet_registration_enabled" in out or "lighter_environment" in out


def test_armed_production_passes_the_deployment_gate(cli, capsys, monkeypatch):
    """A fully armed production/mainnet deployment gets past gate A.

    It must NOT exit 3; the command then proceeds to its own guards (the
    operator token, confirm phrases, and the service-layer arming checks).
    """
    monkeypatch.setattr(cli.settings, "environment", "production")
    monkeypatch.setattr(cli.settings, "lighter_environment", "mainnet")
    monkeypatch.setattr(cli.settings, "mainnet_registration_enabled", True)
    rc = cli.main(["status", "--operator-token", _TOKEN, "--agent-id", "1"])
    assert rc != 3


def test_private_key_shaped_arg_refused(cli, capsys):
    rc = cli.main(
        [
            "associate-owner-wallet",
            "--operator-token", _TOKEN,
            "--agent-id", "1",
            "--user-id", "7",
            "--wallet-address", "0xAbC0000000000000000000000000000000000123",
            "--privy-wallet-id", "0x" + "a" * 64,  # private-key-shaped
            "--privy-user-id", "pu-1",
            "--confirm",
        ]
    )
    assert rc == 5
    assert "not accepted" in capsys.readouterr().out


def test_status_runs_read_only_and_prints_not_ready(cli, capsys):
    rc = cli.main(
        ["status", "--operator-token", _TOKEN, "--agent-id", "1"]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["onboarding_ready"] is False
    assert payload["submission_enabled"] is False
    assert payload["live_agent_bound"] is False


def test_mutating_subcommand_without_confirm_refused(cli, capsys):
    rc = cli.main(
        [
            "provision-live-agent",
            "--operator-token", _TOKEN,
            "--agent-id", "1",
            "--owner-user-id", "7",
            "--account-index", "5",
            "--api-key-index", "3",
        ]
    )
    assert rc == 6
    assert "--confirm" in capsys.readouterr().out


def test_mutating_without_confirm_phrase_refused_exit_6(cli, capsys):
    rc = cli.main(
        [
            "provision-live-agent",
            "--operator-token", _TOKEN,
            "--agent-id", "1",
            "--owner-user-id", "7",
            "--account-index", "5",
            "--api-key-index", "3",
            "--confirm",
        ]
    )
    assert rc == 6
    out = capsys.readouterr().out
    assert "--confirm-phrase" in out


def test_smoke_mode_blocks_mutating_subcommand_exit_7(cli, capsys, monkeypatch):
    monkeypatch.setenv("PURP_ONBOARDING_SMOKE", "1")
    rc = cli.main(
        [
            "provision-live-agent",
            "--operator-token", _TOKEN,
            "--agent-id", "1",
            "--owner-user-id", "7",
            "--account-index", "5",
            "--api-key-index", "3",
            "--confirm",
            "--confirm-phrase", "CONFIRM-TESTNET-STAGING",
        ]
    )
    assert rc == 7
    assert "smoke mode" in capsys.readouterr().out


def test_smoke_mode_allows_read_only_status(cli, capsys, monkeypatch):
    monkeypatch.setenv("PURP_ONBOARDING_SMOKE", "1")
    rc = cli.main(["status", "--operator-token", _TOKEN, "--agent-id", "1"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["onboarding_ready"] is False


def test_smoke_mode_allows_read_only_faucet_status(cli, capsys, monkeypatch):
    monkeypatch.setenv("PURP_ONBOARDING_SMOKE", "1")
    rc = cli.main(["faucet-status", "--operator-token", _TOKEN])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["faucet"] == "FAUCET_ACTION_REQUIRED"


def test_faucet_status_requires_operator_token(cli, capsys):
    rc = cli.main(["faucet-status", "--operator-token", "wrong-token"])
    assert rc == 4


def test_approval_plan_read_only(cli, capsys):
    rc = cli.main(
        ["approval-plan", "--operator-token", _TOKEN, "--amount-usdg", "10"]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    # CCTP: no ZkLighter approve — no spender, no selector.
    assert payload["executable"] is False
    assert payload["classification"] == "NO_APPROVAL_REQUIRED_CCTP"
    assert payload["selector"] is None
    assert payload["spender"] is None


def test_deposit_plan_over_cap_refused_exit_5(cli, capsys):
    # Over-cap is rejected before any network call (amount validated first).
    rc = cli.main(
        ["deposit-plan", "--operator-token", _TOKEN, "--amount-usdc", "51"]
    )
    assert rc == 5


def test_privy_diagnostic_read_only_values_free(cli, capsys):
    rc = cli.main(["privy-diagnostic", "--operator-token", _TOKEN])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    # Only the five sanitized booleans; no Privy server wallet configured in tests.
    assert set(payload.keys()) == {
        "privy_app_configured", "server_authorization_configured",
        "wallet_id_configured", "public_address_configured", "signing_adapter_available",
    }
    assert payload["signing_adapter_available"] is False
    assert all(isinstance(v, bool) for v in payload.values())


def test_owner_wallet_plan_read_only(cli, capsys):
    rc = cli.main(
        ["owner-wallet-plan", "--operator-token", _TOKEN, "--environment", "testnet"]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["chain_type"] == "ethereum"
    assert payload["executable"] is False
    assert payload["mutation"] is False


def test_create_owner_wallet_requires_confirm_exit_6(cli, capsys):
    # Mutating command: dry-run (no --confirm) is refused with exit 6, no wallet created.
    rc = cli.main(
        [
            "create-owner-wallet", "--operator-token", _TOKEN,
            "--environment", "testnet", "--idempotency-key", "idem-cli-1",
        ]
    )
    assert rc == 6


def test_create_owner_wallet_blocked_in_smoke_mode_exit_7(cli, capsys, monkeypatch):
    monkeypatch.setenv("PURP_ONBOARDING_SMOKE", "true")
    rc = cli.main(
        [
            "create-owner-wallet", "--operator-token", _TOKEN,
            "--environment", "testnet", "--idempotency-key", "idem-cli-2",
            "--confirm", "--confirm-phrase", "CONFIRM-TESTNET-STAGING", "--approve",
        ]
    )
    assert rc == 7


def test_associate_owner_wallet_happy_path_with_phrase(cli, capsys):
    rc = cli.main(
        [
            "associate-owner-wallet",
            "--operator-token", _TOKEN,
            "--agent-id", "1",
            "--user-id", "7",
            "--wallet-address", "0xAbC0000000000000000000000000000000000123",
            "--privy-wallet-id", "clwallet0a1b2c3d4e5f6g7h8",
            "--privy-user-id", "cluser0a1b2c3d4e5f6g7h8i9",
            "--confirm",
            "--confirm-phrase", "CONFIRM-TESTNET-STAGING",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ACTIVE"
    assert payload["wallet_address_masked"] == "0xabc0…0123"


def test_service_owner_plan_read_only(cli, capsys):
    rc = cli.main(["service-owner-plan", "--operator-token", _TOKEN, "--environment", "testnet"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["principal_type"] == "SERVICE"
    assert payload["can_login"] is False
    assert payload["mutation"] is False


def test_create_service_owner_requires_confirm_exit_6(cli, capsys):
    rc = cli.main([
        "create-service-owner", "--operator-token", _TOKEN, "--environment", "testnet",
        "--idempotency-key", "svc-cli-1",
    ])
    assert rc == 6


def test_associate_server_wallet_requires_confirm_exit_6(cli, capsys):
    rc = cli.main([
        "associate-server-wallet", "--operator-token", _TOKEN, "--environment", "testnet",
        "--privy-wallet-id", "vbiny9l26yv62moct73vsxe6",
        "--wallet-address", "0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35",
        "--service-principal-id", "1", "--idempotency-key", "assoc-cli-1",
    ])
    assert rc == 6


def test_create_service_owner_requires_prepared_hash_exit_6(cli, capsys):
    rc = cli.main([
        "create-service-owner", "--operator-token", _TOKEN, "--environment", "testnet",
        "--idempotency-key", "svc-cli-h", "--confirm", "--confirm-phrase",
        "CONFIRM-TESTNET-STAGING", "--approve",
    ])
    assert rc == 6
    assert "prepared-command-hash" in capsys.readouterr().out


def test_associate_server_wallet_requires_expires_at_exit_6(cli, capsys):
    rc = cli.main([
        "associate-server-wallet", "--operator-token", _TOKEN, "--environment", "testnet",
        "--privy-wallet-id", "vbiny9l26yv62moct73vsxe6",
        "--wallet-address", "0xD32b2AEF6c3e61e28f91CC4D75140542607D7b35",
        "--service-principal-id", "1", "--idempotency-key", "assoc-cli-h",
        "--confirm", "--confirm-phrase", "CONFIRM-TESTNET-STAGING", "--approve",
        "--prepared-command-hash", "abc",
    ])
    assert rc == 6
    assert "expires-at" in capsys.readouterr().out
