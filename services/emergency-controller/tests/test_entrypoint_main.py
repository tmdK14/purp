"""Entrypoint runtime wiring (Plan 3).

``main`` must fail closed (non-zero, sanitized) rather than silently run the
safety system on unavailable / in-memory defaults. ``build_controller`` must
assemble a working controller from injected ports. Every diagnostic names only
variable NAMES / roles, never configured values.
"""
from __future__ import annotations

import sys
import types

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

# A real-looking (but non-secret) value for every required variable.
_PLACEHOLDER = "configured-but-not-a-real-secret"
_VALUES = {
    "PURP_EMERGENCY_INCIDENT_DB_DSN": "sqlite://",
    "PURP_SIGNER_BASE_URL": _PLACEHOLDER,
    "PURP_SIGNER_INTERNAL_TOKEN": _PLACEHOLDER,
    "PURP_MAINNET_API_URL": _PLACEHOLDER,
    "PURP_EMERGENCY_AGENT_IDS": "agent-1,agent-2",
    "PURP_MAINNET_ACCOUNT_INDEX": "7",
    "PURP_EMERGENCY_MARKET_INDEX": "3",
    "PURP_EMERGENCY_NORMAL_SLIPPAGE_BPS": "30",
    "PURP_EMERGENCY_MAX_SLIPPAGE_BPS": "150",
    "PURP_EMERGENCY_SIZE_DECIMALS": "4",
    "PURP_EMERGENCY_PRICE_DECIMALS": "2",
    "PURP_MAINNET_API_KEY_INDEX": "2",
    "PURP_LIGHTER_ENVIRONMENT": "mainnet",
}


def _set_full_env(monkeypatch) -> None:
    for name, value in _VALUES.items():
        monkeypatch.setenv(name, value)


def test_main_refuses_when_config_missing(monkeypatch, capsys):
    for name in ep._REQUIRED_ENV:
        monkeypatch.delenv(name, raising=False)
    rc = ep.main()
    assert rc != 0
    err = capsys.readouterr().err
    assert "refusing to start" in err
    # Sanitized: only names appear. Every missing required variable is named.
    for name in ep._REQUIRED_ENV:
        assert name in err


def test_main_refuses_on_invalid_numeric_config(monkeypatch, capsys):
    _set_full_env(monkeypatch)
    monkeypatch.setenv("PURP_MAINNET_ACCOUNT_INDEX", "-1")  # unresolved sentinel
    rc = ep.main()
    assert rc != 0
    err = capsys.readouterr().err
    assert "refusing to start" in err
    assert "PURP_MAINNET_ACCOUNT_INDEX" in err
    # The offending value is never echoed back.
    assert "-1" not in err


def test_main_still_refuses_when_config_present_but_adapters_unwired(
    monkeypatch, capsys
):
    _set_full_env(monkeypatch)
    # Ensure no adapters module is importable in this build. Both are needed:
    # `from app import adapters` first reads the ATTRIBUTE off the imported
    # package (set by any sibling test that imported the real module), and only
    # then falls back to the import system -- where a None entry forces
    # ImportError.
    import app as _app_pkg

    monkeypatch.delattr(_app_pkg, "adapters", raising=False)
    monkeypatch.setitem(sys.modules, "app.adapters", None)
    rc = ep.main()
    assert rc != 0
    err = capsys.readouterr().err
    assert "refusing to start" in err
    # The provided values must never be echoed back.
    assert _PLACEHOLDER not in err


def test_main_refuses_on_nonproduction_ports(monkeypatch, capsys):
    """With durable store + config wired but adapters resolving to the fail-closed
    defaults, main must still refuse (naming roles, never values)."""
    _set_full_env(monkeypatch)

    fake = types.ModuleType("app.adapters")
    fake.build_health_probe = lambda **_: UnavailableHealthProbe()
    fake.build_venue_reads = lambda **_: UnavailableVenueReads()
    fake.build_signer_control = lambda **_: UnavailableSigner()
    # The fake must satisfy the whole adapters contract, including the quorum
    # path-group source; a missing name would fail closed one step earlier and
    # mask what this test is actually asserting.
    fake.quorum_path_groups = lambda monitoring_path="monitor": {
        monitoring_path: "monitor"
    }
    # The venue reads now take a signer-minted auth token provider; the fake must
    # offer it or main() fails closed one step earlier and masks this assertion.
    fake.build_signer_auth_token_provider = lambda **_: object()
    monkeypatch.setitem(sys.modules, "app.adapters", fake)
    # `from app import adapters` reads the attribute off the imported package,
    # so patch that too -- otherwise a sibling test that imported the REAL
    # adapters module makes this fake invisible.
    import app as _app_pkg

    monkeypatch.setattr(_app_pkg, "adapters", fake, raising=False)

    rc = ep.main()
    assert rc != 0
    err = capsys.readouterr().err
    assert "refusing to start" in err
    assert "non-production defaults" in err
    assert _PLACEHOLDER not in err


def test_nonproduction_ports_helper_flags_every_default():
    bad = ep._nonproduction_ports(
        probe=UnavailableHealthProbe(),
        venue=UnavailableVenueReads(),
        signer=UnavailableSigner(),
        store=InMemoryIncidentStore(),
    )
    assert len(bad) == 4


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
