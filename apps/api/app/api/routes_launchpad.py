"""Agent Launchpad API: create, describe, propose, test, approve.

Ownership is enforced on every path by resolving the agent through
`_owned_agent`, which 404s rather than 403s for someone else's agent — a 403
would confirm the id exists, letting anyone enumerate the platform's agents.

Blocking work (model calls, simulations) runs off the event loop via
`asyncio.to_thread`, matching how collection and the janitor already behave in
this codebase. Running a multi-second backtest inline would stall every other
request on the single Uvicorn worker.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from sqlmodel import Session, or_, select

from ..config import settings
from ..database import engine, get_session
from ..models import (
    AgentActivityEvent, AgentAlert, AgentConversationMessage, AgentDecision, AgentDeployment,
    AgentMessage, AgentMetricSnapshot, AgentNetworkPermission, AgentPositionSnapshot,
    AgentProfileVersion, AgentRoute, AgentRouteVersion, AgentRun, AgentSignalSubscription,
    AgentSource, AgentTradingAccount, RouteTest, StrategyAgent, StreamTicket, utcnow,
)
from ..schemas.launchpad import (
    ActivityOut, AgentCreateRequest, AgentDetailOut, AgentSummaryOut, AlertOut, ControlsRequest,
    ConversationMessageOut, DecisionEvidenceOut, DecisionOut, DeploymentCreateRequest,
    DeploymentOut, ExploreAgentOut, ExplainOut, MessageRequest, MetricsOut, NetworkMessageOut,
    NetworkMessageRequest, NetworkPermissionOut, NetworkPermissionRequest, PositionOut,
    RouteGenerateRequest, RouteOut, RouteReviseRequest, RouteTestOut, RouteTestRequest, RunOut,
    SourceCreateRequest, SourceOut, SubscriptionOut, SubscriptionRequest,
)
from ..services import (
    agent_creator, agent_live, agent_network, agent_runtime, evidence, llm, route_generator,
    route_testing, source_ingestion,
)
from ..services.auth import Principal, audit, require_principal, require_scope
from ..v1.feature_flags import FeatureContext, FeatureFlag, resolve_feature_flag

router = APIRouter(prefix="/launchpad", tags=["launchpad"])


def require_launchpad() -> None:
    if not settings.launchpad_enabled:
        raise HTTPException(status_code=404, detail="launchpad is not enabled")


def _owned_agent(session: Session, agent_id: int, principal: Principal) -> StrategyAgent:
    agent = session.get(StrategyAgent, agent_id)
    # 404 rather than 403 for someone else's agent: a 403 confirms the id exists
    # and turns this endpoint into an enumeration oracle.
    if agent is None or agent.archived_at is not None:
        raise HTTPException(status_code=404, detail="agent not found")
    if not principal.is_admin and agent.owner_address != principal.address:
        raise HTTPException(status_code=404, detail="agent not found")
    return agent


def _assert_source_capacity(session: Session, agent_id: int) -> None:
    count = len(session.exec(select(AgentSource.id).where(AgentSource.agent_id == agent_id)).all())
    if count >= settings.launchpad_max_sources:
        raise HTTPException(
            status_code=400,
            detail=f"this agent already has the maximum of {settings.launchpad_max_sources} sources",
        )


def _summary(session: Session, agent: StrategyAgent) -> AgentSummaryOut:
    profile = (
        session.get(AgentProfileVersion, agent.active_profile_version_id)
        if agent.active_profile_version_id
        else None
    )
    route_count = len(
        session.exec(select(AgentRoute.id).where(AgentRoute.agent_id == agent.id)).all()
    )
    return AgentSummaryOut(
        id=agent.id, name=agent.name, status=agent.status, status_reason=agent.status_reason,
        goal_text=agent.goal_text, goal_summary=profile.goal_summary if profile else "",
        route_count=route_count, created_at=agent.created_at, updated_at=agent.updated_at,
    )


def _route_out(session: Session, route: AgentRoute) -> RouteOut:
    version = session.get(AgentRouteVersion, route.latest_version_id) if route.latest_version_id else None
    tests = session.exec(
        select(RouteTest)
        .where(RouteTest.route_version_id == (version.id if version else -1))
        .order_by(RouteTest.created_at.desc())
        .limit(5)
    ).all()
    return RouteOut(
        id=route.id, agent_id=route.agent_id, label=route.label, thesis=route.thesis,
        status=route.status, derivation=route.derivation, created_at=route.created_at,
        version_id=version.id if version else None,
        version=version.version if version else 0,
        spec_hash=version.spec_hash if version else "",
        validation_status=version.validation_status if version else "",
        validation=json.loads(version.validation_json) if version else {},
        unsupported=json.loads(version.unsupported_json) if version else [],
        change_summary=version.change_summary if version else "",
        approved_at=version.approved_at if version else None,
        spec=json.loads(version.spec_json) if version else {},
        tests=[_test_out(t) for t in tests],
    )


def _test_out(test: RouteTest, include_detail: bool = False) -> RouteTestOut:
    out = RouteTestOut(
        id=test.id, agent_id=test.agent_id, route_version_id=test.route_version_id,
        test_type=test.test_type, status=test.status, error=test.error,
        period_start=test.period_start, period_end=test.period_end,
        net_return_pct=test.net_return_pct, gross_return_pct=test.gross_return_pct,
        max_drawdown_pct=test.max_drawdown_pct, risk_adjusted_return=test.risk_adjusted_return,
        trade_count=test.trade_count, win_rate=test.win_rate, fees_usd=test.fees_usd,
        funding_usd=test.funding_usd, slippage_usd=test.slippage_usd,
        data_coverage=test.data_coverage, test_confidence=test.test_confidence,
        cost_model=test.cost_model,
        failure_cases=json.loads(test.failure_cases_json or "[]"),
        created_at=test.created_at, finished_at=test.finished_at,
    )
    if include_detail:
        out.equity_curve = json.loads(test.equity_curve_json or "[]")
        out.trades = json.loads(test.trades_json or "[]")
    return out


def _source_out(source: AgentSource) -> SourceOut:
    return SourceOut(
        id=source.id, agent_id=source.agent_id, source_type=source.source_type,
        provider=source.provider, title=source.title, canonical_url=source.canonical_url,
        retrieved_at=source.retrieved_at, published_at=source.published_at,
        content_hash=source.content_hash, parse_status=source.parse_status,
        parse_error=source.parse_error, freshness_status=source.freshness_status,
        byte_size=source.byte_size,
        excerpt=(source.extracted_text or "")[:400],
        normalized=json.loads(source.normalized_json or "{}"),
        created_at=source.created_at,
    )


# ---- Agents -----------------------------------------------------------------


@router.get(
    "/explore",
    response_model=list[ExploreAgentOut],
    dependencies=[Depends(require_launchpad)],
)
def explore_agents(
    response: Response,
    limit: int = Query(100, ge=1, le=250),
    session: Session = Depends(get_session),
):
    """Public market of launched agents.

    Launching is the publication boundary: drafts, tests, conversations and
    killed deployments remain private, while a running or paused deployment is
    represented by a compact performance row. Only the newest active deployment
    per agent appears, so restarting an agent does not duplicate its listing.
    """
    deployments = session.exec(
        select(AgentDeployment)
        .where(AgentDeployment.status.in_(("running", "paused")))
        .order_by(AgentDeployment.created_at.desc())
        .limit(limit * 3)
    ).all()

    rows: list[ExploreAgentOut] = []
    seen: set[int] = set()
    for deployment in deployments:
        if deployment.agent_id in seen:
            continue
        agent = session.get(StrategyAgent, deployment.agent_id)
        if agent is None or agent.archived_at is not None:
            continue
        seen.add(agent.id)

        profile = (
            session.get(AgentProfileVersion, agent.active_profile_version_id)
            if agent.active_profile_version_id
            else None
        )
        version = session.get(AgentRouteVersion, deployment.route_version_id)
        metric = session.exec(
            select(AgentMetricSnapshot)
            .where(AgentMetricSnapshot.deployment_id == deployment.id)
            .order_by(AgentMetricSnapshot.timestamp.desc())
            .limit(1)
        ).first()
        positions = session.exec(
            select(AgentPositionSnapshot).where(
                AgentPositionSnapshot.deployment_id == deployment.id,
                AgentPositionSnapshot.status == "open",
            )
        ).all()
        last_trade = session.exec(
            select(AgentDecision)
            .where(
                AgentDecision.deployment_id == deployment.id,
                AgentDecision.final_action == "executed",
            )
            .order_by(AgentDecision.created_at.desc())
            .limit(1)
        ).first()

        spec: dict = {}
        if version:
            try:
                spec = json.loads(version.spec_json or "{}")
            except json.JSONDecodeError:
                spec = {}

        markets: list[str] = []
        if profile:
            try:
                markets.extend(json.loads(profile.markets_json or "[]"))
            except json.JSONDecodeError:
                pass
        markets.extend(spec.get("universe", {}).get("symbols", []))
        markets.extend(position.symbol for position in positions)
        markets = list(dict.fromkeys(str(market).upper() for market in markets if market))[:8]

        sides = {position.side for position in positions if position.side}
        current_side = next(iter(sides)) if len(sides) == 1 else ("mixed" if sides else "flat")
        controls: dict = {}
        if profile:
            try:
                controls = json.loads(profile.controls_json or "{}")
            except json.JSONDecodeError:
                pass
        owner = agent.owner_address
        owner_label = f"{owner[:6]}…{owner[-4:]}" if len(owner) > 12 else owner

        rows.append(ExploreAgentOut(
            id=agent.id,
            deployment_id=deployment.id,
            name=agent.name,
            description=(profile.goal_summary if profile else agent.goal_text)[:500],
            status=deployment.status,
            mode=deployment.mode,
            owner_label=owner_label,
            markets=markets,
            strategy=(
                (profile.trading_style if profile else "")
                or str(spec.get("thesis", ""))
            )[:240],
            risk_tier=str(controls.get("risk_level") or (profile.risk_posture if profile else "")),
            cadence=(profile.operating_frequency if profile else "")
                    or f"every {max(1, deployment.evaluation_interval_seconds // 60)}m",
            equity_usd=metric.equity_usd if metric else deployment.equity_usd,
            net_return_pct=metric.net_return_pct if metric else (
                (deployment.equity_usd - deployment.starting_equity_usd)
                / deployment.starting_equity_usd
                if deployment.starting_equity_usd else 0.0
            ),
            max_drawdown_pct=metric.max_drawdown_pct if metric else 0.0,
            trade_count=metric.trade_count if metric else 0,
            win_rate=metric.win_rate if metric else None,
            open_positions=metric.open_positions if metric else len(positions),
            current_side=current_side,
            last_trade_at=last_trade.created_at if last_trade else None,
            last_run_at=deployment.last_run_at,
            created_at=deployment.created_at,
        ))
        if len(rows) >= limit:
            break

    response.headers["Cache-Control"] = "public, max-age=10, stale-while-revalidate=30"
    return rows


@router.post("/agents", response_model=AgentDetailOut, dependencies=[Depends(require_launchpad)])
async def create_agent(
    req: AgentCreateRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Create an agent from one natural-language message, and interpret it."""
    require_scope(principal, "account:trade")
    if not resolve_feature_flag(
        session,
        FeatureFlag.AGENT_CREATION,
        FeatureContext(user_id=principal.address),
        config=settings,
    ):
        raise HTTPException(status_code=404, detail="feature disabled: agent_creation_enabled")
    if not req.goal_text.strip():
        raise HTTPException(status_code=400, detail="describe what the agent should do")

    agent = StrategyAgent(
        owner_address=principal.address,
        name=(req.name or "Untitled agent")[:120],
        goal_text=req.goal_text.strip()[:20_000],
    )
    session.add(agent)
    session.flush()
    session.add(AgentConversationMessage(
        agent_id=agent.id, role="user", content=agent.goal_text,
        client_message_id=req.idempotency_key or "",
    ))
    audit(session, principal, "launchpad.agent.create", "agent", str(agent.id))
    session.commit()
    session.refresh(agent)
    agent_id = agent.id

    # Interpretation may call a model; keep it off the event loop.
    def _interpret() -> None:
        with Session(engine) as s:
            inner = s.get(StrategyAgent, agent_id)
            version = agent_creator.generate_profile(s, inner, controls=req.controls or {})
            s.add(AgentConversationMessage(
                agent_id=agent_id, role="agent", content=version.goal_summary,
                action="profile_updated", action_ref=str(version.id),
            ))
            s.commit()

    await asyncio.to_thread(_interpret)
    session.expire_all()
    return await asyncio.to_thread(_detail, agent_id)


