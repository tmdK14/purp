"""Tests for the internal `purp-admin` CLI (`tools/purp_admin/`, Phase 6 WS2
Task 15).

The CLI package lives outside `apps/api` (at the repo root, `tools/`) so it
is never bundled with the deployed API image or the public SDK. It is not
normally on `sys.path` when running `apps/api`'s own test suite, so this
module inserts the repo root before importing it -- the simplest option
that keeps `tools/purp_admin` fully independent of `apps/api` packaging.

Run with: `cd apps/api && python -m pytest -q app/tests/test_purp_admin_cli.py`
"""
from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.purp_admin import credentials as credentials_mod
from tools.purp_admin import pkce as pkce_mod
from tools.purp_admin.client import AdminClient, ClientResponse, generate_idempotency_key
from tools.purp_admin.commands import controls as controls_mod
from tools.purp_admin.commands.login import LoginFailed, login as login_command
from tools.purp_admin.commands.logout import logout as logout_command
from tools.purp_admin.credentials import (
    CredentialStoreUnavailable,
    KeychainCredentialStore,
    MemoryCredentialStore,
    delete_credential,
    save_credential,
)
from tools.purp_admin.loopback import LOOPBACK_HOST, start_loopback_listener


# ---------------------------------------------------------------------------
# Loopback listener: 127.0.0.1-only, random port/state.
# ---------------------------------------------------------------------------


def test_login_starts_loopback_on_127_0_0_1_only():
    server = start_loopback_listener("admin/cli/callback")
    try:
        assert server.server_address[0] == "127.0.0.1"
        assert server.server_address[0] != "0.0.0.0"
        assert LOOPBACK_HOST == "127.0.0.1"
    finally:
        server.server_close()


def test_login_uses_random_port_and_random_state():
    server_a = start_loopback_listener("admin/cli/callback")
    port_a = server_a.port
    server_a.server_close()

    server_b = start_loopback_listener("admin/cli/callback")
    port_b = server_b.port
    server_b.server_close()

    # Neither port is a hardcoded/fixed value -- both came from OS-assigned
    # ephemeral ports (bind port 0).
    assert isinstance(port_a, int) and 1024 < port_a < 65536
    assert isinstance(port_b, int) and 1024 < port_b < 65536

    state_a = pkce_mod.generate_state()
    state_b = pkce_mod.generate_state()
    assert state_a != state_b
    assert len(state_a) >= 32


# ---------------------------------------------------------------------------
# PKCE S256.
# ---------------------------------------------------------------------------


def test_pkce_verifier_is_s256_and_never_logged(caplog):
    import base64
    import hashlib
    import logging

    caplog.set_level(logging.DEBUG)
    pair = pkce_mod.generate_pkce()
    assert pair.method == "S256"

    expected_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(pair.verifier.encode()).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert pair.challenge == expected_challenge
    assert pair.verifier != pair.challenge

    # The verifier must never appear in any log record emitted while
    # generating it.
    for record in caplog.records:
        assert pair.verifier not in record.getMessage()


# ---------------------------------------------------------------------------
# Credential storage: keychain-only, fail closed, one-shot memory mode.
# ---------------------------------------------------------------------------


def test_token_persisted_only_via_os_keychain(monkeypatch):
    calls = []

    class FakeKeyring:
        @staticmethod
        def set_password(service, principal, token):
            calls.append((service, principal, token))

    monkeypatch.setattr(credentials_mod, "_keyring_backend", lambda: FakeKeyring)

    store = save_credential("0xabc", "purp_adm_secret-token")
    assert isinstance(store, KeychainCredentialStore)
    assert calls == [(credentials_mod.SERVICE_NAME, "0xabc", "purp_adm_secret-token")]


