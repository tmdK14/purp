"""Credential lifecycle + revocation ordering (Plan 3 items 4-5)."""
from __future__ import annotations

import pytest

from app.signer.lifecycle import (
    CredentialState,
    InvalidCredentialTransition,
    assert_credential_transition,
    can_activate_policy,
)
from app.signer.revocation import (
    ExposureState,
    VenueRevocationResult,
    revoke_credential,
)


# --- lifecycle ------------------------------------------------------------

def test_happy_lifecycle_path():
    seq = [
        CredentialState.GENERATED, CredentialState.WRAPPED,
        CredentialState.REGISTRATION_PENDING, CredentialState.REGISTERED,
        CredentialState.POLICY_ACTIVE, CredentialState.POLICY_DISABLED,
        CredentialState.REVOCATION_PENDING, CredentialState.REVOKED,
    ]
    for a, b in zip(seq, seq[1:]):
        assert_credential_transition(a, b)


def test_policy_cannot_activate_before_registered():
    assert can_activate_policy(CredentialState.REGISTRATION_PENDING) is False
    assert can_activate_policy(CredentialState.REGISTERED) is True
    with pytest.raises(InvalidCredentialTransition):
        assert_credential_transition(CredentialState.WRAPPED, CredentialState.POLICY_ACTIVE)


def test_disabled_is_terminal_for_version_no_reactivation():
    with pytest.raises(InvalidCredentialTransition):
        assert_credential_transition(CredentialState.POLICY_DISABLED, CredentialState.POLICY_ACTIVE)


def test_revoked_and_replaced_are_terminal():
    for terminal in (CredentialState.REVOKED, CredentialState.REPLACED):
        with pytest.raises(InvalidCredentialTransition):
            assert_credential_transition(terminal, CredentialState.POLICY_ACTIVE)


# --- revocation ordering --------------------------------------------------

class RecordingServices:
    def __init__(self, *, confirmed_exposure=True, unknown=False, venue_confirmed=True, user_action=False):
        self.log: list[str] = []
        self.events: list[str] = []
        self._exposure = ExposureState(confirmed_exposure, unknown)
        self._venue = VenueRevocationResult(venue_confirmed, user_action)

    def disable_policy(self, agent_id): self.log.append("disable_policy")
    def cancel_open_orders(self, agent_id): self.log.append("cancel_open_orders")
    def reconcile(self, agent_id):
        self.log.append("reconcile"); return self._exposure
    def flatten_bounded(self, agent_id): self.log.append("flatten")
    def revoke_at_venue(self, agent_id):
        self.log.append("revoke_at_venue"); return self._venue
    def notify_user(self, agent_id, event): self.log.append(f"notify:{event}")
    def record_event(self, agent_id, action, detail): self.events.append(action)


def test_revocation_disables_policy_first():
    svc = RecordingServices()
    out = revoke_credential(svc, agent_id="a")
    assert svc.log[0] == "disable_policy"
    assert out.actions[0] == "SIGNER_POLICY_DISABLED"
    assert svc.events[0] == "SIGNER_POLICY_DISABLED"


def test_revocation_full_ordering_with_confirmed_exposure():
    svc = RecordingServices(confirmed_exposure=True)
    out = revoke_credential(svc, agent_id="a")
    assert svc.log == [
        "disable_policy", "cancel_open_orders", "reconcile", "flatten",
        "revoke_at_venue", "notify:revoked",
    ]
    assert out.status == "revoked"


def test_unknown_alone_does_not_flatten():
    # No confirmed exposure, only UNKNOWN -> no blind flatten.
    svc = RecordingServices(confirmed_exposure=False, unknown=True)
    revoke_credential(svc, agent_id="a")
    assert "flatten" not in svc.log


def test_pending_venue_revocation_stays_pending_and_surfaces_user_action():
    svc = RecordingServices(venue_confirmed=False, user_action=True)
    out = revoke_credential(svc, agent_id="a")
    assert out.status == "revocation_pending"
    assert out.user_action_required is True
    assert "REVOKED" not in svc.events  # never reported revoked


def test_revocation_is_idempotent():
    svc = RecordingServices()
    out = revoke_credential(svc, agent_id="a", already_revoked=True)
    assert out.status == "noop"
    assert svc.log == []
