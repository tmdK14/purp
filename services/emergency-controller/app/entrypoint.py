"""Emergency controller entrypoint (Plan 3).

Constructs the health quorum + emergency exit loop and (in the deployed GCP
boundary) runs the controller loop, operating independently of the public API
and normal workers. It reaches the signer and Lighter reads over private
networking wired at deploy time; it holds no credential and signs nothing.

:func:`build_controller` assembles an :class:`~app.controller.EmergencyController`
from explicit, injected ports -- this is what tests and a real deployment both
call. :func:`main` is the process entrypoint: it reads configuration from the
environment, builds the DURABLE incident store + quorum + concrete adapters, and
runs the restart-safe loop. It REFUSES to start (non-zero exit, sanitized
message naming only MISSING/INVALID variable NAMES -- never values) when:

* any required environment variable is absent or unparseable; or
* the concrete signer/venue/health adapters are not wired into this build
  (``app.adapters`` import fails); or
* any resolved port would be a fail-closed / in-memory default -- production must
  never silently run the halt-and-close safety system on a non-durable store or
  unavailable ports.

REQUIRED ENVIRONMENT FOR A REAL DEPLOYMENT (names only; never values). Existing
deployment variable names are reused where they exist; only genuinely new
settings take a ``PURP_EMERGENCY_*`` name.

* ``PURP_EMERGENCY_INCIDENT_DB_DSN`` -- DSN for the durable incident store
  (SQLAlchemy Core, e.g. ``postgresql+psycopg2://.../emergency``).
* ``PURP_SIGNER_BASE_URL`` -- private base URL of the isolated signer control
  plane (reused from the API deployment contract).
* ``PURP_SIGNER_INTERNAL_TOKEN`` -- shared internal token presented to the signer
  (reused from the API deployment contract). Never logged.
* ``PURP_MAINNET_API_URL`` -- venue (Lighter mainnet) reconciled-read base URL
  (reused from the API deployment contract).
* ``PURP_EMERGENCY_AGENT_IDS`` -- comma-separated agent ids the controller
  flattens.
* ``PURP_MAINNET_ACCOUNT_INDEX`` -- resolved venue account index (>= 0; the -1
  sentinel means "unresolved" and is refused). Reused from the API contract.
* ``PURP_EMERGENCY_MARKET_INDEX`` -- venue market index to flatten (>= 0).
* ``PURP_EMERGENCY_NORMAL_SLIPPAGE_BPS`` -- normal (non-emergency) slippage bound
  in basis points.
* ``PURP_EMERGENCY_MAX_SLIPPAGE_BPS`` -- maximum EMERGENCY slippage ceiling in
  basis points (the hard cap re-enforced by the controller and signer).
* ``PURP_EMERGENCY_SIZE_DECIMALS`` -- venue size decimals (>= 0).
* ``PURP_EMERGENCY_PRICE_DECIMALS`` -- venue price decimals (>= 0).
* ``PURP_MAINNET_API_KEY_INDEX`` -- resolved api-key slot the emergency exit is
  signed for (>= 0; the -1 sentinel is refused). Reused from the API contract.
* ``PURP_LIGHTER_ENVIRONMENT`` -- venue environment the signer is bound to
  (``testnet`` / ``mainnet``); a mismatch is refused by the signer's own fence.

No secret value is ever printed or logged; only variable *names* appear in
diagnostics.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal, InvalidOperation
from typing import Callable, Mapping

from app.controller import EmergencyController
from app.health_quorum import HealthQuorum
from app.ports import (
    HealthProbePort,
    IncidentStorePort,
    InMemoryIncidentStore,
    SignerControlPort,
    UnavailableHealthProbe,
    UnavailableSigner,
    UnavailableVenueReads,
    VenueReadPort,
)
from app.runner import plan_next_exit  # noqa: F401  (loop step; re-exported)
from app.store import SqlIncidentStore, create_engine_from_dsn, ensure_schema

__all__ = ["build_quorum", "build_controller", "main"]

# --- Required environment (names only; never values) ---------------------- #
_ENV_DSN = "PURP_EMERGENCY_INCIDENT_DB_DSN"
_ENV_SIGNER_URL = "PURP_SIGNER_BASE_URL"
_ENV_SIGNER_TOKEN = "PURP_SIGNER_INTERNAL_TOKEN"
_ENV_VENUE_URL = "PURP_MAINNET_API_URL"
_ENV_AGENT_IDS = "PURP_EMERGENCY_AGENT_IDS"
_ENV_ACCOUNT_INDEX = "PURP_MAINNET_ACCOUNT_INDEX"
_ENV_MARKET_INDEX = "PURP_EMERGENCY_MARKET_INDEX"
_ENV_NORMAL_SLIPPAGE = "PURP_EMERGENCY_NORMAL_SLIPPAGE_BPS"
_ENV_MAX_SLIPPAGE = "PURP_EMERGENCY_MAX_SLIPPAGE_BPS"
_ENV_SIZE_DECIMALS = "PURP_EMERGENCY_SIZE_DECIMALS"
_ENV_PRICE_DECIMALS = "PURP_EMERGENCY_PRICE_DECIMALS"
# The signer envelope is bound to a specific api-key slot and venue environment;
# both must match the isolated signer's own fence or it refuses the request.
_ENV_API_KEY_INDEX = "PURP_MAINNET_API_KEY_INDEX"
_ENV_LIGHTER_ENVIRONMENT = "PURP_LIGHTER_ENVIRONMENT"

_REQUIRED_ENV = (
    _ENV_DSN,
    _ENV_SIGNER_URL,
    _ENV_SIGNER_TOKEN,
    _ENV_VENUE_URL,
    _ENV_AGENT_IDS,
    _ENV_ACCOUNT_INDEX,
    _ENV_MARKET_INDEX,
    _ENV_NORMAL_SLIPPAGE,
    _ENV_MAX_SLIPPAGE,
    _ENV_SIZE_DECIMALS,
    _ENV_PRICE_DECIMALS,
    _ENV_API_KEY_INDEX,
    _ENV_LIGHTER_ENVIRONMENT,
)

# Health paths grouped by INDEPENDENT provider so a single provider outage cannot
# masquerade as two independent failures (see HealthQuorum).
_PATH_GROUPS = {"signer": "signer", "venue": "lighter", "monitor": "monitor"}
_MONITORING_PATH = "monitor"

_LOOP_MIN_INTERVAL_MS = 500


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
    A real deployment passes wired signer / Lighter-read / durable-DB adapters
    here; tests pass fakes.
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


# --------------------------------------------------------------------------- #
# main() helpers -- all sanitized: they emit NAMES and roles only, never values. #
# --------------------------------------------------------------------------- #


def _missing_required_env(env: Mapping[str, str]) -> list[str]:
    """Return the names (only) of required env vars that are absent or empty."""
    return [name for name in _REQUIRED_ENV if not env.get(name)]


def _refuse(reason: str, code: int) -> int:
    sys.stderr.write("emergency-controller refusing to start: " + reason + "\n")
    return code


def _parse_config(env: Mapping[str, str]) -> tuple[dict | None, list[str]]:
    """Parse typed config from ``env``.

    Returns ``(config, invalid_names)``. ``invalid_names`` lists the variable
    NAMES whose values are present but unparseable/out of range (never the
    values). When ``invalid_names`` is non-empty ``config`` is ``None``.
    """
    invalid: list[str] = []

    def _int(name: str, *, minimum: int | None = None) -> int | None:
        try:
            value = int(env[name])
        except (KeyError, ValueError):
            invalid.append(name)
            return None
        if minimum is not None and value < minimum:
            invalid.append(name)
            return None
        return value

    def _dec(name: str, *, positive: bool = False) -> Decimal | None:
        try:
            value = Decimal(env[name])
        except (KeyError, InvalidOperation):
            invalid.append(name)
            return None
        if positive and value <= 0:
            invalid.append(name)
            return None
        return value

    agent_ids = [a.strip() for a in env.get(_ENV_AGENT_IDS, "").split(",") if a.strip()]
    if not agent_ids:
        invalid.append(_ENV_AGENT_IDS)

    account_index = _int(_ENV_ACCOUNT_INDEX, minimum=0)
    market_index = _int(_ENV_MARKET_INDEX, minimum=0)
    normal_slippage = _dec(_ENV_NORMAL_SLIPPAGE, positive=True)
    max_slippage = _dec(_ENV_MAX_SLIPPAGE, positive=True)
    size_decimals = _int(_ENV_SIZE_DECIMALS, minimum=0)
    price_decimals = _int(_ENV_PRICE_DECIMALS, minimum=0)
    # -1 is the documented "unresolved" sentinel; an emergency exit signed for an
    # unresolved slot would be refused by the signer, so refuse it here instead.
    api_key_index = _int(_ENV_API_KEY_INDEX, minimum=0)

    if invalid:
        return None, invalid

    config = {
        "dsn": env[_ENV_DSN],
        "signer_base_url": env[_ENV_SIGNER_URL],
        "signer_internal_token": env[_ENV_SIGNER_TOKEN],
        "venue_base_url": env[_ENV_VENUE_URL],
        "agent_ids": agent_ids,
        "account_index": account_index,
        "market_index": market_index,
        "normal_slippage_bps": normal_slippage,
        "max_emergency_slippage_bps": max_slippage,
        "size_decimals": size_decimals,
        "price_decimals": price_decimals,
        "api_key_index": api_key_index,
        "environment": env[_ENV_LIGHTER_ENVIRONMENT],
    }
    return config, invalid


def _nonproduction_ports(
    *,
    probe: HealthProbePort,
    venue: VenueReadPort,
    signer: SignerControlPort,
    store: IncidentStorePort,
) -> list[str]:
    """Return ROLE names of any port that is a fail-closed / in-memory default.

    Running the safety system on the unavailable or in-memory defaults would
    silently defeat its purpose, so ``main`` refuses when this is non-empty. Only
    role names are returned -- never any configured value.
    """
    bad: list[str] = []
    if isinstance(store, InMemoryIncidentStore) or not isinstance(store, SqlIncidentStore):
        bad.append("incident-store (must be the durable SQL store)")
    if isinstance(probe, UnavailableHealthProbe):
        bad.append("health-probe (unavailable default)")
    if isinstance(venue, UnavailableVenueReads):
        bad.append("venue-reads (unavailable default)")
    if isinstance(signer, UnavailableSigner):
        bad.append("signer-control (unavailable default)")
    return bad


def main() -> int:
    """Process entrypoint. Fails closed (non-zero, sanitized) unless fully wired.

    Order of refusal, each with a distinct non-zero code:

    * ``2`` -- required configuration missing or unparseable (names only).
    * ``3`` -- concrete adapters not wired into this build (``app.adapters``
      missing) or the durable store cannot be initialized.
    * ``4`` -- a resolved port is a fail-closed / in-memory default.
    """
    env = os.environ

    missing = _missing_required_env(env)
    if missing:
        return _refuse("missing required configuration: " + ", ".join(missing), 2)

    config, invalid = _parse_config(env)
    if config is None:
        return _refuse("invalid required configuration: " + ", ".join(invalid), 2)

    # Build the DURABLE incident store first. Any DB/DSN problem fails closed with
    # a sanitized message (create_engine_from_dsn / ensure_schema never leak the
    # DSN).
    try:
        engine = create_engine_from_dsn(config["dsn"])
        ensure_schema(engine)
        store: IncidentStorePort = SqlIncidentStore(engine=engine)
    except Exception:  # noqa: BLE001 -- never surface DSN/driver detail.
        return _refuse(
            "durable incident store could not be initialized from "
            + _ENV_DSN
            + "; not degrading to a non-durable store",
            3,
        )

    # Construct the concrete signer/venue/health adapters ONLY via a lazy import
    # so a build without them (another worker is adding app.adapters) fails closed
    # rather than crashing. ANY failure here -> refuse.
    try:
        from app import adapters  # noqa: PLC0415 -- deliberately lazy/local.

        probe: HealthProbePort = adapters.build_health_probe(
            signer_base_url=config["signer_base_url"],
            venue_base_url=config["venue_base_url"],
            market_index=config["market_index"],
            signer_internal_token=config["signer_internal_token"],
            monitoring_path=_MONITORING_PATH,
        )
        # accountActiveOrders REQUIRES an auth token, which only the signer can
        # mint (it holds the key). Without it that read fails, so
        # unknown_order_outstanding fails closed to True and the controller
        # refuses to flatten -- observed in a live drill, where a real position
        # stayed open across every step with "unknown order outstanding". This
        # provider is therefore load-bearing for the whole halt-and-close path,
        # not an optimisation.
        venue: VenueReadPort = adapters.build_venue_reads(
            base_url=config["venue_base_url"],
            account_index=config["account_index"],
            market_index=config["market_index"],
            auth_token_provider=adapters.build_signer_auth_token_provider(
                base_url=config["signer_base_url"],
                internal_token=config["signer_internal_token"],
                account_index=config["account_index"],
                api_key_index=config["api_key_index"],
            ),
        )
        signer: SignerControlPort = adapters.build_signer_control(
            base_url=config["signer_base_url"],
            internal_token=config["signer_internal_token"],
            account_index=config["account_index"],
            market_index=config["market_index"],
            api_key_index=config["api_key_index"],
            environment=config["environment"],
        )
        # The quorum must know EVERY path the probe can report, plus the
        # controller's probe-failure fallback path. Deriving them from the
        # adapter (rather than a hardcoded map) means an unknown path can never
        # reach the quorum, which would otherwise raise KeyError mid-incident.
        path_groups = adapters.quorum_path_groups(_MONITORING_PATH)
    except Exception:  # noqa: BLE001 -- missing/incomplete adapters must fail closed.
        return _refuse(
            "concrete signer/venue/health adapters are not wired into this build "
            "(app.adapters unavailable); the unavailable fail-closed defaults must "
            "never run in production",
            3,
        )

    nonproduction = _nonproduction_ports(
        probe=probe, venue=venue, signer=signer, store=store
    )
    if nonproduction:
        return _refuse(
            "resolved ports are non-production defaults: " + ", ".join(nonproduction),
            4,
        )

    quorum = build_quorum(path_groups)
    controller = build_controller(
        probe=probe,
        venue=venue,
        signer=signer,
        store=store,
        quorum=quorum,
        normal_slippage_bps=config["normal_slippage_bps"],
        max_emergency_slippage_bps=config["max_emergency_slippage_bps"],
        size_decimals=config["size_decimals"],
        price_decimals=config["price_decimals"],
        monitoring_path=_MONITORING_PATH,
    )

    _run_loop(controller, config["agent_ids"])
    return 0


def _run_loop(controller: EmergencyController, agent_ids: list[str]) -> None:
    """Wire shutdown signals (entrypoint's job) and drive the restart-safe loop.

    Signal handling lives HERE, not in :mod:`app.loop`, so the loop stays
    trivially unit-testable. SIGTERM/SIGINT set a flag that the loop's ``stop``
    predicate observes for graceful shutdown.
    """
    import signal
    import time

    from app.loop import run_forever

    stop_requested = {"value": False}

    def _request_stop(_signum: int, _frame: object) -> None:
        stop_requested["value"] = True

    for signame in ("SIGTERM", "SIGINT"):
        signum = getattr(signal, signame, None)
        if signum is not None:
            try:
                signal.signal(signum, _request_stop)
            except (ValueError, OSError):  # pragma: no cover -- non-main thread etc.
                pass

    run_forever(
        controller,
        agent_ids,
        clock=time.monotonic,
        sleep=time.sleep,
        stop=lambda: stop_requested["value"],
        min_interval_ms=_LOOP_MIN_INTERVAL_MS,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