def test_no_plaintext_fallback_when_keychain_unavailable(monkeypatch, tmp_path):
    class BrokenKeyring:
        @staticmethod
        def set_password(service, principal, token):
            raise RuntimeError("no backend available")

    monkeypatch.setattr(credentials_mod, "_keyring_backend", lambda: BrokenKeyring)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    with pytest.raises(CredentialStoreUnavailable):
        save_credential("0xabc", "purp_adm_secret-token")

    # Nothing was written to disk anywhere under the fake home directory.
    assert list(tmp_path.rglob("*")) == []


def test_one_shot_memory_only_mode_does_not_persist(monkeypatch):
    keyring_calls = []

    class FakeKeyring:
        @staticmethod
        def set_password(service, principal, token):
            keyring_calls.append((service, principal, token))

    monkeypatch.setattr(credentials_mod, "_keyring_backend", lambda: FakeKeyring)

    store = save_credential("0xabc", "purp_adm_secret-token", one_shot=True)
    assert isinstance(store, MemoryCredentialStore)
    assert store.is_persistent() is False
    assert store.load("0xabc") == "purp_adm_secret-token"
    assert keyring_calls == []  # OS keychain never touched in one-shot mode.


# ---------------------------------------------------------------------------
# Logout: deletes local credential AND revokes the server session.
# ---------------------------------------------------------------------------


def test_logout_deletes_local_credential_and_revokes_server_session():
    store = MemoryCredentialStore()
    store.save("0xabc", "purp_adm_secret-token")

    logout_calls = []

    class FakeClient:
        def logout(self):
            logout_calls.append("logout")

        def logout_all(self):
            logout_calls.append("logout_all")

    logout_command(principal="0xabc", client=FakeClient(), store=store)

    assert logout_calls == ["logout"]
    assert store.load("0xabc") is None


# ---------------------------------------------------------------------------
# Machine tokens never touch the human credential store.
# ---------------------------------------------------------------------------


def test_machine_token_never_written_to_human_credential_store(monkeypatch):
    keyring_calls = []

    class FakeKeyring:
        @staticmethod
        def set_password(service, principal, token):
            keyring_calls.append((service, principal, token))

    monkeypatch.setattr(credentials_mod, "_keyring_backend", lambda: FakeKeyring)

    # A machine-admin flow authenticates purely via the `machine_token`
    # constructor arg / X-Admin-Token header -- it never calls
    # `save_credential` at all.
    transport_calls = []

    def fake_transport(*, method, path, json_body, headers):
        transport_calls.append(headers)
        return ClientResponse(status_code=200, body={})

    client = AdminClient("http://127.0.0.1:8000", machine_token="ci-machine-secret", transport=fake_transport)
    client.logout()

    assert transport_calls[0] == {"X-Admin-Token": "ci-machine-secret"}
    assert keyring_calls == []


# ---------------------------------------------------------------------------
# State-changing commands: reason + confirm required.
# ---------------------------------------------------------------------------


def _fake_client(response=None):
    response = response or {"request_id": "req_1", "audit_event_id": "audit_1", "state": "done"}

    class FakeClient:
        def post_control(self, path, *, reason, confirm, expected_state=None, idempotency_key=None, extra_body=None):
            self.last_call = {
                "path": path,
                "reason": reason,
                "confirm": confirm,
                "expected_state": expected_state,
                "idempotency_key": idempotency_key,
                "extra_body": extra_body,
            }
            return response

    return FakeClient()


def _run(spec_name="agent_pause", **overrides):
    spec = controls_mod.CONTROL_SPECS[spec_name]
    client = overrides.pop("client", None) or _fake_client()
    kwargs = dict(
        client=client,
        spec=spec,
        path=spec.path(agent_id=1) if "{agent_id}" in spec.path_template else "/v1/admin/flags/paper-trading/disable",
        target="agent_id=1",
        principal="0xabc",
        environment="development",
        environment_flag=None,
        reason="incident 123",
        confirm=True,
        non_interactive=False,
        print_fn=lambda *_: None,
    )
    kwargs.update(overrides)
    return controls_mod.run_control_command(**kwargs)


def test_state_changing_command_requires_reason_and_confirm():
    with pytest.raises(controls_mod.UsageError):
        _run(reason="")
    with pytest.raises(controls_mod.UsageError):
        _run(reason="   ")


