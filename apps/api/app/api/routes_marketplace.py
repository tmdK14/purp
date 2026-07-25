"""Public strategy marketplace and guarded fee-ledger administration."""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlmodel import Session, select

from ..config import settings
from ..database import engine, get_session
from ..models import PaperVault, StrategyFeeAccrual, StrategyListing
from ..schemas import (
    StrategyCandlesOut, StrategyDetailOut, StrategyFeeRequest,
    StrategyListingCreateRequest, StrategyMarketplaceOut,
)
from ..services.marketplace import (
    cached_strategy_metrics, fee_amount, refresh_strategy_metrics_cache,
    strategy_drivers, strategy_metrics,
)
from ..services.vault_candles import strategy_candles
from ..services.vault_trades import derive_trades
from ..models import PaperVaultSnapshot

router = APIRouter(prefix="/marketplace", tags=["marketplace"])


def require_marketplace_admin(x_admin_token: str | None = Header(default=None)) -> None:
    if not settings.admin_token:
        raise HTTPException(status_code=503, detail="admin endpoint disabled")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, settings.admin_token):
        raise HTTPException(status_code=403, detail="invalid admin token")


@router.post("/strategies", dependencies=[Depends(require_marketplace_admin)])
def create_listing(req: StrategyListingCreateRequest, session: Session = Depends(get_session)):
    if session.get(PaperVault, req.paper_vault_id) is None:
        raise HTTPException(status_code=400, detail="paper vault not found")
    if session.exec(select(StrategyListing).where(StrategyListing.slug == req.slug)).first():
        raise HTTPException(status_code=409, detail="strategy slug already exists")
    if req.status not in {"paper", "guarded_live", "paused", "closed"}:
        raise HTTPException(status_code=400, detail="invalid strategy status")
    listing = StrategyListing(**req.model_dump())
    session.add(listing)
    session.commit()
    session.refresh(listing)
    row = strategy_metrics(session, listing)
    refresh_strategy_metrics_cache(session)
    return row


@router.get("/strategies", response_model=list[StrategyMarketplaceOut])
def list_strategies(
    response: Response,
    status: str | None = None,
    featured: bool | None = None,
    sort_by: str = Query("return", description="return|drawdown|track_record|featured"),
):
    # Normal requests never open a database connection. The cache is warmed
    # before startup completes and refreshed after each vault tick; this fallback
    # only covers direct function use or an explicitly cleared cache.
    rows = cached_strategy_metrics()
    if rows is None:
        with Session(engine) as session:
            rows = refresh_strategy_metrics_cache(session)

    if status:
        rows = [row for row in rows if row["status"] == status]
    if featured is not None:
        rows = [row for row in rows if row["featured"] == featured]
    keys = {
        "return": lambda row: -row["return_pct"],
        "drawdown": lambda row: row["max_drawdown_pct"],
        "track_record": lambda row: -row["track_days"],
        "featured": lambda row: (not row["featured"], -row["return_pct"]),
    }
    rows.sort(key=keys.get(sort_by, keys["return"]))
    response.headers["Cache-Control"] = (
        "public, max-age=300, s-maxage=300, stale-while-revalidate=3600"
    )
    return rows


@router.get("/strategies/{strategy_id}", response_model=StrategyMarketplaceOut)
def strategy_detail(strategy_id: int, session: Session = Depends(get_session)):
    listing = session.get(StrategyListing, strategy_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    return strategy_metrics(session, listing)


# Detail is expensive (metrics + drivers + full history) but only changes when a
# vault ticks, every ~30 min. A response cache keeps loads instant and shields the
# endpoint from background-job contention on a small database — same reason the
# market rows and candles are cached. TTL is minutes, not seconds: the data barely
# changes within a tick cycle, and a warm cache is what keeps a cold miss (which
# can run into tens of seconds while a collection/janitor pass competes for the DB)
# from ever reaching a user.
_DETAIL_TTL = 300.0
_detail_cache: dict[int, tuple[float, dict]] = {}

_HISTORY_FIELDS = (
    "timestamp", "price", "raw_verdict", "target_allocation", "effective_voices",
    "contributing_wallets", "independent_clusters", "confidence_low", "confidence_high",
    "data_coverage", "visibility_confidence", "signal_age_seconds", "expected_cost_bps",
    "signal_reason", "model_version", "nav", "gross_nav", "hold_nav", "turnover",
    "funding_cost_usd", "execution_cost_usd",
)


@router.get("/strategies/{strategy_id}/detail", response_model=StrategyDetailOut)
def strategy_full_detail(strategy_id: int, session: Session = Depends(get_session)):
    import time

    hit = _detail_cache.get(strategy_id)
    if hit and time.time() - hit[0] < _DETAIL_TTL:
        return hit[1]

    listing = session.get(StrategyListing, strategy_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    history = session.exec(select(PaperVaultSnapshot).where(
        PaperVaultSnapshot.vault_id == listing.paper_vault_id
    ).order_by(PaperVaultSnapshot.timestamp.asc())).all()
    # Serialize to plain dicts before caching — ORM rows are bound to this session.
    # Trades are derived from the history we just loaded, so the ledger costs no
    # extra query and can never disagree with the NAV series it explains.
    payload = {
        "strategy": strategy_metrics(session, listing),
        "history": [{f: getattr(row, f) for f in _HISTORY_FIELDS} for row in history],
        "trades": derive_trades(history),
        "drivers": strategy_drivers(session, listing),
    }
    _detail_cache[strategy_id] = (time.time(), payload)
    return payload


@router.get("/strategies/{strategy_id}/candles", response_model=StrategyCandlesOut)
async def strategy_candle_series(
    strategy_id: int,
    interval: str = Query("1h", pattern="^(15m|1h|4h|1d)$"),
    days: int = Query(7, ge=1, le=90),
    session: Session = Depends(get_session),
):
    """OHLC for the vault's coin — real Hyperliquid candles, else our tick prices."""
    listing = session.get(StrategyListing, strategy_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    return await strategy_candles(session, listing, interval=interval, days=days)


@router.post(
    "/strategies/{strategy_id}/fees",
    dependencies=[Depends(require_marketplace_admin)],
)
def record_fee(strategy_id: int, req: StrategyFeeRequest, session: Session = Depends(get_session)):
    listing = session.get(StrategyListing, strategy_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    if req.fee_type not in {"execution", "performance", "management", "referral"}:
        raise HTTPException(status_code=400, detail="invalid fee type")
    fee = StrategyFeeAccrual(
        strategy_id=strategy_id, fee_type=req.fee_type,
        basis_usd=req.basis_usd, rate_bps=req.rate_bps,
        amount_usd=fee_amount(req.basis_usd, req.rate_bps),
        venue=req.venue, reference=req.reference,
    )
    session.add(fee)
    session.commit()
    session.refresh(fee)
    refresh_strategy_metrics_cache(session)
    return fee
