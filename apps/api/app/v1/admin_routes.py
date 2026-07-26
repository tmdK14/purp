"""Admin agent-lifecycle and vault controls (Phase 6 WS2 Tasks 6-7).

Controls 1-2 (pause/resume) and 3-4 (vault deposits close/open) of the
admin-controls surface. Every endpoint in this module funnels through
:func:`app.v1.admin_controls.execute_admin_control` so the reason/confirm
validation, idempotency claim, target lock, mutation, audit event, and single
commit are always atomic and cannot be bypassed by a future control -- see
``admin_controls.py`` for the full 8-step sequence.

Task 8+ extends this same ``admin_controls_router`` with further admin
controls; keep each control's helpers narrowly scoped so later controls do
not inherit unrelated behavior by accident.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlmodel import Session, select

from ..config import settings
from ..database import get_session
from ..models import AgentDeployment, Market, StrategyAgent
from .admin_auth import AdminPrincipal, require_admin_principal
from .admin_controls import AdminControlRequest, execute_admin_control
from .credentials import revoke_credential_in_transaction
from .domain import DeploymentStatus, InvalidStateTransition, validate_transition
from .errors import ErrorCode, V1Error, request_id
from .feature_flags import (
    EmergencyFlagState,
    FeatureFlag,
    emergency_flag_state,
    set_emergency_flag_disabled_in_transaction,
)
from .models import AgentApiKey, FeatureFlagOverride, Vault, VaultRiskLimits, VaultRiskState
from .money import q
from .reconciliation_diagnostics import (
    ReconciliationRunRequest,
    all_vaults,
    resolve_market,
    resolve_vault_for_agent,
    run_diagnostics,
    vaults_for_market,
    vaults_for_period,
)
from .risk.state import _clear_flags, enter_close_only, ensure_risk_state
from .routes import _idempotency_key
from .vaults.nav import compute_nav, record_snapshot, require_available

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


# ---------------------------------------------------------------------------
# Controls 3-4 (Task 7): vault deposits close / open.
# ---------------------------------------------------------------------------


def _load_vault(session: Session, vault_id: int) -> Vault:
    vault = session.get(Vault, vault_id)
    if vault is None:
        raise HTTPException(status_code=404, detail="vault not found")
    return vault


def _lock_vault(session: Session, vault_id: int) -> Vault:
    return session.exec(
        select(Vault).where(Vault.id == vault_id).with_for_update()
    ).one()


def _effective_deposits_available(session: Session, vault: Vault) -> EmergencyFlagState:
    """A vault only actually accepts deposits when BOTH the vault's own
    `deposits_enabled` flag AND the global `paper_deposits_enabled` emergency
    flag are on. Uses `emergency_flag_state`, the SAME resolver enforced by
    the real gate (`vaults/deposits.py::_validate_deposit`), so this admin
    display can never diverge from what a real deposit attempt would do.
    Opening a single vault must never look like it bypasses a global
    deposits-disabled flag.
    """
    return emergency_flag_state(session, FeatureFlag.PAPER_DEPOSITS, config=settings)


def _deposits_close_apply(session: Session, vault: Vault) -> tuple[dict, dict, dict]:
    if not vault.deposits_enabled:
        raise V1Error(
            409, ErrorCode.IDEMPOTENCY_CONFLICT, "vault deposits are already closed"
        )

    before = {"deposits_enabled": vault.deposits_enabled}
    vault.deposits_enabled = False
    vault.updated_at = _now()
    session.add(vault)
    after = {"deposits_enabled": vault.deposits_enabled}

    response_body = {
        "vault_id": vault.id,
        "action": "deposits_close",
        "deposits_enabled": vault.deposits_enabled,
    }
    return before, after, response_body


def _deposits_open_apply(session: Session, vault: Vault) -> tuple[dict, dict, dict]:
    if vault.deposits_enabled:
        raise V1Error(
            409, ErrorCode.IDEMPOTENCY_CONFLICT, "vault deposits are already open"
        )

    before = {"deposits_enabled": vault.deposits_enabled}
    vault.deposits_enabled = True
    vault.updated_at = _now()
    session.add(vault)
    after = {"deposits_enabled": vault.deposits_enabled}

    # Opening the vault never bypasses the global `paper_deposits_enabled`
    # emergency flag: the response surfaces both the vault-local flag this
    # control just set and the effective (both-gates) availability -- computed
    # with the SAME `emergency_flag_state` resolver the real deposit gate
    # enforces -- so a caller can never mistake "vault-open" for "actually
    # accepting deposits" while the global flag is off, and this display can
    # never diverge from real enforcement.
    flag_state = _effective_deposits_available(session, vault)
    response_body = {
        "vault_id": vault.id,
        "action": "deposits_open",
        "deposits_enabled": vault.deposits_enabled,
        "effective_deposits_available": bool(vault.deposits_enabled) and flag_state.effective,
        "paper_deposits_env_baseline": flag_state.env_baseline,
        "paper_deposits_global_override": flag_state.global_override,
    }
    return before, after, response_body


@admin_controls_router.post(
    "/vaults/{vault_id}/deposits/close",
    operation_id="adminVaultDepositsClose",
    summary="Close a vault's deposits",
    description=(
        "Sets the vault's `deposits_enabled` flag to false, blocking new "
        "deposit attempts on this vault. Idempotent: closing an "
        "already-closed vault under the same idempotency key replays the "
        "stored result."
    ),
)
def admin_vault_deposits_close_endpoint(
    vault_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    _load_vault(session, vault_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/vaults/{vault_id}/deposits/close",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_vault(db, vault_id),
        apply=_deposits_close_apply,
        audit_action="admin.vault.deposits_close",
        resource_type="vault",
        resource_id=str(vault_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


@admin_controls_router.post(
    "/vaults/{vault_id}/deposits/open",
    operation_id="adminVaultDepositsOpen",
    summary="Open a vault's deposits",
    description=(
        "Sets the vault's `deposits_enabled` flag to true. The response "
        "reports both the vault-local `deposits_enabled` value this control "
        "just set and `effective_deposits_available`, which additionally "
        "requires the global `paper_deposits_enabled` emergency flag (resolved "
        "with the same `emergency_flag_state` the real deposit gate enforces) "
        "-- opening one vault never overrides a global deposits-disabled flag, "
        "and this display can never diverge from real enforcement. "
        "`paper_deposits_env_baseline` and `paper_deposits_global_override` "
        "are also surfaced so an operator can see why deposits are "
        "unavailable when they are."
    ),
)
def admin_vault_deposits_open_endpoint(
    vault_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    _load_vault(session, vault_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/vaults/{vault_id}/deposits/open",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_vault(db, vault_id),
        apply=_deposits_open_apply,
        audit_action="admin.vault.deposits_open",
        resource_type="vault",
        resource_id=str(vault_id),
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


# ---------------------------------------------------------------------------
# Controls 5a-5b (Task 8): vault close-only manual SET / CLEAR, source-aware.
# ---------------------------------------------------------------------------

# The one reason this control ever writes, and the sole vocabulary entry it
# is authorised to touch -- see `.risk.state._REASON_PRECEDENCE`, where
# ``manual`` sits between ``disconnected`` and ``drawdown``. Only ``drawdown``
# outranks it; every other reason (``paused``, ``daily_loss``,
# ``disconnected``) is weaker.
_MANUAL_CLOSE_ONLY_REASON = "manual"


def _lock_risk_state(session: Session, vault: Vault) -> VaultRiskState:
    """Return the vault's risk-state row, locked, creating it if absent.

    ``ensure_risk_state`` may insert-and-flush a fresh row; the follow-up
    ``with_for_update`` select is what actually takes the row lock this
    control's mutation needs (mirroring `_lock_vault`/`_lock_agent` above).
    """
    ensure_risk_state(session, vault)
    return session.exec(
        select(VaultRiskState).where(VaultRiskState.vault_id == vault.id).with_for_update()
    ).one()


def _any_deployment(session: Session, vault: Vault) -> AgentDeployment | None:
    """One deployment of the vault's agent, for the risk event's FK columns.

    Any deployment row works here: it is only used to populate the
    ``RuntimeEvent`` FK columns (``agent_id``/``deployment_id``) on the
    ``manual`` risk event this control emits, not to determine live runtime
    state -- see ``_any_disconnected_deployment`` for that.
    """
    return session.exec(
        select(AgentDeployment)
        .where(AgentDeployment.agent_id == vault.agent_id)
        .order_by(AgentDeployment.id)
    ).first()


def _any_disconnected_deployment(session: Session, vault: Vault) -> AgentDeployment | None:
    """Whether *any* deployment of the vault's agent is currently disconnected.

    Disconnect is recorded per-deployment (``on_runtime_disconnected`` in
    ``risk/state.py`` acts on a single ``AgentDeployment``), and an agent
    accumulates many deployment rows over redeploys. Reconstructing the
    ``disconnected`` condition from a single (e.g. oldest) deployment would
    both miss a still-disconnected *current* deployment (a safety false-
    release) and could wrongly report disconnected from a stale row that has
    long since redeployed. The correct reconstruction is therefore an
    EXISTS-any check across every deployment belonging to the agent, not a
    single row.
    """
    return session.exec(
        select(AgentDeployment).where(
            AgentDeployment.agent_id == vault.agent_id,
            AgentDeployment.status == DeploymentStatus.DISCONNECTED.value,
        )
    ).first()


def _close_only_dump(state: VaultRiskState) -> dict[str, Any]:
    return {
        "close_only": state.close_only,
        "close_only_reason": state.close_only_reason,
        "requires_manual_reset": state.requires_manual_reset,
        "close_only_manual_set_at": (
            state.close_only_manual_set_at.isoformat()
            if state.close_only_manual_set_at is not None
            else None
        ),
        "close_only_manual_actor": state.close_only_manual_actor,
    }


def _close_only_response(vault: Vault, state: VaultRiskState, action: str) -> dict[str, Any]:
    return {
        "vault_id": vault.id,
        "action": action,
        "close_only": state.close_only,
        "close_only_reason": state.close_only_reason,
        "requires_manual_reset": state.requires_manual_reset,
        "close_only_manual_actor": state.close_only_manual_actor,
    }


def _reconstruct_non_manual_reason(
    session: Session, vault: Vault, state: VaultRiskState
) -> tuple[str, bool] | None:
    """Re-derive whether a reason weaker than ``manual`` is still independently
    active, so clearing the manual source never silently drops a concurrent
    breach.

    `enter_close_only`'s monotonic-severity rule (`.risk.state`) never lets a
    weaker reason overwrite a stronger one already on file: while ``manual``
    (rank 4) is the recorded reason, a ``disconnected`` (rank 3) or
    ``daily_loss`` (rank 2) condition arriving concurrently is a silent no-op
    at the engine level -- it never gets to record itself in
    ``close_only_reason``. So this function does not read that field (it has
    nothing to read); instead it re-checks the same live conditions the
    engine itself checks when it *first* decides to enter one of these
    reasons (`on_runtime_disconnected`, `on_daily_loss_breached`), strongest
    first. ``drawdown`` (rank 5) is not reconstructed here: it outranks
    ``manual`` and would already have taken over ``close_only_reason``
    itself, which the caller checks before ever reaching this function.
    """
    if _any_disconnected_deployment(session, vault) is not None:
        return "disconnected", False

    limits = session.get(VaultRiskLimits, vault.id)
    if limits is not None and limits.max_daily_loss_pct > 0 and state.day_start_nav > 0:
        nav = q(vault.net_asset_value)
        day_start_nav = q(state.day_start_nav)
        loss = q(day_start_nav - nav)
        cap = q(day_start_nav * limits.max_daily_loss_pct)
        if loss > cap:
            return "daily_loss", False

    return None


def _close_only_set_apply(
    session: Session, vault: Vault, *, admin: AdminPrincipal
) -> tuple[dict, dict, dict]:
    """Lock the vault close-only under the ``manual`` reason and record who did it.

    Precondition: the manual source must not already be set (checked via
    `close_only_manual_set_at`, not `close_only_reason` -- a stronger
    concurrent lock such as `drawdown` may already be the recorded reason
    while manual has never been set, and that must not block a first manual
    set). The actual close-only transition goes through `enter_close_only`,
    which will not downgrade an already-stronger lock (e.g. an active
    `drawdown`) -- in that case the manual provenance is still recorded (an
    admin's manual lock intent is never lost), but `close_only_reason`
    correctly stays at the stronger reason.

    A second precondition: the vault's agent must have at least one
    deployment. `enter_close_only` emits a `RuntimeEvent` row that carries
    `deployment_id` as a real foreign key -- there is no such thing as a
    valid `deployment_id=0`, and inserting one 500s on Postgres. An agent
    with zero deployments is rejected up front with a clean 409 instead.
    """
    state = _lock_risk_state(session, vault)
    if state.close_only_manual_set_at is not None:
        raise V1Error(
            409, ErrorCode.IDEMPOTENCY_CONFLICT, "vault manual close-only is already set"
        )

    deployment = _any_deployment(session, vault)
    if deployment is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "vault's agent has no deployment; close-only cannot be set",
        )

    before = _close_only_dump(state)

    enter_close_only(
        session,
        state,
        reason=_MANUAL_CLOSE_ONLY_REASON,
        requires_manual_reset=True,
        agent_id=vault.agent_id,
        deployment_id=deployment.id,
        detail={"actor": admin.actor_id},
    )

    now = _now()
    state.close_only_manual_set_at = now
    state.close_only_manual_actor = admin.actor_id
    session.add(state)

    after = _close_only_dump(state)
    response_body = _close_only_response(vault, state, "close_only_set")
    return before, after, response_body


def _close_only_clear_apply(session: Session, vault: Vault) -> tuple[dict, dict, dict]:
    """Release only the ``manual`` source, never a stronger or independently
    still-active weaker one.

    Precondition: the manual source must be set. Two cases follow:

    * ``close_only_reason`` is something other than ``manual`` -- only
      ``drawdown`` (rank 5) outranks manual (rank 4) in
      `_REASON_PRECEDENCE`, so this means drawdown has already taken over the
      recorded reason. The manual provenance is cleared, but
      `close_only`/`close_only_reason` are left completely untouched: the
      drawdown lock is never even inspected, let alone cleared.
    * ``close_only_reason`` is still ``manual`` -- `_reconstruct_non_manual_reason`
      re-checks whether a weaker concurrent condition (`disconnected`,
      `daily_loss`) is independently still active and, if so, relabels the
      still-active lock to that surviving reason (dropping
      `requires_manual_reset`, which only `drawdown`/`manual` carry). Only
      when nothing survives does `_clear_flags` fully release close-only,
      reusing the exact same coherent-reset helper `clear_close_only` uses.
    """
    state = _lock_risk_state(session, vault)
    if state.close_only_manual_set_at is None:
        raise V1Error(
            409, ErrorCode.IDEMPOTENCY_CONFLICT, "vault manual close-only is not set"
        )

    before = _close_only_dump(state)

    state.close_only_manual_set_at = None
    state.close_only_manual_actor = None

    if state.close_only_reason == _MANUAL_CLOSE_ONLY_REASON:
        surviving = _reconstruct_non_manual_reason(session, vault, state)
        if surviving is None:
            _clear_flags(state)
        else:
            reason, requires_manual_reset = surviving
            state.close_only_reason = reason
            state.requires_manual_reset = requires_manual_reset
            # `close_only` stays True and `close_only_since` is left as-is --
            # the lock has been continuously active, only relabelled.
    # Else: a strictly stronger reason (only `drawdown` can outrank
    # `manual`) already owns `close_only_reason` -- leave it untouched.

    state.state_version += 1
    state.updated_at = _now()
    session.add(state)

    after = _close_only_dump(state)
    response_body = _close_only_response(vault, state, "close_only_clear")
    return before, after, response_body


@admin_controls_router.post(
    "/vaults/{vault_id}/close-only/set",
    operation_id="adminVaultCloseOnlySet",
    summary="Manually lock a vault to close-only",
    description=(
        "Locks the vault close-only under the `manual` reason and records "
        "who did it (`close_only_manual_set_at`/`close_only_manual_actor`). "
        "Reuses the risk-state engine's precedence rule (`manual` outranks "
        "`paused`/`daily_loss`/`disconnected` but not `drawdown`): if a "
        "stronger lock is already active, the manual provenance is still "
        "recorded, but `close_only_reason` correctly stays at the stronger "
        "reason. Rejected with 409 if the manual source is already set."
    ),
)
def admin_vault_close_only_set_endpoint(
    vault_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    _load_vault(session, vault_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/vaults/{vault_id}/close-only/set",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_vault(db, vault_id),
        apply=lambda db, vault: _close_only_set_apply(db, vault, admin=admin),
        audit_action="admin.vault.close_only.set",
        resource_type="vault",
        resource_id=str(vault_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


@admin_controls_router.post(
    "/vaults/{vault_id}/close-only/clear",
    operation_id="adminVaultCloseOnlyClear",
    summary="Clear only the manual close-only source, source-aware",
    description=(
        "Releases only the `manual` close-only source. Never clears a "
        "stronger lock (`drawdown`) that has already taken over "
        "`close_only_reason`. If `manual` is still the recorded reason, "
        "re-evaluates whether a weaker concurrent source (`disconnected`, "
        "`daily_loss`) is independently still active -- one that "
        "`enter_close_only`'s precedence rule never let record itself while "
        "manual was on file -- and keeps the vault close-only under that "
        "surviving reason. Only fully releases close-only when manual was "
        "the sole source. Rejected with 409 if the manual source is not set."
    ),
)
def admin_vault_close_only_clear_endpoint(
    vault_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    _load_vault(session, vault_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/vaults/{vault_id}/close-only/clear",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_vault(db, vault_id),
        apply=_close_only_clear_apply,
        audit_action="admin.vault.close_only.clear",
        resource_type="vault",
        resource_id=str(vault_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


# ---------------------------------------------------------------------------
# Controls 6-7 (Task 9): revoke one runtime credential / revoke every
# non-revoked runtime credential of an agent. Both IRREVERSIBLE -- a revoked
# credential can never authenticate a runtime request again.
# ---------------------------------------------------------------------------


def _lock_key(session: Session, agent_id: int, key_id: int) -> AgentApiKey:
    key = session.exec(
        select(AgentApiKey)
        .where(AgentApiKey.id == key_id, AgentApiKey.agent_id == agent_id)
        .with_for_update()
    ).one_or_none()
    if key is None:
        raise V1Error(404, ErrorCode.INVALID_CREDENTIAL, "credential not found")
    return key


def _key_revoke_apply(
    session: Session, key: AgentApiKey, *, agent: StrategyAgent, admin: AdminPrincipal
) -> tuple[dict, dict, dict]:
    """Revoke exactly one key, reusing `revoke_credential_in_transaction`'s
    hashing/revocation semantics unchanged -- this control only adds the
    precondition, audit action, and response shaping the framework requires.

    Precondition: the key must not already be revoked (mirrors every other
    control's already-applied 409). `revoke_credential_in_transaction` stages
    the mutation and its own `api_key.revoke` audit event but does NOT
    commit; `execute_admin_control` writes the `admin.key.revoke` audit
    event, completes the idempotency record, and commits exactly once, so
    the revocation, both audit events, and the idempotency completion land
    atomically -- all or nothing.
    """
    if key.revoked_at is not None:
        raise V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, "credential is already revoked")

    before = {"revoked_at": None}
    revoked = revoke_credential_in_transaction(session, agent=agent, key=key, actor_id=admin.actor_id)
    after = {"revoked_at": revoked.revoked_at.isoformat() if revoked.revoked_at else None}

    response_body = {
        "agent_id": agent.id,
        "key_id": key.id,
        "action": "key_revoke",
        "revoked_at": after["revoked_at"],
        "irreversible": True,
    }
    return before, after, response_body


def _keys_revoke_all_apply(
    session: Session, agent: StrategyAgent, *, admin: AdminPrincipal
) -> tuple[dict, dict, dict]:
    """Revoke every currently non-revoked key of `agent`, one at a time via
    `revoke_credential_in_transaction` -- the exact same per-key semantics
    the single-key control above uses, so hashing/revocation is never
    reimplemented. None of the per-key mutations commit here; they land in
    the framework's single commit together with the `admin.key.revoke_all`
    audit event and the idempotency completion, so a crash mid-loop rolls
    back every key in the batch, not just the tail.

    Unlike the single-key control, an empty eligible set is never an error:
    replaying (or freshly calling) this after every key is already revoked
    simply reports `revoked_key_count: 0`.
    """
    keys = list(
        session.exec(
            select(AgentApiKey)
            .where(AgentApiKey.agent_id == agent.id, AgentApiKey.revoked_at.is_(None))
            .order_by(AgentApiKey.id)
            .with_for_update()
        ).all()
    )
    before = {"pending_key_ids": [key.id for key in keys]}
    revoked_ids: list[int] = []
    for key in keys:
        revoke_credential_in_transaction(session, agent=agent, key=key, actor_id=admin.actor_id)
        revoked_ids.append(key.id)
    after = {"revoked_key_ids": revoked_ids}

    response_body = {
        "agent_id": agent.id,
        "action": "key_revoke_all",
        "revoked_key_count": len(revoked_ids),
        "revoked_key_ids": revoked_ids,
        "irreversible": True,
    }
    return before, after, response_body


@admin_controls_router.post(
    "/agents/{agent_id}/keys/{key_id}/revoke",
    operation_id="adminKeyRevoke",
    summary="Revoke one runtime credential (IRREVERSIBLE)",
    description=(
        "Revokes a single runtime API key belonging to the agent. "
        "IRREVERSIBLE: once revoked, the credential can never again "
        "authenticate a runtime request -- issue a new credential if the "
        "runtime still needs one. Wraps the same revocation helper the "
        "owner-facing revoke endpoint uses, so hashing and revocation "
        "semantics are identical. Rejected with 409 if the key is already "
        "revoked."
    ),
)
def admin_key_revoke_endpoint(
    agent_id: int,
    key_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    agent = _load_agent(session, agent_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/agents/{agent_id}/keys/{key_id}/revoke",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_key(db, agent_id, key_id),
        apply=lambda db, key: _key_revoke_apply(db, key, agent=agent, admin=admin),
        audit_action="admin.key.revoke",
        resource_type="api_key",
        resource_id=str(key_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


@admin_controls_router.post(
    "/agents/{agent_id}/keys/revoke-all",
    operation_id="adminKeyRevokeAll",
    summary="Revoke every non-revoked runtime credential of an agent (IRREVERSIBLE)",
    description=(
        "Revokes every currently non-revoked runtime API key belonging to "
        "the agent, all at once. IRREVERSIBLE: once revoked, none of these "
        "credentials can ever again authenticate a runtime request. Reuses "
        "the same per-key revocation helper once per key -- the same "
        "underlying semantics the single-key revoke control and the "
        "owner-facing endpoint use. "
        "Unlike the single-key control, calling this with no eligible keys "
        "left is not an error: it reports `revoked_key_count: 0`."
    ),
)
def admin_key_revoke_all_endpoint(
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
        endpoint="/v1/admin/agents/{agent_id}/keys/revoke-all",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_agent(db, agent_id),
        apply=lambda db, locked_agent: _keys_revoke_all_apply(db, locked_agent, admin=admin),
        audit_action="admin.key.revoke_all",
        resource_type="agent",
        resource_id=str(agent_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


# ---------------------------------------------------------------------------
# Controls 8a-8b (Task 10): per-market disable / enable, distinct from
# ``Market.is_active`` (venue-reported listing status, managed by the
# stale-market job -- see ``deactivate_stale_markets`` in
# ``services/queries.py``, which only ever touches ``is_active`` and must
# never clear ``admin_disabled``: the operator's kill switch is sticky).
# ---------------------------------------------------------------------------


def _load_market(session: Session, market_id: int) -> Market:
    market = session.get(Market, market_id)
    if market is None:
        raise HTTPException(status_code=404, detail="market not found")
    return market


def _lock_market(session: Session, market_id: int) -> Market:
    return session.exec(
        select(Market).where(Market.id == market_id).with_for_update()
    ).one()


def _market_disable_apply(session: Session, market: Market) -> tuple[dict, dict, dict]:
    """Set the admin kill switch, blocking new open/increase intents on this
    market at the runtime chokepoint (``runtime_routes.py::runtime_trade_intent``).

    Existing non-terminal exposure-increasing paper orders are not cancelled
    here: the current paper-execution architecture (``execution/paper.py``)
    has no order-cancellation primitive at all (no `/cancel` endpoint, no
    background matcher that revisits resting orders) for ANY actor, admin or
    otherwise -- market orders settle synchronously within the same request
    that submitted them, so there is never a non-terminal *market* order left
    over once this control returns. A resting ``gtc`` *limit* order that
    missed its fill can stay ``submitted``, but cancelling it would require
    inventing a wholly new cancellation primitive, which is out of scope for
    this control and would touch shared execution architecture Task 10 is not
    authorised to change. Reduce/close intents are deliberately left able to
    flow (checked in the runtime chokepoint, not here) so a vault can still
    de-risk out of a market an operator just disabled.
    """
    if market.admin_disabled:
        raise V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, "market is already disabled")

    before = {"admin_disabled": market.admin_disabled}
    market.admin_disabled = True
    session.add(market)
    after = {"admin_disabled": market.admin_disabled}

    response_body = {
        "market_id": market.id,
        "action": "market_disable",
        "admin_disabled": market.admin_disabled,
        "is_active": market.is_active,
    }
    return before, after, response_body


def _market_enable_apply(session: Session, market: Market) -> tuple[dict, dict, dict]:
    """Clear ONLY the admin kill switch. `is_active` is never forced true here
    -- it stays whatever the stale-market job last decided (a market can be
    admin-enabled yet still `is_active=False` if it has gone stale, and this
    control never overrides that independent judgment).
    """
    if not market.admin_disabled:
        raise V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, "market is not disabled")

    before = {"admin_disabled": market.admin_disabled}
    market.admin_disabled = False
    session.add(market)
    after = {"admin_disabled": market.admin_disabled}

    response_body = {
        "market_id": market.id,
        "action": "market_enable",
        "admin_disabled": market.admin_disabled,
        "is_active": market.is_active,
    }
    return before, after, response_body


@admin_controls_router.post(
    "/markets/{market_id}/disable",
    operation_id="adminMarketDisable",
    summary="Disable a market (admin kill switch)",
    description=(
        "Sets `markets.admin_disabled = true`, independent of `is_active` "
        "(the venue-listing signal the stale-market job manages). The "
        "runtime trade-intent chokepoint rejects new `open`/`increase` "
        "intents on this market with `MARKET_DISABLED`; `reduce`/`close` "
        "keep flowing so a vault can still de-risk out of it. Rejected with "
        "409 if the market is already disabled."
    ),
)
def admin_market_disable_endpoint(
    market_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    _load_market(session, market_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/markets/{market_id}/disable",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_market(db, market_id),
        apply=_market_disable_apply,
        audit_action="admin.market.disable",
        resource_type="market",
        resource_id=str(market_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


@admin_controls_router.post(
    "/markets/{market_id}/enable",
    operation_id="adminMarketEnable",
    summary="Re-enable a market (clear the admin kill switch)",
    description=(
        "Clears ONLY `markets.admin_disabled` back to false. Never forces "
        "`is_active` true -- that remains whatever the stale-market job's "
        "own venue-freshness judgment last set; a re-enabled market can "
        "still read `is_active=false` if it is stale. Rejected with 409 if "
        "the market is not currently disabled."
    ),
)
def admin_market_enable_endpoint(
    market_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    _load_market(session, market_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/markets/{market_id}/enable",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_market(db, market_id),
        apply=_market_enable_apply,
        audit_action="admin.market.enable",
        resource_type="market",
        resource_id=str(market_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


# ---------------------------------------------------------------------------
# Controls 9-11 (Task 11): per-flag emergency disable / enable for the three
# enforced emergency flags (``paper_trading_enabled``, ``paper_deposits_enabled``,
# ``paper_withdrawals_enabled``). These are dedicated operator endpoints on
# top of the Task 7A enforcement foundation (``emergency_flag_state`` /
# ``set_emergency_flag_disabled_in_transaction`` in ``feature_flags.py``) --
# override resolution and writing are never reimplemented here. `apply()`
# uses the NON-COMMITTING variant so the mutation, its own
# `feature_flag.override[.cleared]` audit event, the framework's
# `admin.flag.*` audit event, and the idempotency completion all land in the
# framework's single commit (`execute_admin_control` step 8) -- see the
# atomicity fix in feature_flags.py. Both human and machine admin may call
# these (unlike the generic `PUT /v1/admin/feature-flags`, which Task 3
# restricted to machine-admin only and which this task does not touch).
# ---------------------------------------------------------------------------


def _lock_emergency_override(session: Session, flag: FeatureFlag) -> FeatureFlagOverride | None:
    """Lock the flag's global override row if one exists; `None` is a valid,
    lockable "no override yet" target -- `apply()` never dereferences it, it
    only uses `flag` (closed over separately) to call the Task 7A helpers.
    """
    return session.exec(
        select(FeatureFlagOverride)
        .where(
            FeatureFlagOverride.flag_name == flag.value,
            FeatureFlagOverride.subject_type == "global",
            FeatureFlagOverride.subject_id == "*",
        )
        .with_for_update()
    ).first()


def _emergency_state_dict(state: EmergencyFlagState) -> dict[str, Any]:
    return {
        "env_baseline": state.env_baseline,
        "global_override": state.global_override,
        "effective": state.effective,
    }


def _emergency_flag_disable_apply(
    session: Session,
    _target: FeatureFlagOverride | None,
    *,
    flag: FeatureFlag,
    admin: AdminPrincipal,
    idempotency_key: str,
) -> tuple[dict, dict, dict]:
    """Narrow (disable) the flag via `set_emergency_flag_disabled`, reusing the
    Task 7A write helper unchanged. Rejected with 409 if already disabled.

    The framework's own idempotency key (the request's `Idempotency-Key`,
    already the sole basis on which `execute_admin_control` decides whether
    `apply()` is even invoked) is passed straight through as this write's
    idempotency key too, so the audit trail this helper writes carries the
    same identity as the outer admin-control audit event -- a fresh claim per
    distinct request, never reused stale state from an unrelated call.
    """
    before_state = emergency_flag_state(session, flag, config=settings)
    if before_state.global_override is False:
        raise V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, f"{flag.value} is already disabled")

    before = _emergency_state_dict(before_state)
    after_state = set_emergency_flag_disabled_in_transaction(
        session,
        flag,
        disabled=True,
        actor_id=admin.actor_id,
        idempotency_key=idempotency_key,
        config=settings,
    )
    after = _emergency_state_dict(after_state)
    response_body = {"flag": flag.value, "action": "disable", **after}
    return before, after, response_body


def _emergency_flag_enable_apply(
    session: Session,
    _target: FeatureFlagOverride | None,
    *,
    flag: FeatureFlag,
    admin: AdminPrincipal,
    idempotency_key: str,
) -> tuple[dict, dict, dict]:
    """Clear the global override via `set_emergency_flag_disabled(disabled=False)`,
    restoring the environment baseline. This can NEVER force-enable a flag the
    environment has disabled -- the helper only ever clears the override row,
    it never persists `enabled=True` (see `set_emergency_flag_disabled`'s own
    docstring). Rejected with 409 if there is no override to clear.
    """
    before_state = emergency_flag_state(session, flag, config=settings)
    if before_state.global_override is None:
        raise V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, f"{flag.value} is already enabled")

    before = _emergency_state_dict(before_state)
    after_state = set_emergency_flag_disabled_in_transaction(
        session,
        flag,
        disabled=False,
        actor_id=admin.actor_id,
        idempotency_key=idempotency_key,
        config=settings,
    )
    after = _emergency_state_dict(after_state)
    response_body = {"flag": flag.value, "action": "enable", **after}
    return before, after, response_body


def _emergency_flag_endpoint(
    *,
    flag: FeatureFlag,
    slug: str,
    action: str,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal,
    idempotency_key: str,
    session: Session,
) -> dict:
    # Deliberately the SAME endpoint identity for both `disable` and `enable`
    # of one flag (not action-suffixed) -- the two actions share one
    # idempotency-claim namespace per flag/principal/key. `audit_action`
    # (folded into `canonical_payload["action"]` by `execute_admin_control`)
    # is what then makes a reused key with the opposite action a genuine
    # `IDEMPOTENCY_CONFLICT` rather than two independently-scoped claims that
    # would never even see each other.
    endpoint = f"/v1/admin/flags/{slug}"
    apply_fn = (
        _emergency_flag_disable_apply if action == "disable" else _emergency_flag_enable_apply
    )
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint=endpoint,
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_emergency_override(db, flag),
        apply=lambda db, target: apply_fn(
            db, target, flag=flag, admin=admin, idempotency_key=idempotency_key
        ),
        audit_action=f"admin.flag.{flag.name.lower()}.{action}",
        resource_type="feature_flag",
        resource_id=flag.value,
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


@admin_controls_router.post(
    "/flags/paper-trading/disable",
    operation_id="adminFlagPaperTradingDisable",
    summary="Disable paper trading (emergency kill switch)",
    description=(
        "Narrows the global `paper_trading_enabled` emergency flag to "
        "disabled, blocking new `open`/`increase` runtime trade intents at "
        "the chokepoint (`runtime_routes.py`). The response reports "
        "`env_baseline`, `global_override`, and the final `effective` state, "
        "computed with the same `emergency_flag_state` resolver the real "
        "gate enforces. Rejected with 409 if already disabled."
    ),
)
def admin_flag_paper_trading_disable_endpoint(
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    return _emergency_flag_endpoint(
        flag=FeatureFlag.PAPER_TRADING,
        slug="paper-trading",
        action="disable",
        body=body,
        http_request=http_request,
        admin=admin,
        idempotency_key=idempotency_key,
        session=session,
    )


@admin_controls_router.post(
    "/flags/paper-trading/enable",
    operation_id="adminFlagPaperTradingEnable",
    summary="Re-enable paper trading (clear the emergency override)",
    description=(
        "Clears the global `paper_trading_enabled` override, restoring the "
        "environment baseline. Can NEVER force-enable trading if the "
        "environment itself has it disabled -- only the override is cleared, "
        "never forced to `true`. The response reports `env_baseline`, "
        "`global_override`, and the final `effective` state. Rejected with "
        "409 if there is no override to clear."
    ),
)
def admin_flag_paper_trading_enable_endpoint(
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    return _emergency_flag_endpoint(
        flag=FeatureFlag.PAPER_TRADING,
        slug="paper-trading",
        action="enable",
        body=body,
        http_request=http_request,
        admin=admin,
        idempotency_key=idempotency_key,
        session=session,
    )


@admin_controls_router.post(
    "/flags/paper-deposits/disable",
    operation_id="adminFlagPaperDepositsDisable",
    summary="Disable paper deposits (emergency kill switch)",
    description=(
        "Narrows the global `paper_deposits_enabled` emergency flag to "
        "disabled, blocking new deposits at the real deposit gate "
        "(`vaults/deposits.py`). The response reports `env_baseline`, "
        "`global_override`, and the final `effective` state. Rejected with "
        "409 if already disabled."
    ),
)
def admin_flag_paper_deposits_disable_endpoint(
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    return _emergency_flag_endpoint(
        flag=FeatureFlag.PAPER_DEPOSITS,
        slug="paper-deposits",
        action="disable",
        body=body,
        http_request=http_request,
        admin=admin,
        idempotency_key=idempotency_key,
        session=session,
    )


@admin_controls_router.post(
    "/flags/paper-deposits/enable",
    operation_id="adminFlagPaperDepositsEnable",
    summary="Re-enable paper deposits (clear the emergency override)",
    description=(
        "Clears the global `paper_deposits_enabled` override, restoring the "
        "environment baseline. Can NEVER force-enable deposits if the "
        "environment itself has them disabled. The response reports "
        "`env_baseline`, `global_override`, and the final `effective` state. "
        "Rejected with 409 if there is no override to clear."
    ),
)
def admin_flag_paper_deposits_enable_endpoint(
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    return _emergency_flag_endpoint(
        flag=FeatureFlag.PAPER_DEPOSITS,
        slug="paper-deposits",
        action="enable",
        body=body,
        http_request=http_request,
        admin=admin,
        idempotency_key=idempotency_key,
        session=session,
    )


@admin_controls_router.post(
    "/flags/paper-withdrawals/disable",
    operation_id="adminFlagPaperWithdrawalsDisable",
    summary="Disable paper withdrawals (emergency kill switch)",
    description=(
        "Narrows the global `paper_withdrawals_enabled` emergency flag to "
        "disabled, blocking new withdrawals at the real withdrawal gate "
        "(`vaults/withdrawals.py`). The response reports `env_baseline`, "
        "`global_override`, and the final `effective` state. Rejected with "
        "409 if already disabled."
    ),
)
def admin_flag_paper_withdrawals_disable_endpoint(
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    return _emergency_flag_endpoint(
        flag=FeatureFlag.PAPER_WITHDRAWALS,
        slug="paper-withdrawals",
        action="disable",
        body=body,
        http_request=http_request,
        admin=admin,
        idempotency_key=idempotency_key,
        session=session,
    )


@admin_controls_router.post(
    "/flags/paper-withdrawals/enable",
    operation_id="adminFlagPaperWithdrawalsEnable",
    summary="Re-enable paper withdrawals (clear the emergency override)",
    description=(
        "Clears the global `paper_withdrawals_enabled` override, restoring "
        "the environment baseline. Can NEVER force-enable withdrawals if the "
        "environment itself has them disabled. The response reports "
        "`env_baseline`, `global_override`, and the final `effective` state. "
        "Rejected with 409 if there is no override to clear."
    ),
)
def admin_flag_paper_withdrawals_enable_endpoint(
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    return _emergency_flag_endpoint(
        flag=FeatureFlag.PAPER_WITHDRAWALS,
        slug="paper-withdrawals",
        action="enable",
        body=body,
        http_request=http_request,
        admin=admin,
        idempotency_key=idempotency_key,
        session=session,
    )


# ---------------------------------------------------------------------------
# Controls 12a-12b (Task 12): mark / clear "performance under review" on an
# agent (``StrategyAgent.performance_under_review_at``, added by Task 1).
#
# Privacy split (spec Sec 6, BINDING): the admin-supplied ``reason`` (the
# private incident reason) is written ONLY into the audit event's ``after``
# payload -- never into the endpoint's own response body, and never into any
# public projection. The public projection (``public_routes.py``) only ever
# reads ``performance_under_review_at`` itself to derive a boolean status +
# timestamp; it has no access to -- and therefore can never leak -- the
# reason text.
#
# Ranking exclusion (NOT visibility exclusion -- the agent stays publicly
# discoverable) is enforced at query time in
# ``public_routes.py::explore_agents_endpoint`` (an extra
# ``StrategyAgent.performance_under_review_at.is_(None)`` predicate on the
# ranked/keyset ``items`` query, and its mirror-image ``.is_not(None)`` on the
# separate, unranked ``under_review`` query), not here and not in the
# marketplace-metrics refresh job: `VaultMarketplaceMetrics` keeps being
# computed/upserted for a marked agent exactly as before, so no historical
# row is ever deleted or skipped -- the agent just moves from the ranked
# keyset into the unranked `under_review` section (and out of
# `explore_stats_endpoint`'s aggregate catalog) while under review, and back
# once cleared.
# ---------------------------------------------------------------------------


def _performance_under_review_mark_apply(
    session: Session, agent: StrategyAgent, *, reason: str
) -> tuple[dict, dict, dict]:
    if agent.performance_under_review_at is not None:
        raise V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, "agent is already under performance review")

    before = {"performance_under_review_at": None}
    now = _now()
    agent.performance_under_review_at = now
    session.add(agent)
    # `reason` is folded into the audit `after` payload ONLY -- the private
    # incident reason must never be echoed back in the HTTP response body.
    after = {"performance_under_review_at": now.isoformat(), "reason": reason}

    response_body = {
        "agent_id": agent.id,
        "action": "performance_under_review_mark",
        "performance_under_review": True,
        "performance_under_review_since": now.isoformat(),
    }
    return before, after, response_body


def _performance_under_review_clear_apply(
    session: Session, agent: StrategyAgent, *, reason: str
) -> tuple[dict, dict, dict]:
    if agent.performance_under_review_at is None:
        raise V1Error(409, ErrorCode.IDEMPOTENCY_CONFLICT, "agent is not under performance review")

    before = {"performance_under_review_at": agent.performance_under_review_at.isoformat()}
    agent.performance_under_review_at = None
    session.add(agent)
    after = {"performance_under_review_at": None, "reason": reason}

    response_body = {
        "agent_id": agent.id,
        "action": "performance_under_review_clear",
        "performance_under_review": False,
        "performance_under_review_since": None,
    }
    return before, after, response_body


@admin_controls_router.post(
    "/agents/{agent_id}/performance/under-review/mark",
    operation_id="adminAgentPerformanceUnderReviewMark",
    summary="Mark an agent's performance as under review",
    description=(
        "Sets `strategy_agents.performance_under_review_at = now`. The public "
        "agent projection then exposes `performance_under_review=true` and "
        "the timestamp -- but never the private `reason`, which is recorded "
        "ONLY on the audit event. A marked agent stays publicly discoverable "
        "(card + detail expose `under_review=true`/`performance_under_review=true`) "
        "but is moved out of the ranked `/v1/explore/agents` keyset into that "
        "response's separate `under_review` section: it carries no rank, and "
        "is excluded from leaderboard/featured/top-performer calculations "
        "(historical marketplace-metrics rows are never deleted or skipped). "
        "Rejected with 409 if already marked."
    ),
)
def admin_agent_performance_under_review_mark_endpoint(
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
        endpoint="/v1/admin/agents/{agent_id}/performance/under-review/mark",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_agent(db, agent_id),
        apply=lambda db, locked_agent: _performance_under_review_mark_apply(
            db, locked_agent, reason=body.reason
        ),
        audit_action="admin.agent.performance_under_review.mark",
        resource_type="agent",
        resource_id=str(agent_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


@admin_controls_router.post(
    "/agents/{agent_id}/performance/under-review/clear",
    operation_id="adminAgentPerformanceUnderReviewClear",
    summary="Clear an agent's performance-under-review status",
    description=(
        "Sets `strategy_agents.performance_under_review_at = NULL`, restoring "
        "the agent's eligibility for the ranked/explore marketplace set. The "
        "private `reason` is recorded ONLY on the audit event, never in this "
        "response. Rejected with 409 if the agent is not currently marked."
    ),
)
def admin_agent_performance_under_review_clear_endpoint(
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
        endpoint="/v1/admin/agents/{agent_id}/performance/under-review/clear",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_agent(db, agent_id),
        apply=lambda db, locked_agent: _performance_under_review_clear_apply(
            db, locked_agent, reason=body.reason
        ),
        audit_action="admin.agent.performance_under_review.clear",
        resource_type="agent",
        resource_id=str(agent_id),
        request_id=request_id(http_request),
    )
    return {**result.response_body, "replayed": result.replayed}


# ---------------------------------------------------------------------------
# Control 13 (Task 13): per-vault admin-triggered NAV recalculation.
#
# Reuses the Phase 4 accounting path unchanged -- `compute_nav`/
# `record_snapshot`/`require_available` are the ONLY NAV math this control
# ever touches. Locking is the framework's `target_lock` (`_lock_vault`,
# `with_for_update`), so no two admin recalculations (or a recalculation
# racing an accounting-job snapshot) ever interleave on the same vault row.
#
# This control only ever APPENDS a fresh `NavSnapshot` row -- no historical
# snapshot or ledger row is ever read for mutation, updated, or deleted. When
# required marks are unavailable, `require_available` raises a stable 409
# (`NAV_UNAVAILABLE`) before `record_snapshot` is ever called, so an
# unpriceable recalculation leaves the vault's cached NAV/share_price and the
# snapshot history completely untouched -- no partial mutation.
# ---------------------------------------------------------------------------


def _nav_recalculate_apply(session: Session, vault: Vault) -> tuple[dict, dict, dict]:
    """Recompute and record ONE authoritative NAV snapshot for `vault`.

    `vault` here is already the `with_for_update`-locked row from
    `target_lock` -- fresh marks are read and the resulting snapshot/cache
    refresh happen entirely inside the framework's single transaction, so no
    other writer can observe or race a half-applied recalculation.
    """
    now = _now()
    previous = {
        "net_asset_value": format(q(vault.net_asset_value), "f"),
        "share_price": format(q(vault.share_price), "f"),
    }

    # Refuses (409 NAV_UNAVAILABLE, not a 500) before any snapshot is written
    # or any cached vault field is touched when required marks are missing or
    # stale -- see `nav.require_available`.
    result = require_available(compute_nav(session, vault, now=now))

    snapshot = record_snapshot(
        session, vault, now=now, trigger="admin_manual_recalculation", result=result
    )
    session.flush()

    new_state = {
        "net_asset_value": format(q(vault.net_asset_value), "f"),
        "share_price": format(q(vault.share_price), "f"),
    }

    before = {"previous": previous}
    after = {"new": new_state, "snapshot_id": snapshot.id}
    response_body = {
        "vault_id": vault.id,
        "action": "nav_recalculate",
        "previous": previous,
        "new": new_state,
        "snapshot_id": snapshot.id,
    }
    return before, after, response_body


@admin_controls_router.post(
    "/vaults/{vault_id}/nav/recalculate",
    operation_id="adminVaultNavRecalculate",
    summary="Recalculate a vault's NAV on demand (admin-triggered)",
    description=(
        "Recomputes ONE authoritative NAV snapshot for the vault using fresh "
        "marks and the same Phase 4 accounting path every other NAV consumer "
        "uses (`compute_nav`/`record_snapshot`) -- NAV math is never "
        "reimplemented here. The vault row is locked for the duration of the "
        "recalculation, so it cannot race a concurrent accounting-job "
        "snapshot or another admin recalculation. Refused with 409 "
        "`NAV_UNAVAILABLE` (not a 500) when required marks are missing or "
        "stale, leaving the vault's cached NAV/share_price and snapshot "
        "history completely untouched. Only ever appends a new `NavSnapshot` "
        "row (`trigger=admin_manual_recalculation`) -- no historical snapshot "
        "or ledger row is ever mutated. The response reports the prior "
        "(`previous`) and new (`new`) NAV/share_price, the new snapshot id, "
        "and this call's `request_id`/`audit_event_id`. Idempotent: replaying "
        "the same `Idempotency-Key` returns the prior run's stored result "
        "without creating a second snapshot."
    ),
)
def admin_vault_nav_recalculate_endpoint(
    vault_id: int,
    body: AdminControlRequest,
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    _load_vault(session, vault_id)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/vaults/{vault_id}/nav/recalculate",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_vault(db, vault_id),
        apply=_nav_recalculate_apply,
        audit_action="admin.vault.nav_recalculate",
        resource_type="vault",
        resource_id=str(vault_id),
        request_id=request_id(http_request),
    )
    return {
        **result.response_body,
        "replayed": result.replayed,
        "request_id": result.request_id,
        "audit_event_id": result.audit_event_id,
    }


# ---------------------------------------------------------------------------
# Control 14 (Task 14): read-only reconciliation diagnostics.
#
# Owner-mandated: this endpoint must NOT mutate domain/accounting state -- the
# only writes are the framework's audit event + idempotency record
# (`execute_admin_control`'s steps 6-7). Every check is a pure read computed
# by `reconciliation_diagnostics.run_diagnostics`; nothing in this section
# ever calls a mutating reconciliation path
# (`services/reconciliation.py::reconcile_account`/`record_reconciliation`,
# `jobs/execution_reconciliation.py::sync_open_execution_intents_once`).
#
# The request schema is a Pydantic discriminated union on `scope`
# (`ReconciliationRunRequest`): every non-global member declares its target
# field required, so a missing target 422s before this endpoint body is even
# constructed -- it can never silently widen to a global run. `dry_run`
# defaults to (and is validation-pinned at) `True`: WS2 has no remediation
# path, so this control is always diagnostic.
# ---------------------------------------------------------------------------

# The generic response redactor (`redaction.py::redact_bounded_details`)
# truncates any list to `_MAX_DETAIL_ITEMS` (50) items and appends a literal
# `"[TRUNCATED]"` *string* into the array when it does, which would corrupt
# an otherwise object-typed `mismatches` list. To keep the response
# well-typed we cap `mismatches` ourselves, at or below that framework
# bound, so the framework's truncator never has anything left to truncate
# -- and we report the cap explicitly via `mismatches_truncated` while
# `mismatch_count` always reflects the true total.
MAX_RECONCILIATION_MISMATCHES = 50


def _resolve_reconciliation_vaults(
    session: Session, body: Any
) -> tuple[list[Vault], dict[str, Any]]:
    """Resolve the vaults in scope for `body`, 404ing on a named target that
    does not exist. Called once *before* `execute_admin_control` (so an
    invalid target never even claims idempotency) and again, on the same
    session, inside `_reconciliation_run_apply` for a fresh read within the
    framework's transaction.
    """
    if body.scope == "vault":
        vault = session.get(Vault, body.vault_id)
        if vault is None:
            raise HTTPException(status_code=404, detail="vault not found")
        return [vault], {"vault_id": body.vault_id}
    if body.scope == "agent":
        agent = _load_agent(session, body.agent_id)
        vault = resolve_vault_for_agent(session, agent.id)
        return ([vault] if vault is not None else []), {"agent_id": body.agent_id}
    if body.scope == "market":
        market = resolve_market(session, body.market_id)
        if market is None:
            raise HTTPException(status_code=404, detail="market not found")
        return (
            vaults_for_market(session, market.symbol),
            {"market_id": body.market_id, "market_symbol": market.symbol},
        )
    if body.scope == "accounting-period":
        return vaults_for_period(session, body.period_key), {"period_key": body.period_key}
    # scope == "global": only reachable when the request explicitly asked for it.
    return all_vaults(session), {}


def _reconciliation_resource_id(body: Any) -> str:
    if body.scope == "vault":
        return f"vault:{body.vault_id}"
    if body.scope == "agent":
        return f"agent:{body.agent_id}"
    if body.scope == "market":
        return f"market:{body.market_id}"
    if body.scope == "accounting-period":
        return f"period:{body.period_key}"
    return "global"


def _lock_reconciliation_target(session: Session, body: Any):
    """Lock (read-lock, via `with_for_update`) exactly the row this scope
    names -- never anything wider. `accounting-period`/`global` name no
    single row, so there is nothing to lock; `apply()` never mutates
    whatever `target_lock` returns regardless.
    """
    if body.scope == "vault":
        return _lock_vault(session, body.vault_id)
    if body.scope == "agent":
        return _lock_agent(session, body.agent_id)
    if body.scope == "market":
        return _lock_market(session, body.market_id)
    return None


def _reconciliation_run_apply(
    session: Session, _target: Any, *, body: Any
) -> tuple[None, dict, dict]:
    """Compute mismatches for exactly the requested `checks` over exactly the
    resolved scope. `before` is `None` -- there is no domain/accounting state
    for this control to have changed. `after` carries only the summary
    (scope, checks, mismatch count, duration, result) the audit event must
    record; the full mismatch list lives in the response body, not the
    permanent audit trail.
    """
    vaults, target_ids = _resolve_reconciliation_vaults(session, body)
    checks_run = [check.value for check in body.checks]
    diagnostics = run_diagnostics(
        session,
        scope=body.scope,
        vaults=vaults,
        checks=checks_run,
        period_key=getattr(body, "period_key", None),
    )
    total_mismatch_count = len(diagnostics.mismatches)
    mismatches_truncated = total_mismatch_count > MAX_RECONCILIATION_MISMATCHES
    mismatches_payload = [
        {
            "code": finding.code,
            "check": finding.check,
            "vault_id": finding.vault_id,
            "message": finding.message,
            "details": finding.details,
        }
        for finding in diagnostics.mismatches[:MAX_RECONCILIATION_MISMATCHES]
    ]
    duration_ms = round(diagnostics.duration_ms, 3)
    result_label = "clean" if not diagnostics.mismatches else "mismatches_found"

    response_body = {
        "action": "reconciliation_run",
        "scope": body.scope,
        "target": target_ids,
        "checks_run": checks_run,
        "vault_ids": diagnostics.vault_ids,
        "mismatch_count": total_mismatch_count,
        "mismatches": mismatches_payload,
        "mismatches_truncated": mismatches_truncated,
        "duration_ms": duration_ms,
        "dry_run": True,
        "result": result_label,
    }
    after = {
        "scope": body.scope,
        "checks_run": checks_run,
        "mismatch_count": len(diagnostics.mismatches),
        "duration_ms": duration_ms,
        "result": result_label,
    }
    return None, after, response_body


@admin_controls_router.post(
    "/reconciliation/run",
    operation_id="adminReconciliationRun",
    summary="Run read-only reconciliation diagnostics",
    description=(
        "Computes structured accounting/domain mismatches for the requested "
        "`scope` (`vault`/`agent`/`market`/`accounting-period`/`global`, a "
        "discriminated union -- every non-global member's target field is "
        "required and a missing one 422s rather than ever widening to "
        "`global`) and `checks` (a bounded subset of `cash`, `positions`, "
        "`orders_fills`, `shares`, `vault_total_shares`, `nav`, "
        "`paper_balances`, `fees`, `runtime_state`; only the requested checks "
        "run). READ-ONLY with respect to domain and accounting state: the "
        "only writes this endpoint makes are the framework's audit event and "
        "idempotency record. `dry_run` defaults to, and is pinned at, `true` "
        "-- WS2 has no remediation path, so an explicit `dry_run=false` is "
        "rejected at request validation rather than silently ignored. The "
        "audit event records scope, checks, mismatch count, duration, and "
        "result; mismatches themselves are returned with stable `code`s in "
        "the response body only."
    ),
)
def admin_reconciliation_run_endpoint(
    body: Annotated[ReconciliationRunRequest, Body()],
    http_request: Request,
    admin: AdminPrincipal = Depends(require_admin_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
) -> dict:
    # 404 on a named target that does not exist BEFORE any idempotency claim
    # is made -- mirrors `_load_vault`/`_load_agent`/`_load_market` guards on
    # every other control in this module.
    _resolve_reconciliation_vaults(session, body)
    result = execute_admin_control(
        session,
        principal=admin,
        endpoint="/v1/admin/reconciliation/run",
        idempotency_key=idempotency_key,
        request_payload=body.model_dump(mode="json"),
        target_lock=lambda db: _lock_reconciliation_target(db, body),
        apply=lambda db, target: _reconciliation_run_apply(db, target, body=body),
        audit_action="admin.reconciliation.run",
        resource_type="reconciliation",
        resource_id=_reconciliation_resource_id(body),
        request_id=request_id(http_request),
    )
    return {
        **result.response_body,
        "replayed": result.replayed,
        "request_id": result.request_id,
        "audit_event_id": result.audit_event_id,
    }
