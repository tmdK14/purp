"""Strategy / risk / provisioning routes for ``/v1/live`` (Plan 5).

Strategy and mandate versions are immutable governance records. Risk is two-step:
creating a higher mandate (POST /mandates) does NOT change the effective limit;
only an explicit additional-risk authorization (POST /risk-authorizations)
deploys it. A reduced mandate may be deployed immediately. Provisioning never
activates a signer policy while Plan 3 external gates remain blocked.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from typing import Optional

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.v1.live import schemas as S
from app.v1.live.authz import bind_subaccount
from app.v1.live.dependencies import (
    LiveAgentContext,
    idempotency_key_header,
    live_agent_context,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import CommandResult, run_idempotent
from app.v1.money import qs
from app.v1.models import AgentVersion
from app.trading.models.backtest import LiveBacktest
from app.trading.models.live_agent import (
    EffectiveRiskAuthorization,
    LiveAgent,
    RiskMandateVersion,
)
from app.trading.models.ownership import LiveAgentSubaccountBinding

router = APIRouter(prefix="/v1/live", tags=["live-governance"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(content: object) -> str:
    return sha256(json.dumps(content, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _next_version(session: Session, model, agent_col, agent_id: int) -> int:
    rows = session.exec(select(model).where(agent_col == agent_id)).all()
    return 1 + max((getattr(r, "version_number", 0) for r in rows), default=0)


# --------------------------------------------------------------------------- #
# Strategy versions (immutable)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/strategy-versions", response_model=S.LiveStrategyVersionOut, status_code=201)
def create_strategy_version(
    body: S.LiveStrategyVersionIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            sa_id = ctx.live_agent.agent_id
            vnum = _next_version(ctx.session, AgentVersion, AgentVersion.agent_id, sa_id)
            content_hash = _hash(body.strategy_config)
            av = AgentVersion(
                agent_id=sa_id, version_number=vnum, strategy_config=body.strategy_config,
                content_hash=content_hash, version_label=body.version_label,
            )
            ctx.session.add(av)
            ctx.session.commit()
            ctx.session.refresh(av)
            return CommandResult(
                status=201,
                body={"id": av.id, "version_number": av.version_number,
                      "version_label": av.version_label, "content_hash": av.content_hash,
                      "created_at": av.created_at.isoformat()},
                domain_key=f"strategy_version:{av.id}", operation_reference=f"strategy_version:{av.id}",
            )
        _, data = run_idempotent(ctx.session, user_id=ctx.user_id, operation="create_strategy_version",
                                 key=key, payload=body.model_dump(), execute=execute,
                                 agent_id=ctx.live_agent.id)
        return S.LiveStrategyVersionOut(
            id=data["id"], version_number=data["version_number"], version_label=data["version_label"],
            content_hash=data["content_hash"], activated_at=None,
            created_at=datetime.fromisoformat(data["created_at"]),
        )
    except LiveApiError as e:
        raise to_http_exception(e)


@router.post("/agents/{agent_id}/strategy-versions/{version_id}/activate", response_model=S.LiveCommandAcceptedOut)
def activate_strategy_version(
    version_id: int,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            av = ctx.session.get(AgentVersion, version_id)
            if av is None or av.agent_id != ctx.live_agent.agent_id:
                raise LiveApiError(LiveErrorCode.VERSION_STALE, "strategy version not found")
            # Activates for the NEXT decision cycle (pointer update only).
            ctx.live_agent.active_strategy_version_id = version_id
            ctx.live_agent.updated_at = _now()
            ctx.session.add(ctx.live_agent)
            ctx.session.commit()
            ref = f"activate_strategy:{ctx.live_agent.id}:{version_id}"
            return CommandResult(status=200, body={"ok": True, "operation_reference": ref},
                                 domain_key=ref, operation_reference=ref)
        _, data = run_idempotent(ctx.session, user_id=ctx.user_id, operation="activate_strategy_version",
                                 key=key, payload={"version_id": version_id}, execute=execute,
                                 agent_id=ctx.live_agent.id)
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


@router.get("/agents/{agent_id}/strategy-versions", response_model=list[S.LiveStrategyVersionOut])
def list_strategy_versions(ctx: LiveAgentContext = Depends(live_agent_context)):
    rows = ctx.session.exec(
        select(AgentVersion).where(AgentVersion.agent_id == ctx.live_agent.agent_id)
    ).all()
    return [
        S.LiveStrategyVersionOut(
            id=r.id, version_number=r.version_number, version_label=r.version_label,
            content_hash=r.content_hash, activated_at=getattr(r, "activated_at", None),
            created_at=r.created_at,
        )
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# Mandates (immutable) + two-step risk
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/mandates", response_model=S.LiveMandateVersionOut, status_code=201)
def create_mandate(
    body: S.LiveMandateIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            vnum = _next_version(ctx.session, RiskMandateVersion,
                                 RiskMandateVersion.live_agent_id, ctx.live_agent.id)
            content = body.model_dump()
            m = RiskMandateVersion(
                live_agent_id=ctx.live_agent.id, version_number=vnum,
                max_leverage=Decimal(body.max_leverage),
                max_position_notional_per_market=Decimal(body.max_position_notional_per_market),
                max_total_deployed_margin=Decimal(body.max_total_deployed_margin),
                max_single_order_notional=Decimal(body.max_single_order_notional),
                daily_loss_halt=Decimal(body.daily_loss_halt),
                max_drawdown=Decimal(body.max_drawdown),
                normal_slippage_bps=Decimal(body.normal_slippage_bps),
                max_emergency_slippage_bps=Decimal(body.max_emergency_slippage_bps),
                content_hash=_hash(content), approved_by=ctx.user_id,
            )
            ctx.session.add(m)
            ctx.session.commit()
            ctx.session.refresh(m)
            return CommandResult(
                status=201,
                body={"id": m.id, "version_number": m.version_number, "content_hash": m.content_hash,
                      "created_at": m.created_at.isoformat()},
                domain_key=f"mandate:{m.id}", operation_reference=f"mandate:{m.id}",
            )
        _, data = run_idempotent(ctx.session, user_id=ctx.user_id, operation="create_mandate",
                                 key=key, payload=body.model_dump(), execute=execute,
                                 agent_id=ctx.live_agent.id)
        m = ctx.session.get(RiskMandateVersion, data["id"])
        # An approved mandate alone is NOT deployed (effective unchanged).
        return _mandate_out(m)
    except LiveApiError as e:
        raise to_http_exception(e)


def _mandate_out(m: RiskMandateVersion) -> S.LiveMandateVersionOut:
    return S.LiveMandateVersionOut(
        id=m.id, version_number=m.version_number, content_hash=m.content_hash,
        max_leverage=qs(m.max_leverage),
        max_position_notional_per_market=qs(m.max_position_notional_per_market),
        max_total_deployed_margin=qs(m.max_total_deployed_margin),
        max_single_order_notional=qs(m.max_single_order_notional),
        created_at=m.created_at,
    )


@router.get("/agents/{agent_id}/mandates", response_model=list[S.LiveMandateVersionOut])
def list_mandates(ctx: LiveAgentContext = Depends(live_agent_context)):
    rows = ctx.session.exec(
        select(RiskMandateVersion).where(RiskMandateVersion.live_agent_id == ctx.live_agent.id)
    ).all()
    return [_mandate_out(m) for m in rows]


@router.post("/agents/{agent_id}/risk-authorizations", response_model=S.LiveEffectiveRiskOut, status_code=201)
def authorize_additional_risk(
    body: S.LiveAdditionalRiskIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    """Deploy a mandate as the effective risk (the second step of an increase, or
    an immediate reduction). A higher mandate is inert until this runs."""
    try:
        def execute() -> CommandResult:
            m = ctx.session.get(RiskMandateVersion, body.mandate_version_id)
            if m is None or m.live_agent_id != ctx.live_agent.id:
                raise LiveApiError(LiveErrorCode.VERSION_STALE, "mandate not found")
            # Supersede the prior active authorization.
            prior = ctx.session.exec(
                select(EffectiveRiskAuthorization).where(
                    EffectiveRiskAuthorization.live_agent_id == ctx.live_agent.id,
                    EffectiveRiskAuthorization.status == "active",
                )
            ).all()
            for p in prior:
                p.status = "superseded"
                ctx.session.add(p)
            auth = EffectiveRiskAuthorization(
                live_agent_id=ctx.live_agent.id, mandate_version_id=m.id,
                authorized_by=ctx.user_id, authorized_at=_now(), status="active",
                idempotency_key=f"eff:{ctx.live_agent.id}:{m.id}:{key}",
            )
            ctx.session.add(auth)
            # Deploying makes this mandate the effective one.
            ctx.live_agent.active_mandate_version_id = m.id
            ctx.session.add(ctx.live_agent)
            ctx.session.commit()
            ctx.session.refresh(auth)
            return CommandResult(
                status=201,
                body={"id": auth.id, "mandate_version_id": m.id,
                      "effective_limit": qs(m.max_total_deployed_margin)},
                domain_key=auth.idempotency_key, operation_reference=f"eff_risk:{auth.id}",
            )
        _, data = run_idempotent(ctx.session, user_id=ctx.user_id, operation="authorize_additional_risk",
                                 key=key, payload=body.model_dump(), execute=execute,
                                 agent_id=ctx.live_agent.id)
        return _effective_risk_out(ctx)
    except LiveApiError as e:
        raise to_http_exception(e)


def _effective_risk_out(ctx: LiveAgentContext) -> S.LiveEffectiveRiskOut:
    # Approved = latest mandate; effective = deployed (active) mandate.
    mandates = ctx.session.exec(
        select(RiskMandateVersion).where(RiskMandateVersion.live_agent_id == ctx.live_agent.id)
    ).all()
    latest = max(mandates, key=lambda m: m.version_number, default=None)
    effective = (
        ctx.session.get(RiskMandateVersion, ctx.live_agent.active_mandate_version_id)
        if ctx.live_agent.active_mandate_version_id else None
    )
    approved_limit = latest.max_total_deployed_margin if latest else Decimal(0)
    effective_limit = effective.max_total_deployed_margin if effective else Decimal(0)
    additional = approved_limit - effective_limit
    if additional < 0:
        additional = Decimal(0)  # a reduction is effective immediately; no gap
    auth = ctx.session.exec(
        select(EffectiveRiskAuthorization).where(
            EffectiveRiskAuthorization.live_agent_id == ctx.live_agent.id,
            EffectiveRiskAuthorization.status == "active",
        )
    ).first()
    return S.LiveEffectiveRiskOut(
        id=(auth.id if auth else 0),
        mandate_version_id=(effective.id if effective else 0),
        approved_limit=qs(approved_limit), effective_limit=qs(effective_limit),
        additional_awaiting_authorization=qs(additional),
        status=(auth.status if auth else "none"),
        created_at=(auth.created_at if auth else _now()),
    )


@router.get("/agents/{agent_id}/effective-risk", response_model=S.LiveEffectiveRiskOut)
def effective_risk(ctx: LiveAgentContext = Depends(live_agent_context)):
    return _effective_risk_out(ctx)


# --------------------------------------------------------------------------- #
# Provisioning (never activates a signer policy)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/provisioning", response_model=S.LiveProvisioningOut, status_code=202)
def start_provisioning(
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            # Backend assigns the dedicated subaccount index; the browser never
            # supplies one. A deterministic per-agent index keeps it stable and
            # unique (the binding's unique index enforces no cross-agent reuse).
            index = ctx.live_agent.id
            bind_subaccount(ctx.session, live_agent_id=ctx.live_agent.id,
                            environment=ctx.live_agent.environment, subaccount_index=index,
                            evidence="provisioning_started", now=_now(), status="PENDING")
            if ctx.live_agent.state in ("DRAFT", "BACKTEST_READY"):
                ctx.live_agent.state = "PROVISIONING"
                ctx.live_agent.updated_at = _now()
                ctx.session.add(ctx.live_agent)
                ctx.session.commit()
            ref = f"provisioning:{ctx.live_agent.id}"
            # NOTE: a signer policy is NEVER activated here — Plan 3 external gates
            # remain blocked; provisioning only records intent + subaccount binding.
            return CommandResult(status=202, body={"ok": True, "operation_reference": ref},
                                 domain_key=ref, operation_reference=ref)
        run_idempotent(ctx.session, user_id=ctx.user_id, operation="start_provisioning",
                       key=key, payload={"agent": ctx.live_agent.id}, execute=execute,
                       agent_id=ctx.live_agent.id)
        return _provisioning_out(ctx)
    except LiveApiError as e:
        raise to_http_exception(e)


def _provisioning_out(ctx: LiveAgentContext) -> S.LiveProvisioningOut:
    sub = ctx.session.exec(
        select(LiveAgentSubaccountBinding).where(
            LiveAgentSubaccountBinding.live_agent_id == ctx.live_agent.id,
            LiveAgentSubaccountBinding.environment == ctx.live_agent.environment,
        )
    ).first()
    return S.LiveProvisioningOut(
        environment=ctx.live_agent.environment,
        subaccount_bound=sub is not None,
        subaccount_index=(sub.subaccount_index if sub else None),
        signer_policy_status="disabled",  # never active in Plan 5
        credential_registered=False,
        status=ctx.live_agent.state,
    )


@router.get("/agents/{agent_id}/provisioning", response_model=S.LiveProvisioningOut)
def provisioning_status(ctx: LiveAgentContext = Depends(live_agent_context)):
    return _provisioning_out(ctx)


# --------------------------------------------------------------------------- #
# Historical backtests (strictly historical, non-predictive)
# --------------------------------------------------------------------------- #
def _backtest_out(b: LiveBacktest) -> S.LiveBacktestOut:
    return S.LiveBacktestOut(
        id=b.id, status=b.status, result_summary=(b.result_json or None),
        created_at=b.created_at,
    )


@router.post("/agents/{agent_id}/backtests", response_model=S.LiveBacktestOut, status_code=201)
def create_backtest(
    body: S.LiveBacktestIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            bt = LiveBacktest(
                live_agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
                strategy_version_id=body.strategy_version_id, market=body.market,
                period_start=body.start, period_end=body.end, status="PENDING",
                result_json={},
            )
            ctx.session.add(bt)
            ctx.session.commit()
            ctx.session.refresh(bt)
            return CommandResult(status=201, body={"id": bt.id},
                                 domain_key=f"backtest:{bt.id}", operation_reference=f"backtest:{bt.id}")
        _, data = run_idempotent(ctx.session, user_id=ctx.user_id, operation="create_backtest",
                                 key=key, payload=body.model_dump(), execute=execute,
                                 agent_id=ctx.live_agent.id)
        return _backtest_out(ctx.session.get(LiveBacktest, data["id"]))
    except LiveApiError as e:
        raise to_http_exception(e)


@router.get("/agents/{agent_id}/backtests", response_model=list[S.LiveBacktestOut])
def list_backtests(ctx: LiveAgentContext = Depends(live_agent_context)):
    rows = ctx.session.exec(
        select(LiveBacktest).where(LiveBacktest.live_agent_id == ctx.live_agent.id)
    ).all()
    return [_backtest_out(b) for b in rows]


@router.get("/agents/{agent_id}/backtests/{backtest_id}", response_model=S.LiveBacktestOut)
def get_backtest(backtest_id: int, ctx: LiveAgentContext = Depends(live_agent_context)):
    b = ctx.session.get(LiveBacktest, backtest_id)
    if b is None or b.live_agent_id != ctx.live_agent.id:
        raise to_http_exception(LiveApiError(LiveErrorCode.AGENT_NOT_FOUND, "backtest not found"))
    return _backtest_out(b)
