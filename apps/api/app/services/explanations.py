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
    sentences: list[str] = []

    # Headline tradability.
    q = s.quality_score
    if q is not None and q >= HIGH:
        sentences.append(f"{label} is highly tradeable")
    elif q is not None and q <= LOW:
        sentences.append(f"{label} has weak trading conditions right now")
    else:
        sentences.append(f"{label} has moderate trading conditions")

    # Interest follow-on, merged into the first sentence.
    i = s.interest_score
    if i is not None and i >= HIGH:
        sentences[0] += " and is currently active."
    elif i is not None and i <= LOW:
        sentences[0] += " and is currently quiet."
    else:
        sentences[0] += "."

    # Liquidity / spread.
    spread_sc = c.get("spread_score")
    if spread_sc is not None and spread_sc >= HIGH:
        sentences.append("Spread is tight and liquidity conditions are clean.")
    elif spread_sc is not None and spread_sc <= LOW:
        sentences.append("Spread is wide, reducing tradability.")

    # OI + volume expansion together.
    oi_up = (c.get("oi_expansion") or 0) >= HIGH
    vol_hi = (c.get("volume_expansion") or 0) >= HIGH
    if oi_up and vol_hi:
        sentences.append(
            "OI and volume are expanding together, suggesting fresh positioning is entering the market."
        )
    elif oi_up:
        sentences.append("Open interest is expanding, suggesting new positioning.")

    # Funding.
    if f.annualized_funding is not None and (c.get("funding_extremity") or 0) >= HIGH:
        if f.funding_rate and f.funding_rate > 0:
            sentences.append("Funding is highly positive, suggesting longs may be crowded.")
        else:
            sentences.append("Funding is highly negative, suggesting shorts may be crowded.")
    elif f.funding_rate is not None and abs(f.funding_rate) > 0:
        side = "positive" if f.funding_rate > 0 else "negative"
        sentences.append(f"Funding is {side} but not extreme.")

    # Basis.
    if (c.get("basis_extremity") or 0) >= HIGH:
        sentences.append(
            "Perp price is diverging from index price, creating a possible structure distortion."
        )

    # Volatility.
    if (c.get("vol_percentile") or 0) >= HIGH:
        sentences.append("Volatility is elevated relative to other markets.")

    return " ".join(sentences)