def test_non_interactive_requires_confirm_flag():
    with pytest.raises(controls_mod.UsageError):
        _run(confirm=False, non_interactive=True)

    # Interactive (not non-interactive) without --confirm prompts instead,
    # and an affirmative answer proceeds.
    result = _run(confirm=False, non_interactive=False, input_fn=lambda _: "y")
    assert result["request_id"] == "req_1"

    with pytest.raises(controls_mod.ConfirmationDeclined):
        _run(confirm=False, non_interactive=False, input_fn=lambda _: "n")


# ---------------------------------------------------------------------------
# Preview: target, change, environment, principal, always before confirm.
# ---------------------------------------------------------------------------


def test_preview_prints_target_change_environment_principal():
    printed = []
    _run(print_fn=printed.append)
    preview_text = printed[0]
    assert "Target: agent_id=1" in preview_text
    assert "Environment: development" in preview_text
    assert "Principal: 0xabc" in preview_text
    assert "Change:" in preview_text


# ---------------------------------------------------------------------------
# Production refusal.
# ---------------------------------------------------------------------------


def test_production_refused_without_explicit_production_flag():
    with pytest.raises(controls_mod.ProductionRefused):
        _run(environment="production", environment_flag=None)

    # Explicit --environment production authorizes it.
    result = _run(environment="production", environment_flag="production")
    assert result["request_id"] == "req_1"


# ---------------------------------------------------------------------------
# Irreversible commands are labelled.
# ---------------------------------------------------------------------------


def test_irreversible_commands_are_labelled():
    assert "key_revoke" in controls_mod.IRREVERSIBLE_ACTIONS
    assert "key_revoke_all" in controls_mod.IRREVERSIBLE_ACTIONS

    printed = []
    spec = controls_mod.CONTROL_SPECS["key_revoke"]
    controls_mod.run_control_command(
        client=_fake_client(),
        spec=spec,
        path=spec.path(agent_id=1, key_id=2),
        target="agent_id=1, key_id=2",
        principal="0xabc",
        environment="development",
        environment_flag=None,
        reason="compromised key",
        confirm=True,
        non_interactive=False,
        print_fn=printed.append,
    )
    assert any("IRREVERSIBLE" in line for line in printed)

    # A reversible control's preview never claims to be irreversible.
    printed_reversible = []
    _run(print_fn=printed_reversible.append)
    assert not any("IRREVERSIBLE" in line for line in printed_reversible)


# ---------------------------------------------------------------------------
# Output never contains tokens/secrets.
# ---------------------------------------------------------------------------


def test_output_never_contains_tokens_or_secrets():
    secret_token = "purp_adm_super-secret-value-should-never-print"
    response = {
        "request_id": "req_1",
        "audit_event_id": "audit_1",
        "state": "done",
        "admin_token": secret_token,
        "note": f"Bearer {secret_token}",
    }
    printed = []
    _run(client=_fake_client(response), json_output=True, print_fn=printed.append)
    combined = "\n".join(printed)
    assert secret_token not in combined
    assert "[REDACTED]" in combined


# ---------------------------------------------------------------------------
# JSON output includes request_id/audit_event_id/final state.
# ---------------------------------------------------------------------------


def test_json_output_includes_request_id_audit_event_id_final_state():
    response = {"request_id": "req_42", "audit_event_id": "audit_42", "agent_id": 1, "final_state": "paused"}
    printed = []
    _run(client=_fake_client(response), json_output=True, print_fn=printed.append)
    parsed = json.loads(printed[-1])
    assert parsed["request_id"] == "req_42"
    assert parsed["audit_event_id"] == "audit_42"
    assert parsed["final_state"] == "paused"


# ---------------------------------------------------------------------------
# Idempotency key: auto-generated and overridable.
# ---------------------------------------------------------------------------


