"""Admin agent-lifecycle controls (Phase 6 WS2 Task 6): pause / resume.

Controls 1-2 of the admin-controls surface. Every endpoint in this module
funnels through :func:`app.v1.admin_controls.execute_admin_control` so the
reason/confirm validation, idempotency claim, target lock, mutation, audit
event, and single commit are always atomic and cannot be bypassed by a
future control -- see ``admin_controls.py`` for the full 8-step sequence.

Task 7+ extends this same ``admin_controls_router`` with further admin
controls; keep this module's helpers (``_load_agent``, the pause/resume
``apply`` functions) narrowly scoped to controls 1-2 so later controls do not
inherit unrelated behavior by accident.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session, select

from ..database import get_session
from ..models import AgentDeployment, StrategyAgent
from .admin_auth import AdminPrincipal, require_admin_principal
from .admin_controls import AdminControlRequest, execute_admin_control
from .domain import DeploymentStatus, InvalidStateTransition, validate_transition
from .errors import ErrorCode, V1Error, request_id
from .routes import _idempotency_key

admin_controls_router = APIRouter(prefix="/v1/admin", tags=["admin-controls"])

# Stable provenance marker recorded on `AgentDeployment.status_reason` when a
# deployment is paused via this admin control -- resume must only ever act on
# deployments carrying this exact marker, never on owner- or risk-paused ones.
ADMIN_PAUSE_MARKER = "admin_paused"

# Runtime-capable == a deployment currently doing (or about to do) live work.
# Mirrors the owner-pause allowed set in `lifecycle.py::transition_owner_deployment`.
_PAUSABLE_STATUSES = frozenset(
    {DeploymentStatus.RUNNING.value, DeploymentStatus.DEGRADED.value, DeploymentStatus.DISCONNECTED.value}
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _dump(deployment: AgentDeployment) -> dict[str, Any]:
    return deployment.model_dump(mode="json")


def _load_agent(session: Session, agent_id: int) -> StrategyAgent:
    agent = session.get(StrategyAgent, agent_id)
    if agent is None:
        raise V1Error(404, ErrorCode.AGENT_NOT_FOUND, "agent not found")
    return agent


def _lock_agent(session: Session, agent_id: int) -> StrategyAgent:
    return session.exec(
        select(StrategyAgent).where(StrategyAgent.id == agent_id).with_for_update()
    ).one()


def _locked_deployments(session: Session, agent_id: int) -> list[AgentDeployment]:
    return list(
        session.exec(
            select(AgentDeployment)
            .where(AgentDeployment.agent_id == agent_id)
            .order_by(AgentDeployment.id)
            .with_for_update()
        ).all()
    )


def _pause_apply(session: Session, agent: StrategyAgent) -> tuple[dict, dict, dict]:
    """Pause every runtime-capable deployment of `agent`, all-or-nothing.

    Runs entirely inside `execute_admin_control`'s single transaction: if
    `validate_transition` raises for any pausable deployment, the exception
    propagates out of this function (and out of `execute_admin_control`)
    before the framework's one `session.commit()` -- so no partial pause is
    ever persisted.
    """
    now = _now()
    deployments = _locked_deployments(session, agent.id)
    pausable = [item for item in deployments if item.status in _PAUSABLE_STATUSES]
    if not pausable:
        raise V1Error(
            409, ErrorCode.IDEMPOTENCY_CONFLICT, "agent has no deployment that can pause"
        )

    before = {"deployments": [_dump(item) for item in pausable]}
    paused_ids: list[int] = []
    for deployment in pausable:
        deployment.status = validate_transition(
            DeploymentStatus(deployment.status), DeploymentStatus.PAUSED
        ).value
        deployment.status_reason = ADMIN_PAUSE_MARKER
        deployment.state_version += 1
        deployment.updated_at = now
        session.add(deployment)
        paused_ids.append(deployment.id)

    agent.status = "paused"
    agent.updated_at = now
    session.add(agent)

    after = {"deployments": [_dump(item) for item in pausable]}
    response_body = {
        "agent_id": agent.id,
        "action": "pause",
        "paused_deployment_ids": paused_ids,
    }
    return before, after, response_body


def _resume_apply(session: Session, agent: StrategyAgent) -> tuple[dict, dict, dict]:
    """Resume only deployments this control previously admin-paused.

    A deployment carrying the admin-pause marker whose transition is
    rejected by `validate_transition` (the same state-machine gate every
    other lifecycle path uses -- no bypass) simply stays paused; it is never
    forced. Deployments paused for any other reason (owner, risk) are never
    even considered here -- the admin-pause marker filter excludes them
    up front.
    """
    now = _now()
    deployments = _locked_deployments(session, agent.id)
    admin_paused = [
        item
        for item in deployments
        if item.status == DeploymentStatus.PAUSED.value and item.status_reason == ADMIN_PAUSE_MARKER
    ]
    if not admin_paused:
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "agent has no admin-paused deployment to resume",
        )

    before = {"deployments": [_dump(item) for item in admin_paused]}
    resumed_ids: list[int] = []
    still_paused_ids: list[int] = []
    for deployment in admin_paused:
        try:
            new_status = validate_transition(
                DeploymentStatus.PAUSED, DeploymentStatus.STARTING
            ).value
        except InvalidStateTransition:
            still_paused_ids.append(deployment.id)
            continue
        deployment.status = new_status
        deployment.status_reason = "Resumed by admin."
        deployment.state_version += 1
        deployment.updated_at = now
        session.add(deployment)
        resumed_ids.append(deployment.id)

    if resumed_ids:
        agent.status = "testing"
        agent.updated_at = now
        session.add(agent)

    after = {"deployments": [_dump(item) for item in admin_paused]}
    response_body = {
        "agent_id": agent.id,
        "action": "resume",
        "resumed_deployment_ids": resumed_ids,
        "still_paused_deployment_ids": still_paused_ids,
    }
    return before, after, response_body


@admin_controls_router.post(
    "/agents/{agent_id}/pause",
    operation_id="adminAgentPause",
    summary="Pause every runtime-capable deployment of an agent",
    description=(
        "Atomically pauses every current runtime-capable deployment "
        "(running/degraded/disconnected) of the agent, all-or-nothing, and "
        "records admin-pause provenance on each so `resume` can later act on "
        "exactly these deployments and no others."
    ),
)
def admin_agent_pause_endpoint(
    agent_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    _load_agent(session, agent_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/agents/{agent_id}/pause",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_agent(db, agent_id),
        apply=_pause_apply,
        audit_action="admin.agent.pause",
        resource_type="agent",
        resource_id=str(agent_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


@admin_controls_router.post(
    "/agents/{agent_id}/resume",
    operation_id="adminAgentResume",
    summary="Resume an agent's admin-paused deployments",
    description=(
        "Resumes only the deployments this admin control previously paused "
        "(identified by admin-pause provenance) -- deployments paused by the "
        "owner or by risk are left untouched. Never bypasses the existing "
        "state-transition validation: a deployment that cannot legally "
        "resume stays paused."
    ),
)
def admin_agent_resume_endpoint(
    agent_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    _load_agent(session, agent_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/agents/{agent_id}/resume",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_agent(db, agent_id),
        apply=_resume_apply,
        audit_action="admin.agent.resume",
        resource_type="agent",
        resource_id=str(agent_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}
