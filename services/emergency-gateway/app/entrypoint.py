"""Emergency gateway entrypoint (Plan 3).

Builds the minimal ``EmergencyGateway`` (closed 4-operation surface) and, in the
deployed boundary, serves it behind IAP/an authenticated LB with mTLS to the
private emergency controller. Holds no credentials and signs nothing.
"""
from __future__ import annotations

import os

from app.gateway import EmergencyControllerClient, EmergencyGateway


def build_gateway(controller: EmergencyControllerClient) -> EmergencyGateway:
    token = os.environ.get("PURP_EMERGENCY_GATEWAY_TOKEN", "")
    return EmergencyGateway(controller=controller, auth_token=token)


def main() -> int:  # pragma: no cover - the authenticated server runs only in GCP
    raise SystemExit(
        "The emergency gateway runs behind IAP/authenticated LB with mTLS to the "
        "private emergency controller. Wire the controller client + transport at "
        "deploy time (see plan3-gcp-deployment.md)."
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
