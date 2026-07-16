"""Typed, read/plan-only API surface for autonomous trading clients."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session

from ..database import get_session
from ..schemas import (
    AgentCapabilitiesResponse,
    AgentMarketContext,
    AgentPlanRequest,
    AgentPlanResponse,
)
from ..services.agent_intelligence import build_agent_plan
from ..services.execution_scoring import execution_confidence, score_options
from ..services.opportunities import build_opportunities, risk_level
from ..services.queries import get_rows

router = APIRouter(prefix="/agent", tags=["agent"])


@router.get("/capabilities", response_model=AgentCapabilitiesResponse)
def capabilities():
    return {
        "api_version": "2026-07-phase1",
        "mode": "intelligence_and_planning",
        "live_execution": False,
        "capabilities": [
            "rank_markets",
            "select_execution_venue",
            "size_position",
            "validate_risk_policy",
            "estimate_slippage_funding_and_liquidation",
            "produce_monitoring_contract",
        ],
        "safety_invariants": [
            "no credential ingestion",
            "no order placement",
            "no custody",
            "stale and low-confidence data are explicit",
            "all sizing is bounded by caller-supplied policy",
        ],
        "endpoints": {
            "markets": "GET /agent/markets",
            "plan": "POST /agent/markets/{market_id}/plan",
            "openapi": "GET /openapi.json",
        },
    }


@router.get("/markets", response_model=list[AgentMarketContext])
def agent_markets(
    bucket: str = Query("hot"),
    limit: int = Query(20, ge=1, le=100),
    asset_class: str | None = None,
    session: Session = Depends(get_session),
):
    rows = get_rows(session)
    by_id = {r["market_id"]: r for r in rows}
    cards = build_opportunities(rows, bucket=bucket, limit=limit, asset_class=asset_class)
    out = []
    for card in cards:
        row = by_id[card["market_id"]]
        scored = score_options([row])[0]
        low, note = execution_confidence(scored, None)
        warnings = []
        if scored.get("stale"):
            warnings.append("data_stale")
        if low:
            warnings.append("execution_inputs_low_confidence")
        out.append({
            "rank": card["rank"],
            "market_id": card["market_id"],
            "base_asset": card["base_asset"],
            "symbol": card["symbol"],
            "venue": card["venue"],
            "venue_slug": card["venue_slug"],
            "price": card["price"],
            "quality_score": card["quality_score"],
            "interest_score": card["interest_score"],
            "risk_score": card["risk_score"],
            "execution_score": scored.get("execution_score"),
            "risk_level": risk_level(card["risk_score"]),
            "stale": scored.get("stale", False),
            "low_confidence": low,
            "confidence_note": note,
            "main_reason": card["main_reason"],
            "risk_summary": card["risk_summary"],
            "warnings": warnings,
        })
    return out


@router.post("/markets/{market_id}/plan", response_model=AgentPlanResponse)
def plan_market(
    market_id: str,
    req: AgentPlanRequest,
    session: Session = Depends(get_session),
):
    row = next((r for r in get_rows(session) if r["market_id"] == market_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="market not found or no live data")
    try:
        return build_agent_plan(row, req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
