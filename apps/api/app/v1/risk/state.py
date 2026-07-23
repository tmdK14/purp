"""Risk-state transitions: the close-only machine behind a vault's risk posture.

The context loader (``context.py``) is a pure read: it never creates the
``vault_risk_state`` row and never mutates it. This module owns the writes.
Every risk breach, every runtime disconnect, every pause and every day roll
lands here, and each one obeys the same three invariants:

* **Coherence.** ``close_only`` and ``close_only_reason`` move together --
  ``close_only=True`` iff the reason is non-empty -- because the database CHECK
  ``ck_vault_risk_state_close_only_coherent`` refuses any other combination.
  Clearing sets both back to their empty forms in one step.

* **Idempotency.** Re-entering close-only for a reason already set is a no-op:
  no version bump, no duplicate event. Two workers racing the same breach on the
  same loaded row therefore converge, and the ``runtime_events`` uniqueness on
  ``(deployment_id, event_type, state_version)`` is the database backstop that
  makes the event emission idempotent even across processes.

* **Precedence.** A more severe lock is never silently downgraded by a milder
  one. The ordering is fixed in ``_REASON_PRECEDENCE`` below: a ``daily_loss``
  breach can never relabel -- or clear the ``requires_manual_reset`` flag of --
  an active ``drawdown`` lock. ``drawdown`` outranks everything.

Two reasons carry a manual-reset flag: ``drawdown`` sets it, and only an
authorised actor calling :func:`clear_close_only` (or, for ``daily_loss`` alone,
the UTC day roll) may take a vault back out of close-only. No scheduled job can
clear a manual-reset lock; that is what stops a breach from silently
self-healing.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..models import Order, RuntimeEvent, Vault, VaultRiskState, utcnow
from ..money import q, qs
from ...models import AgentDeployment, StrategyAgent
from .. import orders as orders_module


# The stable close-only vocabulary, ranked from mildest to most severe. The
# empty string is "not close-only". ``enter_close_only`` will only ever move the
# reason to a strictly higher rank, so a milder breach cannot downgrade a
# stronger lock. The binding contract is that ``daily_loss`` never downgrades
# ``drawdown``; the full ordering is:
#
#   paused < daily_loss < disconnected < manual < drawdown
#
# * ``paused`` is the mildest -- an operational hold, cleared when the agent
#   resumes.
# * ``daily_loss`` auto-clears at the next UTC day boundary, so it is the least
#   sticky *breach*.
# * ``disconnected`` means the runtime is unreachable; more dangerous than a
#   daily-loss stop because open orders had to be cancelled blind.
# * ``manual`` is an explicit human lock and must not be relabelled by an
#   automatic disconnect underneath the operator.
# * ``drawdown`` is the hardest lock -- it requires a manual reset -- and
#   outranks every other reason.
_REASON_PRECEDENCE = {
    "": 0,
    "paused": 1,
    "daily_loss": 2,
    "disconnected": 3,
    "manual": 4,
    "drawdown": 5,
}

_VALID_REASONS = frozenset(_REASON_PRECEDENCE) - {""}

# Severity per reason for the emitted ``runtime.risk.*`` event. ``daily_loss``
# is a warning and ``drawdown`` is critical by contract; a disconnect is
# critical too because it cancels working orders with the runtime dark.
_REASON_SEVERITY = {
    "daily_loss": "warning",
    "drawdown": "critical",
    "disconnected": "critical",
    "paused": "warning",
    "manual": "warning",
}

# The ``runtime_events`` index that makes one transition emit exactly one event
# even if two processes both apply the same breach to the same loaded state.
_TRANSITION_EVENT_UNIQUE_INDEX = "uq_runtime_event_transition_version"


def ensure_risk_state(session: Session, vault: Vault) -> VaultRiskState:
    """Return the persisted risk-state row for ``vault``, creating it if absent.

    The defaults are exactly those of the transient default the context loader
    hands the rules when no row exists (``context._risk_state``): ``close_only``
    off, ``state_version`` zero, ``day_start_nav``/``peak_nav`` zero. Keeping the
    two in step means bootstrapping the row never changes what the rules would
    have decided against the transient default -- the day roll is what seeds the
    NAV anchors from a real number.
    """
    existing = session.get(VaultRiskState, vault.id)
    if existing is not None:
        return existing
    state = VaultRiskState(vault_id=vault.id)
    session.add(state)
    session.flush()
    return state


def roll_risk_day(
    session: Session, state: VaultRiskState, nav, now: datetime
) -> None:
    """Advance ``state`` to the UTC day of ``now``; a no-op within the same day.

    On a genuine day change this resets the loss anchor (``day_start_nav = nav``),
    carries the peak forward as ``max(peak, nav)``, and clears a ``daily_loss``
    close-only -- and *only* a ``daily_loss`` one. A ``drawdown`` lock (or any
    other reason) survives untouched, because a manual-reset breach must never be
    erased by a scheduled roll. The version and timestamp bump only when the day
    actually turns, so calling this repeatedly inside one day changes nothing.
    """
    today = now.date().isoformat()
    # ``>=`` rather than ``==``: a backwards clock skew across a day boundary
    # must not re-anchor day_start_nav/peak_nav and, worse, lift a live
    # daily_loss stop. ISO dates compare lexicographically as dates do.
    if state.day_boundary_date >= today:
        return

    nav = q(nav)
    state.day_boundary_date = today
    state.day_start_nav = nav
    state.peak_nav = nav if nav > q(state.peak_nav) else q(state.peak_nav)

    if state.close_only and state.close_only_reason == "daily_loss":
        _clear_flags(state)

    state.state_version += 1
    state.updated_at = utcnow()
    session.add(state)


def enter_close_only(
    session: Session,
    state: VaultRiskState,
    *,
    reason: str,
    requires_manual_reset: bool,
    agent_id: int,
    deployment_id: int,
    detail: dict | None = None,
) -> None:
    """Move ``state`` into close-only for ``reason``, respecting precedence.

    Idempotent for an already-set reason and monotonic in severity: the reason
    only ever moves to a strictly higher :data:`_REASON_PRECEDENCE` rank, so a
    milder breach arriving after a stronger one is a no-op rather than a
    downgrade. Each real transition bumps ``state_version``, stamps
    ``updated_at``, and emits one ``runtime.risk.<reason>`` event whose payload
    reconstructs the move (old and new reason, the manual-reset flag, and any
    ``detail`` the caller supplies -- the NAV numbers, for a breach).

    ``detail`` is the one addition beyond the task's named parameters: the
    breach handlers own the NAV context, not this function, so they thread it
    through here to satisfy "every event carries enough payload to reconstruct
    why". Callers with no numbers (a pause) simply omit it.
    """
    if reason not in _VALID_REASONS:
        raise ValueError(f"unknown close-only reason: {reason!r}")

    old_reason = state.close_only_reason

    # Already locked for this exact reason: nothing to record.
    if state.close_only and old_reason == reason:
        return

    # Never downgrade a stronger lock with a milder one.
    if state.close_only and _REASON_PRECEDENCE[old_reason] >= _REASON_PRECEDENCE[reason]:
        return

    now = utcnow()
    was_close_only = state.close_only
    state.close_only = True
    state.close_only_reason = reason
    state.requires_manual_reset = requires_manual_reset
    if not was_close_only:
        state.close_only_since = now
    state.state_version += 1
    state.updated_at = now
    session.add(state)

    payload: dict = {
        "from_reason": old_reason,
        "to_reason": reason,
        "requires_manual_reset": requires_manual_reset,
    }
    if detail:
        payload.update(detail)
    _emit_risk_event(
        session,
        agent_id=agent_id,
        deployment_id=deployment_id,
        reason=reason,
        transition_from=old_reason,
        state_version=state.state_version,
        payload=payload,
        now=now,
    )


def on_daily_loss_breached(session: Session, context) -> None:
    """The daily-loss cap was breached: enter a self-healing ``daily_loss`` lock.

    Cleared automatically at the next UTC day boundary by :func:`roll_risk_day`,
    so ``requires_manual_reset`` stays ``False``.
    """
    state = ensure_risk_state(session, context.vault)
    enter_close_only(
        session,
        state,
        reason="daily_loss",
        requires_manual_reset=False,
        agent_id=context.agent.id,
        deployment_id=context.deployment.id,
        detail={
            "nav": qs(context.nav),
            "day_start_nav": qs(context.day_start_nav),
        },
    )


def on_drawdown_breached(session: Session, context) -> None:
    """The drawdown cap was breached: enter a hard, manual-reset ``drawdown`` lock.

    No scheduled job clears this; only :func:`clear_close_only` with an
    authorised actor can, so a drawdown breach cannot silently self-heal.
    """
    state = ensure_risk_state(session, context.vault)
    enter_close_only(
        session,
        state,
        reason="drawdown",
        requires_manual_reset=True,
        agent_id=context.agent.id,
        deployment_id=context.deployment.id,
        detail={
            "nav": qs(context.nav),
            "peak_nav": qs(context.peak_nav),
        },
    )


def on_runtime_disconnected(session: Session, deployment: AgentDeployment) -> None:
    """The runtime dropped: cancel every working order, but never a position.

    Cancellation goes through ``orders.transition`` so the store's terminal-order
    guarantee holds -- a filled or already-cancelled order is left as the
    historical fact it is. Positions are deliberately untouched: a disconnect
    freezes the book, it does not liquidate. The vault then enters a
    ``disconnected`` close-only (which may itself be outranked by an existing
    ``drawdown`` lock, in which case the reason flag is left stronger while the
    orders are still cancelled).
    """
    vault = session.exec(
        select(Vault).where(Vault.agent_id == deployment.agent_id)
    ).one_or_none()
    if vault is None:
        return

    state = ensure_risk_state(session, vault)

    working = session.exec(
        select(Order).where(
            Order.vault_id == vault.id,
            Order.status.not_in(tuple(orders_module.TERMINAL_STATUSES)),
        )
    ).all()
    for order in working:
        orders_module.transition(session, order, "cancelled")

    enter_close_only(
        session,
        state,
        reason="disconnected",
        requires_manual_reset=False,
        agent_id=deployment.agent_id,
        deployment_id=deployment.id,
        detail={"cancelled_orders": len(working)},
    )


def clear_close_only(session: Session, state: VaultRiskState, *, actor: str) -> None:
    """Take ``state`` out of close-only, refusing an actor who does not own it.

    ``actor`` is a wallet address. Authorisation mirrors the ownership check the
    rest of the codebase uses (``agent.owner_address == principal.address`` in
    ``routes.py``): the actor must equal the owning agent's ``owner_address`` (or
    its ``owner_wallet_address``). This is the narrowest workable in-module gate.
    Risk-admin delegation lives one layer up -- the endpoint that authenticates a
    risk-admin passes the owner-equivalent address here; this function does not
    reach into an ambient identity of its own.

    An authorised clear releases a manual-reset lock (that is the whole point of
    the flag). Clearing an already-clear state is a no-op after the check.
    """
    vault = session.get(Vault, state.vault_id)
    agent = session.get(StrategyAgent, vault.agent_id) if vault is not None else None
    owners = {
        value
        for value in (
            getattr(agent, "owner_address", None),
            getattr(agent, "owner_wallet_address", None),
        )
        if value
    }
    if actor not in owners:
        raise PermissionError(
            "actor is not authorised to clear the vault's close-only state"
        )

    if not state.close_only:
        return

    _clear_flags(state)
    state.state_version += 1
    state.updated_at = utcnow()
    session.add(state)


def _clear_flags(state: VaultRiskState) -> None:
    """Reset the close-only fields coherently in one step.

    Both halves of ``ck_vault_risk_state_close_only_coherent`` are satisfied by
    setting the reason empty exactly when ``close_only`` goes false, and the
    manual-reset flag is dropped with them so a re-lock starts from a clean
    posture.
    """
    state.close_only = False
    state.close_only_reason = ""
    state.close_only_since = None
    state.requires_manual_reset = False


def _emit_risk_event(
    session: Session,
    *,
    agent_id: int,
    deployment_id: int,
    reason: str,
    transition_from: str,
    state_version: int,
    payload: dict,
    now: datetime,
) -> None:
    """Append one ``runtime.risk.<reason>`` event, tolerating a racing duplicate.

    The ``(deployment_id, event_type, state_version)`` uniqueness makes a second
    process that applied the same transition at the same version collide here
    instead of writing a duplicate. The collision is swallowed the same way
    ``heartbeat._append_transition_event`` swallows it: a savepoint isolates the
    insert so the surrounding transaction survives.
    """
    event_type = f"runtime.risk.{reason}"
    event = RuntimeEvent(
        agent_id=agent_id,
        deployment_id=deployment_id,
        event_type=event_type,
        transition_from=transition_from,
        transition_to=reason,
        state_version=state_version,
        severity=_REASON_SEVERITY[reason],
        message=f"Vault entered close-only ({reason})",
        payload=payload,
        created_at=now,
    )
    try:
        with session.begin_nested():
            session.add(event)
            session.flush()
    except IntegrityError as error:
        original = getattr(error, "orig", error)
        diagnostic = getattr(original, "diag", None)
        constraint_name = getattr(diagnostic, "constraint_name", None)
        sqlite_unique_columns = (
            "unique constraint failed: runtime_events.deployment_id, "
            "runtime_events.event_type, runtime_events.state_version"
        )
        is_transition_collision = (
            constraint_name == _TRANSITION_EVENT_UNIQUE_INDEX
            or sqlite_unique_columns in str(original).lower()
        )
        if not is_transition_collision:
            raise
