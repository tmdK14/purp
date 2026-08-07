"""Credential revocation orchestration (Plan 3 item 5).

Enforces the exact ordering:

  1. signer policy disabled (immediate, terminal for the version);
  2. new signatures rejected (a consequence of (1) — the signer refuses on a
     disabled policy);
  3. open-order cancellations requested;
  4. authoritative reconciliation;
  5. bounded reduce-only flattening ONLY when confirmed exposure exists
     (UNKNOWN state alone must NOT trigger blind flattening);
  6. credential replacement/revocation initiated at the venue;
  7. venue state verified;
  8. user notification requested;
  9. immutable evidence recorded.

If venue replacement requires a user L1 signature, the flow stays
``REVOCATION_PENDING`` and surfaces the required user action — it never reports
the credential revoked until the venue confirms. Idempotent: re-running a
completed revocation is a no-op.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ExposureState:
    confirmed_exposure: bool
    unknown_orders: bool


@dataclass(frozen=True, slots=True)
class VenueRevocationResult:
    confirmed: bool
    user_action_required: bool


class RevocationServices(Protocol):
    def disable_policy(self, agent_id: str) -> None: ...
    def cancel_open_orders(self, agent_id: str) -> None: ...
    def reconcile(self, agent_id: str) -> ExposureState: ...
    def flatten_bounded(self, agent_id: str) -> None: ...
    def revoke_at_venue(self, agent_id: str) -> VenueRevocationResult: ...
    def notify_user(self, agent_id: str, event: str) -> None: ...
    def record_event(self, agent_id: str, action: str, detail: dict) -> None: ...


@dataclass
class RevocationOutcome:
    status: str  # 'revoked' | 'revocation_pending' | 'noop'
    user_action_required: bool
    actions: list[str] = field(default_factory=list)


def revoke_credential(services: RevocationServices, *, agent_id: str, already_revoked: bool = False) -> RevocationOutcome:
    actions: list[str] = []

    if already_revoked:
        return RevocationOutcome(status="noop", user_action_required=False, actions=actions)

    # 1. disable signer policy FIRST — this is what stops new signatures (2).
    services.disable_policy(agent_id)
    actions.append("SIGNER_POLICY_DISABLED")
    services.record_event(agent_id, "SIGNER_POLICY_DISABLED", {})

    # 3. request open-order cancellations.
    services.cancel_open_orders(agent_id)
    actions.append("OPEN_ORDERS_CANCELLED")

    # 4. authoritative reconciliation.
    exposure = services.reconcile(agent_id)
    actions.append("RECONCILED")

    # 5. bounded reduce-only flatten ONLY on confirmed exposure. UNKNOWN alone
    #    must not cause blind flattening.
    if exposure.confirmed_exposure:
        services.flatten_bounded(agent_id)
        actions.append("FLATTENED")

    # 6. initiate credential replacement/revocation at the venue.
    result = services.revoke_at_venue(agent_id)
    actions.append("VENUE_REVOCATION_INITIATED")

    # 7. verify venue state.
    if not result.confirmed:
        # Stays pending; surface the required user action. NEVER report revoked.
        services.record_event(agent_id, "REVOCATION_PENDING",
                              {"user_action_required": result.user_action_required})
        services.notify_user(agent_id, "revocation_pending")
        actions.append("NOTIFIED")
        return RevocationOutcome(
            status="revocation_pending",
            user_action_required=result.user_action_required, actions=actions,
        )

    actions.append("VENUE_VERIFIED")
    # 8. notify user.
    services.notify_user(agent_id, "revoked")
    actions.append("NOTIFIED")
    # 9. immutable evidence.
    services.record_event(agent_id, "REVOKED", {})
    actions.append("EVIDENCE_RECORDED")
    return RevocationOutcome(status="revoked", user_action_required=False, actions=actions)