def test_idempotency_key_auto_generated_and_overridable():
    key_a = generate_idempotency_key()
    key_b = generate_idempotency_key()
    assert key_a != key_b
    assert len(key_a) > 8

    client = _fake_client()
    _run(client=client)
    assert client.last_call["idempotency_key"] is not None
    assert client.last_call["idempotency_key"].startswith("purp-admin_")

    client2 = _fake_client()
    _run(client=client2, idempotency_key="my-custom-key")
    assert client2.last_call["idempotency_key"] == "my-custom-key"


# ---------------------------------------------------------------------------
# Login end-to-end orchestration (mocked HTTP + loopback callback).
# ---------------------------------------------------------------------------


def test_login_flow_persists_token_and_never_logs_secrets(monkeypatch):
    keyring_calls = []

    class FakeKeyring:
        @staticmethod
        def set_password(service, principal, token):
            keyring_calls.append((service, principal, token))

    monkeypatch.setattr(credentials_mod, "_keyring_backend", lambda: FakeKeyring)

    class FakeClient:
        def create_login_request(self, *, redirect_uri, state_hash, pkce_challenge):
            assert redirect_uri.startswith("http://127.0.0.1:")
            return {"request_id": "admlrq_1"}

        def exchange(self, *, request_id, code, code_verifier, state):
            assert request_id == "admlrq_1"
            assert code == "exchange-code"
            return {"admin_token": "purp_adm_final-token"}

    class FakeServer:
        def __init__(self):
            self.port = 54321
            self.redirect_uri = "http://127.0.0.1:54321/admin/cli/callback"

        def wait_for_callback(self):
            from tools.purp_admin.loopback import CallbackResult

            return CallbackResult(code="exchange-code")

        def server_close(self):
            pass

    monkeypatch.setattr(
        "tools.purp_admin.commands.login.start_loopback_listener", lambda callback_path: FakeServer()
    )

    printed = []
    token, store = login_command(
        base_url="http://127.0.0.1:8000",
        callback_path="admin/cli/callback",
        principal="0xabc",
        client=FakeClient(),
        browser_open=lambda url: None,
        print_fn=printed.append,
    )

    assert token == "purp_adm_final-token"
    assert keyring_calls == [(credentials_mod.SERVICE_NAME, "0xabc", "purp_adm_final-token")]
    assert not any("purp_adm_final-token" in line for line in printed)


# ---------------------------------------------------------------------------
# main()-level coverage: the tests above bypass `main()`/argparse entirely,
# which is exactly the gap that let a `logout` `AttributeError`, a mismatched
# default callback path, and a substring-sniffed environment check all ship.
# These drive the real CLI entry point end to end.
# ---------------------------------------------------------------------------


from tools.purp_admin import __main__ as cli_main  # noqa: E402


def test_logout_via_main_deletes_credential_and_revokes_server(monkeypatch):
    store = MemoryCredentialStore()
    store.save("0xabc", "purp_adm_secret-token")
    # `_load_token` (in `__main__.py`) and `delete_credential` (called by
    # `commands/logout.py` with `store=None`) each resolve their own
    # `KeychainCredentialStore` reference -- patch both bindings so neither
    # path ever touches the real OS keychain in this test.
    monkeypatch.setattr(cli_main, "KeychainCredentialStore", lambda: store)
    monkeypatch.setattr(credentials_mod, "KeychainCredentialStore", lambda: store)

    server_calls = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def logout(self):
            server_calls.append("logout")

    monkeypatch.setattr(cli_main, "AdminClient", FakeClient)

    # This must not raise AttributeError (logout's subparser never defined
    # --one-shot before the fix) and must complete both halves of logout.
    exit_code = cli_main.main(["logout", "--principal", "0xabc"])

    assert exit_code == 0
    assert server_calls == ["logout"]
    assert store.load("0xabc") is None


def test_login_default_callback_path_matches_server():
    # The CLI default MUST equal the server's default
    # (`app/config.py::admin_callback_path`) so a fresh `login` doesn't 400
    # on a mismatched redirect path.
    from app.config import settings

    parser = cli_main.build_parser()
    args = parser.parse_args(["login"])
    resolved_path = cli_main._callback_path(args)

    server_default = settings.admin_callback_path
    assert "/" + resolved_path.strip("/") == "/" + server_default.strip("/")


