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
from urllib.parse import urlsplit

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
from .commands.backup import run_backup_create, run_backup_verify
from .commands.restore import run_restore_verify_cmd
from .commands.recovery import run_recovery_report_cmd
from .credentials import CredentialStoreUnavailable, KeychainCredentialStore, MemoryCredentialStore

# Must match the server's default (`app/config.py::admin_callback_path`)
# exactly, so a fresh `login` succeeds out of the box instead of the server
# 400-ing a mismatched redirect path. `loopback.py` normalizes the leading
# slash, so the leading "/" here is cosmetic but kept for clarity/parity
# with the server-side setting.
DEFAULT_CALLBACK_PATH = "/purp-admin/callback"

# Hostnames that are treated as an obvious local/dev target -- anything else
# is an "unknown" target and, per the owner's fail-closed requirement, a
# state-changing command against it REQUIRES an explicit `--environment`.
_LOCAL_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def _base_url(args: argparse.Namespace) -> str:
    return args.base_url or os.environ.get("PURP_ADMIN_BASE_URL", "http://127.0.0.1:8000")


def _principal(args: argparse.Namespace) -> str:
    return args.principal or os.environ.get("PURP_ADMIN_PRINCIPAL", "default")


def _is_local_target(base_url: str) -> bool:
    hostname = urlsplit(base_url).hostname or ""
    return hostname.lower() in _LOCAL_HOSTNAMES


def _resolve_environment(args: argparse.Namespace) -> tuple[str, str | None]:
    """Returns ``(resolved_environment, explicit_flag_value)``.

    FAIL CLOSED: the environment is only ever inferred (as "development")
    when the target base URL is an obvious loopback/localhost dev target.
    For any other target, the operator MUST pass an explicit
    ``--environment`` value -- there is no substring-sniffing of the base
    URL to guess "production" (and thus also no way for a flag-less
    ``--environment staging`` default to silently downgrade a real
    production target). ``--environment production`` still additionally
    requires the explicit flag to match at the call site
    (``run_control_command``'s ``ProductionRefused`` check) plus
    confirmation, exactly as before.
    """
    base_url = _base_url(args)
    explicit = args.environment
    if explicit is None:
        if _is_local_target(base_url):
            return "development", None
        raise UsageError(
            f"refusing to run a state-changing command against a non-local "
            f"target ({base_url!r}) without an explicit --environment flag; "
            "pass --environment development|staging|production to declare "
            "the target's environment"
        )
    return explicit, explicit


def _build_client(args: argparse.Namespace, *, token: str | None) -> AdminClient:
    machine_token = os.environ.get("PURP_ADMIN_MACHINE_TOKEN")
    return AdminClient(_base_url(args), token=token, machine_token=machine_token)


def _load_token(args: argparse.Namespace) -> str | None:
    if os.environ.get("PURP_ADMIN_MACHINE_TOKEN"):
        # Machine-token flow never reads/writes the human credential store.
        return None
    principal = _principal(args)
    # `getattr(..., "one_shot", False)` -- robust for every subcommand,
    # including ones (like `logout`) that never define `--one-shot` at all,
    # so this never raises AttributeError.
    one_shot = bool(getattr(args, "one_shot", False))
    store = MemoryCredentialStore() if one_shot else KeychainCredentialStore()
    try:
        return store.load(principal)
    except CredentialStoreUnavailable:
        return None


