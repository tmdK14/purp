"""Entrypoint runtime wiring (Plan 3).

``main`` must fail closed (non-zero, sanitized) rather than silently run the
safety system on unavailable / in-memory defaults. ``build_controller`` must
assemble a working controller from injected ports.
"""
from __future__ import annotations

from decimal import Decimal

import app.entrypoint as ep
from app.controller import EmergencyController
from app.health_quorum import HealthQuorum
from app.ports import (
    InMemoryIncidentStore,
    UnavailableHealthProbe,
    UnavailableSigner,
    UnavailableVenueReads,
)


def test_main_refuses_when_config_missing(monkeypatch, capsys):
    for name in ep._REQUIRED_ENV:
        monkeypatch.delenv(name, raising=False)
    rc = ep.main()
    assert rc != 0
    err = capsys.readouterr().err
    assert "refusing to start" in err
    # Sanitized: only names appear, never secret values.
    assert "EMERGENCY_SIGNER_MTLS_ENDPOINT" in err


def test_main_still_refuses_when_config_present_but_adapters_unwired(monkeypatch, capsys):
    for name in ep._REQUIRED_ENV:
        monkeypatch.setenv(name, "configured-but-not-a-real-secret")
    rc = ep.main()
    assert rc != 0
    err = capsys.readouterr().err
    assert "refusing to start" in err
    # The provided values must never be echoed back.
    assert "configured-but-not-a-real-secret" not in err


def test_build_controller_assembles_from_ports():
    ctrl = ep.build_controller(
        probe=UnavailableHealthProbe(),
        venue=UnavailableVenueReads(),
        signer=UnavailableSigner(),
        store=InMemoryIncidentStore(),
        quorum=HealthQuorum(grace_seconds=45.0, path_groups={"monitor": "monitor"}),
        normal_slippage_bps=Decimal("30"),
        max_emergency_slippage_bps=Decimal("150"),
        size_decimals=4,
        price_decimals=2,
    )
    assert isinstance(ctrl, EmergencyController)


def test_build_quorum_still_works():
    q = ep.build_quorum({"signer": "signer", "venue": "lighter"})
    assert q.state is not None