def test_state_changing_command_against_nonlocal_url_requires_explicit_environment(monkeypatch, capsys):
    exit_code = cli_main.main(
        [
            "agent",
            "pause",
            "1",
            "--base-url",
            "https://admin.purp.example.com",
            "--reason",
            "incident",
            "--confirm",
        ]
    )
    assert exit_code == 2
    captured = capsys.readouterr()
    assert "--environment" in captured.err


def test_production_requires_explicit_flag_and_confirm(monkeypatch, capsys):
    # Non-local target + --environment staging must NOT silence the refusal
    # for a target that could really be production -- but here we exercise
    # the production-specific gate directly: --environment production
    # without an explicit confirm still needs to go through the interactive
    # confirm/--non-interactive gate, and omitting --environment production
    # when the flag itself isn't "production" is refused outright.
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def post_control(self, path, *, reason, confirm, expected_state=None, idempotency_key=None, extra_body=None):
            return {"request_id": "req_1", "audit_event_id": "audit_1"}

    monkeypatch.setattr(cli_main, "AdminClient", FakeClient)

    exit_code = cli_main.main(
        [
            "agent",
            "pause",
            "1",
            "--base-url",
            "https://admin.purp.example.com",
            "--environment",
            "staging",
            "--reason",
            "incident",
            "--confirm",
        ]
    )
    assert exit_code == 0  # staging on a non-local URL is fine once declared explicitly.

    # production requires the explicit --environment production flag.
    exit_code = cli_main.main(
        [
            "agent",
            "pause",
            "1",
            "--base-url",
            "https://admin.purp.example.com",
            "--environment",
            "production",
            "--reason",
            "incident",
            "--non-interactive",
        ]
    )
    assert exit_code == 2
    captured = capsys.readouterr()
    assert "confirmation is required" in captured.err

    # production + explicit confirm succeeds.
    exit_code = cli_main.main(
        [
            "agent",
            "pause",
            "1",
            "--base-url",
            "https://admin.purp.example.com",
            "--environment",
            "production",
            "--reason",
            "incident",
            "--confirm",
        ]
    )
    assert exit_code == 0


def test_json_output_is_clean_single_document(monkeypatch, capsys):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def post_control(self, path, *, reason, confirm, expected_state=None, idempotency_key=None, extra_body=None):
            return {"request_id": "req_1", "audit_event_id": "audit_1", "final_state": "paused"}

    monkeypatch.setattr(cli_main, "AdminClient", FakeClient)

    exit_code = cli_main.main(
        [
            "agent",
            "pause",
            "1",
            "--base-url",
            "http://127.0.0.1:8000",
            "--reason",
            "incident",
            "--confirm",
            "--json",
        ]
    )
    assert exit_code == 0
    captured = capsys.readouterr()
    # stdout parses as exactly one JSON document.
    parsed = json.loads(captured.out.strip())
    assert isinstance(parsed, dict)
    # The human preview went to stderr, not stdout.
    assert "Target:" in captured.err
    assert "Target:" not in captured.out


def test_reconcile_sends_scope_in_body(monkeypatch):
    captured_bodies = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def post_control(self, path, *, reason, confirm, expected_state=None, idempotency_key=None, extra_body=None):
            captured_bodies.append(extra_body)
            return {"request_id": "req_1", "audit_event_id": "audit_1"}

    monkeypatch.setattr(cli_main, "AdminClient", FakeClient)

    exit_code = cli_main.main(
        [
            "reconcile",
            "--scope",
            "vault",
            "--vault-id",
            "42",
            "--base-url",
            "http://127.0.0.1:8000",
            "--reason",
            "incident",
            "--confirm",
        ]
    )

    assert exit_code == 0
    assert captured_bodies == [{"scope": "vault", "vault_id": 42}]
