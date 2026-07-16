"""Administrative execution control plane; live sending is deployment-gated."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlmodel import Session, select

from ..collectors.hyperliquid import HyperliquidAdapter
from ..config import settings
from ..database import get_session
from ..models import AgentTradingAccount, ExecutionFill, ExecutionIntent, PositionReconciliation
from ..schemas import (
    ExecutePlanRequest, ExecutionFillOut, ExecutionIntentOut, KillSwitchRequest, ReconciliationOut,
    TradingAccountCreateRequest, TradingAccountOut,
)
from ..services.execution import create_execution_intent, sync_hyperliquid_intent, sync_lighter_intent
from ..services.auth import Principal, audit, require_principal, require_scope
from ..services.queries import get_rows

router = APIRouter(prefix="/execution", tags=["execution"])


def require_execution_admin(x_admin_token: str | None = Header(default=None)) -> None:
    if not settings.admin_token:
        raise HTTPException(status_code=503, detail="admin endpoint disabled")
    if x_admin_token != settings.admin_token:
        raise HTTPException(status_code=403, detail="invalid admin token")


def _account_out(account: AgentTradingAccount) -> TradingAccountOut:
    return TradingAccountOut(**account.model_dump(), live_execution_enabled=settings.execution_enabled)


@router.post("/accounts", response_model=TradingAccountOut)
def create_account(
    req: TradingAccountCreateRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    if req.venue_slug not in {"hyperliquid", "lighter"}:
        raise HTTPException(status_code=400, detail="supported venues: hyperliquid, lighter")
    if req.venue_slug == "lighter" and (
        req.venue_account_index is None or req.venue_api_key_index is None
    ):
        raise HTTPException(status_code=400, detail="Lighter requires account and API key indices")
    if req.venue_slug == "lighter" and (req.integrator_taker_fee or req.integrator_maker_fee) and req.integrator_account_index is None:
        raise HTTPException(status_code=400, detail="Lighter integrator fees require integrator_account_index")
    if not req.key_ref.startswith("PURP_EXECUTION_KEY_"):
        raise HTTPException(status_code=400, detail="key_ref must start with PURP_EXECUTION_KEY_")
    if not req.owner_address.startswith("0x") or len(req.owner_address) != 42:
        raise HTTPException(status_code=400, detail="invalid owner address")
    if not principal.is_admin and req.owner_address.lower() != principal.address:
        raise HTTPException(status_code=403, detail="cannot attach an account owned by another wallet")
    account = AgentTradingAccount(**req.model_dump(), owner_address=req.owner_address.lower())
    session.add(account)
    session.flush()
    audit(session, principal, "execution.account.create", "account", str(account.id), venue=req.venue_slug)
    session.commit()
    session.refresh(account)
    return _account_out(account)


@router.get("/accounts", response_model=list[TradingAccountOut])
def list_accounts(
    principal: Principal = Depends(require_principal), session: Session = Depends(get_session)
):
    require_scope(principal, "account:read")
    query = select(AgentTradingAccount)
    if not principal.is_admin:
        query = query.where(AgentTradingAccount.owner_address == principal.address)
    return [_account_out(account) for account in session.exec(query).all()]


@router.post(
    "/accounts/{account_id}/kill-switch",
    response_model=TradingAccountOut,
)
def set_kill_switch(
    account_id: int, req: KillSwitchRequest,
    principal: Principal = Depends(require_principal), session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    account = session.get(AgentTradingAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    if not principal.is_admin and account.owner_address != principal.address:
        raise HTTPException(status_code=404, detail="account not found")
    account.kill_switch = req.enabled
    session.add(account)
    audit(session, principal, "execution.kill_switch", "account", str(account.id), enabled=req.enabled)
    session.commit()
    session.refresh(account)
    return _account_out(account)


@router.post(
    "/accounts/{account_id}/intents",
    response_model=ExecutionIntentOut,
)
def execute_plan(
    account_id: int, req: ExecutePlanRequest,
    principal: Principal = Depends(require_principal), session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    account = session.get(AgentTradingAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    if not principal.is_admin and account.owner_address != principal.address:
        raise HTTPException(status_code=404, detail="account not found")
    row = next((row for row in get_rows(session) if row["market_id"] == req.market_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="market not found or no live data")
    intent = create_execution_intent(
        session, account=account, idempotency_key=req.idempotency_key,
        row=row, policy=req.policy.model_dump(), reduce_only=req.reduce_only,
    )
    audit(session, principal, "execution.intent.create", "intent", str(intent.id), status=intent.status)
    session.commit()
    return intent


@router.get("/intents", response_model=list[ExecutionIntentOut])
def list_intents(
    principal: Principal = Depends(require_principal), session: Session = Depends(get_session)
):
    require_scope(principal, "account:read")
    query = select(ExecutionIntent).join(AgentTradingAccount)
    if not principal.is_admin:
        query = query.where(AgentTradingAccount.owner_address == principal.address)
    return session.exec(query.order_by(ExecutionIntent.created_at.desc())).all()


@router.get("/intents/{intent_id}/fills", response_model=list[ExecutionFillOut])
def list_fills(
    intent_id: int, principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    intent = session.get(ExecutionIntent, intent_id)
    account = session.get(AgentTradingAccount, intent.account_id) if intent else None
    if intent is None or account is None or (not principal.is_admin and account.owner_address != principal.address):
        raise HTTPException(status_code=404, detail="intent not found")
    return session.exec(select(ExecutionFill).where(
        ExecutionFill.intent_id == intent.id
    ).order_by(ExecutionFill.timestamp)).all()


@router.post("/intents/{intent_id}/sync", response_model=ExecutionIntentOut)
async def sync_intent(
    intent_id: int, principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    intent = session.get(ExecutionIntent, intent_id)
    account = session.get(AgentTradingAccount, intent.account_id) if intent else None
    if intent is None or account is None or (not principal.is_admin and account.owner_address != principal.address):
        raise HTTPException(status_code=404, detail="intent not found")
    try:
        if account.venue_slug == "hyperliquid":
            async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
                result = await sync_hyperliquid_intent(session, intent, HyperliquidAdapter(client))
        else:
            result = await sync_lighter_intent(session, intent)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"order sync failed: {type(exc).__name__}") from exc
    audit(session, principal, "execution.intent.sync", "intent", str(intent.id), status=result.status)
    session.commit()
    return result


@router.post(
    "/accounts/{account_id}/reconcile",
    response_model=ReconciliationOut,
)
async def reconcile(
    account_id: int, principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:trade")
    account = session.get(AgentTradingAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    if not principal.is_admin and account.owner_address != principal.address:
        raise HTTPException(status_code=404, detail="account not found")
    if account.venue_slug != "hyperliquid":
        raise HTTPException(status_code=501, detail="Lighter reconciliation is not enabled yet")
    try:
        async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
            state = await HyperliquidAdapter(client).fetch_wallet_state(account.owner_address)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"reconciliation fetch failed: {type(exc).__name__}") from exc

    # Compare with the first reconciliation from the current UTC day. Crossing
    # the account loss budget activates the kill switch automatically.
    today = datetime.now(timezone.utc).date()
    history = session.exec(select(PositionReconciliation).where(
        PositionReconciliation.account_id == account.id
    ).order_by(PositionReconciliation.timestamp.asc())).all()
    baseline = next((item for item in history if item.timestamp.date() == today), None)
    loss = max(0.0, (baseline.account_value_usd - state["account_value_usd"])) if baseline else 0.0
    drift_status = "daily_loss_breached" if loss >= account.max_daily_loss_usd else "within_policy"
    if drift_status == "daily_loss_breached":
        account.kill_switch = True
        session.add(account)
    rec = PositionReconciliation(
        account_id=account.id, account_value_usd=state["account_value_usd"],
        total_notional_usd=state["total_notional_usd"], position_count=len(state["positions"]),
        drift_status=drift_status,
        details_json=json.dumps({"daily_loss_usd": loss, "positions": state["positions"]}, default=str),
    )
    session.add(rec)
    session.flush()
    audit(session, principal, "execution.reconcile", "account", str(account.id), drift_status=drift_status)
    session.commit()
    session.refresh(rec)
    return ReconciliationOut(
        id=rec.id, account_id=rec.account_id, timestamp=rec.timestamp,
        account_value_usd=rec.account_value_usd, total_notional_usd=rec.total_notional_usd,
        position_count=rec.position_count, drift_status=rec.drift_status,
        details=json.loads(rec.details_json),
    )
