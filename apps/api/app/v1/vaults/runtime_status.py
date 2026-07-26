"""Shared derivation of the coarse public ``runtime_status`` label.

Both ``marketplace_metrics.refresh_marketplace_metrics`` (the precomputed
explore-list projection) and the public agent detail endpoint
(``app/v1/public_routes.py``) need to turn an agent's most recent
``AgentDeployment`` into the same four-value public label. Sharing this one
function is what keeps the online/stale/offline thresholds from silently
drifting apart between the two call sites.

``running`` -> ``online``, ``degraded`` -> ``stale`` (the runtime-health job
only reaches ``degraded`` once heartbeats are already lagging), everything
else (``disconnected``, ``pending``, ``starting``, ``paused``, ``stopping``,
``stopped``, ``killed``, ``failed``) -> ``offline``, and no deployment at all
-> ``none``.
"""
from __future__ import annotations

from datetime import timezone

from ...models import AgentDeployment


def runtime_status_from_deployment(deployment: AgentDeployment | None) -> str:
    if deployment is None:
        return "none"
    if deployment.status == "running":
        return "online"
    if deployment.status == "degraded":
        return "stale"
    return "offline"


def latest_deployment(deployments: list[AgentDeployment]) -> AgentDeployment | None:
    """The most-recently-active deployment from an already-loaded list.

    Mirrors ``refresh_marketplace_metrics``'s tie-break exactly: rank by
    ``last_heartbeat_at`` when present, else ``created_at``, both normalized
    to UTC before comparison.
    """
    latest: AgentDeployment | None = None
    latest_key = None
    for deployment in deployments:
        key = deployment.last_heartbeat_at or deployment.created_at
        key = key if key.tzinfo else key.replace(tzinfo=timezone.utc)
        if latest is None or key > latest_key:
            latest = deployment
            latest_key = key
    return latest
