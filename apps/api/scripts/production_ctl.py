"""Production operator CLI (Plan 7, Phase 1) — read-only + gated.

Subcommands:
  production-readiness                 read-only readiness report (PASS/FAIL/UNKNOWN)
  production-emergency-stop-status     read-only current emergency-stop state
  activate-production-emergency-stop   operator-gated; emits a sanitized audit
                                       event + the durable operator action
  clear-production-emergency-stop-plan operator-gated PLAN only (prepared-command
                                       hash + expiry + idempotency + prod phrase);
                                       performs NO mutation

Never prints a secret. No public HTTP surface. The durable, cross-service,
restart-fail-closed switch is PURP_EMERGENCY_STOP_ENABLED (an operator dashboard
action) — this CLI arms, audits, and plans around it; it does not itself flip a
production secret.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
import time

PROD_CONFIRM_PHRASE = "CONFIRM-PRODUCTION-MAINNET"


def _settings():
    from app.config import settings
    return settings


def _cmd_readiness(args) -> int:
    from app.ops.production_readiness import (
        build_production_checks,
        format_report,
        overall_ready,
    )

    checks = build_production_checks(_settings(), observations=None)
    print(format_report(checks))
    # Read-only command: exit 0 always (report is the product); NOT-READY is
    # expected until onboarding completes.
    return 0 if overall_ready(checks) else 0


def _emergency_state():
    from app.trading.halt.production_emergency_stop import evaluate_emergency_stop
    s = _settings()
    return evaluate_emergency_stop(
        enabled=bool(getattr(s, "emergency_stop_enabled", False)),
        environment=s.lighter_environment,
    )


def _cmd_stop_status(args) -> int:
    from app.trading.halt.production_emergency_stop import sanitized_audit_event
    state = _emergency_state()
    print(json.dumps(sanitized_audit_event(state, actor="cli", action="status"), indent=2))
    return 0


def _cmd_activate(args) -> int:
    from app.trading.halt.production_emergency_stop import sanitized_audit_event
    if args.confirm_phrase != PROD_CONFIRM_PHRASE:
        print(f"refused: --confirm-phrase must be {PROD_CONFIRM_PHRASE!r}", file=sys.stderr)
        return 2
    if not args.approve:
        print("refused: --approve required", file=sys.stderr)
        return 2
    state = _emergency_state()
    event = sanitized_audit_event(state, actor=args.actor or "operator", action="activate")
    print(json.dumps(event, indent=2))
    # The durable, cross-service activation is an operator dashboard action:
    print(
        "OPERATOR ACTION (durable, fail-closed after restart): set "
        "PURP_EMERGENCY_STOP_ENABLED=true on API, worker AND signer, then redeploy.",
        file=sys.stderr,
    )
    return 0


def _cmd_clear_plan(args) -> int:
    """Emit a gated clear PLAN only — NO mutation is performed here."""
    if args.confirm_phrase != PROD_CONFIRM_PHRASE:
        print(f"refused: --confirm-phrase must be {PROD_CONFIRM_PHRASE!r}", file=sys.stderr)
        return 2
    if not args.idempotency_key:
        print("refused: --idempotency-key required", file=sys.stderr)
        return 2
    expires_at = int(time.time()) + 300
    intent = {
        "action": "clear_production_emergency_stop",
        "environment": _settings().lighter_environment,
        "idempotency_key": args.idempotency_key,
        "confirm_phrase": PROD_CONFIRM_PHRASE,
        "expires_at": expires_at,
    }
    canonical = json.dumps(intent, sort_keys=True, separators=(",", ":")).encode()
    prepared_command_hash = hashlib.sha256(canonical).hexdigest()
    plan = {
        **intent,
        "prepared_command_hash": prepared_command_hash,
        "mutation": False,
        "note": (
            "PLAN ONLY. No mutation performed. Clearing the stop is an operator "
            "action (unset PURP_EMERGENCY_STOP_ENABLED) that must re-present this "
            "prepared_command_hash, a matching idempotency key, and the production "
            "confirmation phrase before expiry."
        ),
    }
    print(json.dumps(plan, indent=2))
    return 0


def _cmd_launch_readiness(args) -> int:
    from app.ops.launch_readiness import (
        blocking_gates,
        build_launch_gates,
        format_launch_report,
        launch_overall_ready,
        launch_totals,
        unresolved_gates,
    )

    # Read-only, config-level aggregate (no DB session here; the DB-backed
    # platform-risk gates are available via GET /v1/admin/launch-readiness).
    checks = build_launch_gates(_settings(), session=None, observations=None)
    print(format_launch_report(checks))
    totals = launch_totals(checks)
    print(
        "LAUNCH: "
        + ("READY" if launch_overall_ready(checks) else "NOT-READY")
        + f"  (PASS={totals['PASS']} FAIL={totals['FAIL']} UNKNOWN={totals['UNKNOWN']})"
    )
    blocking = blocking_gates(checks)
    unresolved = unresolved_gates(checks)
    if blocking:
        print("BLOCKING: " + ", ".join(blocking))
    if unresolved:
        print("UNRESOLVED: " + ", ".join(unresolved))
    # Read-only command: report is the product; NOT-READY is expected pre-launch.
    return 0


def _cmd_release_gate(args) -> int:
    from app.ops.release_gate import (
        build_release_checks,
        format_release_report,
        release_overall_ready,
    )

    # Consolidated, deterministic release gate (submission-disabled, env
    # separation, secret-clean, no-paper, single migration head, launch-gate
    # structure). Unlike the readiness reports, this GATE exits non-zero on any
    # FAIL so CI can block a release; all checks are read-only.
    checks = build_release_checks(_settings())
    print(format_release_report(checks))
    return 0 if release_overall_ready(checks) else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="production-ctl")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("production-readiness").set_defaults(func=_cmd_readiness)
    sub.add_parser("production-launch-readiness").set_defaults(func=_cmd_launch_readiness)
    sub.add_parser("production-release-gate").set_defaults(func=_cmd_release_gate)
    sub.add_parser("production-emergency-stop-status").set_defaults(func=_cmd_stop_status)

    act = sub.add_parser("activate-production-emergency-stop")
    act.add_argument("--approve", action="store_true")
    act.add_argument("--confirm-phrase", default="")
    act.add_argument("--actor", default="")
    act.set_defaults(func=_cmd_activate)

    clr = sub.add_parser("clear-production-emergency-stop-plan")
    clr.add_argument("--confirm-phrase", default="")
    clr.add_argument("--idempotency-key", default="")
    clr.set_defaults(func=_cmd_clear_plan)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
