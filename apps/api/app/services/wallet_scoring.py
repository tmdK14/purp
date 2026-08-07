"""Forward-only wallet scoring and Cream-style cohort consensus."""
from __future__ import annotations

import math
from datetime import datetime
from statistics import mean, median, pstdev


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


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _copyability_metrics(
    episodes: list[dict], *, min_episodes: int, min_active_days: int,
    min_assets: int, required_coin: str | None = None,
) -> dict:
    usable = [
        episode for episode in episodes
        if episode.get("copy_alpha_pct") is not None
        and (required_coin is None or str(episode.get("coin", "")).upper() == required_coin.upper())
    ]
    alphas = [float(episode["copy_alpha_pct"]) / 100.0 for episode in usable]
    returns = [float(episode.get("copy_return_pct") or episode["copy_alpha_pct"]) / 100.0 for episode in usable]
    opened = [episode.get("opened_at") for episode in usable if isinstance(episode.get("opened_at"), datetime)]
    active_days = len({value.date() for value in opened})
    assets = len({str(episode.get("coin") or "").upper() for episode in usable})
    n = len(alphas)
    avg = mean(alphas) if alphas else 0.0
    sigma = pstdev(alphas) if len(alphas) > 1 else 0.0
    # One-sided 95% lower confidence bound. A singleton gets no statistical
    # free pass: its uncertainty is conservatively at least its observed scale.
    uncertainty = (sigma / math.sqrt(n)) if n > 1 else (abs(avg) or 0.01)
    lcb = avg - 1.645 * uncertainty if n else -1.0
    directional_accuracy = sum(1 for value in returns if value > 0) / n if n else 0.0

    curve = [1.0]
    for value in returns:
        curve.append(max(1e-9, curve[-1] * (1.0 + value)))
    drawdown = max_drawdown(curve) or 0.0
    risk_ratio = avg / sigma if sigma > 0 else (1.0 if avg > 0 else 0.0)
    risk_component = _clamp(50.0 + risk_ratio * 20.0)
    accuracy_component = directional_accuracy * 100.0
    drawdown_component = max(0.0, 100.0 - drawdown * 250.0)
    delays = [max(0.0, float(e.get("delay_seconds") or 0.0)) for e in usable]
    timeliness_component = 100.0 * math.exp(-median(delays) / 3600.0) if delays else 0.0
    consistency_component = _clamp(50.0 + (avg / (abs(avg) + sigma + 1e-12)) * 50.0) if alphas else 0.0
    sample_confidence = min(1.0, n / max(1, min_episodes))
    day_confidence = min(1.0, active_days / max(1, min_active_days))
    confidence = sample_confidence * day_confidence
    raw_score = (
        0.35 * risk_component
        + 0.20 * accuracy_component
        + 0.15 * drawdown_component
        + 0.10 * timeliness_component
        + 0.10 * consistency_component
        + 0.10 * confidence * 100.0
    )
    # Empirical-Bayes shrinkage toward an uninformative cohort score. History at
    # the minimum sample gets half its raw deviation; larger samples earn more.
    shrink = n / (n + max(1, min_episodes))
    score = 50.0 + shrink * (raw_score - 50.0)

    missing = []
    if n < min_episodes:
        missing.append(f"needs {min_episodes - n} more completed episodes")
    if active_days < min_active_days:
        missing.append(f"needs {min_active_days - active_days} more active days")
    if assets < min_assets:
        missing.append(f"needs {min_assets - assets} more assets")
    if lcb <= 0:
        missing.append("copy alpha lower confidence bound is not positive")
    eligible = not missing
    return {
        "completed_episodes": n,
        "active_days": active_days,
        "assets_traded": assets,
        "copy_return_pct": round(mean(returns) * 100, 6) if returns else None,
        "directional_accuracy": round(directional_accuracy * 100, 4) if returns else None,
        "copy_alpha_lcb_pct": round(lcb * 100, 6) if alphas else None,
        "copyability_score": round(score, 2),
        "score_confidence": round(confidence, 6),
        "eligible": eligible,
        "reason": "eligible" if eligible else "; ".join(missing),
    }


