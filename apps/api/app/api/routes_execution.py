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
from ..models import AgentTradingAccount, ExecutionIntent, PositionReconciliation
from ..schemas import (
    ExecutePlanRequest, ExecutionIntentOut, KillSwitchRequest, ReconciliationOut,
    TradingAccountCreateRequest, TradingAccountOut,
)
from ..services.execution import create_execution_intent
from ..services.queries import get_rows

router = APIRouter(prefix="/execution", tags=["execution"])


def require_execution_admin(x_admin_token: str | None = Header(default=None)) -> None:
    if not settings.admin_token:
        raise HTTPException(status_code=503, detail="admin endpoint disabled")
    if x_admin_token != settings.admin_token:
        raise HTTPException(status_code=403, detail="invalid admin token")


def _account_out(account: AgentTradingAccount) -> TradingAccountOut:
    return TradingAccountOut(**account.model_dump(), live_execution_enabled=settings.execution_enabled)


@router.post("/accounts", response_model=TradingAccountOut, dependencies=[Depends(require_execution_admin)])
def create_account(req: TradingAccountCreateRequest, session: Session = Depends(get_session)):
    if req.venue_slug not in {"hyperliquid", "lighter"}:
        raise HTTPException(status_code=400, detail="supported venues: hyperliquid, lighter")
    if req.venue_slug == "lighter" and (
        req.venue_account_index is None or req.venue_api_key_index is None
    ):
        raise HTTPException(status_code=400, detail="Lighter requires account and API key indices")
    if not req.key_ref.startswith("PURP_EXECUTION_KEY_"):
        raise HTTPException(status_code=400, detail="key_ref must start with PURP_EXECUTION_KEY_")
    if not req.owner_address.startswith("0x") or len(req.owner_address) != 42:
        raise HTTPException(status_code=400, detail="invalid owner address")
    account = AgentTradingAccount(**req.model_dump(), owner_address=req.owner_address.lower())
    session.add(account)
    session.commit()
    session.refresh(account)
    return _account_out(account)


@router.get("/accounts", response_model=list[TradingAccountOut])
def list_accounts(session: Session = Depends(get_session)):
    return [_account_out(account) for account in session.exec(select(AgentTradingAccount)).all()]


@router.post(
    "/accounts/{account_id}/kill-switch",
    response_model=TradingAccountOut,
    dependencies=[Depends(require_execution_admin)],
)
def set_kill_switch(account_id: int, req: KillSwitchRequest, session: Session = Depends(get_session)):
    account = session.get(AgentTradingAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    account.kill_switch = req.enabled
    session.add(account)
    session.commit()
    session.refresh(account)
    return _account_out(account)


@router.post(
    "/accounts/{account_id}/intents",
    response_model=ExecutionIntentOut,
    dependencies=[Depends(require_execution_admin)],
)
def execute_plan(account_id: int, req: ExecutePlanRequest, session: Session = Depends(get_session)):
    account = session.get(AgentTradingAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    row = next((row for row in get_rows(session) if row["market_id"] == req.market_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="market not found or no live data")
    intent = create_execution_intent(
        session, account=account, idempotency_key=req.idempotency_key,
        row=row, policy=req.policy.model_dump(), reduce_only=req.reduce_only,
    )
    return intent


@router.get("/intents", response_model=list[ExecutionIntentOut])
def list_intents(session: Session = Depends(get_session)):
    return session.exec(select(ExecutionIntent).order_by(ExecutionIntent.created_at.desc())).all()


@router.post(
    "/accounts/{account_id}/reconcile",
    response_model=ReconciliationOut,
    dependencies=[Depends(require_execution_admin)],
)
async def reconcile(account_id: int, session: Session = Depends(get_session)):
    account = session.get(AgentTradingAccount, account_id)
    if account is None:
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
    session.commit()
    session.refresh(rec)
    return ReconciliationOut(
        id=rec.id, account_id=rec.account_id, timestamp=rec.timestamp,
        account_value_usd=rec.account_value_usd, total_notional_usd=rec.total_notional_usd,
        position_count=rec.position_count, drift_status=rec.drift_status,
        details=json.loads(rec.details_json),
    )
