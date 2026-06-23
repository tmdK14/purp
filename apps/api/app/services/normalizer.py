"""Bridge between normalized connector output and the persistence/scoring layers.

Responsibilities:
  * turn a NormalizedSnapshot into market_snapshot + orderbook_snapshot rows
    (computing derived fields: basis_bps, spread_bps, orderbook_imbalance)
  * assemble MarketFeatures from current + historical snapshots for scoring
"""
from __future__ import annotations

from typing import Optional

from ..collectors.base import NormalizedSnapshot
from ..models import MarketSnapshot, OrderbookSnapshot
from . import metrics as M
from .scoring import MarketFeatures

# Number of fields we attempt to populate; used for a crude data-completeness score.
_EXPECTED_FIELDS = [
    "mark_price",
    "index_price",
    "funding_rate",
    "open_interest_usd",
    "volume_24h",
    "best_bid",
    "best_ask",
    "depth_10bps_bid",
    "depth_50bps_bid",
]


def to_rows(snap: NormalizedSnapshot, market_id: int) -> tuple[MarketSnapshot, OrderbookSnapshot]:
    basis = M.basis_bps(snap.mark_price, snap.index_price)
    ms = MarketSnapshot(
        market_id=market_id,
        mark_price=snap.mark_price,
        last_price=snap.last_price,
        index_price=snap.index_price,
        basis_bps=basis,
        funding_rate=snap.funding_rate,
        predicted_funding_rate=snap.predicted_funding_rate,
        funding_interval_hours=snap.funding_interval_hours,
        open_interest=snap.open_interest,
        open_interest_usd=snap.open_interest_usd,
        volume_24h=snap.volume_24h,
        price_change_24h=snap.price_change_24h,
    )

    bid_depth_10 = snap.depth_10bps_bid
    ask_depth_10 = snap.depth_10bps_ask
    imbalance = M.orderbook_imbalance(bid_depth_10, ask_depth_10)
    spread = M.spread_bps(snap.best_bid, snap.best_ask)
    ob = OrderbookSnapshot(
        market_id=market_id,
        best_bid=snap.best_bid,
        best_ask=snap.best_ask,
        bid_size=snap.bid_size,
        ask_size=snap.ask_size,
        spread_bps=spread,
        depth_10bps_bid=snap.depth_10bps_bid,
        depth_10bps_ask=snap.depth_10bps_ask,
        depth_50bps_bid=snap.depth_50bps_bid,
        depth_50bps_ask=snap.depth_50bps_ask,
        orderbook_imbalance=imbalance,
    )
    return ms, ob


def data_completeness(snap: NormalizedSnapshot) -> float:
    present = sum(1 for fld in _EXPECTED_FIELDS if getattr(snap, fld, None) is not None)
    return present / len(_EXPECTED_FIELDS)


def build_features(
    market_id: int,
    symbol: str,
    ms: MarketSnapshot,
    ob: OrderbookSnapshot,
    completeness: float,
    prev_oi: Optional[float] = None,  # previous OI in CONTRACT units
    prev_volume: Optional[float] = None,
    recent_prices: Optional[list[float]] = None,
) -> MarketFeatures:
    depth10 = None
    if ob.depth_10bps_bid is not None or ob.depth_10bps_ask is not None:
        depth10 = (ob.depth_10bps_bid or 0) + (ob.depth_10bps_ask or 0)
    depth50 = None
    if ob.depth_50bps_bid is not None or ob.depth_50bps_ask is not None:
        depth50 = (ob.depth_50bps_bid or 0) + (ob.depth_50bps_ask or 0)

    return MarketFeatures(
        market_id=market_id,
        symbol=symbol,
        spread_bps=ob.spread_bps,
        depth_10bps=depth10,
        depth_50bps=depth50,
        orderbook_imbalance=ob.orderbook_imbalance,
        volume_24h=ms.volume_24h,
        open_interest_usd=ms.open_interest_usd,
        oi_change_pct=M.pct_change(ms.open_interest, prev_oi),
        funding_rate=ms.funding_rate,
        annualized_funding=M.annualized_funding(ms.funding_rate, ms.funding_interval_hours),
        basis_bps=ms.basis_bps,
        realized_vol=M.realized_volatility(recent_prices or []),
        volume_change_pct=M.pct_change(ms.volume_24h, prev_volume),
        data_completeness=completeness,
    )
