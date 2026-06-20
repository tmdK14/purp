"""FastAPI application entrypoint for purp.win.

purp.win ranks perpetual-futures markets by objective trading conditions
(liquidity, spread, OI, funding, volume, depth, basis, volatility, flow).
This is a market-intelligence / ranking layer — NOT trading or price prediction.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import routes_alerts, routes_markets, routes_venues
from .config import settings
from .database import init_db
from .jobs.collect_snapshots import collect_once
from .schemas import CollectResult


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="purp.win API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(routes_venues.router)
app.include_router(routes_markets.router)
app.include_router(routes_alerts.router)


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok", "service": "purp.win", "venues": settings.venue_list}


@app.post("/jobs/collect-once", response_model=CollectResult, tags=["jobs"])
async def collect_once_endpoint():
    """Manually trigger one full collection + scoring pass (dev convenience)."""
    result = await collect_once()
    return CollectResult(
        ok=result["ok"],
        venues=result["venues"],
        markets_seen=result["markets_seen"],
        snapshots_written=result["snapshots_written"],
        scored=result["scored"],
        errors=result["errors"],
        duration_seconds=result["duration_seconds"],
    )
