"""Cross-sectional scoring model.

Scores are percentile-based because raw metrics are not comparable across BTC,
ETH, SOL and small alts. Each market is scored relative to the current universe
of collected markets.

Two headline scores:
  * quality_score  -> how clean / tradable the market is
  * interest_score -> whether something interesting is happening right now

Any missing component is dropped and the remaining weights are renormalized so
partial data never produces a crash or an unfairly low score.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from . import metrics as M


@dataclass
class MarketFeatures:
    """Raw, already-derived metrics for one market's latest snapshot."""

    market_id: int
    symbol: str

    spread_bps: Optional[float] = None
    depth_10bps: Optional[float] = None
    depth_50bps: Optional[float] = None
    orderbook_imbalance: Optional[float] = None
    volume_24h: Optional[float] = None
    open_interest_usd: Optional[float] = None
    oi_change_pct: Optional[float] = None
    funding_rate: Optional[float] = None
    annualized_funding: Optional[float] = None
    basis_bps: Optional[float] = None
    realized_vol: Optional[float] = None
    volume_change_pct: Optional[float] = None
    data_completeness: float = 1.0  # 0..1, fraction of expected fields present


@dataclass
class MarketScores:
    market_id: int
    symbol: str
    liquidity_score: Optional[float] = None
    activity_score: Optional[float] = None
    positioning_score: Optional[float] = None
    funding_score: Optional[float] = None  # quality-oriented (neutral funding = good)
    volatility_score: Optional[float] = None
    structure_score: Optional[float] = None
    risk_score: Optional[float] = None
    quality_score: Optional[float] = None
    interest_score: Optional[float] = None
    components: dict = field(default_factory=dict)


def _weighted(parts: dict[str, tuple[Optional[float], float]]) -> Optional[float]:
    """Combine (value, weight) pairs, dropping None values and renormalizing."""
    usable = {k: (v, w) for k, (v, w) in parts.items() if v is not None}
    total_w = sum(w for _, w in usable.values())
    if total_w == 0:
        return None
    return M.clamp_score(sum(v * w for v, w in usable.values()) / total_w)


# Cross-sectional percentiles need at least this many markets to mean anything —
# a single-market cohort puts everything at the neutral 50th percentile, which
# reads as a real score but isn't one. Below this we emit the market unscored.
MIN_PERCENTILE_COHORT = 2


def score_universe(features: list[MarketFeatures]) -> list[MarketScores]:
    if not features:
        return []
    if len(features) < MIN_PERCENTILE_COHORT:
        return [MarketScores(market_id=f.market_id, symbol=f.symbol) for f in features]

    spreads = [f.spread_bps for f in features]
    depth10 = [f.depth_10bps for f in features]
    depth50 = [f.depth_50bps for f in features]
    volumes = [f.volume_24h for f in features]
    oi = [f.open_interest_usd for f in features]
    oi_chg = [f.oi_change_pct for f in features]
    vol_chg = [f.volume_change_pct for f in features]
    abs_funding = [abs(f.annualized_funding) if f.annualized_funding is not None else None for f in features]
    abs_basis = [abs(f.basis_bps) if f.basis_bps is not None else None for f in features]
    rvol = [f.realized_vol for f in features]

    out: list[MarketScores] = []
    for f in features:
        s = MarketScores(market_id=f.market_id, symbol=f.symbol)

        # --- Liquidity (quality): tight spread + deep book + balanced ---
        spread_score = M.inverse_percentile_score(f.spread_bps, spreads)
        depth10_score = M.percentile_rank(f.depth_10bps, depth10)
        depth50_score = M.percentile_rank(f.depth_50bps, depth50)
        balance_score = None
        if f.orderbook_imbalance is not None:
            # 0.5 is perfectly balanced -> 100; extreme imbalance -> lower.
            balance_score = M.clamp_score(100 - abs(f.orderbook_imbalance - 0.5) * 200)
        s.liquidity_score = _weighted(
            {
                "spread": (spread_score, 0.40),
                "depth10": (depth10_score, 0.30),
                "depth50": (depth50_score, 0.20),
                "balance": (balance_score, 0.10),
            }
        )

        # --- Activity (quality + interest): volume level ---
        s.activity_score = M.percentile_rank(f.volume_24h, volumes)

        # --- Positioning: OI level + OI growth ---
        oi_level = M.percentile_rank(f.open_interest_usd, oi)
        oi_growth = M.percentile_rank(f.oi_change_pct, oi_chg)
        s.positioning_score = _weighted({"level": (oi_level, 0.6), "growth": (oi_growth, 0.4)})

        # --- Funding (quality): neutral funding is best ---
        funding_extremity = M.percentile_rank(
            abs(f.annualized_funding) if f.annualized_funding is not None else None, abs_funding
        )
        if funding_extremity is not None:
            s.funding_score = M.clamp_score(100 - funding_extremity)

        # --- Structure (quality): small basis is best ---
        basis_extremity = M.percentile_rank(
            abs(f.basis_bps) if f.basis_bps is not None else None, abs_basis
        )
        if basis_extremity is not None:
            s.structure_score = M.clamp_score(100 - basis_extremity)

        # --- Volatility ---
        vol_percentile = M.percentile_rank(f.realized_vol, rvol)
        # For quality, lower vol is calmer; for interest, higher vol is spicier.
        s.volatility_score = vol_percentile  # raw percentile; reused both ways

        # --- Risk (quality penalty proxy): extreme funding/basis/vol = riskier ---
        risk_parts = {
            "funding": (funding_extremity, 0.4),
            "basis": (basis_extremity, 0.3),
            "vol": (vol_percentile, 0.3),
        }
        risk_raw = _weighted(risk_parts)
        s.risk_score = M.clamp_score(100 - risk_raw) if risk_raw is not None else None

        # --- Data reliability ---
        data_reliability = M.clamp_score(f.data_completeness * 100)

        # ============ MARKET QUALITY SCORE ============
        calm_vol = M.clamp_score(100 - vol_percentile) if vol_percentile is not None else None
        s.quality_score = _weighted(
            {
                "liquidity": (s.liquidity_score, 0.30),
                "activity": (s.activity_score, 0.20),
                "structure": (s.structure_score, 0.15),
                "funding": (s.funding_score, 0.15),
                "volatility": (calm_vol, 0.10),
                "reliability": (data_reliability, 0.10),
            }
        )

        # ============ OPPORTUNITY / INTEREST SCORE ============
        oi_expansion = M.percentile_rank(f.oi_change_pct, oi_chg)
        volume_expansion = M.percentile_rank(f.volume_change_pct, vol_chg)
        # Fall back to volume level if we have no history for volume expansion yet.
        if volume_expansion is None:
            volume_expansion = s.activity_score
        funding_distortion = funding_extremity
        basis_distortion = basis_extremity
        vol_expansion = vol_percentile
        s.interest_score = _weighted(
            {
                "oi_expansion": (oi_expansion, 0.25),
                "volume_expansion": (volume_expansion, 0.20),
                "funding_distortion": (funding_distortion, 0.15),
                "basis_distortion": (basis_distortion, 0.15),
                # aggressor flow (0.15) omitted in MVP -> reweighted automatically
                "vol_expansion": (vol_expansion, 0.10),
            }
        )

        s.components = {
            "spread_score": spread_score,
            "oi_expansion": oi_expansion,
            "volume_expansion": volume_expansion,
            "funding_extremity": funding_extremity,
            "basis_extremity": basis_extremity,
            "vol_percentile": vol_percentile,
            "oi_level": oi_level,
            "data_reliability": data_reliability,
        }
        out.append(s)

    return out
