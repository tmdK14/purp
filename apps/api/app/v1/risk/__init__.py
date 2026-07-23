"""V1 risk evaluation.

This package owns the batched read that gathers everything the risk rules need
to decide on a single trade intent, and (in later tasks) the pure rules, the
engine that orders them, and the risk-state transitions. The context loader is
deliberately the only place that touches the database on the decision path: the
rules built on top of it are pure functions of the :class:`RiskContext` it
returns, so a decision is reproducible from the context it saw.
"""
from .codes import RiskRejectionCode
from .context import RiskContext, book_quote_snapshot, load_risk_context
from .engine import (
    DuplicateDecisionError,
    RiskEvaluation,
    evaluate,
    persist_decision,
)
from .rules import PASS, RULES, IntentPlan, Rule, RuleResult

__all__ = [
    "RiskContext",
    "book_quote_snapshot",
    "load_risk_context",
    "RiskRejectionCode",
    "IntentPlan",
    "RuleResult",
    "Rule",
    "PASS",
    "RULES",
    "RiskEvaluation",
    "DuplicateDecisionError",
    "evaluate",
    "persist_decision",
]
