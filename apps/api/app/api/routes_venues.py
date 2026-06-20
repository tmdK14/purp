from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from ..database import get_session
from ..models import Venue
from ..schemas import VenueOut

router = APIRouter(tags=["venues"])


@router.get("/venues", response_model=list[VenueOut])
def list_venues(session: Session = Depends(get_session)):
    venues = session.exec(select(Venue)).all()
    return [
        VenueOut(id=v.id, name=v.name, slug=v.slug, type=v.type, is_active=v.is_active)
        for v in venues
    ]
