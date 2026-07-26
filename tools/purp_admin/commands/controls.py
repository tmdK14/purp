"""Generic runner for every state-changing ``/v1/admin/...`` control.

Every command in the ``agent``/``deposits``/``vault``/``key``/``market``/
``paper-trading``/``deposits-global``/``withdrawals-global``/``reconcile``
tree funnels through :func:`run_control_command` so the owner-flagged
behaviors -- required non-empty ``reason``, interactive confirm by default
(``--confirm``/``--yes`` for non-interactive), the pre-confirmation preview,
production refusal without an explicit flag, an auto-generated (overridable)
idempotency key, and never printing secrets -- can never be skipped by an
individual command wiring one control up wrong.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any, Callable

from ..client import AdminClient, generate_idempotency_key
from ..preview import IRREVERSIBLE_ACTIONS, PreviewInfo, render_preview
from ..redact import redact

_AFFIRMATIVE = {"y", "yes"}


class UsageError(ValueError):
    """A CLI-usage mistake (missing reason, missing confirm, etc.) -- distinct
    from a server-side/API error so callers can map it to a clean exit code.
    """


class ProductionRefused(UsageError):
    """The target resolves to production but no explicit production
    authorization flag was supplied.
    """


class ConfirmationDeclined(RuntimeError):
    """The operator was prompted interactively and declined."""


@dataclass(frozen=True)
class ControlSpec:
    """One entry in the command tree -> HTTP-control mapping."""

    action: str
    path_template: str
    change_description: str

    @property
    def irreversible(self) -> bool:
        return self.action in IRREVERSIBLE_ACTIONS

    def path(self, **ids: Any) -> str:
        return self.path_template.format(**ids)


# The full Task 6-14 control surface. Path templates mirror
# `app/v1/admin_routes.py` exactly.
CONTROL_SPECS: dict[str, ControlSpec] = {
    spec.action: spec
    for spec in [
        ControlSpec("agent_pause", "/v1/admin/agents/{agent_id}/pause", "pause agent {agent_id}"),
        ControlSpec("agent_resume", "/v1/admin/agents/{agent_id}/resume", "resume agent {agent_id}"),
        ControlSpec(
            "deposits_open",
            "/v1/admin/vaults/{vault_id}/deposits/open",
            "open deposits for vault {vault_id}",
        ),
        ControlSpec(
            "deposits_close",
            "/v1/admin/vaults/{vault_id}/deposits/close",
            "close deposits for vault {vault_id}",
        ),
        ControlSpec(
            "vault_close_only_set",
            "/v1/admin/vaults/{vault_id}/close-only/set",
            "manually lock vault {vault_id} to close-only",
        ),
        ControlSpec(
            "vault_close_only_clear",
            "/v1/admin/vaults/{vault_id}/close-only/clear",
            "clear the manual close-only lock on vault {vault_id}",
        ),
        ControlSpec(
            "key_revoke",
            "/v1/admin/agents/{agent_id}/keys/{key_id}/revoke",
            "revoke credential {key_id} of agent {agent_id}",
        ),
        ControlSpec(
            "key_revoke_all",
            "/v1/admin/agents/{agent_id}/keys/revoke-all",
            "revoke every credential of agent {agent_id}",
        ),
        ControlSpec("market_disable", "/v1/admin/markets/{market_id}/disable", "disable market {market_id}"),
        ControlSpec("market_enable", "/v1/admin/markets/{market_id}/enable", "enable market {market_id}"),
        ControlSpec(
            "paper_trading_disable",
            "/v1/admin/flags/paper-trading/disable",
            "disable paper trading (global emergency flag)",
        ),
        ControlSpec(
            "paper_trading_enable",
            "/v1/admin/flags/paper-trading/enable",
            "re-enable paper trading (global emergency flag)",
        ),
        ControlSpec(
            "deposits_global_disable",
            "/v1/admin/flags/paper-deposits/disable",
            "disable deposits globally (emergency flag)",
        ),
        ControlSpec(
            "deposits_global_enable",
            "/v1/admin/flags/paper-deposits/enable",
            "re-enable deposits globally (emergency flag)",
        ),
        ControlSpec(
            "withdrawals_global_disable",
            "/v1/admin/flags/paper-withdrawals/disable",
            "disable withdrawals globally (emergency flag)",
        ),
        ControlSpec(
            "withdrawals_global_enable",
            "/v1/admin/flags/paper-withdrawals/enable",
            "re-enable withdrawals globally (emergency flag)",
        ),
        ControlSpec(
            "agent_under_review_mark",
            "/v1/admin/agents/{agent_id}/performance/under-review/mark",
            "mark agent {agent_id} performance under review",
        ),
        ControlSpec(
            "agent_under_review_clear",
            "/v1/admin/agents/{agent_id}/performance/under-review/clear",
            "clear agent {agent_id} performance-under-review status",
        ),
        ControlSpec(
            "vault_nav_recalculate",
            "/v1/admin/vaults/{vault_id}/nav/recalculate",
            "recalculate NAV for vault {vault_id}",
        ),
        ControlSpec("reconcile", "/v1/admin/reconciliation/run", "run reconciliation diagnostics"),
    ]
}


def run_control_command(
    client: AdminClient,
    *,
    spec: ControlSpec,
    path: str,
    target: str,
    principal: str,
    environment: str,
    environment_flag: str | None,
    reason: str,
    confirm: bool,
    non_interactive: bool,
    idempotency_key: str | None = None,
    expected_state: str | None = None,
    json_output: bool = False,
    extra_body: dict[str, Any] | None = None,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Run one control end to end: validate, preview, confirm, call, print.

    Returns the (redacted) response body, always including whatever the
    server returned -- ``request_id``/``audit_event_id``/final-state fields
    included.
    """
    if not reason or not reason.strip():
        raise UsageError("--reason is required and must not be empty")

    # Refuse production unless the operator explicitly typed
    # `--environment production` (or an equivalent explicit flag) --
    # never inferred silently from the target's own resolved environment.
    if environment == "production" and environment_flag != "production":
        raise ProductionRefused(
            "refusing to act against a production target without an "
            "explicit --environment production flag"
        )

    # When JSON output is requested, stdout must be a single clean JSON
    # document -- the human preview/prompt lines go to stderr instead so a
    # machine parser piping stdout never chokes on prose.
    preview_print_fn: Callable[[str], None] = (
        (lambda msg: print(msg, file=sys.stderr)) if json_output else print_fn
    )

    preview = PreviewInfo(
        target=target,
        change=spec.change_description,
        environment=environment,
        principal=principal,
        action=spec.action,
    )
    preview_print_fn(render_preview(preview))

    if not confirm:
        if non_interactive:
            raise UsageError(
                "confirmation is required; pass --confirm/--yes for non-interactive use"
            )
        if json_output:
            print("Proceed? [y/N] ", end="", file=sys.stderr)
            answer = input_fn("").strip().lower()
        else:
            answer = input_fn("Proceed? [y/N] ").strip().lower()
        if answer not in _AFFIRMATIVE:
            raise ConfirmationDeclined("confirmation declined")

    key = idempotency_key or generate_idempotency_key()
    response = client.post_control(
        path,
        reason=reason,
        confirm=True,
        expected_state=expected_state,
        idempotency_key=key,
        extra_body=extra_body,
    )
    safe_response = redact(response)

    if json_output:
        print_fn(json.dumps(safe_response, sort_keys=True))
    else:
        for field in ("request_id", "audit_event_id"):
            if field in safe_response:
                print_fn(f"{field}: {safe_response[field]}")
        print_fn(f"result: {json.dumps(safe_response, sort_keys=True)}")

    return safe_response
