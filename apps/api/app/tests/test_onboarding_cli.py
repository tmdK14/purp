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
    assert "staging-only" in capsys.readouterr().out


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
