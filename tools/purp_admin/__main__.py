"""``purp-admin`` -- internal CLI entry point.

    python -m purp_admin <command> [...args]

Builds the full command tree described in the Task 15 brief: ``login``,
``logout``, and the fourteen state-changing controls grouped under
``agent``, ``deposits``, ``vault``, ``key``, ``market``, ``paper-trading``,
``deposits-global``, ``withdrawals-global``, plus ``reconcile``.
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from .client import AdminClient
from .commands.controls import (
    CONTROL_SPECS,
    ConfirmationDeclined,
    ProductionRefused,
    UsageError,
    run_control_command,
)
from .commands.login import login as login_command
from .commands.logout import logout as logout_command
from .credentials import CredentialStoreUnavailable, KeychainCredentialStore, MemoryCredentialStore

DEFAULT_CALLBACK_PATH = "admin/cli/callback"


def _base_url(args: argparse.Namespace) -> str:
    return args.base_url or os.environ.get("PURP_ADMIN_BASE_URL", "http://127.0.0.1:8000")


def _principal(args: argparse.Namespace) -> str:
    return args.principal or os.environ.get("PURP_ADMIN_PRINCIPAL", "default")


def _resolve_environment(args: argparse.Namespace) -> tuple[str, str | None]:
    """Returns ``(resolved_environment, explicit_flag_value)``.

    The resolved environment defaults to inspecting the base URL; it is
    NEVER allowed to silently become "production" from a flag-less default
    -- only an explicit ``--environment production`` sets the flag value
    that authorizes acting against a production target.
    """
    base_url = _base_url(args)
    inferred = "production" if "prod" in base_url.lower() else "development"
    resolved = args.environment or inferred
    return resolved, args.environment


def _build_client(args: argparse.Namespace, *, token: str | None) -> AdminClient:
    machine_token = os.environ.get("PURP_ADMIN_MACHINE_TOKEN")
    return AdminClient(_base_url(args), token=token, machine_token=machine_token)


def _load_token(args: argparse.Namespace) -> str | None:
    if os.environ.get("PURP_ADMIN_MACHINE_TOKEN"):
        # Machine-token flow never reads/writes the human credential store.
        return None
    principal = _principal(args)
    store = MemoryCredentialStore() if args.one_shot else KeychainCredentialStore()
    try:
        return store.load(principal)
    except CredentialStoreUnavailable:
        return None


def _run_control(args: argparse.Namespace, action: str, ids: dict[str, Any]) -> int:
    spec = CONTROL_SPECS[action]
    client = _build_client(args, token=_load_token(args))
    environment, environment_flag = _resolve_environment(args)
    try:
        run_control_command(
            client,
            spec=spec,
            path=spec.path(**ids),
            target=", ".join(f"{k}={v}" for k, v in ids.items()) or "global",
            principal=_principal(args),
            environment=environment,
            environment_flag=environment_flag,
            reason=args.reason,
            confirm=bool(args.confirm),
            non_interactive=bool(args.non_interactive),
            idempotency_key=args.idempotency_key,
            json_output=bool(args.json),
        )
    except (UsageError, ProductionRefused, ConfirmationDeclined) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _add_common_control_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reason", required=True, help="Non-empty justification, recorded in the audit trail.")
    parser.add_argument("--confirm", "--yes", dest="confirm", action="store_true", help="Skip the interactive prompt.")
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Fail instead of prompting when --confirm/--yes is not also given (for CI).",
    )
    parser.add_argument("--idempotency-key", default=None, help="Override the auto-generated Idempotency-Key.")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output.")
    parser.add_argument(
        "--environment",
        default=None,
        choices=["development", "staging", "production"],
        help="Must be passed explicitly as 'production' to act against a production target.",
    )
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--principal", default=None)
    parser.add_argument("--one-shot", action="store_true", help="Use the memory-only credential store.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="purp-admin")
    sub = parser.add_subparsers(dest="command", required=True)

    login_parser = sub.add_parser("login", help="Log in via the loopback wallet-signature flow.")
    login_parser.add_argument("--base-url", default=None)
    login_parser.add_argument("--principal", default=None)
    login_parser.add_argument("--one-shot", action="store_true", help="Memory-only session; never persisted.")
    login_parser.add_argument("--callback-path", default=DEFAULT_CALLBACK_PATH)
    login_parser.set_defaults(handler=_handle_login)

    logout_parser = sub.add_parser("logout", help="Log out: delete the local credential and revoke the server session.")
    logout_parser.add_argument("--base-url", default=None)
    logout_parser.add_argument("--principal", default=None)
    logout_parser.add_argument("--all", dest="all_sessions", action="store_true", help="Revoke every session, not just this one.")
    logout_parser.set_defaults(handler=_handle_logout)

    def add_control(group: argparse.ArgumentParser | Any, name: str, action: str, id_fields: list[str]) -> None:
        cmd = group.add_parser(name)
        for field in id_fields:
            cmd.add_argument(field, type=int)
        _add_common_control_args(cmd)
        cmd.set_defaults(handler=_handle_control, action=action, id_fields=id_fields)

    agent = sub.add_parser("agent").add_subparsers(dest="subcommand", required=True)
    add_control(agent, "pause", "agent_pause", ["agent_id"])
    add_control(agent, "resume", "agent_resume", ["agent_id"])
    under_review = agent.add_parser("under-review").add_subparsers(dest="subsubcommand", required=True)
    add_control(under_review, "mark", "agent_under_review_mark", ["agent_id"])
    add_control(under_review, "clear", "agent_under_review_clear", ["agent_id"])

    deposits = sub.add_parser("deposits").add_subparsers(dest="subcommand", required=True)
    add_control(deposits, "open", "deposits_open", ["vault_id"])
    add_control(deposits, "close", "deposits_close", ["vault_id"])

    vault = sub.add_parser("vault").add_subparsers(dest="subcommand", required=True)
    close_only = vault.add_parser("close-only").add_subparsers(dest="subsubcommand", required=True)
    add_control(close_only, "set", "vault_close_only_set", ["vault_id"])
    add_control(close_only, "clear", "vault_close_only_clear", ["vault_id"])
    add_control(vault, "nav-recalculate", "vault_nav_recalculate", ["vault_id"])

    key = sub.add_parser("key").add_subparsers(dest="subcommand", required=True)
    add_control(key, "revoke", "key_revoke", ["agent_id", "key_id"])
    add_control(key, "revoke-all", "key_revoke_all", ["agent_id"])

    market = sub.add_parser("market").add_subparsers(dest="subcommand", required=True)
    add_control(market, "disable", "market_disable", ["market_id"])
    add_control(market, "enable", "market_enable", ["market_id"])

    paper_trading = sub.add_parser("paper-trading").add_subparsers(dest="subcommand", required=True)
    add_control(paper_trading, "disable", "paper_trading_disable", [])
    add_control(paper_trading, "enable", "paper_trading_enable", [])

    deposits_global = sub.add_parser("deposits-global").add_subparsers(dest="subcommand", required=True)
    add_control(deposits_global, "disable", "deposits_global_disable", [])
    add_control(deposits_global, "enable", "deposits_global_enable", [])

    withdrawals_global = sub.add_parser("withdrawals-global").add_subparsers(dest="subcommand", required=True)
    add_control(withdrawals_global, "disable", "withdrawals_global_disable", [])
    add_control(withdrawals_global, "enable", "withdrawals_global_enable", [])

    reconcile_cmd = sub.add_parser("reconcile")
    reconcile_cmd.add_argument("--scope", required=True)
    _add_common_control_args(reconcile_cmd)
    reconcile_cmd.set_defaults(handler=_handle_control, action="reconcile", id_fields=[])

    return parser


def _handle_login(args: argparse.Namespace) -> int:
    client = _build_client(args, token=None)
    try:
        login_command(
            base_url=_base_url(args),
            callback_path=args.callback_path,
            principal=_principal(args),
            client=client,
            one_shot=bool(args.one_shot),
        )
    except CredentialStoreUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _handle_logout(args: argparse.Namespace) -> int:
    client = _build_client(args, token=_load_token(args))
    logout_command(principal=_principal(args), client=client, all_sessions=bool(args.all_sessions))
    return 0


def _handle_control(args: argparse.Namespace) -> int:
    ids = {field: getattr(args, field) for field in args.id_fields}
    return _run_control(args, args.action, ids)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
