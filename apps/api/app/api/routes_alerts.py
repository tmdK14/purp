from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from ..database import get_session
from ..models import Market, MarketAlert, Venue
from ..schemas import AlertOut

router = APIRouter(tags=["alerts"])


@router.get("/alerts", response_model=list[AlertOut])
def list_alerts(limit: int = 100, session: Session = Depends(get_session)):
    alerts = session.exec(
        select(MarketAlert).order_by(MarketAlert.timestamp.desc()).limit(limit)
    ).all()
    markets = {m.id: m for m in session.exec(select(Market)).all()}
    venues = {v.id: v for v in session.exec(select(Venue)).all()}
    out: list[AlertOut] = []
    for a in alerts:
        m = markets.get(a.market_id)
        venue = venues.get(m.venue_id) if m else None
        out.append(
            AlertOut(
                id=a.id,
                market_id=a.market_id,
                symbol=m.symbol if m else "?",
                venue=venue.name if venue else "?",
                timestamp=a.timestamp,
                alert_type=a.alert_type,
                severity=a.severity,
                message=a.message,
            )
        )
    return out
