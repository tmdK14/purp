"""Fail-closed default port behavior (Plan 3).

Every default must REFUSE rather than fabricate; none may perform I/O.
"""
from __future__ import annotations

import pytest

from app.ports import (
    ControllerPortUnavailable,
    ExitAttempt,
    ExitState,
    HealthObservation,
    HealthProbePort,
    IncidentStorePort,
    InMemoryIncidentStore,
    SignerControlPort,
    UnavailableHealthProbe,
    UnavailableSigner,
    UnavailableVenueReads,
    VenueReadPort,
)

AGENT = "agent-1"


def test_unavailable_probe_reports_unhealthy_not_healthy():
    obs = UnavailableHealthProbe("monitor").probe(now=0.0)
    assert obs["monitor"].healthy is False
    assert obs["monitor"].critical is False


def test_unavailable_venue_reads_refuse():
    venue = UnavailableVenueReads()
    for call in (
        lambda: venue.reconciled_position(AGENT),
        lambda: venue.reference_price(AGENT),
        lambda: venue.book_is_fresh(AGENT),
        lambda: venue.unknown_order_outstanding(AGENT),
        lambda: venue.open_order_ids(AGENT),
    ):
        with pytest.raises(ControllerPortUnavailable):
            call()


def test_unavailable_signer_is_unavailable_and_refuses():
    signer = UnavailableSigner()
    assert signer.is_available() is False
    with pytest.raises(ControllerPortUnavailable):
        signer.cancel_order(AGENT, "o1")
    with pytest.raises(ControllerPortUnavailable):
        signer.submit_reduce_only(AGENT, object())


def test_in_memory_store_roundtrip():
    store = InMemoryIncidentStore()
    assert store.load_state(AGENT) is None
    state = ExitState(status="EMERGENCY_EXIT_INCOMPLETE", attempt_number=2, last_reason="x")
    store.save_state(AGENT, state)
    assert store.load_state(AGENT) == state
    store.record_attempt(AGENT, ExitAttempt(kind="submit", attempt_number=2, reason="r"))
    assert store.attempts(AGENT)[0].kind == "submit"


def test_defaults_satisfy_protocols_structurally():
    assert isinstance(UnavailableHealthProbe(), HealthProbePort)
    assert isinstance(UnavailableVenueReads(), VenueReadPort)
    assert isinstance(UnavailableSigner(), SignerControlPort)
    assert isinstance(InMemoryIncidentStore(), IncidentStorePort)


def test_health_observation_defaults_non_critical():
    assert HealthObservation(healthy=True).critical is False
