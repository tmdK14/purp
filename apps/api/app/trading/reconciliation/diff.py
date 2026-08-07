"""Pure reconciliation diff logic (Plan 2).

Compares local ledger-derived expectations against authoritative venue state
and returns typed incident specs plus whether new exposure may proceed. It
never mutates anything and never "wins" a disagreement — it only reports it, so
the service layer can record every mismatch as a durable incident (contract
§Reconciliation).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

# Incident reasons — must match the ck_recon_incident_reason CHECK.
POSITION_MISMATCH = "POSITION_MISMATCH"
ORDER_MISMATCH = "ORDER_MISMATCH"
UNKNOWN_ORDER = "UNKNOWN_ORDER"
BALANCE_MISMATCH = "BALANCE_MISMATCH"
STALE_DATA = "STALE_DATA"
NONCE_MISMATCH = "NONCE_MISMATCH"

SEV_INFO = "info"
SEV_WARNING = "warning"
SEV_CRITICAL = "critical"


@dataclass(frozen=True, slots=True)
class IncidentSpec:
    reason: str
    severity: str
    expected: dict
    observed: dict
    exposure_impact: str
    corrective_action: str


@dataclass(frozen=True, slots=True)
class DiffResult:
    incidents: tuple[IncidentSpec, ...] = ()
    exposure_change_allowed: bool = True

    @property
    def blocked(self) -> bool:
        return not self.exposure_change_allowed


def _blocks(incidents: list[IncidentSpec]) -> bool:
    # Any critical incident, or any unknown-order / mismatch, blocks new exposure.
    blocking = {POSITION_MISMATCH, ORDER_MISMATCH, UNKNOWN_ORDER, STALE_DATA}
    return any(i.reason in blocking or i.severity == SEV_CRITICAL for i in incidents)


def diff_positions(
    local: dict[int, Decimal], venue: dict[int, Decimal]
) -> list[IncidentSpec]:
    """One POSITION_MISMATCH per market where local != venue signed size."""
    incidents: list[IncidentSpec] = []
    for market_id in sorted(set(local) | set(venue)):
        lo = local.get(market_id, Decimal(0))
        ve = venue.get(market_id, Decimal(0))
        if lo != ve:
            incidents.append(
                IncidentSpec(
                    reason=POSITION_MISMATCH,
                    severity=SEV_CRITICAL,
                    expected={"market_id": market_id, "signed_size": str(lo)},
                    observed={"market_id": market_id, "signed_size": str(ve)},
                    exposure_impact="blocks new exposure until resolved",
                    corrective_action=(
                        "halt strategy; reconcile the venue position before "
                        "any new order"
                    ),
                )
            )
    return incidents


def diff_open_orders(
    local_open: set[int], venue_open: set[int]
) -> list[IncidentSpec]:
    """ORDER_MISMATCH when our open-order set disagrees with the venue's."""
    missing_locally = venue_open - local_open  # venue has an order we don't track
    missing_at_venue = local_open - venue_open  # we think open, venue doesn't
    incidents: list[IncidentSpec] = []
    if missing_locally or missing_at_venue:
        incidents.append(
            IncidentSpec(
                reason=ORDER_MISMATCH,
                severity=SEV_CRITICAL,
                expected={"open_client_order_indexes": sorted(local_open)},
                observed={"open_client_order_indexes": sorted(venue_open)},
                exposure_impact="blocks new exposure until resolved",
                corrective_action="reconcile open orders before any new order",
            )
        )
    return incidents


def unknown_order_incidents(unknown_coids: set[int]) -> list[IncidentSpec]:
    if not unknown_coids:
        return []
    return [
        IncidentSpec(
            reason=UNKNOWN_ORDER,
            severity=SEV_CRITICAL,
            expected={"resolved": True},
            observed={"unknown_client_order_indexes": sorted(unknown_coids)},
            exposure_impact="blocks all position-changing orders for the agent",
            corrective_action=(
                "resolve each UNKNOWN order by its client_order_index against "
                "authoritative venue state; never resubmit"
            ),
        )
    ]


def stale_data_incident(age_seconds: float, limit_seconds: float) -> list[IncidentSpec]:
    if age_seconds <= limit_seconds:
        return []
    return [
        IncidentSpec(
            reason=STALE_DATA,
            severity=SEV_CRITICAL,
            expected={"max_age_seconds": limit_seconds},
            observed={"age_seconds": age_seconds},
            exposure_impact="blocks new exposure until fresh data returns",
            corrective_action="pause submissions until market data is fresh",
        )
    ]


def balance_incident(local: Decimal | None, venue: Decimal) -> list[IncidentSpec]:
    # Balance disagreement is a warning (does not itself block exposure) unless a
    # position/order mismatch accompanies it.
    if local is None or local == venue:
        return []
    return [
        IncidentSpec(
            reason=BALANCE_MISMATCH,
            severity=SEV_WARNING,
            expected={"collateral": str(local)},
            observed={"collateral": str(venue)},
            exposure_impact="informational; recorded for audit",
            corrective_action="review collateral accounting",
        )
    ]


def combine(*groups: list[IncidentSpec]) -> DiffResult:
    incidents: list[IncidentSpec] = []
    for group in groups:
        incidents.extend(group)
    return DiffResult(
        incidents=tuple(incidents),
        exposure_change_allowed=not _blocks(incidents),
    )
