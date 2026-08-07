"""Live-domain risk assembly + authoritative risk-decision engine.

Two layers coexist here:

* The Plan 3 seam (:mod:`app.trading.risk.context_adapter`) that turns
  authoritative live-domain rows into the dependency-light
  ``purp_trading_core.evaluator`` :class:`RiskInput`. Re-exported below for
  backwards compatibility.
* The Plan 7 Phase 3C authoritative risk-decision engine
  (:mod:`app.trading.risk.engine`, :mod:`app.trading.risk.codes`,
  :mod:`app.trading.risk.service`) producing ALLOW / DENY / HALT decisions with
  machine-readable reason codes, imported directly as submodules by callers.
"""
from __future__ import annotations

from app.trading.risk.context_adapter import EffectiveLimits, build_risk_input

__all__ = ["EffectiveLimits", "build_risk_input"]
