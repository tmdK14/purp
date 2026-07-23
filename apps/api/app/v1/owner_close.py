"""Owner-side reduce-only close: the configured closing path for a paused agent.

A paused agent's *runtime* may submit nothing -- the hard gate at risk rules
4/5/6 (deployment running, agent not paused, vault not paused) stays exactly as
it is, and the runtime auth gate revokes authority before the engine is even
reached. But the vault *owner* shutting down risk must never be trapped by their
own pause, so this path -- wallet-authenticated, owner-scoped -- flattens (or
partially reduces) an open position regardless of agent/deployment pause state
and regardless of any close-only risk state.

Two deliberate departures from the runtime trade-intent orchestration:

* **No 25-rule engine.** This is the owner's risk-reducing override; running the
  engine could only ever *block* a close (close-only, pause, rate limits), which
  is precisely the trap this endpoint exists to avoid. The intent is therefore
  taken straight to execution.
* **No risk decision.** Because no engine ran, there is no verdict to record.
  The intent's ``risk_decision_id`` is left ``null`` and its status walks
  ``validating -> ordered/completed``. The owner-reads surface already renders a
  decision-less intent honestly as ``null`` (the structural-intent path does the
  same), so a synthesized "approved" row would be a lie.

It refuses in exactly three cases, each one where a close cannot honestly happen:
the vault is missing (409 ``DEPLOYMENT_UNAVAILABLE`` -- the risk-state
precedent's code), the market holds no open position (409), or the market's book
is stale or unavailable (409 ``MARKET_STALE`` / ``MARKET_UNAVAILABLE`` -- a close
needs a price to cross, read from the same shared normalized snapshot cache the
risk context uses, never a provider call).
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from sqlmodel import Session, select

from . import events
from .errors import ErrorCode, V1Error
from .execution.interface import adapter_for
from .idempotency import (
    claim_idempotency,
    complete_idempotency,
    preclassify_idempotency,
)
from .models import Order, Position, TradeIntent, Vault, utcnow
from .money import q, qs
from .redaction import redact_secrets
from .risk.context import _market_book
from ..models import AgentDeployment, StrategyAgent


ENDPOINT = "agents.positions.close"

# A deployment in one of these states can no longer anchor a fresh intent; every
# other state -- including ``paused``, which is the whole point of this path --
# is fine.
_TERMINAL_DEPLOYMENT_STATUSES = ("stopped", "killed", "failed")


def _select_deployment(session: Session, agent: StrategyAgent) -> AgentDeployment:
    """The agent's newest non-terminal deployment to anchor the close intent.

    ``trade_intents`` carries non-null ``deployment_id`` / ``agent_version_id``
    foreign keys, so a close intent must be bound to a deployment. A paused
    deployment is a valid anchor -- pause is exactly the state this path serves.
    """
    deployment = session.exec(
        select(AgentDeployment)
        .where(
            AgentDeployment.agent_id == agent.id,
            AgentDeployment.status.notin_(_TERMINAL_DEPLOYMENT_STATUSES),
        )
        .order_by(AgentDeployment.id.desc())
    ).first()
    if deployment is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Agent has no deployment that can anchor a close",
        )
    return deployment


def _emit_close_events(session, principal, result, *, request_id: str) -> None:
    """Emit the order / fill / position events one owner close produced.

    The event vocabulary is the same ``runtime.*`` stream dashboards already
    read, so the owner close shows up on SSE like any other lifecycle. The event
    principal carries a ``null`` ``credential_id``: no runtime credential
    authored this: the owner did.
    """
    order = session.get(Order, result.order_id)
    events.emit_order_submitted(session, principal, order, request_id=request_id)
    if q(result.filled_quantity) <= 0:
        return
    events.emit_order_fill(
        session,
        principal,
        order,
        request_id=request_id,
        partial=result.status != "filled",
    )
    position = session.exec(
        select(Position).where(
            Position.vault_id == result.vault_id,
            Position.market == result.market,
        )
    ).one_or_none()
    if position is None:
        return
    # The owner close always starts from an open position (verified before the
    # intent is written), so the only outcomes are a full flatten (``closed``)
    # or a partial reduce (``changed``); an ``opened`` kind is unreachable here.
    kind = "closed" if position.status == "closed" else "changed"
    events.emit_position_event(session, principal, position, request_id=request_id, kind=kind)


def owner_close_position(
    session: Session,
    *,
    agent: StrategyAgent,
    market: str,
    quantity: Decimal | None,
    reason: str,
    actor_address: str,
    idempotency_key: str,
    request_id: str,
) -> Order:
    """Flatten (or partially reduce) ``market`` for ``agent``'s vault.

    Returns the resulting :class:`Order` row after a single commit. Refuses with
    a typed :class:`V1Error` when there is no vault, no open position, or no
    fresh price; a refusal after the idempotency claim rolls the claim back, so
    a retry is never blocked by a failure that wrote nothing durable.
    """
    market = market.strip().upper()
    payload = {
        "market": market,
        "quantity": qs(quantity) if quantity is not None else None,
    }

    # Replay detection must come FIRST. A full flatten leaves no open position,
    # so a same-key retry that checked the position guard first would get an
    # untruthful "no open position" 409 instead of the recorded success. A
    # completed claim surfaces here as IDEMPOTENCY_REPLAY and returns the
    # stored order; a live processing claim or a payload mismatch raises its
    # own conflict untouched.
    try:
        preclassify_idempotency(
            session, "wallet", actor_address, ENDPOINT, idempotency_key, payload
        )
    except V1Error as error:
        if error.code != ErrorCode.IDEMPOTENCY_REPLAY:
            raise
        resource_id = error.details.get("resource_id")
        order = session.get(Order, int(resource_id)) if resource_id else None
        if order is None or order.agent_id != agent.id:
            raise V1Error(
                409,
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Idempotent close resource is unavailable",
            ) from error
        return order

    # A missing vault is the risk-state precedent's 409, not a 404: a vault-less
    # owned agent is a real, reachable state, not "not your agent".
    if agent.vault_id is None:
        raise V1Error(
            409, ErrorCode.DEPLOYMENT_UNAVAILABLE, "Agent has no vault; a close is unavailable"
        )
    vault = session.get(Vault, agent.vault_id)
    if vault is None:
        raise V1Error(
            409, ErrorCode.DEPLOYMENT_UNAVAILABLE, "Agent has no vault; a close is unavailable"
        )

    # Refuse honestly before claiming idempotency or writing anything: a market
    # with nothing open cannot be closed.
    position = session.exec(
        select(Position).where(
            Position.vault_id == vault.id,
            Position.market == market,
            Position.status == "open",
        )
    ).one_or_none()
    if position is None or q(position.quantity) <= 0:
        raise V1Error(
            409,
            ErrorCode.VALIDATION_ERROR,
            "No open position to close for this market",
            {"market": market},
        )

    deployment = _select_deployment(session, agent)
    agent_version_id = deployment.agent_version_id or agent.current_version_id
    if agent_version_id is None:
        raise V1Error(
            409, ErrorCode.DEPLOYMENT_UNAVAILABLE, "Agent has no version to anchor a close"
        )

    try:
        claim = claim_idempotency(
            session,
            "wallet",
            actor_address,
            ENDPOINT,
            idempotency_key,
            payload,
            use_savepoint=False,
        )
    except V1Error as error:
        if error.code != ErrorCode.IDEMPOTENCY_REPLAY:
            raise
        resource_id = error.details.get("resource_id")
        order = session.get(Order, int(resource_id)) if resource_id else None
        if order is None or order.agent_id != agent.id:
            raise V1Error(
                409,
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Idempotent close resource is unavailable",
            ) from error
        return order

    try:
        # A close needs a price. Read the book from the shared normalized cache
        # exactly as the risk context does -- never a provider call -- and refuse
        # a stale one: an owner flattening into a stale book has no honest price.
        book, _freshness_seconds, is_stale = _market_book(session, market)
        if is_stale:
            raise V1Error(
                409,
                ErrorCode.MARKET_STALE,
                "Market data is stale; a close needs a fresh price",
                {"market": market},
            )

        intent = TradeIntent(
            agent_id=agent.id,
            agent_version_id=agent_version_id,
            deployment_id=deployment.id,
            vault_id=vault.id,
            client_intent_id=f"owner-close:{idempotency_key}"[:128],
            idempotency_key=idempotency_key,
            market=market,
            action="close",
            side=position.side,
            intent_type="trade",
            order_type="market",
            reduce_only=True,
            reason=str(redact_secrets(reason or ""))[:500],
            metadata_={"phase": "owner", "origin": "owner_close", "execution_enabled": True},
            status="validating",
            is_readiness_test=False,
        )
        session.add(intent)
        session.flush()

        adapter = adapter_for(session, vault)
        result = adapter.close_position(
            vault.id, market, intent=intent, book=book, quantity=quantity
        )

        # The event principal is duck-typed to what the emitters read (agent id,
        # deployment id, credential id); the owner has no runtime credential, so
        # ``credential_id`` is ``None``.
        principal = SimpleNamespace(
            agent_id=agent.id, deployment_id=deployment.id, credential_id=None
        )
        _emit_close_events(session, principal, result, request_id=request_id)

        intent.status = "completed" if result.status == "filled" else "ordered"
        intent.processed_at = utcnow()
        session.add(intent)
        session.flush()

        order = session.get(Order, result.order_id)
        complete_idempotency(
            session,
            claim,
            201,
            "order",
            str(order.id),
            {
                "status": intent.status,
                "order_id": result.order_id,
                "order_status": result.status,
            },
        )
        session.commit()
        session.refresh(order)
        return order
    except Exception:
        # A refusal (stale/absent market) or an execution failure discards the
        # idempotency claim and the half-written intent, so nothing durable is
        # left and a retry starts clean.
        session.rollback()
        raise


__all__ = ["owner_close_position"]
