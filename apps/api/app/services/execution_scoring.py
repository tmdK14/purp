"""Execution Score: "which venue is cleanest to place this trade on right now?"

This is a NEW score, distinct from quality/interest. It is computed over the set
of same-asset markets being compared, so spread and depth are ranked *relative to
the other venues for that asset* — exactly the question a router answers.

Weights (reweighted across whatever is present):
    35%  liquidity score   (venue's own liquidity composite, 0-100)
    20%  spread score      (tighter spread than peer venues = higher)
    15%  depth score       (deeper near-touch book than peers = higher)
    10%  funding sanity    (less extreme funding = higher)
    10%  market quality    (the venue's quality score)
    10%  data reliability  (fraction of core fields present)

Penalties applied after weighting:
    * stale data       -> heavy multiplier (frozen data is not executable now)
    * missing book      -> mild multiplier (no spread AND no depth this pass)

Pure and side-effect free for easy testing.
"""
from __future__ import annotations

from typing import Optional

from . import metrics as M

# Component weights. Kept as a dict so reweighting on missing inputs is uniform.
WEIGHTS = {
    "liquidity": 0.35,
    "spread": 0.20,
    "depth": 0.15,
    "funding": 0.10,
    "quality": 0.10,
    "reliability": 0.10,
}

STALE_PENALTY = 0.4       # frozen data should never win a routing decision
BOOK_MISSING_PENALTY = 0.85  # no order book is a handicap, not a disqualifier

# Core fields whose presence defines data reliability for a venue option.
_CORE_FIELDS = ("price", "volume_24h", "funding_rate", "spread_bps", "open_interest_usd")


def reliability(row: dict) -> float:
    """0-100: fraction of core tradeable fields present for this market."""
    present = sum(1 for k in _CORE_FIELDS if row.get(k) is not None)
    return present / len(_CORE_FIELDS) * 100


def total_depth(row: dict) -> Optional[float]:
    """Near-touch (10bps) two-sided depth in USD, or None if neither side known."""
    bid = row.get("depth_10bps_bid")
    ask = row.get("depth_10bps_ask")
    if bid is None and ask is None:
        return None
    return (bid or 0) + (ask or 0)


# Below this reliability the execution score rests on too few real fields to be
# presented as authoritative — the UI shows "verify before routing" instead.
LOW_RELIABILITY = 60.0


def execution_confidence(row: dict, venue_count: Optional[int] = None) -> tuple[bool, str]:
    """Is this venue's execution score trustworthy enough to route on?

    Returns (low_confidence, note). A confident score needs fresh data, a real
    order book, enough core fields, and (for "best venue") a peer to compare
    against. Anything short of that is surfaced honestly rather than dressed up as
    a clean number. `venue_count` is the size of the asset's venue group; pass
    None when it isn't a cross-venue context (single-market preview).
    """
    reasons: list[str] = []
    if row.get("stale"):
        reasons.append("data delayed")
    if reliability(row) < LOW_RELIABILITY:
        reasons.append("incomplete data")
    if row.get("spread_bps") is None and total_depth(row) is None:
        reasons.append("no order book")
    if venue_count is not None and venue_count < 2:
        reasons.append("single venue")
    if not reasons:
        return False, ""
    return True, "Verify before routing — " + ", ".join(reasons) + "."


def funding_sanity(annualized_funding: Optional[float]) -> Optional[float]:
    """0-100, where neutral funding scores high and extreme funding scores low.

    `annualized_funding` is a fraction (0.10 = 10% APR). ~125% APR floors the
    score — funding that extreme is an execution hazard (crowded, mean-reverting).
    """
    if annualized_funding is None:
        return None
    return M.clamp_score(100 - abs(annualized_funding) * 80)


def _weighted(parts: dict[str, tuple[Optional[float], float]]) -> Optional[float]:
    usable = {k: (v, w) for k, (v, w) in parts.items() if v is not None}
    total_w = sum(w for _, w in usable.values())
    if total_w == 0:
        return None
    return sum(v * w for v, w in usable.values()) / total_w


def score_options(rows: list[dict]) -> list[dict]:
    """Annotate each same-asset venue row with an execution score + components.

    Returns NEW dicts (the input cache rows are never mutated), each being the
    original row plus: execution_score (0-100 or None), execution_components,
    spread_score, depth_score. Sorting/ranking is the caller's job.
    """
    spreads = [r.get("spread_bps") for r in rows]
    depths = [total_depth(r) for r in rows]

    out: list[dict] = []
    for r in rows:
        spread_sc = M.inverse_percentile_score(r.get("spread_bps"), spreads)
        depth_sc = M.percentile_rank(total_depth(r), depths)
        funding_sc = funding_sanity(r.get("annualized_funding"))
        rel = reliability(r)

        parts = {
            "liquidity": (r.get("liquidity_score"), WEIGHTS["liquidity"]),
            "spread": (spread_sc, WEIGHTS["spread"]),
            "depth": (depth_sc, WEIGHTS["depth"]),
            "funding": (funding_sc, WEIGHTS["funding"]),
            "quality": (r.get("quality_score"), WEIGHTS["quality"]),
            "reliability": (rel, WEIGHTS["reliability"]),
        }
        base = _weighted(parts)

        if base is not None:
            if r.get("spread_bps") is None and total_depth(r) is None:
                base *= BOOK_MISSING_PENALTY
            if r.get("stale"):
                base *= STALE_PENALTY
            base = round(M.clamp_score(base), 1)

        enriched = dict(r)
        enriched["execution_score"] = base
        enriched["spread_score"] = spread_sc
        enriched["depth_score"] = depth_sc
        enriched["execution_components"] = {
            "liquidity": r.get("liquidity_score"),
            "spread": spread_sc,
            "depth": depth_sc,
            "funding_sanity": funding_sc,
            "quality": r.get("quality_score"),
            "reliability": rel,
        }
        out.append(enriched)
    return out
