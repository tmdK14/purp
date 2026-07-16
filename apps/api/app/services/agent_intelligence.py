"""Deterministic planning contract for autonomous clients.

Phase 1 deliberately stops before execution.  An agent supplies a direction,
capital boundary, and explicit risk policy; Purp sizes the hypothetical position,
estimates its costs, and returns machine-readable pass/fail checks.  No model is
allowed to bypass these checks and nothing here stores credentials or sends an
order.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256

from .order_intent import build_order_preview


def _money(value: float) -> str:
    return f"${value:,.2f}"


def size_position(
    *,
    account_equity_usd: float,
    signal_confidence: float,
    requested_leverage: float,
    max_position_pct: float,
    risk_budget_pct: float,
    stop_distance_pct: float,
) -> dict:
    """Size from both an exposure cap and a stop-distance risk budget."""
    position_cap = account_equity_usd * max_position_pct
    risk_cap = account_equity_usd * risk_budget_pct / stop_distance_pct
    raw = min(position_cap, risk_cap)
    notional = raw * signal_confidence
    binding = "position_cap" if position_cap <= risk_cap else "risk_budget"
    return {
        "account_equity_usd": round(account_equity_usd, 2),
        "confidence_multiplier": round(signal_confidence, 4),
        "position_cap_usd": round(position_cap, 2),
        "risk_cap_usd": round(risk_cap, 2),
        "proposed_notional_usd": round(notional, 2),
        "proposed_margin_usd": round(notional / requested_leverage, 2),
        "requested_leverage": requested_leverage,
        "binding_constraint": binding,
    }


def _check(name: str, passed: bool, reason: str, observed=None, limit=None) -> dict:
    return {
        "name": name,
        "passed": passed,
        "observed": None if observed is None else str(observed),
        "limit": None if limit is None else str(limit),
        "reason": reason,
    }


def build_agent_plan(row: dict, policy: dict) -> dict:
    """Build a bounded, auditable trade plan over the latest cached market row."""
    side = policy["side"].lower().strip()
    if side not in {"long", "short"}:
        raise ValueError("side must be 'long' or 'short'")

    sizing = size_position(
        account_equity_usd=policy["account_equity_usd"],
        signal_confidence=policy["signal_confidence"],
        requested_leverage=policy["requested_leverage"],
        max_position_pct=policy["max_position_pct"],
        risk_budget_pct=policy["risk_budget_pct"],
        stop_distance_pct=policy["stop_distance_pct"],
    )
    if sizing["proposed_notional_usd"] <= 0:
        raise ValueError("signal_confidence produces a zero-sized plan")

    preview = build_order_preview(
        row,
        side,
        size_usd=sizing["proposed_notional_usd"],
        leverage=policy["requested_leverage"],
        holding_hours=policy["holding_hours"],
    )
    slip = preview["slippage"].get("slippage_bps")
    funding = preview["funding"].get("annualized_funding")
    execution_score = preview.get("execution_score")

    checks = [
        _check(
            "leverage",
            policy["requested_leverage"] <= policy["max_leverage"],
            "Requested leverage must remain inside the client policy.",
            f"{policy['requested_leverage']:g}x",
            f"{policy['max_leverage']:g}x",
        ),
        _check(
            "fresh_data",
            not policy["require_fresh"] or not preview["stale"],
            "Fresh market state is required when require_fresh is enabled.",
            "stale" if preview["stale"] else "fresh",
            "fresh",
        ),
        _check(
            "execution_confidence",
            not policy["reject_low_confidence"] or not preview["low_confidence"],
            "Low-confidence routing is rejected when the policy requires verified inputs.",
            "low" if preview["low_confidence"] else "normal",
            "normal",
        ),
        _check(
            "execution_score",
            execution_score is not None and execution_score >= policy["min_execution_score"],
            "Execution quality must meet the configured floor.",
            "unknown" if execution_score is None else f"{execution_score:.1f}",
            f">={policy['min_execution_score']:.1f}",
        ),
        _check(
            "slippage",
            slip is not None and not preview["slippage"]["beyond_book"] and slip <= policy["max_slippage_bps"],
            "The modeled clip must fit the visible book and slippage budget.",
            "unknown" if slip is None else f"{slip:.2f} bps",
            f"<={policy['max_slippage_bps']:.2f} bps",
        ),
        _check(
            "funding",
            funding is not None and abs(funding) <= policy["max_abs_annualized_funding"],
            "Absolute annualized funding must remain inside the policy.",
            "unknown" if funding is None else f"{funding:.4f}",
            f"<={policy['max_abs_annualized_funding']:.4f}",
        ),
        _check(
            "position_cap",
            sizing["proposed_notional_usd"] <= sizing["position_cap_usd"],
            "Proposed notional cannot exceed the configured equity allocation.",
            _money(sizing["proposed_notional_usd"]),
            _money(sizing["position_cap_usd"]),
        ),
    ]
    blocking = [c["name"] + ": " + c["reason"] for c in checks if not c["passed"]]
    approved = not blocking
    now = datetime.now(timezone.utc)
    fingerprint = "|".join(
        [row["market_id"], side, str(sizing["proposed_notional_usd"]), now.isoformat()]
    )
    plan_id = "plan_" + sha256(fingerprint.encode()).hexdigest()[:16]
    max_age = max(120.0, float(row.get("age_seconds") or 0) * 2.0)

    return {
        "plan_id": plan_id,
        "created_at": now,
        "market_id": row["market_id"],
        "side": side,
        "status": "approved_for_handoff" if approved else "rejected_by_policy",
        "approved": approved,
        "sizing": sizing,
        "preview": preview,
        "checks": checks,
        "blocking_reasons": blocking,
        "warnings": list(dict.fromkeys(preview["warnings"])),
        "monitor": {
            "market_id": row["market_id"],
            "target_notional_usd": sizing["proposed_notional_usd"],
            "max_loss_usd": round(policy["account_equity_usd"] * policy["risk_budget_pct"], 2),
            "max_data_age_seconds": round(max_age, 1),
            "max_slippage_bps": policy["max_slippage_bps"],
            "max_abs_annualized_funding": policy["max_abs_annualized_funding"],
            "reevaluate_on": [
                "position_fill",
                "funding_threshold_crossed",
                "data_stale",
                "risk_budget_breached",
                "target_drift",
            ],
        },
        "execution": {
            "enabled": False,
            "handoff": "venue_deep_link" if preview.get("trade_url") else "none",
            "trade_url": preview.get("trade_url"),
            "reason": "Phase 1 produces an auditable plan only; no credential or order path is active.",
        },
    }
