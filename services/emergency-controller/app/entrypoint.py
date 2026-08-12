"""Emergency controller entrypoint (Plan 3).

Constructs the health quorum + emergency exit loop and (in the deployed GCP
boundary) runs the controller loop, operating independently of the public API
and normal workers. It reaches the signer and Lighter reads over mTLS/private
networking wired at deploy time; it holds no credential and signs nothing.

:func:`build_controller` assembles an :class:`~app.controller.EmergencyController`
from explicit, injected ports -- this is what tests and a real deployment both
call. :func:`main` is the process entrypoint: it reads configuration from the
environment and, because no real (mTLS signer / Lighter read / durable DB)
adapters are wired into this service yet, **refuses to run** with a sanitized,
non-zero exit rather than silently degrade to the in-memory / unavailable
fail-closed defaults. Running the halt-and-close safety system on non-durable,
unavailable ports in production would defeat its entire purpose.

REQUIRED ENVIRONMENT FOR A REAL DEPLOYMENT (all must be present and point at
wired adapters before ``main`` will start the loop):

* ``EMERGENCY_SIGNER_MTLS_ENDPOINT`` -- the isolated signer's private mTLS URL.
* ``EMERGENCY_SIGNER_CLIENT_CERT`` / ``EMERGENCY_SIGNER_CLIENT_KEY`` /
  ``EMERGENCY_SIGNER_CA_BUNDLE`` -- filesystem paths to the client mTLS
  certificate, its private key, and the CA bundle used to verify the signer.
* ``EMERGENCY_VENUE_READ_ENDPOINT`` -- the private Lighter reconciled-read URL.
* ``EMERGENCY_INCIDENT_DB_DSN`` -- DSN for the durable incident store.
* ``EMERGENCY_AGENT_IDS`` -- comma-separated agent ids the controller flattens.

No secret value is ever printed or logged; only variable *names* appear in
diagnostics.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal
from typing import Callable, Mapping

from app.controller import EmergencyController
from app.health_quorum import HealthQuorum
from app.ports import (
    HealthProbePort,
    IncidentStorePort,
    SignerControlPort,
    VenueReadPort,
)
from app.runner import plan_next_exit  # noqa: F401  (loop step; re-exported)

__all__ = ["build_quorum", "build_controller", "main"]

# Environment variables a real deployment MUST supply (names only; never values).
_REQUIRED_ENV = (
    "EMERGENCY_SIGNER_MTLS_ENDPOINT",
    "EMERGENCY_SIGNER_CLIENT_CERT",
    "EMERGENCY_SIGNER_CLIENT_KEY",
    "EMERGENCY_SIGNER_CA_BUNDLE",
    "EMERGENCY_VENUE_READ_ENDPOINT",
    "EMERGENCY_INCIDENT_DB_DSN",
    "EMERGENCY_AGENT_IDS",
)


def build_quorum(path_groups: dict[str, str]) -> HealthQuorum:
    return HealthQuorum(grace_seconds=45.0, path_groups=path_groups)


def build_controller(
    *,
    probe: HealthProbePort,
    venue: VenueReadPort,
    signer: SignerControlPort,
    store: IncidentStorePort,
    quorum: HealthQuorum,
    normal_slippage_bps: Decimal,
    max_emergency_slippage_bps: Decimal,
    size_decimals: int,
    price_decimals: int,
    monitoring_path: str = "monitor",
    clock: Callable[[], float] | None = None,
) -> EmergencyController:
    """Assemble an :class:`EmergencyController` from explicit ports.

    Every collaborator is injected; there are no globals and no hidden defaults.
    A real deployment passes wired mTLS-signer / Lighter-read / durable-DB
    adapters here; tests pass fakes.
    """
    return EmergencyController(
        probe=probe,
        venue=venue,
        signer=signer,
        store=store,
        quorum=quorum,
        normal_slippage_bps=normal_slippage_bps,
        max_emergency_slippage_bps=max_emergency_slippage_bps,
        size_decimals=size_decimals,
        price_decimals=price_decimals,
        monitoring_path=monitoring_path,
        clock=clock,
    )


def _missing_required_env(env: Mapping[str, str]) -> list[str]:
    """Return the names (only) of required env vars that are absent or empty."""
    return [name for name in _REQUIRED_ENV if not env.get(name)]


def main() -> int:
    """Process entrypoint.

    Refuses to start unless every required adapter is configured. Because no real
    mTLS-signer / Lighter-read / durable-DB adapter is wired into this service
    yet, this always fails closed with a non-zero exit and a sanitized message
    (no secret values), rather than silently running the safety system on the
    unavailable / in-memory fail-closed defaults.
    """
    missing = _missing_required_env(os.environ)
    if missing:
        sys.stderr.write(
            "emergency-controller refusing to start: missing required "
            "configuration: " + ", ".join(missing) + "\n"
        )
        return 2

    # Configuration is present, but the concrete mTLS-signer, Lighter-read, and
    # durable-DB adapters that satisfy the ports are not part of this service
    # yet. Fail closed rather than degrade to the unavailable/in-memory defaults.
    sys.stderr.write(
        "emergency-controller refusing to start: real signer (mTLS), Lighter "
        "reconciled-read, and durable incident-store adapters are not wired into "
        "this build. Provide them at deploy time via build_controller(); the "
        "in-memory / unavailable fail-closed defaults must never run in "
        "production.\n"
    )
    return 3


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
