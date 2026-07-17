"""Coverage-gated vault universe selection and execution-quality venue routing.

A wallet-consensus vault can only hold a position on a coin its cohort actually
trades: with too few skilled wallets positioned, `consensus_target` returns cash
regardless of how attractive the coin looks in the feed. So the vault universe is
ranked by feed potential but *gated* on cohort coverage — listing a hot coin no
tracked wallet holds would forward-record a permanently flat NAV.
"""
from __future__ import annotations

from sqlmodel import Session

from ..models import WalletCohort
from .wallet_scoring import consensus_target
from .wallet_store import eligible_cohort_positions

# Half the spread crosses the touch; paper vault notionals are far too small to
# walk the book, so impact is a flat modest allowance rather than depth-scaled.
IMPACT_BPS = 2.0

# Effective voices at which breadth stops earning additional rank.
BREADTH_SATURATION = 8.0

# Modeled round-trip cost (bps) at which a venue scores zero on tradeability.
COST_DRAG_CEILING_BPS = 25.0


def execution_cost_bps(row: dict) -> float | None:
    """Modeled cost of crossing on this venue, or None when the book is unknown."""
    spread = row.get("spread_bps")
    if spread is None:
        return None
    return max(0.0, float(spread) / 2 + IMPACT_BPS)


def route_venue(rows: list[dict], coin: str) -> dict | None:
    """Pick the venue offering the best modeled execution for `coin`.

    Cheapest crossing wins; a deeper book breaks ties. Stale or unpriced rows are
    not routable — marking a vault against a stale price would invent a return.
    """
    priced = []
    for row in rows:
        if row.get("base_asset") != coin or not row.get("price") or row.get("stale"):
            continue
        cost = execution_cost_bps(row)
        if cost is None:
            continue
        priced.append((cost, -(row.get("liquidity_score") or 0.0), row))
    if not priced:
        return None
    priced.sort(key=lambda item: (item[0], item[1]))
    return priced[0][2]


def feed_interest(rows: list[dict], coin: str) -> float | None:
    """Strongest interest the feed shows in `coin`, across every venue listing it.

    Read from the routed venue instead, a coin that trades hot on one exchange but
    executes cheapest on a quiet one would be ranked on the quiet venue's score —
    conflating "is this ticker worth a vault" with "where should we fill it".
    """
    scores = [
        row["interest_score"] for row in rows
        if row.get("base_asset") == coin and row.get("interest_score") is not None
    ]
    return max(scores) if scores else None


def potential_score(
    *, effective_voices: float, raw_verdict: float,
    interest_score: float | None, cost_bps: float,
) -> float:
    """Rank a candidate coin: signal it can act on, weighted by feed interest.

    Breadth and conviction carry the majority because together they decide
    whether the vault can take a position at all; feed interest and execution
    cost order the coins that clear that bar.
    """
    breadth = min(1.0, effective_voices / BREADTH_SATURATION)
    conviction = min(1.0, abs(raw_verdict))
    interest = (interest_score if interest_score is not None else 50.0) / 100.0
    cost_drag = max(0.0, 1.0 - cost_bps / COST_DRAG_CEILING_BPS)
    return round(
        100.0 * (0.35 * breadth + 0.30 * conviction + 0.20 * interest + 0.15 * cost_drag),
        4,
    )


def rank_candidate_coins(
    session: Session, cohort: WalletCohort, rows: list[dict],
    *, min_effective_voices: float = 3.0,
) -> list[dict]:
    """Coins the cohort covers well enough to trade, best potential first."""
    coverage = eligible_cohort_positions(session, cohort)
    ranked: list[dict] = []
    for coin, positions in coverage.items():
        signal = consensus_target(positions, min_effective_voices=min_effective_voices)
        if signal["effective_voices"] < min_effective_voices:
            continue
        row = route_venue(rows, coin)
        if row is None:
            continue
        cost = execution_cost_bps(row)
        interest = feed_interest(rows, coin)
        ranked.append({
            "coin": coin,
            "venue_slug": row["venue_slug"],
            "market_id": row["market_id"],
            "effective_voices": signal["effective_voices"],
            "raw_verdict": signal["raw_verdict"],
            "contributing_wallets": signal["contributing_wallets"],
            "execution_cost_bps": round(cost, 4),
            "interest_score": interest,
            "potential_score": potential_score(
                effective_voices=signal["effective_voices"],
                raw_verdict=signal["raw_verdict"],
                interest_score=interest,
                cost_bps=cost,
            ),
        })
    ranked.sort(key=lambda item: (-item["potential_score"], item["coin"]))
    return ranked