def _run_control(
    args: argparse.Namespace,
    action: str,
    ids: dict[str, Any],
    *,
    extra_body: dict[str, Any] | None = None,
    target_override: str | None = None,
) -> int:
    spec = CONTROL_SPECS[action]
    try:
        environment, environment_flag = _resolve_environment(args)
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    client = _build_client(args, token=_load_token(args))
    try:
        run_control_command(
            client,
            spec=spec,
            path=spec.path(**ids),
            target=target_override or (", ".join(f"{k}={v}" for k, v in ids.items()) or "global"),
            principal=_principal(args),
            environment=environment,
            environment_flag=environment_flag,
            reason=args.reason,
            confirm=bool(args.confirm),
            non_interactive=bool(args.non_interactive),
            idempotency_key=args.idempotency_key,
            json_output=bool(args.json),
            extra_body=extra_body,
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
    logout_parser.add_argument(
        "--one-shot",
        action="store_true",
        help="Use the memory-only credential store (matches a --one-shot login in the same process).",
    )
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
    reconcile_cmd.add_argument(
        "--scope",
        required=True,
        choices=["vault", "agent", "market", "accounting-period", "global"],
    )
    # Per the server's discriminated `ReconciliationRunRequest` union
    # (`app/v1/reconciliation_diagnostics.py`), every non-"global" scope
    # requires exactly one matching target field -- forwarded in the request
    # body by `_reconcile_extra_body` below, never silently dropped.
    reconcile_cmd.add_argument("--vault-id", type=int, default=None)
    reconcile_cmd.add_argument("--agent-id", type=int, default=None)
    reconcile_cmd.add_argument("--market-id", type=int, default=None)
    reconcile_cmd.add_argument("--period-key", default=None)
    reconcile_cmd.add_argument(
        "--checks",
        nargs="*",
        default=None,
        help="Subset of diagnostic checks to run (default: server's full set).",
    )
    _add_common_control_args(reconcile_cmd)
    reconcile_cmd.set_defaults(handler=_handle_reconcile, action="reconcile")

    # ------------------------------------------------------------------
    # WS4: local direct-execution commands (backup / restore / recovery).
    # These do NOT call the API -- they operate on a database directly and
    # are CLI-only (never exposed via the SDK or browser UI). They use their
    # own flags, not the HTTP `_add_common_control_args` set.
    # ------------------------------------------------------------------
    backup = sub.add_parser("backup", help="Local PostgreSQL logical backups.").add_subparsers(
        dest="subcommand", required=True
    )
    b_create = backup.add_parser("create", help="Build (and optionally run) a pg_dump backup.")
    b_create.add_argument("--database-url", default=None, help="Source DB URL (default: configured).")
    b_create.add_argument("--kind", choices=["full", "schema", "data"], default="full")
    b_create.add_argument("--output-dir", default=None, help="Backup dir (default: PURP_BACKUP_DIR).")
    b_create.add_argument("--reason", required=True)
    b_create.add_argument("--environment", default=None, choices=["development", "staging", "production"])
    b_create.add_argument("--confirm", "--yes", dest="confirm", action="store_true")
    b_create.add_argument("--execute", action="store_true", help="Actually run pg_dump (else dry-run argv).")
    b_create.add_argument("--json", action="store_true")
    b_create.set_defaults(handler=run_backup_create)

    b_verify = backup.add_parser("verify", help="Verify a dump against its checksum/metadata sidecar.")
    b_verify.add_argument("--dump", required=True)
    b_verify.add_argument("--meta", default=None, help="Sidecar path (default: <dump>.meta.json).")
    b_verify.add_argument("--json", action="store_true")
    b_verify.set_defaults(handler=run_backup_verify)

    restore = sub.add_parser("restore", help="Restore-into-isolated-DB verification.").add_subparsers(
        dest="subcommand", required=True
    )
    r_verify = restore.add_parser("verify", help="Restore into an isolated DB and run the verify chain.")
    r_verify.add_argument("--dump", required=True)
    r_verify.add_argument("--meta", default=None)
    r_verify.add_argument("--target-url", required=True, help="Isolated restore target (never the live DB).")
    r_verify.add_argument("--reason", required=True)
    r_verify.add_argument("--environment", default=None, choices=["development", "staging", "production"])
    r_verify.add_argument("--confirm", "--yes", dest="confirm", action="store_true")
    r_verify.add_argument("--force-empty", action="store_true", help="Allow a non-marker-named Postgres target.")
    r_verify.add_argument("--skip-restore-exec", action="store_true",
                          help="Do not run pg_restore; target is already populated (e.g. SQLite drill).")
    r_verify.add_argument("--json", action="store_true")
    r_verify.set_defaults(handler=run_restore_verify_cmd)

    recovery = sub.add_parser("recovery", help="Read-only recovery integrity report.").add_subparsers(
        dest="subcommand", required=True
    )
    rec_report = recovery.add_parser("report", help="Run the integrity suite and emit a report.")
    rec_report.add_argument("--database-url", default=None)
    rec_report.add_argument("--environment", default=None, choices=["development", "staging", "production"])
    rec_report.add_argument("--confirm", "--yes", dest="confirm", action="store_true")
    rec_report.add_argument("--full", action="store_true", help="Un-redacted report (requires --output).")
    rec_report.add_argument("--output", default=None, help="Write the report to this file.")
    rec_report.add_argument("--json", action="store_true")
    rec_report.set_defaults(handler=run_recovery_report_cmd)

    return parser


def _callback_path(args: argparse.Namespace) -> str:
    return (
        args.callback_path
        or os.environ.get("PURP_ADMIN_CALLBACK_PATH")
        or DEFAULT_CALLBACK_PATH
    )


def _handle_login(args: argparse.Namespace) -> int:
    client = _build_client(args, token=None)
    try:
        login_command(
            base_url=_base_url(args),
            callback_path=_callback_path(args),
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


# Maps `--scope` to the (single, required) matching request-body target
# field, per the server's discriminated `ReconciliationRunRequest` union.
_RECONCILE_SCOPE_FIELDS: dict[str, str] = {
    "vault": "vault_id",
    "agent": "agent_id",
    "market": "market_id",
    "accounting-period": "period_key",
}


def _reconcile_extra_body(args: argparse.Namespace) -> dict[str, Any]:
    """Builds the ``scope`` (+ matching target id, + optional ``checks``)
    fields the server's discriminated reconciliation-run schema requires --
    these were previously collected by argparse but never forwarded.
    """
    scope = args.scope
    body: dict[str, Any] = {"scope": scope}
    field = _RECONCILE_SCOPE_FIELDS.get(scope)
    if field is not None:
        value = getattr(args, field)
        if value is None:
            raise UsageError(f"--{field.replace('_', '-')} is required when --scope {scope} is given")
        body[field] = value
    if args.checks:
        body["checks"] = args.checks
    return body


def _handle_reconcile(args: argparse.Namespace) -> int:
    try:
        extra_body = _reconcile_extra_body(args)
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    target = ", ".join(f"{k}={v}" for k, v in extra_body.items() if k != "checks") or "global"
    return _run_control(args, "reconcile", {}, extra_body=extra_body, target_override=target)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
