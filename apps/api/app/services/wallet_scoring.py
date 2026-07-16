"""Forward-only wallet scoring and Cream-style cohort consensus."""
from __future__ import annotations

import math
from statistics import mean, pstdev


def max_drawdown(values: list[float]) -> float | None:
    if not values:
        return None
    peak = values[0]
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            worst = max(worst, (peak - value) / peak)
    return worst


def score_wallet(values: list[float], *, longevity_days: float, min_observations: int = 24) -> dict:
    """Score adjusted-equity observations; never infer history before first sighting."""
    clean = [float(v) for v in values if v is not None and v > 0]
    n = len(clean)
    if n < 2:
        return {
            "observations": n, "return_pct": None, "max_drawdown_pct": None,
            "consistency_score": None, "risk_adjusted_score": None,
            "longevity_days": longevity_days, "skill_score": 0.0,
            "eligible": False, "reason": "insufficient forward observations",
        }
    returns = [(b / a) - 1 for a, b in zip(clean, clean[1:]) if a > 0]
    total_return = clean[-1] / clean[0] - 1
    drawdown = max_drawdown(clean) or 0.0
    positive = sum(1 for r in returns if r > 0) / len(returns) if returns else 0.0
    volatility = pstdev(returns) if len(returns) > 1 else 0.0
    risk_adjusted = mean(returns) / volatility if volatility > 0 else (1.0 if mean(returns) > 0 else 0.0)

    return_component = max(0.0, min(100.0, 50.0 + total_return * 200.0))
    drawdown_component = max(0.0, 100.0 - drawdown * 250.0)
    consistency = positive * 100.0
    risk_component = max(0.0, min(100.0, 50.0 + risk_adjusted * 20.0))
    longevity_component = min(100.0, longevity_days / 90.0 * 100.0)
    skill = (
        0.30 * risk_component + 0.25 * drawdown_component +
        0.20 * consistency + 0.15 * return_component + 0.10 * longevity_component
    )
    eligible = n >= min_observations
    return {
        "observations": n,
        "return_pct": round(total_return * 100, 4),
        "max_drawdown_pct": round(drawdown * 100, 4),
        "consistency_score": round(consistency, 2),
        "risk_adjusted_score": round(risk_component, 2),
        "longevity_days": round(longevity_days, 2),
        "skill_score": round(skill, 2) if eligible else 0.0,
        "eligible": eligible,
        "reason": "eligible" if eligible else f"needs {min_observations - n} more observations",
    }


def effective_voices(weights: list[float]) -> float:
    total = sum(weights)
    squared = sum(w * w for w in weights)
    return (total * total / squared) if total > 0 and squared > 0 else 0.0


def consensus_target(
    positions: list[dict], *, previous_allocation: float = 0.0,
    entry_threshold: float = 0.12, exit_threshold: float = 0.08,
    min_effective_voices: float = 3.0,
) -> dict:
    """Combine eligible wallet positions into a bounded [-1, 1] allocation."""
    votes = []
    for position in positions:
        skill = float(position.get("skill_score") or 0)
        equity = float(position.get("account_value_usd") or 0)
        notional = abs(float(position.get("notional_usd") or 0))
        signed_size = float(position.get("signed_size") or 0)
        if skill <= 0 or equity <= 0 or notional <= 0 or signed_size == 0:
            continue
        conviction = math.sqrt(min(1.0, notional / equity))
        weight = (skill / 100.0) ** 2 * (1.0 + 0.75 * conviction)
        votes.append((1.0 if signed_size > 0 else -1.0, weight))

    weights = [weight for _, weight in votes]
    eff = effective_voices(weights)
    raw = sum(direction * weight for direction, weight in votes) / sum(weights) if weights else 0.0
    target = max(-1.0, min(1.0, raw))
    reason = "consensus"
    if eff < min_effective_voices:
        target, reason = 0.0, "insufficient_effective_voices"
    elif previous_allocation == 0 and abs(target) < entry_threshold:
        target, reason = 0.0, "inside_entry_deadzone"
    elif previous_allocation != 0 and abs(target) < exit_threshold:
        target, reason = 0.0, "inside_exit_deadzone"
    elif previous_allocation != 0 and target * previous_allocation < 0 and abs(target) < entry_threshold:
        target, reason = 0.0, "reversal_not_decisive"
    return {
        "raw_verdict": round(raw, 6),
        "target_allocation": round(target, 6),
        "effective_voices": round(eff, 4),
        "contributing_wallets": len(votes),
        "reason": reason,
    }


def mark_paper_vault(
    *, previous_nav: float, previous_hold_nav: float, previous_price: float,
    current_price: float, previous_allocation: float, target_allocation: float,
    annualized_funding: float | None = None, elapsed_hours: float = 0.0,
    execution_cost_bps: float = 0.0,
) -> dict:
    price_return = current_price / previous_price - 1 if previous_price > 0 else 0.0
    gross_nav = previous_nav * (1.0 + previous_allocation * price_return)
    # Signed allocation × signed funding: positive means the position pays.
    funding_fraction = (
        previous_allocation * annualized_funding * elapsed_hours / (365 * 24)
        if annualized_funding is not None and elapsed_hours > 0 else 0.0
    )
    funding_cost = previous_nav * funding_fraction
    turnover = abs(target_allocation - previous_allocation)
    execution_cost = previous_nav * turnover * max(0.0, execution_cost_bps) / 10_000
    nav = gross_nav - funding_cost - execution_cost
    hold_nav = previous_hold_nav * (1.0 + price_return)
    return {
        "nav": round(nav, 8),
        "gross_nav": round(gross_nav, 8),
        "hold_nav": round(hold_nav, 8),
        "turnover": round(turnover, 6),
        "funding_cost_usd": round(funding_cost, 8),
        "execution_cost_usd": round(execution_cost, 8),
        "cost_model": "funding_plus_spread_impact" if annualized_funding is not None or execution_cost_bps else "frictionless",
    }