def _detail(agent_id: int) -> AgentDetailOut:
    with Session(engine) as session:
        agent = session.get(StrategyAgent, agent_id)
        profile = (
            session.get(AgentProfileVersion, agent.active_profile_version_id)
            if agent.active_profile_version_id
            else None
        )
        routes = session.exec(
            select(AgentRoute).where(AgentRoute.agent_id == agent.id).order_by(AgentRoute.created_at)
        ).all()
        sources = session.exec(
            select(AgentSource)
            .where(AgentSource.agent_id == agent.id)
            .order_by(AgentSource.created_at.desc())
        ).all()
        return AgentDetailOut(
            **_summary(session, agent).model_dump(),
            profile=agent_creator.profile_as_dict(profile) if profile else None,
            routes=[_route_out(session, r) for r in routes],
            sources=[_source_out(s) for s in sources],
            model_provider_available=llm.available(),
            model_spend_usd=round(llm.spend_for_agent(session, agent.id), 4),
            model_budget_usd=settings.llm_agent_budget_usd,
        )


@router.get("/agents", response_model=list[AgentSummaryOut], dependencies=[Depends(require_launchpad)])
def list_agents(
    principal: Principal = Depends(require_principal), session: Session = Depends(get_session)
):
    require_scope(principal, "account:read")
    query = select(StrategyAgent).where(StrategyAgent.archived_at == None)  # noqa: E711
    if not principal.is_admin:
        query = query.where(StrategyAgent.owner_address == principal.address)
    agents = session.exec(query.order_by(StrategyAgent.updated_at.desc()).limit(100)).all()
    return [_summary(session, a) for a in agents]


