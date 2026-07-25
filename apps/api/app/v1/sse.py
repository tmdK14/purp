"""Single-use stream tickets and bounded owner runtime event streams."""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import AsyncIterator

from fastapi import HTTPException, Request
from sqlalchemy import or_, update
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from ..models import StreamTicket, utcnow
from ..services.auth import Principal, _hash
from .models import RuntimeEvent
from .observability.metrics import SSE_CONNECTIONS, SSE_ERRORS_TOTAL
from .redaction import redact_bounded_details


STREAM_TICKET_TTL_SECONDS = 60
V1_STREAM_BATCH_LIMIT = 100
V1_STREAM_POLL_SECONDS = 1.0
V1_STREAM_MAX_SECONDS = 60.0


@dataclass(frozen=True)
class ConsumedStreamTicket:
    id: int
    address: str
    agent_id: int


def mint_stream_ticket_record(
    session: Session,
    principal: Principal,
    agent_id: int,
    *,
    raw_ticket: str | None = None,
) -> str:
    raw = raw_ticket or secrets.token_urlsafe(48)
    session.add(
        StreamTicket(
            ticket_hash=_hash(raw),
            address=principal.address,
            agent_id=agent_id,
            expires_at=utcnow() + timedelta(seconds=STREAM_TICKET_TTL_SECONDS),
        )
    )
    cutoff = utcnow() - timedelta(hours=1)
    for stale in session.exec(
        select(StreamTicket).where(StreamTicket.expires_at < cutoff).limit(200)
    ).all():
        session.delete(stale)
    session.commit()
    return raw


def consume_stream_ticket(
    session: Session,
    raw_ticket: str,
    agent_id: int,
) -> ConsumedStreamTicket:
    """Atomically spend a live ticket scoped to exactly one agent."""
    now = utcnow()
    row = session.exec(
        update(StreamTicket)
        .where(
            StreamTicket.ticket_hash == _hash(raw_ticket),
            StreamTicket.agent_id == agent_id,
            StreamTicket.used_at.is_(None),
            StreamTicket.expires_at > now,
        )
        .values(used_at=now)
        .returning(StreamTicket.id, StreamTicket.address, StreamTicket.agent_id)
        .execution_options(synchronize_session=False)
    ).first()
    if row is None:
        session.rollback()
        raise HTTPException(status_code=401, detail="invalid or expired stream ticket")
    session.commit()
    mapping = row._mapping
    return ConsumedStreamTicket(
        id=mapping["id"],
        address=mapping["address"],
        agent_id=mapping["agent_id"],
    )


def _event_name(event_type: str) -> str | None:
    if event_type.startswith("deployment."):
        return "deployment"
    if event_type.startswith("runtime."):
        return "runtime"
    if event_type.startswith("readiness."):
        return "readiness"
    return None


def _poll_events(
    engine: Engine,
    agent_id: int,
    last_event_id: int,
) -> list[RuntimeEvent]:
    with Session(engine) as session:
        candidates = session.exec(
            select(RuntimeEvent)
            .where(
                RuntimeEvent.agent_id == agent_id,
                RuntimeEvent.id > last_event_id,
                or_(
                    RuntimeEvent.event_type.like("deployment.%"),
                    RuntimeEvent.event_type.like("runtime.%"),
                    RuntimeEvent.event_type.like("readiness.%"),
                ),
            )
            .order_by(RuntimeEvent.id)
            .limit(V1_STREAM_BATCH_LIMIT)
        ).all()
        return list(candidates)


def _encode_event(event: RuntimeEvent) -> str:
    event_name = _event_name(event.event_type)
    assert event_name is not None
    data = redact_bounded_details(
        {
            "id": event.id,
            "event_type": event.event_type,
            "deployment_id": event.deployment_id,
            "readiness_run_id": event.readiness_run_id,
            "severity": event.severity,
            "message": event.message,
            "payload": event.payload,
            "created_at": event.created_at.isoformat(),
        }
    )
    return (
        f"id: {event.id}\n"
        f"event: {event_name}\n"
        f"data: {json.dumps(data, separators=(',', ':'), ensure_ascii=True)}\n\n"
    )


async def stream_agent_events(
    request: Request,
    engine: Engine,
    agent_id: int,
    *,
    last_event_id: int = 0,
) -> AsyncIterator[str]:
    """Stream an authorized, bounded slice and rotate the connection safely."""
    cursor = last_event_id
    started = time.monotonic()
    SSE_CONNECTIONS.inc()
    try:
        while True:
            if await request.is_disconnected():
                return
            events = await asyncio.to_thread(_poll_events, engine, agent_id, cursor)
            for event in events:
                cursor = event.id
                yield _encode_event(event)
            if time.monotonic() - started >= V1_STREAM_MAX_SECONDS:
                return
            yield ": keep-alive\n\n"
            await asyncio.sleep(V1_STREAM_POLL_SECONDS)
    except Exception:
        SSE_ERRORS_TOTAL.inc()
        raise
    finally:
        SSE_CONNECTIONS.dec()