def score_copyability(
    episodes: list[dict], *, min_episodes: int = 20, min_active_days: int = 14,
    min_assets: int = 3, coin: str | None = None,
) -> dict:
    """Score the follower experience, optionally for one coin specialist."""
    return _copyability_metrics(
        episodes,
        min_episodes=min_episodes,
        min_active_days=min_active_days,
        min_assets=1 if coin else min_assets,
        required_coin=coin,
    )


def score_wallet(
    values: list[float], *, longevity_days: float, min_observations: int = 24,
    episodes: list[dict] | None = None, min_episodes: int = 20,
    min_active_days: int = 14, min_assets: int = 3,
) -> dict:
    """Score trader quality separately from forward-copyable signal quality.

    `episodes=None` retains the legacy pure helper contract for callers that only
    want account-quality analytics. Production qualification always supplies the
    (possibly empty) episode list and therefore never counts snapshots as trades.
    """
    clean = [float(v) for v in values if v is not None and v > 0]
    n = len(clean)
    if n < 2:
        return {
            "observations": n, "return_pct": None, "max_drawdown_pct": None,
            "consistency_score": None, "risk_adjusted_score": None,
            "longevity_days": longevity_days, "completed_episodes": 0,
            "active_days": 0, "assets_traded": 0, "trader_quality_score": 0.0,
            "copyability_score": 0.0, "copy_alpha_lcb_pct": None,
            "score_confidence": 0.0, "skill_score": 0.0,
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
    trader_quality = round(skill, 2) if n >= min_observations else 0.0
    if episodes is not None:
        copied = score_copyability(
            episodes, min_episodes=min_episodes, min_active_days=min_active_days,
            min_assets=min_assets,
        )
        # A wallet may qualify globally or as a coin specialist. Coin-specific
        # eligibility is enforced again at vote time.
        specialist_scores = [
            score_copyability(
                episodes, min_episodes=min_episodes, min_active_days=min_active_days,
                min_assets=1, coin=coin,
            )
            for coin in sorted({str(e.get("coin") or "").upper() for e in episodes})
        ]
        specialist = max(
            (item for item in specialist_scores if item["eligible"]),
            key=lambda item: item["copyability_score"], default=None,
        )
        qualified = copied if copied["eligible"] else specialist
        eligible = qualified is not None and n >= min_observations
        reason = (
            "eligible" if copied["eligible"]
            else "eligible coin specialist" if specialist is not None
            else copied["reason"]
        )
        copy_score = qualified["copyability_score"] if qualified else copied["copyability_score"]
        copy_lcb = qualified["copy_alpha_lcb_pct"] if qualified else copied["copy_alpha_lcb_pct"]
        confidence = qualified["score_confidence"] if qualified else copied["score_confidence"]
        episode_count = qualified["completed_episodes"] if qualified else copied["completed_episodes"]
        active_days = qualified["active_days"] if qualified else copied["active_days"]
        assets_traded = copied["assets_traded"]
        if n < min_observations:
            eligible = False
            reason = f"needs {min_observations - n} more equity observations"
        skill_score = copy_score if eligible else 0.0
    else:
        eligible = n >= min_observations
        reason = "eligible" if eligible else f"needs {min_observations - n} more observations"
        copy_score = 0.0
        copy_lcb = None
        confidence = 0.0
        episode_count = 0
        active_days = 0
        assets_traded = 0
        skill_score = trader_quality
    return {
        "observations": n,
        "return_pct": round(total_return * 100, 4),
        "max_drawdown_pct": round(drawdown * 100, 4),
        "consistency_score": round(consistency, 2),
        "risk_adjusted_score": round(risk_component, 2),
        "longevity_days": round(longevity_days, 2),
        "completed_episodes": episode_count,
        "active_days": active_days,
        "assets_traded": assets_traded,
        "trader_quality_score": trader_quality,
        "copyability_score": copy_score,
        "copy_alpha_lcb_pct": copy_lcb,
        "score_confidence": confidence,
        "skill_score": skill_score,
        "eligible": eligible,
        "reason": reason,
    }


def effective_voices(weights: list[float]) -> float:
    total = sum(weights)
    squared = sum(w * w for w in weights)
    return (total * total / squared) if total > 0 and squared > 0 else 0.0


def _cosine(left: dict[str, float], right: dict[str, float]) -> tuple[float, int]:
    shared = set(left) & set(right)
    if not shared:
        return 0.0, 0
    universe = set(left) | set(right)
    dot = sum(left.get(key, 0.0) * right.get(key, 0.0) for key in universe)
    ln = math.sqrt(sum(value * value for value in left.values()))
    rn = math.sqrt(sum(value * value for value in right.values()))
    return (dot / (ln * rn) if ln > 0 and rn > 0 else 0.0), len(shared)


def cluster_position_vectors(
    vectors: dict[int, dict[str, float]], *, similarity_threshold: float = 0.92,
) -> dict[int, str]:
    """Greedy connected components for near-identical current strategy books."""
    parent = {wallet_id: wallet_id for wallet_id in vectors}

    def find(value: int) -> int:
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def union(left: int, right: int) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[max(a, b)] = min(a, b)

    wallet_ids = sorted(vectors)
    for index, left in enumerate(wallet_ids):
        for right in wallet_ids[index + 1:]:
            similarity, shared = _cosine(vectors[left], vectors[right])
            # Requiring two shared assets avoids calling two BTC-only specialists
            # one entity merely because both happen to be long BTC today.
            if shared >= 2 and similarity >= similarity_threshold:
                union(left, right)
    return {wallet_id: f"cluster-{find(wallet_id)}" for wallet_id in wallet_ids}


def leverage_safety(position: dict) -> float:
    leverage = max(0.0, float(position.get("leverage") or 0.0))
    mark = float(position.get("mark_price") or 0.0)
    liquidation = float(position.get("liquidation_price") or 0.0)
    leverage_factor = 1.0 if leverage <= 1 else 1.0 / (1.0 + (leverage - 1.0) / 3.0)
    liquidation_factor = 1.0
    if mark > 0 and liquidation > 0:
        distance = abs(mark - liquidation) / mark
        liquidation_factor = _clamp(distance / 0.25, 0.10, 1.0)
    return round(_clamp(leverage_factor * liquidation_factor, 0.05, 1.0), 6)


def _weighted_median(values: list[tuple[float, float]]) -> float:
    total = sum(weight for _, weight in values)
    cursor = 0.0
    for value, weight in sorted(values):
        cursor += weight
        if cursor >= total / 2:
            return value
    return 0.0


def _trimmed_weighted_mean(values: list[tuple[float, float]], trim: float = 0.10) -> float:
    if not values:
        return 0.0
    ordered = [[value, weight] for value, weight in sorted(values)]
    remaining_trim = sum(weight for _, weight in ordered) * trim
    for index in range(len(ordered)):
        removed = min(remaining_trim, ordered[index][1])
        ordered[index][1] -= removed
        remaining_trim -= removed
        if remaining_trim <= 0:
            break
    remaining_trim = sum(weight for _, weight in values) * trim
    for index in range(len(ordered) - 1, -1, -1):
        removed = min(remaining_trim, ordered[index][1])
        ordered[index][1] -= removed
        remaining_trim -= removed
        if remaining_trim <= 0:
            break
    total = sum(weight for _, weight in ordered)
    return sum(value * weight for value, weight in ordered) / total if total > 0 else 0.0


# Removed with the agent paper-vault runtime: ``consensus_target`` (cohort-vote
# aggregation) and ``mark_paper_vault`` (per-tick NAV marker) no longer exist.
# Forward paper simulation never runs; no synthetic NAV, turnover or paper-vault
# performance is ever computed.