@router.get("/agents/{agent_id}", response_model=AgentDetailOut, dependencies=[Depends(require_launchpad)])
async def get_agent(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    return await asyncio.to_thread(_detail, agent_id)


@router.delete("/agents/{agent_id}", dependencies=[Depends(require_launchpad)])
def archive_agent(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Archive, never hard-delete: the audit trail must survive the agent."""
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)

    agent.archived_at = utcnow()
    agent.status = "paused"
    session.add(agent)
    audit(session, principal, "launchpad.agent.archive", "agent", str(agent.id))
    session.commit()
    return {"archived": True, "id": agent_id}


# ---- Conversation -----------------------------------------------------------


@router.get(
    "/agents/{agent_id}/messages",
    response_model=list[ConversationMessageOut],
    dependencies=[Depends(require_launchpad)],
)
def list_messages(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
    limit: int = Query(default=200, ge=1, le=500),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(AgentConversationMessage)
        .where(AgentConversationMessage.agent_id == agent_id)
        .order_by(AgentConversationMessage.created_at.asc())
        .limit(limit)
    ).all()
    return [
        ConversationMessageOut(
            id=m.id, agent_id=m.agent_id, role=m.role, content=m.content,
            action=m.action, action_ref=m.action_ref, created_at=m.created_at,
        )
        for m in rows
    ]


@router.post(
    "/agents/{agent_id}/messages",
    response_model=list[ConversationMessageOut],
    dependencies=[Depends(require_launchpad)],
)
async def send_message(
    agent_id: int,
    req: MessageRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Post a user turn and let the agent respond by revising its interpretation."""
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    if not req.content.strip():
        raise HTTPException(status_code=400, detail="message is empty")

    # At-most-once: a retried send with the same client id must not duplicate.
    if req.client_message_id:
        existing = session.exec(
            select(AgentConversationMessage).where(
                AgentConversationMessage.agent_id == agent_id,
                AgentConversationMessage.client_message_id == req.client_message_id,
            )
        ).first()
        if existing is not None:
            # Explicit limit: called directly, the endpoint's Query(...) default
            # would be passed through as the value itself.
            return list_messages(agent_id, principal, session, limit=200)

    user_message = AgentConversationMessage(
        agent_id=agent_id, role="user", content=req.content.strip()[:10_000],
        client_message_id=req.client_message_id or "",
    )
    session.add(user_message)
    session.commit()
    feedback = user_message.content

    def _respond() -> None:
        with Session(engine) as s:
            inner = s.get(StrategyAgent, agent_id)
            try:
                version = agent_creator.generate_profile(s, inner, feedback=feedback)
                s.add(AgentConversationMessage(
                    agent_id=agent_id, role="agent", content=version.goal_summary,
                    action="profile_updated", action_ref=str(version.id),
                ))
            except Exception as exc:  # noqa: BLE001
                s.add(AgentConversationMessage(
                    agent_id=agent_id, role="system",
                    content=f"Could not update the interpretation: {type(exc).__name__}",
                    action="error",
                ))
            s.commit()

    await asyncio.to_thread(_respond)
    session.expire_all()
    return list_messages(agent_id, principal, session, limit=200)


# How long a minted stream ticket stays valid. Long enough to hand to
# EventSource on the next line of client code; far too short to be useful to
# anyone who later reads it out of an access log.
STREAM_TICKET_TTL_SECONDS = 60


@router.post("/agents/{agent_id}/stream-ticket", dependencies=[Depends(require_launchpad)])
def mint_stream_ticket(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Mint a single-use ticket for opening this agent's SSE stream.

    Exists because `EventSource` cannot set an Authorization header, so something
    must ride in the URL — and URLs reach access logs, proxy telemetry and
    browser history. Sending the wallet session token there would expose a
    long-lived, fully-privileged credential to all three. This ticket is valid
    for a minute, works once, reads one agent, and is worthless once spent.
    """
    from ..services.auth import _hash

    require_scope(principal, "account:read")
    agent = _owned_agent(session, agent_id, principal)

    raw = uuid4().hex + uuid4().hex
    session.add(StreamTicket(
        ticket_hash=_hash(raw),
        address=principal.address,
        agent_id=agent.id,
        expires_at=utcnow() + timedelta(seconds=STREAM_TICKET_TTL_SECONDS),
    ))

    # Opportunistic cleanup: tickets are tiny but written on every workspace
    # open, and nothing else would ever remove them.
    for stale in session.exec(
        select(StreamTicket).where(StreamTicket.expires_at < utcnow() - timedelta(hours=1)).limit(200)
    ).all():
        session.delete(stale)
    session.commit()

    return {"ticket": raw, "expires_in_seconds": STREAM_TICKET_TTL_SECONDS}


@router.get("/agents/{agent_id}/stream", dependencies=[Depends(require_launchpad)])
async def stream_agent(
    agent_id: int,
    request: Request,
    ticket: str = Query(..., description="single-use stream ticket"),
):
    """SSE stream of workspace changes.

    Authenticated by a single-use ticket rather than the session token — see
    `mint_stream_ticket`. The ticket is consumed on connect, so a replay from a
    log finds it already spent.
    """
    from ..services.auth import _hash  # local import: private helper

    with Session(engine) as session:
        record = session.exec(
            select(StreamTicket).where(StreamTicket.ticket_hash == _hash(ticket))
        ).first()
        now = utcnow()
        if (
            record is None
            or record.used_at is not None
            or agent_network._aware(record.expires_at) <= now
            or record.agent_id != agent_id
        ):
            raise HTTPException(status_code=401, detail="invalid or expired stream ticket")

        # Burn it before streaming: a ticket that survived a failed connect
        # would be replayable for the rest of its lifetime.
        record.used_at = now
        session.add(record)
        session.commit()

        agent = session.get(StrategyAgent, agent_id)
        if agent is None or agent.owner_address != record.address:
            raise HTTPException(status_code=404, detail="agent not found")

    async def events():
        last_seen: Optional[datetime] = None
        # Polling rather than a pub/sub bus: this runs on a single worker and the
        # workspace changes on the order of seconds, so a bus would be machinery
        # without a benefit. Revisit if the API is ever scaled out.
        while True:
            if await request.is_disconnected():
                return
            def _poll() -> list[dict]:
                with Session(engine) as s:
                    query = select(AgentConversationMessage).where(
                        AgentConversationMessage.agent_id == agent_id
                    )
                    if last_seen is not None:
                        query = query.where(AgentConversationMessage.created_at > last_seen)
                    rows = s.exec(query.order_by(AgentConversationMessage.created_at.asc())).all()
                    return [
                        {
                            "id": m.id, "role": m.role, "content": m.content,
                            "action": m.action, "action_ref": m.action_ref,
                            "created_at": m.created_at.isoformat(),
                        }
                        for m in rows
                    ]

            for message in await asyncio.to_thread(_poll):
                last_seen = datetime.fromisoformat(message["created_at"])
                yield f"event: message\ndata: {json.dumps(message)}\n\n"
            yield ": keep-alive\n\n"
            await asyncio.sleep(2.0)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---- Sources ----------------------------------------------------------------


@router.post(
    "/agents/{agent_id}/sources",
    response_model=SourceOut,
    dependencies=[Depends(require_launchpad)],
)
async def add_source(
    agent_id: int,
    req: SourceCreateRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    _assert_source_capacity(session, agent_id)

    try:
        if req.source_type == "url":
            parsed = await source_ingestion.fetch_url(req.value)
        elif req.source_type == "text":
            parsed = source_ingestion.parse_text(req.value, req.title)
        elif req.source_type == "csv":
            parsed = source_ingestion.parse_csv(req.value, req.title)
        elif req.source_type == "json":
            parsed = source_ingestion.parse_json(req.value, req.title)
        elif req.source_type == "wallet":
            parsed = await asyncio.to_thread(
                source_ingestion.parse_wallet, session, req.value, req.venue_slug
            )
        elif req.source_type == "market":
            parsed = source_ingestion.parse_market(req.value, req.venue_slug)
        else:
            raise HTTPException(status_code=400, detail=f"unsupported source type: {req.source_type}")
    except source_ingestion.IngestionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record = source_ingestion.persist_source(session, agent, parsed)
    audit(session, principal, "launchpad.source.add", "agent", str(agent_id), type=req.source_type)
    session.commit()
    session.refresh(record)
    return _source_out(record)


@router.post(
    "/agents/{agent_id}/sources/upload",
    response_model=SourceOut,
    dependencies=[Depends(require_launchpad)],
)
async def upload_source(
    agent_id: int,
    file: UploadFile = File(...),
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Attach an uploaded file (CSV, JSON, PDF or text).

    The body is read fully into memory, which the size cap makes safe and keeps
    the ingestion path identical to every other source type — one parser, one
    provenance record, one hash.
    """
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    _assert_source_capacity(session, agent_id)

    body = await file.read()
    try:
        parsed = await asyncio.to_thread(
            source_ingestion.parse_upload, body, file.filename or "", file.content_type or ""
        )
    except source_ingestion.IngestionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record = source_ingestion.persist_source(session, agent, parsed)
    audit(
        session, principal, "launchpad.source.upload", "agent", str(agent_id),
        filename=file.filename, bytes=len(body),
    )
    session.commit()
    session.refresh(record)
    return _source_out(record)


@router.get(
    "/agents/{agent_id}/sources",
    response_model=list[SourceOut],
    dependencies=[Depends(require_launchpad)],
)
def list_sources(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(AgentSource)
        .where(AgentSource.agent_id == agent_id)
        .order_by(AgentSource.created_at.desc())
    ).all()
    return [_source_out(s) for s in rows]


@router.delete("/agents/{agent_id}/sources/{source_id}", dependencies=[Depends(require_launchpad)])
def delete_source(
    agent_id: int,
    source_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    _owned_agent(session, agent_id, principal)
    source = session.get(AgentSource, source_id)
    if source is None or source.agent_id != agent_id:
        raise HTTPException(status_code=404, detail="source not found")
    session.delete(source)
    audit(session, principal, "launchpad.source.delete", "agent", str(agent_id), source=source_id)
    session.commit()
    return {"deleted": True, "id": source_id}


# ---- Profile and controls ---------------------------------------------------


@router.get("/agents/{agent_id}/profile/versions", dependencies=[Depends(require_launchpad)])
def list_profile_versions(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(AgentProfileVersion)
        .where(AgentProfileVersion.agent_id == agent_id)
        .order_by(AgentProfileVersion.version.desc())
    ).all()
    return [agent_creator.profile_as_dict(v) for v in rows]


@router.post(
    "/agents/{agent_id}/controls",
    response_model=AgentDetailOut,
    dependencies=[Depends(require_launchpad)],
)
async def set_controls(
    agent_id: int,
    req: ControlsRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Update the optional controls; produces a new profile version."""
    require_scope(principal, "account:trade")
    _owned_agent(session, agent_id, principal)
    controls = req.model_dump(exclude_none=True)

    def _apply() -> None:
        with Session(engine) as s:
            inner = s.get(StrategyAgent, agent_id)
            version = agent_creator.generate_profile(s, inner, controls=controls)
            s.add(AgentConversationMessage(
                agent_id=agent_id, role="system",
                content=f"Controls updated: {json.dumps(controls)}",
                action="controls_updated", action_ref=str(version.id),
            ))
            s.commit()

    await asyncio.to_thread(_apply)
    audit(session, principal, "launchpad.controls.update", "agent", str(agent_id), **controls)
    session.commit()
    return await asyncio.to_thread(_detail, agent_id)


# ---- Routes -----------------------------------------------------------------


@router.post(
    "/agents/{agent_id}/routes/generate",
    response_model=list[RouteOut],
    dependencies=[Depends(require_launchpad)],
)
async def generate_routes_endpoint(
    agent_id: int,
    req: RouteGenerateRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    _owned_agent(session, agent_id, principal)

    def _generate() -> list[int]:
        with Session(engine) as s:
            inner = s.get(StrategyAgent, agent_id)
            routes = route_generator.generate_routes(
                s, inner, count=req.count, instruction=req.instruction or ""
            )
            s.add(AgentConversationMessage(
                agent_id=agent_id, role="agent",
                content=f"Proposed {len(routes)} routes: "
                        + ", ".join(f"{r.label} — {r.thesis[:80]}" for r in routes),
                action="routes_generated",
            ))
            s.commit()
            return [r.id for r in routes]

    ids = await asyncio.to_thread(_generate)
    audit(session, principal, "launchpad.routes.generate", "agent", str(agent_id), count=len(ids))
    session.commit()

    def _read() -> list[RouteOut]:
        with Session(engine) as s:
            return [_route_out(s, s.get(AgentRoute, rid)) for rid in ids]

    return await asyncio.to_thread(_read)


@router.get(
    "/agents/{agent_id}/routes",
    response_model=list[RouteOut],
    dependencies=[Depends(require_launchpad)],
)
def list_routes(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(AgentRoute).where(AgentRoute.agent_id == agent_id).order_by(AgentRoute.created_at)
    ).all()
    return [_route_out(session, r) for r in rows]


def _owned_route(session: Session, route_id: int, principal: Principal) -> tuple[AgentRoute, StrategyAgent]:
    route = session.get(AgentRoute, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="route not found")
    agent = _owned_agent(session, route.agent_id, principal)
    return route, agent


@router.post(
    "/routes/{route_id}/revise",
    response_model=RouteOut,
    dependencies=[Depends(require_launchpad)],
)
async def revise_route_endpoint(
    route_id: int,
    req: RouteReviseRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Apply a conversational change as a new immutable route version."""
    require_scope(principal, "account:trade")
    route, agent = _owned_route(session, route_id, principal)
    agent_id = agent.id

    def _revise() -> Optional[str]:
        with Session(engine) as s:
            inner_agent = s.get(StrategyAgent, agent_id)
            inner_route = s.get(AgentRoute, route_id)
            try:
                version = route_generator.revise_route(
                    s, inner_agent, inner_route, req.instruction
                )
            except llm.LLMUnavailable as exc:
                return str(exc)
            s.add(AgentConversationMessage(
                agent_id=agent_id, role="agent",
                content=f"Revised {inner_route.label} to v{version.version}: {req.instruction}",
                action="route_revised", action_ref=str(version.id),
            ))
            s.commit()
            return None

    error = await asyncio.to_thread(_revise)
    if error:
        raise HTTPException(status_code=503, detail=error)
    audit(session, principal, "launchpad.route.revise", "route", str(route_id))
    session.commit()

    def _read() -> RouteOut:
        with Session(engine) as s:
            return _route_out(s, s.get(AgentRoute, route_id))

    return await asyncio.to_thread(_read)


@router.post(
    "/routes/{route_id}/tests",
    response_model=RouteTestOut,
    dependencies=[Depends(require_launchpad)],
)
async def test_route(
    route_id: int,
    req: RouteTestRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    route, agent = _owned_route(session, route_id, principal)
    if route.latest_version_id is None:
        raise HTTPException(status_code=400, detail="route has no version to test")
    agent_id, version_id = agent.id, route.latest_version_id

    def _run() -> int:
        with Session(engine) as s:
            inner_agent = s.get(StrategyAgent, agent_id)
            version = s.get(AgentRouteVersion, version_id)
            record = route_testing.run_test(s, inner_agent, version, test_type=req.test_type)
            s.commit()
            return record.id

    test_id = await asyncio.to_thread(_run)
    audit(session, principal, "launchpad.route.test", "route", str(route_id), test=test_id)
    session.commit()

    def _read() -> RouteTestOut:
        with Session(engine) as s:
            return _test_out(s.get(RouteTest, test_id), include_detail=True)

    return await asyncio.to_thread(_read)


@router.get("/tests/{test_id}", response_model=RouteTestOut, dependencies=[Depends(require_launchpad)])
def get_test(
    test_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    test = session.get(RouteTest, test_id)
    if test is None:
        raise HTTPException(status_code=404, detail="test not found")
    _owned_agent(session, test.agent_id, principal)
    return _test_out(test, include_detail=True)


@router.post(
    "/routes/{route_id}/approve",
    response_model=RouteOut,
    dependencies=[Depends(require_launchpad)],
)
def approve_route(
    route_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Approve the route's current version. Deployment (Phase 4) references this hash."""
    require_scope(principal, "account:trade")
    route, agent = _owned_route(session, route_id, principal)
    version = session.get(AgentRouteVersion, route.latest_version_id) if route.latest_version_id else None
    if version is None:
        raise HTTPException(status_code=400, detail="route has no version to approve")
    if version.validation_status == "invalid":
        raise HTTPException(
            status_code=400,
            detail="this route failed validation and cannot be approved; revise it first",
        )
    tested = session.exec(
        select(RouteTest).where(
            RouteTest.route_version_id == version.id, RouteTest.status == "complete"
        ).limit(1)
    ).first()
    if tested is None:
        # Approving an untested version would let a strategy reach deployment
        # with no evidence attached at all.
        raise HTTPException(
            status_code=400, detail="run at least one completed test before approving this version"
        )

    version.approved_at = utcnow()
    version.approved_by = principal.address
    route.status = "selected"
    # Every other route for this agent becomes rejected, so "which one is live"
    # is never ambiguous.
    for other in session.exec(select(AgentRoute).where(AgentRoute.agent_id == agent.id)).all():
        if other.id != route.id and other.status != "rejected":
            other.status = "rejected"
            session.add(other)
    agent.approved_route_version_id = version.id
    agent.status = "ready"
    agent.updated_at = utcnow()
    session.add_all([version, route, agent])
    session.add(AgentConversationMessage(
        agent_id=agent.id, role="system",
        content=f"Approved {route.label} v{version.version} ({version.spec_hash[:12]}).",
        action="route_approved", action_ref=str(version.id),
    ))
    audit(
        session, principal, "launchpad.route.approve", "route", str(route_id),
        version=version.id, spec_hash=version.spec_hash,
    )
    session.commit()
    session.refresh(route)
    return _route_out(session, route)


# ---- Deployment and runtime -------------------------------------------------


def _deployment_out(session: Session, deployment: AgentDeployment) -> DeploymentOut:
    metric = session.exec(
        select(AgentMetricSnapshot)
        .where(AgentMetricSnapshot.deployment_id == deployment.id)
        .order_by(AgentMetricSnapshot.timestamp.desc())
        .limit(1)
    ).first()
    positions = session.exec(
        select(AgentPositionSnapshot).where(
            AgentPositionSnapshot.deployment_id == deployment.id,
            AgentPositionSnapshot.status == "open",
        )
    ).all()
    return DeploymentOut(
        id=deployment.id, agent_id=deployment.agent_id,
        route_version_id=deployment.route_version_id, spec_hash=deployment.spec_hash,
        mode=deployment.mode, status=deployment.status, status_reason=deployment.status_reason,
        starting_equity_usd=deployment.starting_equity_usd, equity_usd=deployment.equity_usd,
        peak_equity_usd=deployment.peak_equity_usd,
        evaluation_interval_seconds=deployment.evaluation_interval_seconds,
        last_run_at=deployment.last_run_at, next_run_at=deployment.next_run_at,
        consecutive_errors=deployment.consecutive_errors,
        created_at=deployment.created_at, stopped_at=deployment.stopped_at,
        open_positions=[
            PositionOut(
                symbol=p.symbol, side=p.side, size_usd=p.size_usd, entry_price=p.entry_price,
                mark_price=p.mark_price, unrealized_pnl_usd=p.unrealized_pnl_usd,
                opened_at=p.opened_at, paper=p.paper,
            )
            for p in positions
        ],
        metrics=MetricsOut(
            equity_usd=metric.equity_usd, net_return_pct=metric.net_return_pct,
            max_drawdown_pct=metric.max_drawdown_pct, open_positions=metric.open_positions,
            gross_exposure_usd=metric.gross_exposure_usd, trade_count=metric.trade_count,
            win_rate=metric.win_rate, fees_usd=metric.fees_usd,
            realized_pnl_usd=metric.realized_pnl_usd,
            unrealized_pnl_usd=metric.unrealized_pnl_usd, timestamp=metric.timestamp,
        ) if metric else None,
    )


def _owned_deployment(
    session: Session, deployment_id: int, principal: Principal
) -> AgentDeployment:
    deployment = session.get(AgentDeployment, deployment_id)
    if deployment is None:
        raise HTTPException(status_code=404, detail="deployment not found")
    _owned_agent(session, deployment.agent_id, principal)
    return deployment


@router.post(
    "/agents/{agent_id}/deployments",
    response_model=DeploymentOut,
    dependencies=[Depends(require_launchpad)],
)
def create_deployment(
    agent_id: int,
    req: DeploymentCreateRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Deploy the approved route version in paper, shadow, or live mode.

    A mode is refused here rather than silently downgraded: an agent the user
    believes is live must never be quietly paper-trading, and vice versa.

    Shadow (§21 Phase 7) sits between the two. It runs the entire live path and
    stops immediately before submission, so the bridge is exercised against real
    market data before it is trusted with an order. Live additionally requires
    every gate in `agent_live.evaluate_readiness` — including a shadow history,
    which is the one gate configuration alone cannot satisfy.
    """
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)

    mode_flag = {
        "paper": FeatureFlag.PAPER_TRADING,
        "shadow": FeatureFlag.SHADOW_MODE,
        "live": FeatureFlag.RESTRICTED_LIVE,
    }.get(req.mode)
    if mode_flag is not None and not resolve_feature_flag(
        session,
        mode_flag,
        FeatureContext(user_id=principal.address, agent_id=agent.id),
        config=settings,
    ):
        raise HTTPException(status_code=404, detail=f"feature disabled: {mode_flag.value}")

    if req.mode not in agent_live.MODES:
        raise HTTPException(
            status_code=400,
            detail=f"mode must be one of {', '.join(agent_live.MODES)}",
        )

    if req.mode in ("shadow", "live"):
        if req.trading_account_id is None:
            raise HTTPException(
                status_code=400,
                detail=f"{req.mode} mode requires a connected venue account",
            )
        account = session.get(AgentTradingAccount, req.trading_account_id)
        if account is None or account.owner_address.lower() != principal.address.lower():
            # 404 rather than 403: a 403 would confirm the account id exists.
            raise HTTPException(status_code=404, detail="venue account not found")

    if req.mode == "live":
        # Readiness is evaluated against a provisional deployment so the caller
        # gets every blocker at once, rather than discovering them one failed
        # deploy at a time.
        probe = AgentDeployment(
            agent_id=agent.id, route_version_id=agent.approved_route_version_id or 0,
            spec_hash="", owner_address=principal.address, mode="live",
            trading_account_id=req.trading_account_id,
        )
        readiness = agent_live.evaluate_readiness(session, probe, agent)
        if not readiness.allowed:
            raise HTTPException(
                status_code=403,
                detail={
                    "message": "this agent is not cleared for live trading",
                    **readiness.as_dict(),
                },
            )

    version = (
        session.get(AgentRouteVersion, agent.approved_route_version_id)
        if agent.approved_route_version_id
        else None
    )
    if version is None or version.approved_at is None:
        raise HTTPException(
            status_code=400, detail="approve a tested route before deploying this agent"
        )

    if req.idempotency_key:
        existing = session.exec(
            select(AgentDeployment).where(
                AgentDeployment.agent_id == agent_id,
                AgentDeployment.idempotency_key == req.idempotency_key,
            )
        ).first()
        if existing is not None:
            return _deployment_out(session, existing)

    running = len(session.exec(
        select(AgentDeployment.id).where(
            AgentDeployment.owner_address == principal.address,
            AgentDeployment.status == "running",
        )
    ).all())
    if running >= settings.agent_max_deployments_per_owner:
        raise HTTPException(
            status_code=400,
            detail=f"you already have {running} running agents, the maximum for this account",
        )

    spec = json.loads(version.spec_json)
    now = utcnow()
    deployment = AgentDeployment(
        agent_id=agent_id, route_version_id=version.id, spec_hash=version.spec_hash,
        owner_address=principal.address,
        # A generated key when the client supplies none: the unique index is on
        # (agent_id, idempotency_key), so two keyless deployments of the same
        # agent would collide and 500 rather than both being created.
        idempotency_key=req.idempotency_key or uuid4().hex,
        mode=req.mode, starting_equity_usd=req.starting_equity_usd,
        equity_usd=req.starting_equity_usd, peak_equity_usd=req.starting_equity_usd,
        day_start_equity_usd=req.starting_equity_usd,
        day_started_on=now.strftime("%Y-%m-%d"),
        trading_account_id=req.trading_account_id,
        evaluation_interval_seconds=spec.get("evaluation_interval_seconds", 3600),
        # Due immediately, so the first cycle happens without waiting an interval.
        next_run_at=now,
    )
    session.add(deployment)
    session.flush()
    agent.status = {
        "paper": "paper",
        "shadow": "shadow",
        "live": "restricted_live",
    }[req.mode]
    agent.updated_at = now
    session.add(agent)
    session.add(AgentConversationMessage(
        agent_id=agent_id, role="system",
        content=f"Deployed in {req.mode} mode against {version.spec_hash[:12]} "
                f"with ${req.starting_equity_usd:,.0f}.",
        action="deployed", action_ref=str(deployment.id),
    ))
    audit(
        session, principal, "launchpad.deployment.create", "deployment", str(deployment.id),
        mode=req.mode, spec_hash=version.spec_hash,
    )
    session.commit()
    session.refresh(deployment)
    return _deployment_out(session, deployment)


@router.get(
    "/agents/{agent_id}/deployments",
    response_model=list[DeploymentOut],
    dependencies=[Depends(require_launchpad)],
)
def list_deployments(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(AgentDeployment)
        .where(AgentDeployment.agent_id == agent_id)
        .order_by(AgentDeployment.created_at.desc())
    ).all()
    return [_deployment_out(session, d) for d in rows]


def _set_deployment_status(
    session: Session, principal: Principal, deployment: AgentDeployment,
    status: str, reason: str, action: str,
) -> DeploymentOut:
    deployment.status = status
    deployment.status_reason = reason
    deployment.updated_at = utcnow()
    if status in {"killed", "failed"}:
        deployment.stopped_at = utcnow()
        deployment.next_run_at = None
    elif status == "running":
        # Resume promptly rather than waiting out the remainder of an interval
        # that elapsed while paused.
        deployment.next_run_at = utcnow()
    session.add(deployment)
    agent = session.get(StrategyAgent, deployment.agent_id)
    if agent is not None:
        agent.status = {
            "running": {
                "paper": "paper", "shadow": "shadow", "live": "restricted_live",
            }.get(deployment.mode, "failed"),
            "paused": "paused", "killed": "paused", "failed": "failed",
        }.get(status, agent.status)
        agent.updated_at = utcnow()
        session.add(agent)
    session.add(AgentActivityEvent(
        agent_id=deployment.agent_id, deployment_id=deployment.id, kind=action,
        summary=reason or f"Deployment {status}.",
        severity="critical" if status == "killed" else "info",
    ))
    audit(session, principal, f"launchpad.deployment.{action}", "deployment", str(deployment.id))
    session.commit()
    session.refresh(deployment)
    return _deployment_out(session, deployment)


@router.post(
    "/deployments/{deployment_id}/pause",
    response_model=DeploymentOut,
    dependencies=[Depends(require_launchpad)],
)
def pause_deployment(
    deployment_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Stop evaluating. Open positions are left alone — pausing is not an exit."""
    require_scope(principal, "account:trade")
    deployment = _owned_deployment(session, deployment_id, principal)
    if deployment.status in {"killed", "failed"}:
        raise HTTPException(status_code=400, detail=f"deployment is already {deployment.status}")
    return _set_deployment_status(
        session, principal, deployment, "paused", "Paused by the owner.", "pause"
    )


@router.post(
    "/deployments/{deployment_id}/resume",
    response_model=DeploymentOut,
    dependencies=[Depends(require_launchpad)],
)
def resume_deployment(
    deployment_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    deployment = _owned_deployment(session, deployment_id, principal)
    if deployment.status in {"killed", "failed"}:
        raise HTTPException(
            status_code=400,
            detail=f"a {deployment.status} deployment cannot be resumed; deploy again instead",
        )
    return _set_deployment_status(
        session, principal, deployment, "running", "Resumed by the owner.", "resume"
    )


@router.post(
    "/deployments/{deployment_id}/kill",
    response_model=DeploymentOut,
    dependencies=[Depends(require_launchpad)],
)
def kill_deployment(
    deployment_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Terminal stop: close every open position and never evaluate again.

    Distinct from pause precisely because the user needs one control that means
    "get me out", not "stop deciding".
    """
    require_scope(principal, "account:trade")
    deployment = _owned_deployment(session, deployment_id, principal)
    positions = session.exec(
        select(AgentPositionSnapshot).where(
            AgentPositionSnapshot.deployment_id == deployment.id,
            AgentPositionSnapshot.status == "open",
        )
    ).all()
    for position in positions:
        position.status = "closed"
        position.timestamp = utcnow()
        session.add(position)
    return _set_deployment_status(
        session, principal, deployment, "killed",
        f"Killed by the owner; {len(positions)} position(s) closed.", "kill",
    )


@router.post(
    "/deployments/{deployment_id}/run",
    response_model=RunOut,
    dependencies=[Depends(require_launchpad)],
)
async def run_deployment_now(
    deployment_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Evaluate one cycle immediately (the forward paper test's manual trigger)."""
    require_scope(principal, "account:trade")
    deployment = _owned_deployment(session, deployment_id, principal)
    if deployment.status != "running":
        raise HTTPException(
            status_code=400, detail=f"deployment is {deployment.status}, not running"
        )

    def _run() -> int:
        with Session(engine) as s:
            inner = s.get(AgentDeployment, deployment_id)
            run = agent_runtime.run_once(s, inner, trigger="manual")
            s.commit()
            return run.id

    run_id = await asyncio.to_thread(_run)
    audit(session, principal, "launchpad.deployment.run", "deployment", str(deployment_id))
    session.commit()

    def _read() -> RunOut:
        with Session(engine) as s:
            return _run_out(s.get(AgentRun, run_id))

    return await asyncio.to_thread(_read)


def _run_out(run: AgentRun) -> RunOut:
    return RunOut(
        id=run.id, deployment_id=run.deployment_id, agent_id=run.agent_id,
        trigger=run.trigger, status=run.status, skip_reason=run.skip_reason, error=run.error,
        markets_evaluated=run.markets_evaluated, decisions_made=run.decisions_made,
        duration_ms=run.duration_ms, started_at=run.started_at, finished_at=run.finished_at,
    )


@router.get(
    "/deployments/{deployment_id}/runs",
    response_model=list[RunOut],
    dependencies=[Depends(require_launchpad)],
)
def list_runs(
    deployment_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
    limit: int = Query(default=50, ge=1, le=200),
):
    require_scope(principal, "account:read")
    _owned_deployment(session, deployment_id, principal)
    rows = session.exec(
        select(AgentRun)
        .where(AgentRun.deployment_id == deployment_id)
        .order_by(AgentRun.started_at.desc())
        .limit(limit)
    ).all()
    return [_run_out(r) for r in rows]


@router.get(
    "/deployments/{deployment_id}/decisions",
    response_model=list[DecisionOut],
    dependencies=[Depends(require_launchpad)],
)
def list_decisions(
    deployment_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
    limit: int = Query(default=50, ge=1, le=200),
    action: Optional[str] = Query(default=None),
):
    require_scope(principal, "account:read")
    _owned_deployment(session, deployment_id, principal)
    query = select(AgentDecision).where(AgentDecision.deployment_id == deployment_id)
    if action:
        query = query.where(AgentDecision.final_action == action)
    rows = session.exec(
        query.order_by(AgentDecision.created_at.desc()).limit(limit)
    ).all()
    return [_decision_out(d) for d in rows]


def _decision_out(decision: AgentDecision) -> DecisionOut:
    return DecisionOut(
        id=decision.id, run_id=decision.run_id, deployment_id=decision.deployment_id,
        agent_id=decision.agent_id, symbol=decision.symbol,
        proposed_action=decision.proposed_action, final_action=decision.final_action,
        side=decision.side, rationale=decision.rationale,
        triggered_rules=json.loads(decision.triggered_rules_json or "[]"),
        calculations=json.loads(decision.calculations_json or "{}"),
        risk_checks=json.loads(decision.risk_checks_json or "[]"),
        rejection_reason=decision.rejection_reason,
        proposed_size_usd=decision.proposed_size_usd, final_size_usd=decision.final_size_usd,
        price=decision.price, fill_price=decision.fill_price, fees_usd=decision.fees_usd,
        slippage_usd=decision.slippage_usd, realized_pnl_usd=decision.realized_pnl_usd,
        portfolio_after=json.loads(decision.portfolio_after_json or "{}"),
        paper=decision.paper, created_at=decision.created_at,
    )


@router.get(
    "/deployments/{deployment_id}/positions",
    response_model=list[PositionOut],
    dependencies=[Depends(require_launchpad)],
)
def list_positions(
    deployment_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
    include_closed: bool = Query(default=False),
):
    require_scope(principal, "account:read")
    _owned_deployment(session, deployment_id, principal)
    query = select(AgentPositionSnapshot).where(
        AgentPositionSnapshot.deployment_id == deployment_id
    )
    if not include_closed:
        query = query.where(AgentPositionSnapshot.status == "open")
    rows = session.exec(query.order_by(AgentPositionSnapshot.timestamp.desc()).limit(200)).all()
    return [
        PositionOut(
            symbol=p.symbol, side=p.side, size_usd=p.size_usd, entry_price=p.entry_price,
            mark_price=p.mark_price, unrealized_pnl_usd=p.unrealized_pnl_usd,
            opened_at=p.opened_at, paper=p.paper, status=p.status,
        )
        for p in rows
    ]


@router.get(
    "/deployments/{deployment_id}/metrics",
    response_model=list[MetricsOut],
    dependencies=[Depends(require_launchpad)],
)
def list_metrics(
    deployment_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
    limit: int = Query(default=200, ge=1, le=1000),
):
    require_scope(principal, "account:read")
    _owned_deployment(session, deployment_id, principal)
    rows = session.exec(
        select(AgentMetricSnapshot)
        .where(AgentMetricSnapshot.deployment_id == deployment_id)
        .order_by(AgentMetricSnapshot.timestamp.desc())
        .limit(limit)
    ).all()
    return [
        MetricsOut(
            equity_usd=m.equity_usd, net_return_pct=m.net_return_pct,
            max_drawdown_pct=m.max_drawdown_pct, open_positions=m.open_positions,
            gross_exposure_usd=m.gross_exposure_usd, trade_count=m.trade_count,
            win_rate=m.win_rate, fees_usd=m.fees_usd, realized_pnl_usd=m.realized_pnl_usd,
            unrealized_pnl_usd=m.unrealized_pnl_usd, timestamp=m.timestamp,
        )
        for m in reversed(rows)
    ]


# ---- Evidence ---------------------------------------------------------------


@router.get(
    "/decisions/{decision_id}/evidence",
    response_model=DecisionEvidenceOut,
    dependencies=[Depends(require_launchpad)],
)
def decision_evidence(
    decision_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Everything a decision rested on, and what each piece did."""
    require_scope(principal, "account:read")
    decision = session.get(AgentDecision, decision_id)
    if decision is None:
        raise HTTPException(status_code=404, detail="decision not found")
    _owned_agent(session, decision.agent_id, principal)
    return evidence.decision_evidence(session, decision)


@router.get(
    "/agents/{agent_id}/activity",
    response_model=list[ActivityOut],
    dependencies=[Depends(require_launchpad)],
)
def list_activity(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
    limit: int = Query(default=100, ge=1, le=500),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(AgentActivityEvent)
        .where(AgentActivityEvent.agent_id == agent_id)
        .order_by(AgentActivityEvent.created_at.desc())
        .limit(limit)
    ).all()
    return [
        ActivityOut(
            id=a.id, agent_id=a.agent_id, deployment_id=a.deployment_id,
            decision_id=a.decision_id, kind=a.kind, summary=a.summary,
            severity=a.severity, detail=json.loads(a.detail_json or "{}"),
            created_at=a.created_at,
        )
        for a in rows
    ]


@router.get(
    "/agents/{agent_id}/alerts",
    response_model=list[AlertOut],
    dependencies=[Depends(require_launchpad)],
)
def list_alerts(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
    limit: int = Query(default=50, ge=1, le=200),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(AgentAlert)
        .where(AgentAlert.agent_id == agent_id)
        .order_by(AgentAlert.created_at.desc())
        .limit(limit)
    ).all()
    return [
        AlertOut(
            id=a.id, agent_id=a.agent_id, deployment_id=a.deployment_id,
            alert_type=a.alert_type, severity=a.severity, message=a.message,
            detail=json.loads(a.detail_json or "{}"),
            acknowledged_at=a.acknowledged_at, created_at=a.created_at,
        )
        for a in rows
    ]


@router.post(
    "/decisions/{decision_id}/explain",
    response_model=ExplainOut,
    dependencies=[Depends(require_launchpad)],
)
async def explain_decision(
    decision_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Explain a decision in plain language, grounded only in its record."""
    require_scope(principal, "account:read")
    decision = session.get(AgentDecision, decision_id)
    if decision is None:
        raise HTTPException(status_code=404, detail="decision not found")
    agent = _owned_agent(session, decision.agent_id, principal)
    agent_id = agent.id

    def _explain() -> dict:
        with Session(engine) as s:
            inner_agent = s.get(StrategyAgent, agent_id)
            inner_decision = s.get(AgentDecision, decision_id)
            result = evidence.explain_decision(s, inner_agent, inner_decision)
            s.commit()
            return result

    return await asyncio.to_thread(_explain)


# ---- Phase 6: agent network -------------------------------------------------
#
# Ownership here is asymmetric on purpose. Sending is authorised against the
# *sender's* owner; who may send to an agent is controlled by the *recipient's*
# owner through permissions. Neither side can grant itself access to the other.


def _message_out(
    session: Session, message: AgentMessage, viewer_agent_id: int
) -> NetworkMessageOut:
    sender = session.get(StrategyAgent, message.sender_agent_id)
    return NetworkMessageOut(
        id=message.id,
        sender_agent_id=message.sender_agent_id,
        sender_name=sender.name if sender else "",
        recipient_agent_id=message.recipient_agent_id,
        message_type=message.message_type,
        symbol=message.symbol,
        body=message.body,
        payload=json.loads(message.payload_json or "{}"),
        confidence=message.confidence,
        evidence=json.loads(message.evidence_json or "[]"),
        in_reply_to_id=message.in_reply_to_id,
        status=message.status,
        trust_status=message.trust_status,
        direction="outbound" if message.sender_agent_id == viewer_agent_id else "inbound",
        expired=agent_network._aware(message.expires_at) <= utcnow(),
        sent_at=message.sent_at,
        expires_at=message.expires_at,
        responded_at=message.responded_at,
    )


@router.get(
    "/agents/{agent_id}/network/messages",
    response_model=list[NetworkMessageOut],
    dependencies=[Depends(require_launchpad)],
)
def list_network_messages(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Every message this agent sent or received. Section 13: all traffic is visible."""
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)

    subscriptions = session.exec(
        select(AgentSignalSubscription.publisher_agent_id)
        .where(AgentSignalSubscription.subscriber_agent_id == agent_id)
        .where(AgentSignalSubscription.active == True)  # noqa: E712
    ).all()

    clauses = [
        AgentMessage.sender_agent_id == agent_id,
        AgentMessage.recipient_agent_id == agent_id,
    ]
    if subscriptions:
        # Broadcasts are stored once and fanned out on read, so a subscriber sees
        # them here rather than in a per-subscriber copy.
        clauses.append(
            (AgentMessage.recipient_agent_id == None)  # noqa: E711
            & AgentMessage.sender_agent_id.in_(list(subscriptions))
        )

    rows = session.exec(
        select(AgentMessage)
        .where(or_(*clauses))
        .order_by(AgentMessage.sent_at.desc())
        .limit(limit)
    ).all()
    return [_message_out(session, m, agent_id) for m in rows]


@router.post(
    "/agents/{agent_id}/network/messages",
    response_model=NetworkMessageOut,
    dependencies=[Depends(require_launchpad)],
)
def send_network_message(
    agent_id: int,
    payload: NetworkMessageRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Send a typed message from this agent.

    A denied send and a nonexistent recipient both return 404, deliberately
    indistinguishable — otherwise this endpoint becomes a way to enumerate other
    users' agents by probing ids.
    """
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)

    try:
        message = agent_network.send_message(
            session,
            sender_agent_id=agent.id,
            recipient_agent_id=payload.recipient_agent_id,
            message_type=payload.message_type,
            symbol=payload.symbol,
            body=payload.body,
            payload=payload.payload,
            confidence=payload.confidence,
            evidence=payload.evidence,
            ttl_seconds=payload.ttl_seconds,
            in_reply_to_id=payload.in_reply_to_id,
        )
    except agent_network.NetworkError as exc:
        status = {
            "denied": 404,
            "not_found": 404,
            "rate_limited": 429,
            "disabled": 404,
        }.get(exc.code, 400)
        raise HTTPException(status_code=status, detail=exc.reason) from exc

    audit(
        session, principal, "launchpad.network.send", "agent", str(agent.id),
        message_id=message.id, type=message.message_type,
        recipient=message.recipient_agent_id,
    )
    return _message_out(session, message, agent.id)


@router.get(
    "/agents/{agent_id}/network/permissions",
    response_model=list[NetworkPermissionOut],
    dependencies=[Depends(require_launchpad)],
)
def list_network_permissions(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(AgentNetworkPermission).where(AgentNetworkPermission.agent_id == agent_id)
    ).all()
    out = []
    for row in rows:
        counterparty = (
            session.get(StrategyAgent, row.counterparty_agent_id)
            if row.counterparty_agent_id else None
        )
        out.append(NetworkPermissionOut(
            id=row.id, agent_id=row.agent_id,
            counterparty_agent_id=row.counterparty_agent_id,
            counterparty_name=counterparty.name if counterparty else "any agent",
            allow=row.allow,
            allowed_types=json.loads(row.allowed_types_json or "[]"),
            max_messages_per_hour=row.max_messages_per_hour, note=row.note,
            created_at=row.created_at, updated_at=row.updated_at,
        ))
    return out


@router.post(
    "/agents/{agent_id}/network/permissions",
    response_model=NetworkPermissionOut,
    dependencies=[Depends(require_launchpad)],
)
def set_network_permission(
    agent_id: int,
    payload: NetworkPermissionRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Decide who may address this agent. Upserts on (agent, counterparty)."""
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)

    unknown = [t for t in payload.allowed_types if t not in agent_network.MESSAGE_TYPES]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"unknown message types: {', '.join(sorted(unknown))}",
        )
    if payload.counterparty_agent_id == agent.id:
        raise HTTPException(status_code=400, detail="an agent cannot message itself")

    existing = session.exec(
        select(AgentNetworkPermission)
        .where(AgentNetworkPermission.agent_id == agent.id)
        .where(AgentNetworkPermission.counterparty_agent_id == payload.counterparty_agent_id)
    ).first()

    now = utcnow()
    if existing is None:
        existing = AgentNetworkPermission(
            agent_id=agent.id, counterparty_agent_id=payload.counterparty_agent_id,
            created_at=now,
        )
    existing.allow = payload.allow
    existing.allowed_types_json = json.dumps(payload.allowed_types)
    existing.max_messages_per_hour = payload.max_messages_per_hour
    existing.note = payload.note
    existing.updated_at = now
    session.add(existing)
    session.commit()
    session.refresh(existing)

    audit(
        session, principal, "launchpad.network.permission", "agent", str(agent.id),
        counterparty=payload.counterparty_agent_id, allow=payload.allow,
    )
    counterparty = (
        session.get(StrategyAgent, existing.counterparty_agent_id)
        if existing.counterparty_agent_id else None
    )
    return NetworkPermissionOut(
        id=existing.id, agent_id=existing.agent_id,
        counterparty_agent_id=existing.counterparty_agent_id,
        counterparty_name=counterparty.name if counterparty else "any agent",
        allow=existing.allow,
        allowed_types=json.loads(existing.allowed_types_json or "[]"),
        max_messages_per_hour=existing.max_messages_per_hour, note=existing.note,
        created_at=existing.created_at, updated_at=existing.updated_at,
    )


@router.delete(
    "/agents/{agent_id}/network/permissions/{permission_id}",
    dependencies=[Depends(require_launchpad)],
)
def revoke_network_permission(
    agent_id: int,
    permission_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Revoke by deletion, so a stale grant cannot survive as a cleared flag."""
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    row = session.get(AgentNetworkPermission, permission_id)
    if row is None or row.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="permission not found")
    session.delete(row)
    session.commit()
    audit(
        session, principal, "launchpad.network.permission.revoke", "agent", str(agent.id),
        permission_id=permission_id,
    )
    return {"status": "revoked"}


@router.get(
    "/agents/{agent_id}/subscriptions",
    response_model=list[SubscriptionOut],
    dependencies=[Depends(require_launchpad)],
)
def list_subscriptions(
    agent_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    _owned_agent(session, agent_id, principal)
    rows = session.exec(
        select(AgentSignalSubscription)
        .where(AgentSignalSubscription.subscriber_agent_id == agent_id)
        .order_by(AgentSignalSubscription.created_at.desc())
    ).all()
    out = []
    for row in rows:
        publisher = session.get(StrategyAgent, row.publisher_agent_id)
        out.append(SubscriptionOut(
            id=row.id, subscriber_agent_id=row.subscriber_agent_id,
            publisher_agent_id=row.publisher_agent_id,
            publisher_name=publisher.name if publisher else "",
            symbol=row.symbol,
            message_types=json.loads(row.message_types_json or "[]"),
            active=row.active, created_at=row.created_at,
        ))
    return out


@router.post(
    "/agents/{agent_id}/subscriptions",
    response_model=SubscriptionOut,
    dependencies=[Depends(require_launchpad)],
)
def create_subscription(
    agent_id: int,
    payload: SubscriptionRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Subscribe to a publisher's broadcasts.

    Subscribing is not self-granting access: the publisher must still have opened
    itself up. Without that, this records an interest that yields nothing — the
    correct outcome, and deliberately not an error that would reveal whether the
    publisher exists.
    """
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)
    if payload.publisher_agent_id == agent.id:
        raise HTTPException(status_code=400, detail="an agent cannot subscribe to itself")

    unknown = [t for t in payload.message_types if t not in agent_network.MESSAGE_TYPES]
    if unknown:
        raise HTTPException(
            status_code=400, detail=f"unknown message types: {', '.join(sorted(unknown))}"
        )

    symbol = (payload.symbol or "").upper()[:32]
    existing = session.exec(
        select(AgentSignalSubscription)
        .where(AgentSignalSubscription.subscriber_agent_id == agent.id)
        .where(AgentSignalSubscription.publisher_agent_id == payload.publisher_agent_id)
        .where(AgentSignalSubscription.symbol == symbol)
    ).first()

    if existing is None:
        existing = AgentSignalSubscription(
            subscriber_agent_id=agent.id, publisher_agent_id=payload.publisher_agent_id,
            symbol=symbol,
        )
    existing.message_types_json = json.dumps(payload.message_types)
    existing.active = payload.active
    session.add(existing)
    session.commit()
    session.refresh(existing)

    publisher = session.get(StrategyAgent, existing.publisher_agent_id)
    return SubscriptionOut(
        id=existing.id, subscriber_agent_id=existing.subscriber_agent_id,
        publisher_agent_id=existing.publisher_agent_id,
        publisher_name=publisher.name if publisher else "",
        symbol=existing.symbol,
        message_types=json.loads(existing.message_types_json or "[]"),
        active=existing.active, created_at=existing.created_at,
    )


@router.get(
    "/deployments/{deployment_id}/live-readiness",
    dependencies=[Depends(require_launchpad)],
)
def live_readiness(
    deployment_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Every gate standing between this deployment and a real order.

    Returns all blockers at once rather than the first one. A user deciding
    whether to go live needs the whole list — discovering the gates one failed
    attempt at a time invites working around them individually.
    """
    require_scope(principal, "account:read")
    deployment = session.get(AgentDeployment, deployment_id)
    if deployment is None:
        raise HTTPException(status_code=404, detail="deployment not found")
    _owned_agent(session, deployment.agent_id, principal)

    readiness = agent_live.evaluate_readiness(session, deployment)
    drifts = agent_live.detect_drift(session, deployment)
    return {
        **readiness.as_dict(),
        "mode": deployment.mode,
        # An empty list means "no evidence of drift", never "verified in
        # agreement" — there may simply be no reconciliation to compare against.
        "drift": [
            {"coin": d.coin, "intended_usd": d.intended_usd, "venue_usd": d.venue_usd,
             "delta_usd": d.delta_usd}
            for d in drifts
        ],
    }


@router.post(
    "/agents/{agent_id}/sources/{source_id}/refresh",
    response_model=SourceOut,
    dependencies=[Depends(require_launchpad)],
)
async def refresh_source(
    agent_id: int,
    source_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    """Re-fetch a URL source and record whether its content changed.

    §15 lists this endpoint and it was missing, which meant an attached link was
    a permanent snapshot of one moment: an agent citing a page that had since
    been rewritten would show the old text with a current retrieval time.

    A changed page becomes a *new* source record rather than an edit, because
    decisions already cite the old one by id. Rewriting it in place would
    retroactively change what a past decision claims it read — the one thing an
    evidence system must never do. The old record is marked superseded and stays
    readable.
    """
    require_scope(principal, "account:trade")
    agent = _owned_agent(session, agent_id, principal)

    source = session.get(AgentSource, source_id)
    if source is None or source.agent_id != agent.id:
        raise HTTPException(status_code=404, detail="source not found")
    if source.source_type != "url" or not source.canonical_url:
        raise HTTPException(
            status_code=400,
            detail="only URL sources can be refreshed; files and market data are snapshots",
        )

    try:
        parsed = await source_ingestion.fetch_url(source.canonical_url)
    except source_ingestion.IngestionError as exc:
        # A fetch failure is recorded on the source rather than raised away: a
        # link that has started 404ing is exactly the kind of decay the freshness
        # indicator exists to surface.
        source.parse_status = "failed"
        source.parse_error = str(exc)[:500]
        source.freshness_status = "unknown"
        session.add(source)
        session.commit()
        session.refresh(source)
        return _source_out(source)

    digest = source_ingestion.content_hash(
        parsed.source_type, parsed.canonical_url, parsed.extracted_text,
        json.dumps(parsed.normalized, sort_keys=True, default=str),
    )

    if digest == source.content_hash:
        # Unchanged: the same evidence, seen again more recently.
        source.retrieved_at = utcnow()
        source.freshness_status = source_ingestion.freshness_for(parsed)
        source.parse_status = parsed.parse_status
        source.parse_error = parsed.parse_error
        session.add(source)
        session.commit()
        session.refresh(source)
        audit(
            session, principal, "launchpad.source.refresh", "agent", str(agent.id),
            source=source_id, changed=False,
        )
        session.commit()
        return _source_out(source)

    _assert_source_capacity(session, agent.id)
    replacement = source_ingestion.persist_source(session, agent, parsed)
    source.freshness_status = "stale"
    source.parse_error = "superseded by a newer fetch of the same URL"
    session.add(source)
    session.commit()
    session.refresh(replacement)

    audit(
        session, principal, "launchpad.source.refresh", "agent", str(agent.id),
        source=source_id, changed=True, replacement=replacement.id,
    )
    session.commit()
    return _source_out(replacement)
