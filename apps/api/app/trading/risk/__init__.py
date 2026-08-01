"""Live-domain risk assembly (Plan 3 Task 2).

The shared, dependency-light order-risk evaluator lives in
``purp_trading_core.evaluator``; it is pure and knows nothing about the database.
This package is the API-side seam that turns authoritative live-domain rows
(:class:`~app.trading.models.live_agent.LiveAgent`, the execution ledger, and
reconciliation incidents) into the evaluator's :class:`~purp_trading_core.evaluator.RiskInput`.
"""
from __future__ import annotations

from app.trading.risk.context_adapter import EffectiveLimits, build_risk_input

__all__ = ["EffectiveLimits", "build_risk_input"]
