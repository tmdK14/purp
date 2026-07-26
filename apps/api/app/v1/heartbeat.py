"""Throttled custom-runtime heartbeat projection and restoration transitions."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..config import settings
from ..models import AgentDeployment, StrategyAgent
from .errors import ErrorCode, V1Error
from .credentials import TERMINAL_DEPLOYMENT_STATUSES
from .models import AgentApiKey, RuntimeEvent, RuntimeHeartbeatRetiredBoot
from .redaction import redact_bounded_details
from .runtime_auth import RuntimePrincipal
from .schemas import HeartbeatOut, HeartbeatRequest


RESTORE_ON_HEARTBEAT = {"pending", "starting", "degraded", "disconnected"}
TRANSITION_EVENT_UNIQUE_INDEX = "uq_runtime_event_transition_version"


def _as_utc(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def database_now(session: Session) -> datetime:
    """Read the authoritative time from the current database connection."""
    return _as_utc(session.exec(select(func.current_timestamp())).one())


def lock_agent(session: Session, agent_id: int) -> None:
    """Lock the owning agent row *before* its deployment row.

    Establishes a single global lock order shared with the owner-side pause path
    (``transition_owner_deployment`` locks ``strategy_agents`` then
    ``agent_deployments``): agent first, deployment second. Without this, a
    heartbeat locks the deployment first and then takes an implicit
    ``FOR KEY SHARE`` on the agent (via the ``RuntimeEvent`` foreign-key insert),
    which is the reverse order and deadlocks a concurrent pause on PostgreSQL.

    Uses ``FOR KEY SHARE`` -- the same strength the later FK insert would take --
    so ordinary heartbeats do not serialize against each other, while still
    conflicting with the pause's ``FOR UPDATE`` on the agent row. No-op on
    SQLite, which has no row-level locking.
    """
    if session.bind is None or session.bind.dialect.name != "postgresql":
        return
    session.exec(
        select(StrategyAgent)
        .where(StrategyAgent.id == agent_id)
        .with_for_update(read=True, key_share=True)
    ).one_or_none()


def lock_deployment(session: Session, deployment_id: int) -> AgentDeployment:
    query = select(AgentDeployment).where(AgentDeployment.id == deployment_id)
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    deployment = session.exec(query).one_or_none()
    if deployment is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential deployment is unavailable",
        )
    return deployment


def _sequence_rejection(current_sequence: int | None = None) -> V1Error:
    details = (
        {"minimum_sequence": current_sequence + 1}
        if current_sequence is not None
        else {}
    )
    return V1Error(
        409,
        ErrorCode.VALIDATION_ERROR,
        "Heartbeat sequence must increase within the authoritative runtime boot",
        details,
    )


def claim_heartbeat_watermark(
    session: Session,
    *,
    deployment_id: int,
    runtime_boot_id: str,
    sequence: int,
    now: datetime,
) -> bool:
    """Atomically advance accepted request order, returning whether boot changed."""
    for _attempt in range(8):
        same_boot_winner = session.exec(
            update(AgentDeployment)
            .where(
                AgentDeployment.id == deployment_id,
                AgentDeployment.accepted_runtime_boot_id == runtime_boot_id,
                or_(
                    AgentDeployment.accepted_heartbeat_sequence.is_(None),
                    AgentDeployment.accepted_heartbeat_sequence < sequence,
                ),
            )
            .values(accepted_heartbeat_sequence=sequence)
            .returning(AgentDeployment.id)
            .execution_options(synchronize_session=False)
        ).first()
        if same_boot_winner is not None:
            return False

        accepted = session.exec(
            select(
                AgentDeployment.accepted_runtime_boot_id,
                AgentDeployment.accepted_heartbeat_sequence,
            ).where(AgentDeployment.id == deployment_id)
        ).one_or_none()
        if accepted is None:
            raise V1Error(
                409,
                ErrorCode.DEPLOYMENT_UNAVAILABLE,
                "Credential deployment is unavailable",
            )
        current_boot_id, current_sequence = accepted
        if current_boot_id == runtime_boot_id:
            raise _sequence_rejection(current_sequence)

        retired = session.exec(
            select(RuntimeHeartbeatRetiredBoot.id).where(
                RuntimeHeartbeatRetiredBoot.deployment_id == deployment_id,
                RuntimeHeartbeatRetiredBoot.runtime_boot_id == runtime_boot_id,
            )
        ).first()
        if retired is not None:
            raise V1Error(
                409,
                ErrorCode.VALIDATION_ERROR,
                "Runtime boot has been superseded",
            )

        expected_sequence = (
            AgentDeployment.accepted_heartbeat_sequence.is_(None)
            if current_sequence is None
            else AgentDeployment.accepted_heartbeat_sequence == current_sequence
        )
        new_boot_winner = session.exec(
            update(AgentDeployment)
            .where(
                AgentDeployment.id == deployment_id,
                AgentDeployment.accepted_runtime_boot_id == current_boot_id,
                expected_sequence,
            )
            .values(
                accepted_runtime_boot_id=runtime_boot_id,
                accepted_heartbeat_sequence=sequence,
            )
            .returning(AgentDeployment.id)
            .execution_options(synchronize_session=False)
        ).first()
        if new_boot_winner is None:
            session.expire_all()
            continue
        if current_boot_id:
            session.add(
                RuntimeHeartbeatRetiredBoot(
                    deployment_id=deployment_id,
                    runtime_boot_id=current_boot_id,
                    retired_at=now,
                )
            )
            session.flush()
        return True

    raise V1Error(
        409,
        ErrorCode.DEPLOYMENT_UNAVAILABLE,
        "Heartbeat authority changed while the request was processed",
    )


def reject_terminal_deployment(
    session: Session, deployment: AgentDeployment, now: datetime
) -> None:
    if deployment.status not in TERMINAL_DEPLOYMENT_STATUSES:
        return
    if deployment.status in {"stopped", "killed"}:
        session.exec(
            update(AgentApiKey)
            .where(
                AgentApiKey.deployment_id == deployment.id,
                AgentApiKey.revoked_at.is_(None),
            )
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )
        session.commit()
    raise V1Error(
        409,
        ErrorCode.DEPLOYMENT_UNAVAILABLE,
        "Credential deployment is terminal",
    )


def _transition_statement(
    *,
    deployment_id: int,
    expected_status: str,
    expected_version: int,
    target_status: str,
    now: datetime,
):
    return (
        update(AgentDeployment)
        .where(
            AgentDeployment.id == deployment_id,
            AgentDeployment.status == expected_status,
            AgentDeployment.state_version == expected_version,
        )
        .values(
            status=target_status,
            state_version=AgentDeployment.state_version + 1,
            updated_at=now,
        )
        .returning(
            AgentDeployment.id,
            AgentDeployment.agent_id,
            AgentDeployment.status,
            AgentDeployment.state_version,
        )
    )


def _append_transition_event(
    session: Session,
    *,
    agent_id: int,
    deployment_id: int,
    expected_status: str,
    target_status: str,
    state_version: int,
    now: datetime,
    credential_id: int | None,
) -> None:
    event = RuntimeEvent(
        agent_id=agent_id,
        deployment_id=deployment_id,
        event_type=f"deployment.{target_status}",
        credential_id=credential_id,
        transition_from=expected_status,
        transition_to=target_status,
        state_version=state_version,
        severity="warning" if target_status in {"degraded", "disconnected"} else "info",
        message=f"Deployment transitioned from {expected_status} to {target_status}",
        payload={},
        created_at=now,
    )
    try:
        with session.begin_nested():
            session.add(event)
            session.flush()
    except IntegrityError as error:
        original = error.orig
        diagnostic = getattr(original, "diag", None)
        constraint_name = getattr(diagnostic, "constraint_name", None)
        sqlite_unique_columns = (
            "unique constraint failed: runtime_events.deployment_id, "
            "runtime_events.event_type, runtime_events.state_version"
        )
        is_transition_unique_violation = (
            constraint_name == TRANSITION_EVENT_UNIQUE_INDEX
            or sqlite_unique_columns in str(original).lower()
        )
        if not is_transition_unique_violation:
            raise error
        duplicate = session.exec(
            select(RuntimeEvent.id).where(
                RuntimeEvent.deployment_id == deployment_id,
                RuntimeEvent.event_type == event.event_type,
                RuntimeEvent.state_version == state_version,
                RuntimeEvent.transition_from == expected_status,
                RuntimeEvent.transition_to == target_status,
            )
        ).first()
        if duplicate is None:
            raise error


def _reload_deployment(session: Session, deployment_id: int) -> AgentDeployment:
    session.expire_all()
    deployment = session.get(AgentDeployment, deployment_id)
    if deployment is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Credential deployment is unavailable",
        )
    return deployment


def transition_if_changed(
    session: Session,
    deployment: AgentDeployment,
    target_status: str,
    now: datetime,
    *,
    credential_id: int,
) -> AgentDeployment:
    if deployment.status == target_status:
        return deployment
    expected_status = deployment.status
    expected_version = deployment.state_version
    row = session.exec(
        _transition_statement(
            deployment_id=deployment.id,
            expected_status=expected_status,
            expected_version=expected_version,
            target_status=target_status,
            now=now,
        ).execution_options(synchronize_session=False)
    ).first()
    if row is None:
        current = _reload_deployment(session, deployment.id)
        if current.status != target_status:
            raise V1Error(
                409,
                ErrorCode.DEPLOYMENT_UNAVAILABLE,
                "Deployment state changed while heartbeat was processed",
            )
        return current
    mapping = row._mapping
    _append_transition_event(
        session,
        agent_id=mapping["agent_id"],
        deployment_id=mapping["id"],
        expected_status=expected_status,
        target_status=target_status,
        state_version=mapping["state_version"],
        now=now,
        credential_id=credential_id,
    )
    return _reload_deployment(session, deployment.id)


def _projection_payload(request: HeartbeatRequest) -> dict:
    return redact_bounded_details(
        {
            "runtime_status": request.runtime_status,
            "strategy_status": request.strategy_status,
            "uptime_seconds": request.uptime_seconds,
            "metadata": request.metadata,
        }
    )


def persist_projection_if_due(
    session: Session,
    deployment: AgentDeployment,
    principal: RuntimePrincipal,
    request: HeartbeatRequest,
    now: datetime,
    *,
    new_boot: bool,
) -> AgentDeployment:
    cutoff = now - timedelta(seconds=settings.runtime_heartbeat_persist_seconds)
    due = or_(
        AgentDeployment.last_heartbeat_persisted_at.is_(None),
        AgentDeployment.last_heartbeat_persisted_at <= cutoff,
    )
    if new_boot:
        due = or_(due, AgentDeployment.runtime_boot_id != request.runtime_boot_id)
    statement = (
        update(AgentDeployment)
        .where(
            AgentDeployment.id == deployment.id,
            AgentDeployment.status == deployment.status,
            AgentDeployment.state_version == deployment.state_version,
            due,
        )
        .values(
            heartbeat_sequence=request.sequence,
            runtime_boot_id=request.runtime_boot_id,
            runtime_protocol_version=principal.protocol_version,
            sdk_version=principal.sdk_version,
            runtime_version=principal.runtime_version,
            runtime_language=request.runtime_language,
            runtime_metadata=_projection_payload(request),
            last_heartbeat_at=now,
            last_heartbeat_persisted_at=now,
            updated_at=now,
            last_error=(
                ""
                if request.runtime_status != "degraded"
                else redact_bounded_details({"error": request.strategy_status})["error"]
            ),
        )
        .returning(AgentDeployment.id)
        .execution_options(synchronize_session=False)
    )
    session.exec(statement).first()
    return _reload_deployment(session, deployment.id)


def persist_error_if_present(
    session: Session,
    deployment: AgentDeployment,
    request: HeartbeatRequest,
    now: datetime,
) -> AgentDeployment:
    if request.runtime_status != "degraded":
        return deployment
    safe_error = redact_bounded_details({"error": request.strategy_status})["error"]
    statement = (
        update(AgentDeployment)
        .where(
            AgentDeployment.id == deployment.id,
            AgentDeployment.status == deployment.status,
            AgentDeployment.state_version == deployment.state_version,
        )
        .values(last_error=safe_error, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    session.exec(statement)
    return _reload_deployment(session, deployment.id)


def sample_healthy_if_due(
    session: Session,
    deployment: AgentDeployment,
    principal: RuntimePrincipal,
    request: HeartbeatRequest,
    now: datetime,
) -> None:
    if request.runtime_status != "healthy":
        return
    cutoff = now - timedelta(seconds=settings.runtime_healthy_sample_seconds)
    statement = (
        update(AgentDeployment)
        .where(
            AgentDeployment.id == deployment.id,
            AgentDeployment.status == deployment.status,
            AgentDeployment.state_version == deployment.state_version,
            or_(
                AgentDeployment.last_healthy_sample_at.is_(None),
                AgentDeployment.last_healthy_sample_at <= cutoff,
            ),
        )
        .values(last_healthy_sample_at=now)
        .returning(AgentDeployment.id)
        .execution_options(synchronize_session=False)
    )
    winner = session.exec(statement).first()
    if winner is None:
        return
    session.add(
        RuntimeEvent(
            agent_id=principal.agent_id,
            deployment_id=deployment.id,
            event_type="runtime.heartbeat",
            credential_id=principal.credential_id,
            severity="info",
            message="Healthy runtime heartbeat accepted",
            payload=redact_bounded_details(
                {
                    "runtime_status": request.runtime_status,
                    "runtime_language": request.runtime_language,
                }
            ),
            created_at=now,
        )
    )


def heartbeat_response(deployment: AgentDeployment, now: datetime) -> HeartbeatOut:
    close_only = deployment.status in {"paused", "stopping"}
    return HeartbeatOut(
        next_heartbeat_seconds=settings.runtime_heartbeat_interval_seconds,
        server_time=now,
        deployment_state=deployment.status,
        state_version=deployment.state_version,
        close_only=close_only,
        must_stop=deployment.status == "stopping",
    )


def accept_heartbeat(
    session: Session,
    principal: RuntimePrincipal,
    request: HeartbeatRequest,
    *,
    commit: bool = True,
) -> HeartbeatOut:
    """Accept one authenticated heartbeat in an atomic, guarded transaction."""
    try:
        # Lock the owning agent row before the deployment row so this path and
        # the owner-side pause path share one global lock order (agent ->
        # deployment), preventing a pause/heartbeat deadlock on PostgreSQL.
        lock_agent(session, principal.agent_id)
        deployment = lock_deployment(session, principal.deployment_id)
        if deployment.agent_id != principal.agent_id:
            raise V1Error(
                409,
                ErrorCode.DEPLOYMENT_UNAVAILABLE,
                "Credential deployment binding is invalid",
            )
        now = database_now(session)
        reject_terminal_deployment(session, deployment, now)
        new_boot = claim_heartbeat_watermark(
            session,
            deployment_id=deployment.id,
            runtime_boot_id=request.runtime_boot_id,
            sequence=request.sequence,
            now=now,
        )
        target = (
            "running"
            if deployment.status in RESTORE_ON_HEARTBEAT
            else deployment.status
        )
        deployment = transition_if_changed(
            session,
            deployment,
            target,
            now,
            credential_id=principal.credential_id,
        )
        deployment = persist_error_if_present(session, deployment, request, now)
        deployment = persist_projection_if_due(
            session,
            deployment,
            principal,
            request,
            now,
            new_boot=new_boot,
        )
        sample_healthy_if_due(session, deployment, principal, request, now)
        if commit:
            session.commit()
        else:
            session.flush()
        deployment = _reload_deployment(session, deployment.id)
        return heartbeat_response(deployment, now)
    except Exception:
        session.rollback()
        raise
