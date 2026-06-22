"""Plain-English explanation + status-tag generator.

IMPORTANT product rule: this is market intelligence, NOT financial advice. Never
emit buy/sell/short/profit language. Use descriptive language only: "active",
"crowded", "clean", "thin liquidity", "basis divergence", "OI expansion", etc.
"""
from __future__ import annotations

from .scoring import MarketFeatures, MarketScores

# Thresholds (percentile-based components are 0-100).
HIGH = 70.0
LOW = 30.0


def build_status_tags(f: MarketFeatures, s: MarketScores) -> list[str]:
    tags: list[str] = []
    c = s.components

    if (s.quality_score or 0) >= HIGH and (s.interest_score or 0) >= HIGH:
        tags.append("Hot")
    if (s.liquidity_score or 0) >= HIGH and (c.get("spread_score") or 0) >= HIGH:
        tags.append("Clean")
    if (s.liquidity_score is not None) and s.liquidity_score <= LOW:
        tags.append("Thin Liquidity")
    if (c.get("spread_score") is not None) and c["spread_score"] <= LOW:
        tags.append("Wide Spread")

    if (c.get("oi_expansion") or 0) >= HIGH:
        tags.append("OI Expansion")

    if f.annualized_funding is not None and (c.get("funding_extremity") or 0) >= HIGH:
        tags.append("Crowded Longs" if f.funding_rate and f.funding_rate > 0 else "Crowded Shorts")

    if (c.get("basis_extremity") or 0) >= HIGH:
        tags.append("Basis Divergence")

    if (c.get("vol_percentile") or 0) >= HIGH:
        tags.append("High Volatility")

    if (s.activity_score or 0) >= HIGH:
        tags.append("Strong Flow")

    # Dead market: low activity and low interest.
    if (s.activity_score is not None and s.activity_score <= LOW) and (
        s.interest_score is not None and s.interest_score <= LOW
    ):
        tags.append("Dead Market")

    if not tags:
        tags.append("Neutral")
    # De-dupe preserving order.
    seen: set[str] = set()
    return [t for t in tags if not (t in seen or seen.add(t))]


def build_explanation(
    f: MarketFeatures, s: MarketScores, venue_name: str, base_asset: str
) -> str:
    c = s.components
    label = f"{base_asset}-PERP on {venue_name}"
    parts: list[str] = []

    # Conditions + activity, one terse clause.
    q = s.quality_score
    if q is not None and q >= HIGH:
        cond = "clean conditions"
    elif q is not None and q <= LOW:
        cond = "poor conditions"
    else:
        cond = "average conditions"
    i = s.interest_score
    if i is not None and i >= HIGH:
        act = "high activity"
    elif i is not None and i <= LOW:
        act = "low activity"
    else:
        act = "moderate activity"
    parts.append(f"{label}: {cond}, {act}.")

    # Liquidity / spread.
    spread_sc = c.get("spread_score")
    if spread_sc is not None and spread_sc >= HIGH:
        parts.append("Spread tight, book deep.")
    elif spread_sc is not None and spread_sc <= LOW:
        parts.append("Spread wide; higher execution cost.")

    # OI + volume expansion.
    oi_up = (c.get("oi_expansion") or 0) >= HIGH
    vol_hi = (c.get("volume_expansion") or 0) >= HIGH
    if oi_up and vol_hi:
        parts.append("OI and volume expanding together; fresh positioning entering.")
    elif oi_up:
        parts.append("OI expanding.")

    # Funding.
    if f.annualized_funding is not None and (c.get("funding_extremity") or 0) >= HIGH:
        if f.funding_rate and f.funding_rate > 0:
            parts.append("Funding stretched positive; longs crowded.")
        else:
            parts.append("Funding stretched negative; shorts crowded.")
    elif f.funding_rate is not None and abs(f.funding_rate) > 0:
        side = "positive" if f.funding_rate > 0 else "negative"
        parts.append(f"Funding {side}, contained.")

    # Basis.
    if (c.get("basis_extremity") or 0) >= HIGH:
        parts.append("Perp diverging from index (basis distortion).")

    # Volatility.
    if (c.get("vol_percentile") or 0) >= HIGH:
        parts.append("Realized volatility elevated.")

    return " ".join(parts)
