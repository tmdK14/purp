"""Phase 11 live-testnet safety guarantees (regression gate).

These tests PROVE, as fast offline unit tests, that the product runtime is
fail-closed and cannot paper/simulate. They assert against the *real* symbols,
exceptions, and messages in the runtime -- not against a description of them --
so a future change that re-opens a simulation path or softens a fail-closed
guard breaks a test here.

Scope of this file (API side):
  1. ``adapter_for`` refuses paper/shadow/unknown modes (no simulated adapter).
  2. Deprecated paper env vars enable no paper mode (config cannot select paper).
  3. ``require_port(None)`` raises ``ExecutionUnavailable`` (no simulated fallback).
  5. A venue read that fails (transport error / 5xx) raises the typed
     ``LighterTemporaryOutage`` and never fabricates a fill; an ``UNKNOWN`` order
     is unresolved / blocks exposure and is never treated as ``FILLED``.
  7. ``lighter_base_url`` fails closed (ValueError) for an unknown/paper env.

The signer-side proofs (4, 6, and the mainnet-denial half of 7) live in
``services/purp-lighter-signer/tests/test_phase11_denials.py``.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.v1.errors import ErrorCode, V1Error
from app.v1.execution.interface import adapter_for
from app.v1.models import Vault


# --------------------------------------------------------------------------- #
# Proof 1: paper mode cannot be selected -- adapter_for refuses every mode.
# --------------------------------------------------------------------------- #
def test_paper_mode_cannot_be_selected() -> None:
    """``adapter_for`` RAISES ``EXECUTION_DISABLED`` for paper/shadow/unknown.

    It never *returns* an adapter for any mode: simulated, live, or unrecognised.
    The exception is ``V1Error`` with code ``EXECUTION_DISABLED`` (a 409). We also
    assert there is no default fall-through: an arbitrary/unknown mode fails the
    same closed way a known simulated mode does.
    """
    for mode in ("paper", "shadow", "totally-unknown-mode", ""):
        vault = Vault(agent_id=1, name="t", mode=mode)
        with pytest.raises(V1Error) as excinfo:
            adapter_for(None, vault)  # session is unused before the raise
        assert excinfo.value.code is ErrorCode.EXECUTION_DISABLED
        assert excinfo.value.status_code == 409
        # The message states plainly that simulation was removed.
        assert "simulation was removed" in str(excinfo.value.message)


def test_no_paper_or_shadow_adapter_class_is_importable() -> None:
    """No paper/shadow adapter class is importable from the execution seam.

    The seam module exposes only the ``ExecutionAdapter`` Protocol and value
    objects; there is no concrete simulated adapter to import or instantiate.
    """
    import importlib

    import app.v1.execution.interface as interface

    for forbidden in (
        "PaperExecutionAdapter",
        "ShadowExecutionAdapter",
        "PaperAdapter",
        "ShadowAdapter",
        "SimulatedExecutionAdapter",
    ):
        assert not hasattr(interface, forbidden), (
            f"{forbidden!r} is importable from the execution seam; simulated "
            "adapters must not exist in the runtime"
        )

    # The dedicated simulated-adapter modules do not exist at all.
    for module in ("app.v1.execution.paper", "app.v1.execution.shadow"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module)


# --------------------------------------------------------------------------- #
# Proof 2: paper configuration is rejected/ignored -- it enables no paper mode.
# --------------------------------------------------------------------------- #
def test_paper_configuration_is_rejected_or_ignored(monkeypatch) -> None:
    """Setting deprecated paper env vars enables NO truthy paper-mode flag.

    ``PURP_PAPER_TRADING_ENABLED=true`` (and its siblings) are deprecated: the
    corresponding Settings fields were removed. Setting them:
      * adds no attribute to ``settings`` that becomes ``True``;
      * emits a ``DeprecationWarning`` so operators know the var does nothing.
    Paper configuration therefore cannot select paper mode.
    """
    from app.config import (
        DEPRECATED_SIMULATION_ENV_VARS,
        Settings,
        SimulationModeRejected,
    )

    paper_env_vars = (
        "PURP_PAPER_TRADING_ENABLED",
        "PURP_PAPER_DEPOSITS_ENABLED",
        "PURP_PAPER_WITHDRAWALS_ENABLED",
    )
    # An ENABLING paper value is REJECTED at startup (fail closed), not ignored.
    for name in paper_env_vars:
        assert name in DEPRECATED_SIMULATION_ENV_VARS
        for other in DEPRECATED_SIMULATION_ENV_VARS:
            monkeypatch.delenv(other, raising=False)
        monkeypatch.setenv(name, "true")
        with pytest.raises(SimulationModeRejected, match=name):
            Settings()

    # An inert leftover (=false) constructs (warns) and adds no paper flag.
    for other in DEPRECATED_SIMULATION_ENV_VARS:
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv("PURP_PAPER_TRADING_ENABLED", "false")
    with pytest.warns(DeprecationWarning):
        settings = Settings()

    # No removed paper flag became a live Settings field...
    removed_fields = (
        "paper_trading_enabled",
        "paper_deposits_enabled",
        "paper_withdrawals_enabled",
        "v1_paper_initial_balance",
    )
    fields = set(Settings.model_fields)
    assert not (fields & set(removed_fields)), (
        "a deprecated paper flag reappeared as an active Settings field"
    )
    for name in removed_fields:
        assert not getattr(settings, name, False)

    # There is no truthy "paper"/"simulate"/"shadow" mode flag anywhere on the
    # settings surface that a deprecated var could have switched on.
    for attr, value in vars(settings).items():
        lowered = attr.lower()
        if "paper" in lowered or "simulate" in lowered or "shadow" in lowered:
            assert value is not True, (
                f"settings.{attr} is True -- paper configuration must never "
                "activate a simulation mode"
            )


# --------------------------------------------------------------------------- #
# Proof 3: no simulation fallback exists -- require_port(None) raises.
# --------------------------------------------------------------------------- #
def test_no_simulation_fallback_exists() -> None:
    """``require_port(None)`` raises ``ExecutionUnavailable`` ("refusing to simulate").

    There is no default, mock, or simulated implementation: absence of a wired
    adapter is a safe-stop signal, never a fabricated ``ExecutionResult``. When a
    real port IS supplied it is returned unchanged (no wrapping/substitution).
    """
    from app.trading.ports.execution import (
        ExecutionResult,
        ExecutionUnavailable,
        require_port,
    )

    with pytest.raises(ExecutionUnavailable) as excinfo:
        require_port(None)
    # The message documents the fail-closed intent explicitly.
    assert "refusing to simulate" in str(excinfo.value)

    # No ExecutionResult was manufactured on the way out (defensive: the raising
    # path returns nothing, so require_port(None) can never yield a result).
    assert not isinstance(excinfo.value, ExecutionResult)

    # A supplied port is passed straight through -- no simulated substitute.
    sentinel = object()
    assert require_port(sentinel) is sentinel  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Proof 5: an unavailable venue is UNKNOWN/failed, never a fabricated success.
# --------------------------------------------------------------------------- #
def _read_client(handler):
    """Build a ``LighterReadClient`` driven entirely by an httpx MockTransport."""
    from app.venues.lighter.client import LighterReadClient

    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport)
    client = LighterReadClient(
        base_url="https://api.rh-testnet.lighter.xyz", http=http
    )
    return client, http


def test_venue_transport_error_raises_temporary_outage_not_success() -> None:
    """A transport error on a venue read raises ``LighterTemporaryOutage``.

    The client maps a dropped connection to a typed transient-outage error; it
    never returns a decoded body (and therefore never a fabricated fill).
    """
    from app.venues.lighter.errors import LighterTemporaryOutage

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async def run() -> None:
        client, http = _read_client(handler)
        try:
            with pytest.raises(LighterTemporaryOutage):
                await client.get("accountPositions")
        finally:
            await http.aclose()

    asyncio.run(run())


def test_venue_5xx_raises_temporary_outage_not_success() -> None:
    """A venue 5xx raises ``LighterTemporaryOutage`` rather than a parsed result."""
    from app.venues.lighter.errors import LighterTemporaryOutage

    def handler(request: httpx.Request) -> httpx.Response:
        # Body deliberately looks like a success; the 5xx status must still win.
        return httpx.Response(503, json={"code": 200, "positions": []})

    async def run() -> None:
        client, http = _read_client(handler)
        try:
            with pytest.raises(LighterTemporaryOutage):
                await client.get("accountPositions")
        finally:
            await http.aclose()

    asyncio.run(run())


def test_unknown_order_state_is_unresolved_and_blocks_never_filled() -> None:
    """An ``UNKNOWN`` venue read is unresolved/blocking, never ``FILLED``.

    The order state machine treats ``UNKNOWN`` (a lost venue status) as a dead
    end that blocks new exposure and is not a resolved/terminal state. Escaping
    it requires explicit reconciliation, and ``FILLED`` is never assumed.
    """
    from app.trading.domain.states import (
        ORDER_TERMINAL_STATES,
        OrderState,
        is_order_resolved,
        order_blocks_new_exposure,
    )

    assert OrderState.UNKNOWN not in ORDER_TERMINAL_STATES
    assert is_order_resolved(OrderState.UNKNOWN) is False
    assert order_blocks_new_exposure(OrderState.UNKNOWN) is True
    assert OrderState.UNKNOWN is not OrderState.FILLED


def test_unknown_order_reconciliation_incident_blocks_exposure() -> None:
    """An unresolved venue read produces an exposure-blocking UNKNOWN incident.

    The pure reconciliation diff records an ``UNKNOWN_ORDER`` incident and the
    combined result forbids new exposure -- it never silently reports a fill.
    """
    from app.trading.reconciliation.diff import (
        UNKNOWN_ORDER,
        combine,
        unknown_order_incidents,
    )

    incidents = unknown_order_incidents({4242})
    assert [i.reason for i in incidents] == [UNKNOWN_ORDER]

    result = combine(incidents)
    assert result.exposure_change_allowed is False
    assert result.blocked is True


# --------------------------------------------------------------------------- #
# Proof 7 (venue half): lighter_base_url fails closed for unknown/paper env.
# --------------------------------------------------------------------------- #
def test_venue_url_selection_fails_closed_for_unknown_env() -> None:
    """``lighter_base_url`` returns testnet and RAISES for an unknown/paper env.

    A misconfiguration must fail closed with ``ValueError`` rather than defaulting
    to a live venue. ``"paper"`` is not a venue environment and is rejected.
    """
    from app.venues.lighter.config import lighter_base_url

    assert lighter_base_url("testnet") == "https://api.rh-testnet.lighter.xyz"

    for bad in ("paper", "shadow", "prod", "", "TESTNET"):
        with pytest.raises(ValueError):
            lighter_base_url(bad)
