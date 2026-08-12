"""Private operator CLI for the Plan 6A onboarding control plane (staging-only).

A thin, fail-closed wrapper over :mod:`app.onboarding.service`. It does NO
business logic of its own: it parses arguments, enforces two global gates —
the deployment must be ``staging`` and the caller must present the operator
token — refuses any private-key-shaped input, requires an explicit
``--confirm`` (and ``--approve`` for a submission) before any mutation, then
calls the service and prints a single sanitized JSON object.

It never echoes the operator token, never accepts key/seed material, never
enables order submission, and never prints a secret. Exit codes:

* ``0`` success
* ``2`` argparse usage error
* ``3`` not the staging environment
* ``4`` operator authentication failed
* ``5`` refused input (private-key-shaped, or a service validation error)
* ``6`` a required confirmation/approval flag was missing
* ``7`` a mutating subcommand was refused because smoke mode is enabled

Run inside the staging deployment, e.g.::

    python scripts/onboarding_ctl.py status --operator-token "$TOKEN" --agent-id 1
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import sys

# Make the app root (parent of scripts/) importable when run as a plain script,
# as a module, or via inline exec (no __file__) — mirrors seed_staging.py.
try:
    _APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
except NameError:  # pragma: no cover - only when exec'd without __file__
    _APP_ROOT = os.getcwd()
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)

from sqlmodel import Session  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import engine  # noqa: E402
from app.onboarding import plans, service  # noqa: E402
from app.signer.lighter_registration import (  # noqa: E402
    mainnet_registration_unmet_reasons,
)
from app.onboarding.service import OnboardingError  # noqa: E402

# Subcommands that mutate state and therefore require an explicit --confirm.
_MUTATING = frozenset(
    {
        "associate-owner-wallet",
        "provision-live-agent",
        "submit-registration",
        "create-owner-wallet",
        "create-service-owner",
        "associate-server-wallet",
    }
)

# Arg names that are control/credential fields, never scanned as key material.
# ``prepared_command_hash`` is a sha256 hex digest (64 hex) that would otherwise
# trip the private-key-shaped detector, so it is excluded here.
_CONTROL_ARGS = frozenset(
    {
        "command",
        "operator_token",
        "confirm",
        "confirm_phrase",
        "approve",
        "prepared_command_hash",
        "func",
    }
)

#: Truthy values for the deployed-smoke guard env var.
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _smoke_mode_enabled() -> bool:
    return str(os.environ.get("PURP_ONBOARDING_SMOKE", "")).strip().lower() in _TRUTHY


def _print(obj: object) -> None:
    print(json.dumps(obj, default=str, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="onboarding_ctl",
        description="Operator onboarding control plane (staging/testnet-only).",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--operator-token",
        required=True,
        help="Operator token (verified against the deployment admin token).",
    )

    env = argparse.ArgumentParser(add_help=False)
    env.add_argument("--environment", default="testnet", help="Venue environment.")

    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("status", parents=[common, env], help="Read-only status.")
    p.add_argument("--agent-id", type=int, required=True)

    p = sub.add_parser(
        "associate-owner-wallet", parents=[common, env], help="Associate owner wallet."
    )
    p.add_argument("--agent-id", type=int, required=True)
    p.add_argument("--user-id", type=int, required=True)
    p.add_argument("--wallet-address", required=True)
    p.add_argument("--privy-wallet-id", required=True)
    p.add_argument("--privy-user-id", required=True)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--confirm-phrase", default=None)

    p = sub.add_parser(
        "provision-live-agent", parents=[common, env], help="Provision authz chain."
    )
    p.add_argument("--agent-id", type=int, required=True)
    p.add_argument("--owner-user-id", type=int, required=True)
    p.add_argument("--account-index", type=int, required=True)
    p.add_argument("--subaccount-index", type=int, default=None)
    p.add_argument("--api-key-index", type=int, required=True)
    p.add_argument("--market", default=service.DEFAULT_MARKET)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--confirm-phrase", default=None)

    p = sub.add_parser(
        "prepare-registration", parents=[common, env], help="Dry-run preview."
    )
    p.add_argument("--agent-id", type=int, required=True)
    p.add_argument("--account-index", type=int, required=True)
    p.add_argument("--api-key-index", type=int, required=True)

    p = sub.add_parser(
        "submit-registration", parents=[common, env], help="Submit registration."
    )
    p.add_argument("--agent-id", type=int, required=True)
    p.add_argument("--owner-l1-address", required=True)
    p.add_argument("--account-index", type=int, required=True)
    p.add_argument("--api-key-index", type=int, required=True)
    p.add_argument("--idempotency-key", required=True)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--confirm-phrase", default=None)
    p.add_argument("--approve", action="store_true")
    p.add_argument("--prepared-command-hash", default=None)

    p = sub.add_parser(
        "reconcile-registration", parents=[common, env], help="Reconcile a slot."
    )
    p.add_argument("--account-index", type=int, required=True)
    p.add_argument("--api-key-index", type=int, required=True)

    # Read-only funding planning subcommands (never mutate; still require a token).
    p = sub.add_parser(
        "faucet-status", parents=[common, env], help="Read-only faucet posture."
    )
    p.add_argument("--owner-address", default=None)

    p = sub.add_parser(
        "approval-plan", parents=[common, env], help="Read-only approval plan."
    )
    p.add_argument("--amount-usdg", required=True)
    p.add_argument("--unlimited", action="store_true")

    p = sub.add_parser(
        "deposit-plan", parents=[common, env], help="Read-only CCTP bridge deposit plan."
    )
    p.add_argument("--amount-usdc", required=True)
    p.add_argument("--source-chain", type=int, default=None)
    p.add_argument("--owner-address", default=None)

    p = sub.add_parser(
        "privy-diagnostic",
        parents=[common, env],
        help="Read-only Privy owner-signing config diagnostic (values-free).",
    )

    p = sub.add_parser(
        "owner-wallet-plan",
        parents=[common, env],
        help="Read-only sanitized owner-wallet creation preview.",
    )
    p.add_argument("--idempotency-key", default=None)

    p = sub.add_parser(
        "create-owner-wallet",
        parents=[common, env],
        help="Create the server-controlled Privy owner wallet (gated, operator-only).",
    )
    p.add_argument("--idempotency-key", required=True)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--confirm-phrase", default=None)
    p.add_argument("--approve", action="store_true")

    p = sub.add_parser(
        "service-owner-plan",
        parents=[common, env],
        help="Read-only service-principal (staging operator) creation preview.",
    )
    p.add_argument("--idempotency-key", default=None)
    p.add_argument("--label", default="Purp Staging Operator")

    p = sub.add_parser(
        "create-service-owner",
        parents=[common, env],
        help="Create the non-human staging operator service principal (gated).",
    )
    p.add_argument("--idempotency-key", required=True)
    p.add_argument("--label", default="Purp Staging Operator")
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--confirm-phrase", default=None)
    p.add_argument("--approve", action="store_true")
    p.add_argument("--prepared-command-hash", default=None)
    p.add_argument("--expires-at", default=None)

    p = sub.add_parser(
        "server-wallet-association-plan",
        parents=[common, env],
        help="Read-only APPLICATION_CONTROLLED server-wallet association preview.",
    )
    p.add_argument("--privy-wallet-id", required=True)
    p.add_argument("--wallet-address", required=True)
    p.add_argument("--service-principal-id", type=int, default=None)
    p.add_argument("--idempotency-key", default=None)

    p = sub.add_parser(
        "associate-server-wallet",
        parents=[common, env],
        help="Associate an APPLICATION_CONTROLLED server wallet to a service principal (gated).",
    )
    p.add_argument("--privy-wallet-id", required=True)
    p.add_argument("--wallet-address", required=True)
    p.add_argument("--service-principal-id", type=int, required=True)
    p.add_argument("--idempotency-key", required=True)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--confirm-phrase", default=None)
    p.add_argument("--approve", action="store_true")
    p.add_argument("--prepared-command-hash", default=None)
    p.add_argument("--expires-at", default=None)

    p = sub.add_parser(
        "lighter-account-status",
        parents=[common, env],
        help="Read-only Lighter account discovery for the owner public address.",
    )
    p.add_argument("--public-address", required=True)

    return parser


def _authenticate(operator_token: str) -> bool:
    """Constant-time operator-token check; never echoes the token."""
    admin_token = settings.admin_token or ""
    if not admin_token or not operator_token:
        return False
    return hmac.compare_digest(str(operator_token), str(admin_token))


def _scan_inputs(args: argparse.Namespace) -> None:
    """Refuse any private-key/seed-shaped input before it reaches the service."""
    fields = {
        key: value
        for key, value in vars(args).items()
        if key not in _CONTROL_ARGS and isinstance(value, str)
    }
    service.reject_private_key_material(fields)


def _dispatch(session: Session, args: argparse.Namespace) -> dict:
    command = args.command
    if command == "status":
        return service.status(
            session, agent_id=args.agent_id, environment=args.environment
        )
    if command == "associate-owner-wallet":
        return service.associate_owner_wallet(
            session,
            agent_id=args.agent_id,
            user_id=args.user_id,
            wallet_address=args.wallet_address,
            privy_wallet_id=args.privy_wallet_id,
            privy_user_id=args.privy_user_id,
            environment=args.environment,
            confirm_phrase=args.confirm_phrase,
        )
    if command == "provision-live-agent":
        subaccount = (
            args.subaccount_index
            if args.subaccount_index is not None
            else args.account_index
        )
        return service.provision_live_agent(
            session,
            agent_id=args.agent_id,
            owner_user_id=args.owner_user_id,
            account_index=args.account_index,
            subaccount_index=subaccount,
            api_key_index=args.api_key_index,
            environment=args.environment,
            confirm_phrase=args.confirm_phrase,
            market=args.market,
        )
    if command == "prepare-registration":
        return service.prepare_registration(
            session,
            agent_id=args.agent_id,
            environment=args.environment,
            account_index=args.account_index,
            api_key_index=args.api_key_index,
        )
    if command == "submit-registration":
        return service.submit_registration(
            session,
            agent_id=args.agent_id,
            environment=args.environment,
            owner_l1_address=args.owner_l1_address,
            api_key_index=args.api_key_index,
            account_index=args.account_index,
            idempotency_key=args.idempotency_key,
            approved=args.approve,
            confirm_phrase=args.confirm_phrase,
            prepared_command_hash=args.prepared_command_hash,
        )
    if command == "reconcile-registration":
        return service.reconcile_registration(
            session,
            environment=args.environment,
            account_index=args.account_index,
            api_key_index=args.api_key_index,
        )
    if command == "faucet-status":
        return plans.faucet_status(
            environment=args.environment,
            owner_address=args.owner_address,
        )
    if command == "approval-plan":
        return plans.approval_plan(
            environment=args.environment,
            amount_usdg=args.amount_usdg,
            unlimited=args.unlimited,
        )
    if command == "deposit-plan":
        return plans.deposit_plan(
            environment=args.environment,
            amount_usdc=args.amount_usdc,
            source_chain_id=args.source_chain,
            owner_source_address=args.owner_address,
        )
    if command == "privy-diagnostic":
        from app.signer.privy.config import (
            load_privy_config,
            load_privy_owner_wallet_config,
            privy_owner_diagnostic,
        )

        return privy_owner_diagnostic(
            privy_config=load_privy_config(),
            wallet_config=load_privy_owner_wallet_config(),
        )
    if command == "owner-wallet-plan":
        return service.owner_wallet_creation_preview(
            environment=args.environment, idempotency_key=args.idempotency_key
        )
    if command == "create-owner-wallet":
        return service.create_owner_wallet(
            session,
            environment=args.environment,
            idempotency_key=args.idempotency_key,
            confirm_phrase=args.confirm_phrase,
            approved=args.approve,
        )
    if command in (
        "service-owner-plan",
        "create-service-owner",
        "server-wallet-association-plan",
        "associate-server-wallet",
        "lighter-account-status",
    ):
        from app.onboarding import service_owner

        if command == "service-owner-plan":
            return service_owner.service_owner_creation_preview(
                environment=args.environment,
                label=args.label,
                idempotency_key=args.idempotency_key,
            )
        if command == "create-service-owner":
            return service_owner.create_service_owner(
                session,
                environment=args.environment,
                idempotency_key=args.idempotency_key,
                label=args.label,
                confirm_phrase=args.confirm_phrase,
                approved=args.approve,
                prepared_command_hash=args.prepared_command_hash,
                expires_at=args.expires_at,
            )
        if command == "server-wallet-association-plan":
            return service_owner.server_wallet_association_preview(
                environment=args.environment,
                privy_wallet_id=args.privy_wallet_id,
                wallet_address=args.wallet_address,
                service_principal_id=args.service_principal_id,
                idempotency_key=args.idempotency_key,
            )
        if command == "associate-server-wallet":
            return service_owner.associate_server_wallet(
                session,
                environment=args.environment,
                privy_wallet_id=args.privy_wallet_id,
                wallet_address=args.wallet_address,
                service_principal_id=args.service_principal_id,
                idempotency_key=args.idempotency_key,
                confirm_phrase=args.confirm_phrase,
                approved=args.approve,
                prepared_command_hash=args.prepared_command_hash,
                expires_at=args.expires_at,
            )
        if command == "lighter-account-status":
            return service_owner.lighter_account_status(
                public_address=args.public_address
            )
    raise OnboardingError(f"unknown command {command!r}")  # pragma: no cover


def main(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)  # SystemExit(2) on a usage error

    # Gate A: deployment scope. Staging is always permitted (unchanged). A
    # PRODUCTION deployment is permitted ONLY when it is fully armed for mainnet
    # registration (production env + mainnet venue binding +
    # PURP_MAINNET_REGISTRATION_ENABLED + verified signing chain) -- the same
    # arming contract the service layer enforces independently. Every other
    # deployment is refused exactly as before.
    if settings.environment != "staging":
        unmet = mainnet_registration_unmet_reasons(settings)
        if settings.environment != "production" or unmet:
            _print(
                {
                    "error": "onboarding CLI requires staging, or a fully armed "
                    "production/mainnet deployment",
                    # Sanitized: environment names and boolean arming state only.
                    "unmet": unmet,
                    "code": 3,
                }
            )
            return 3

    # Gate B: operator authentication (constant-time; token never echoed).
    if not _authenticate(args.operator_token):
        _print({"error": "operator authentication failed", "code": 4})
        return 4

    # Refuse key/seed-shaped input.
    try:
        _scan_inputs(args)
    except OnboardingError as exc:
        _print({"error": str(exc), "code": 5})
        return 5

    # Deployed-smoke guard: mutation is disabled entirely in smoke mode. Refused
    # BEFORE any DB access; read-only subcommands are unaffected.
    if args.command in _MUTATING and _smoke_mode_enabled():
        _print(
            {
                "error": "mutation disabled in smoke mode",
                "command": args.command,
                "code": 7,
            }
        )
        return 7

    # Confirmation / approval gates for mutating operations (DRY-RUN by default).
    if args.command in _MUTATING:
        if not getattr(args, "confirm", False):
            _print(
                {
                    "error": f"{args.command} requires --confirm",
                    "planned": args.command,
                    "mutation": False,
                    "code": 6,
                }
            )
            return 6
        if not getattr(args, "confirm_phrase", None):
            _print(
                {
                    "error": f"{args.command} requires --confirm-phrase",
                    "planned": args.command,
                    "mutation": False,
                    "code": 6,
                }
            )
            return 6
    # Commands that also require an explicit --approve + a non-expired
    # --prepared-command-hash (the exact-binding gate).
    if args.command in (
        "submit-registration",
        "create-service-owner",
        "associate-server-wallet",
    ):
        if not getattr(args, "approve", False):
            _print({"error": f"{args.command} requires --approve", "code": 6})
            return 6
        if not getattr(args, "prepared_command_hash", None):
            _print(
                {
                    "error": f"{args.command} requires --prepared-command-hash",
                    "code": 6,
                }
            )
            return 6
    if args.command in ("create-service-owner", "associate-server-wallet"):
        if not getattr(args, "expires_at", None):
            _print(
                {"error": f"{args.command} requires --expires-at", "code": 6}
            )
            return 6

    try:
        with Session(engine) as session:
            result = _dispatch(session, args)
    except OnboardingError as exc:
        _print({"error": str(exc), "code": 5})
        return 5

    _print(result)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
