"""Asset-centric routes: every venue carrying a given base asset.

Powers cross-venue comparison components today and a future /assets/{base} page.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..database import get_session
from ..schemas import AssetVenuesResponse
from ..services.queries import get_rows
from ..services.venue_comparison import list_asset_venues

router = APIRouter(tags=["assets"])


@router.get("/assets/{base_asset}/venues", response_model=AssetVenuesResponse)
def asset_venues(base_asset: str, session: Session = Depends(get_session)):
    """List every venue where `base_asset` trades, ranked by execution score."""
    rows = get_rows(session)
    return list_asset_venues(rows, base_asset)
