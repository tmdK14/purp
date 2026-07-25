"""Wallet leaderboard, cohort administration, and paper-vault endpoints."""
from __future__ import annotations

import hmac

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlmodel import Session, select

from ..config import settings
from ..collectors.hyperliquid import HyperliquidAdapter
from ..database import get_session
from ..models import (
    PaperVault, PaperVaultSnapshot, TrackedWallet, WalletCohort,
    WalletCohortMember,
)
from ..schemas import (
    CohortCreateRequest, PaperVaultCreateRequest, PaperVaultOut,
    PaperVaultTickRequest, WalletLeaderboardEntry, WalletObservationRequest,
)
from ..services.wallet_store import (
    latest_scores, record_observation, refresh_wallet_score, tick_paper_vault,
)

router = APIRouter(tags=["wallet-intelligence"])


def require_wallet_admin(x_admin_token: str | None = Header(default=None)) -> None:
    if not settings.admin_token:
        raise HTTPException(status_code=503, detail="admin endpoint disabled")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, settings.admin_token):
        raise HTTPException(status_code=403, detail="invalid admin token")


@router.post("/wallets/observations", dependencies=[Depends(require_wallet_admin)])
def observe_wallet(req: WalletObservationRequest, session: Session = Depends(get_session)):
    data = req.model_dump()
    data["positions"] = [position.model_dump() for position in req.positions]
    try:
        wallet = record_observation(session, data)
        score = refresh_wallet_score(session, wallet)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"wallet_id": wallet.id, "address": wallet.address, "score": score.model_dump()}


@router.post(
    "/wallets/hyperliquid/{address}/collect",
    dependencies=[Depends(require_wallet_admin)],
)
async def collect_hyperliquid_wallet(address: str, session: Session = Depends(get_session)):
    """Snapshot one explicitly tracked public wallet; never scans arbitrary addresses."""
    if not address.startswith("0x") or len(address) != 42:
        raise HTTPException(status_code=400, detail="invalid EVM address")
    try:
        async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
            state = await HyperliquidAdapter(client).fetch_wallet_state(address)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Hyperliquid wallet fetch failed: {type(exc).__name__}") from exc
    if state["account_value_usd"] <= 0:
        raise HTTPException(status_code=400, detail="wallet has no positive account value")
    state["venue_slug"] = "hyperliquid"
    wallet = record_observation(session, state)
    score = refresh_wallet_score(session, wallet)
    return {"wallet_id": wallet.id, "address": wallet.address, "positions": len(state["positions"]), "score": score.model_dump()}


@router.post("/wallets/{wallet_id}/score", dependencies=[Depends(require_wallet_admin)])
def rescore_wallet(wallet_id: int, session: Session = Depends(get_session)):
    wallet = session.get(TrackedWallet, wallet_id)
    if wallet is None:
        raise HTTPException(status_code=404, detail="wallet not found")
    return refresh_wallet_score(session, wallet)


@router.get("/wallets/leaderboard", response_model=list[WalletLeaderboardEntry])
def wallet_leaderboard(
    limit: int = Query(50, ge=1, le=500),
    eligible_only: bool = False,
    session: Session = Depends(get_session),
):
    wallets = {w.id: w for w in session.exec(select(TrackedWallet)).all()}
    entries = []
    for wallet_id, score in latest_scores(session).items():
        wallet = wallets.get(wallet_id)
        if wallet is None or (eligible_only and not score.eligible):
            continue
        entries.append(WalletLeaderboardEntry(
            wallet_id=wallet.id, venue_slug=wallet.venue_slug,
            address=wallet.address, label=wallet.label,
            observations=score.observations, return_pct=score.return_pct,
            max_drawdown_pct=score.max_drawdown_pct,
            consistency_score=score.consistency_score,
            risk_adjusted_score=score.risk_adjusted_score,
            longevity_days=score.longevity_days,
            completed_episodes=score.completed_episodes,
            active_days=score.active_days,
            assets_traded=score.assets_traded,
            trader_quality_score=score.trader_quality_score,
            copyability_score=score.copyability_score,
            copy_alpha_lcb_pct=score.copy_alpha_lcb_pct,
            score_confidence=score.score_confidence,
            skill_score=score.skill_score,
            eligible=score.eligible, reason=score.reason,
        ))
    entries.sort(key=lambda item: (not item.eligible, -item.skill_score))
    return entries[:limit]


@router.post("/cohorts", dependencies=[Depends(require_wallet_admin)])
def create_cohort(req: CohortCreateRequest, session: Session = Depends(get_session)):
    if session.exec(select(WalletCohort).where(WalletCohort.slug == req.slug)).first():
        raise HTTPException(status_code=409, detail="cohort slug already exists")
    missing = [wid for wid in req.wallet_ids if session.get(TrackedWallet, wid) is None]
    if missing:
        raise HTTPException(status_code=400, detail=f"unknown wallet ids: {missing}")
    cohort = WalletCohort(
        slug=req.slug, name=req.name, description=req.description,
        min_skill_score=req.min_skill_score, min_observations=req.min_observations,
    )
    session.add(cohort)
    session.commit()
    session.refresh(cohort)
    session.add_all([WalletCohortMember(cohort_id=cohort.id, wallet_id=wid) for wid in set(req.wallet_ids)])
    session.commit()
    return {"id": cohort.id, "slug": cohort.slug, "wallet_count": len(set(req.wallet_ids))}


@router.post("/paper-vaults", dependencies=[Depends(require_wallet_admin)])
def create_paper_vault(req: PaperVaultCreateRequest, session: Session = Depends(get_session)):
    if session.get(WalletCohort, req.cohort_id) is None:
        raise HTTPException(status_code=400, detail="cohort not found")
    if session.exec(select(PaperVault).where(PaperVault.slug == req.slug)).first():
        raise HTTPException(status_code=409, detail="vault slug already exists")
    data = req.model_dump()
    data["coin"] = req.coin.upper()
    vault = PaperVault(**data)
    session.add(vault)
    session.commit()
    session.refresh(vault)
    return vault


@router.post("/paper-vaults/{vault_id}/tick", dependencies=[Depends(require_wallet_admin)])
def paper_vault_tick(vault_id: int, req: PaperVaultTickRequest, session: Session = Depends(get_session)):
    vault = session.get(PaperVault, vault_id)
    if vault is None:
        raise HTTPException(status_code=404, detail="paper vault not found")
    return tick_paper_vault(session, vault, req.price, req.observed_at)


@router.get("/paper-vaults", response_model=list[PaperVaultOut])
def list_paper_vaults(session: Session = Depends(get_session)):
    out = []
    for vault in session.exec(select(PaperVault)).all():
        latest = session.exec(select(PaperVaultSnapshot).where(
            PaperVaultSnapshot.vault_id == vault.id
        ).order_by(PaperVaultSnapshot.timestamp.desc())).first()
        out.append(PaperVaultOut(
            id=vault.id, slug=vault.slug, name=vault.name, coin=vault.coin,
            cohort_id=vault.cohort_id, created_at=vault.created_at,
            latest=latest.model_dump() if latest else None,
        ))
    return out
