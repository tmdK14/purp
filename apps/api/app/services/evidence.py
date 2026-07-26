"""Assemble a decision's evidence, and explain it in plain language.

Two rules shape this module.

**The explanation may only use what was recorded.** `explain_decision` builds a
factual account from the decision row and its sources, and hands the model that
account and nothing else. It cannot reach the database, the strategy, or the
market — so it cannot invent a reason that was not in the record. If no provider
is configured, the deterministic summary is returned instead, which is a
slightly drier version of the same facts rather than a degraded one.

**"Thinking" is an evidence-backed summary, not private reasoning** (§2). What
is exposed here is: the rules that fired, the values they fired on, the risk
checks and their outcomes, and the sources with their ages. No chain of thought.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Session, select

from ..models import AgentDecision, AgentSource, DecisionSource, StrategyAgent
from . import llm

EXPLAIN_SYSTEM = """\
You explain a single trading decision made by an automated agent, to the person \
who owns it.

You are given a factual record: the rules that fired, the values they were \
evaluated against, the deterministic risk checks, and the data the decision \
rested on. Explain what happened and why, in two or three plain sentences.

Rules you must follow:
* Use ONLY the facts in the record. Do not add market commentary, predictions, \
  or reasons that are not present.
* If the decision was a rejection or a no-trade, say plainly what stopped it.
* Do not speculate about whether the decision was correct or profitable.
* Never describe your own reasoning process; describe the agent's evidence.
* Write for someone who is not reading the JSON. No field names, no code.
"""


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _freshness(age_seconds: Optional[float], limit: Optional[float] = None) -> str:
    if age_seconds is None:
        return "unknown"
    if limit is not None and age_seconds > limit:
        return "stale"
    if age_seconds <= 3600:
        return "fresh"
    if age_seconds <= 86400:
        return "aging"
    return "stale"


def decision_evidence(session: Session, decision: AgentDecision) -> dict:
    """Everything behind one decision, shaped for the evidence window."""
    links = session.exec(
        select(DecisionSource)
        .where(DecisionSource.decision_id == decision.id)
        .order_by(DecisionSource.role)
    ).all()

    sources: list[dict] = []
    for link in links:
        attached = session.get(AgentSource, link.source_id) if link.source_id else None
        sources.append({
            "id": link.id,
            "source_id": link.source_id,
            "role": link.role,
            "influence": link.influence,
            "origin": link.origin,
            "extracted_fact": link.extracted_fact,
            "observed_value": link.observed_value,
            "observed_at": link.observed_at,
            "age_seconds": link.age_seconds,
            "freshness": _freshness(link.age_seconds),
            # A live observation has no clickable URL; an attached source does.
            "canonical_url": link.canonical_url or (attached.canonical_url if attached else ""),
            "title": attached.title if attached else link.extracted_fact,
            "provider": attached.provider if attached else link.origin,
        })

    risk_checks = json.loads(decision.risk_checks_json or "[]")
    conflicts = _detect_conflicts(sources, risk_checks, decision)

    return {
        "decision": {
            "id": decision.id,
            "symbol": decision.symbol,
            "proposed_action": decision.proposed_action,
            "final_action": decision.final_action,
            "side": decision.side,
            "rationale": decision.rationale,
            "rejection_reason": decision.rejection_reason,
            "proposed_size_usd": decision.proposed_size_usd,
            "final_size_usd": decision.final_size_usd,
            "price": decision.price,
            "fill_price": decision.fill_price,
            "fees_usd": decision.fees_usd,
            "slippage_usd": decision.slippage_usd,
            "realized_pnl_usd": decision.realized_pnl_usd,
            "paper": decision.paper,
            "created_at": decision.created_at,
        },
        "triggered_rules": json.loads(decision.triggered_rules_json or "[]"),
        "calculations": json.loads(decision.calculations_json or "{}"),
        "risk_checks": risk_checks,
        "portfolio_after": json.loads(decision.portfolio_after_json or "{}"),
        "sources": sources,
        "conflicts": conflicts,
    }


def _detect_conflicts(sources: list[dict], risk_checks: list[dict], decision: AgentDecision) -> list[str]:
    """Surface tensions the user should see rather than have to spot."""
    conflicts: list[str] = []
    stale = [s for s in sources if s["freshness"] == "stale"]
    if stale:
        names = ", ".join(sorted({s["extracted_fact"] for s in stale}))
        conflicts.append(f"Some evidence was stale at decision time: {names}.")
    contradicting = [s for s in sources if s["influence"] == "contradicting"]
    if contradicting:
        conflicts.append(
            "Some evidence pointed the other way: "
            + ", ".join(s["extracted_fact"] for s in contradicting)
            + "."
        )
    failed = [c for c in risk_checks if not c.get("passed")]
    if failed and decision.final_action == "executed":
        conflicts.append(
            "A risk check did not pass but the trade proceeded — this should not happen; "
            "please report it."
        )
    if decision.final_size_usd and decision.proposed_size_usd:
        if decision.final_size_usd < decision.proposed_size_usd * 0.999:
            conflicts.append(
                f"Position size was reduced from ${decision.proposed_size_usd:,.0f} to "
                f"${decision.final_size_usd:,.0f} to stay inside the risk limits."
            )
    return conflicts


def factual_summary(evidence: dict) -> str:
    """A deterministic account of the decision, in plain sentences.

    This is both the no-provider fallback and the exact material the model is
    given — so the explained version can be richer in wording but never in
    substance.
    """
    decision = evidence["decision"]
    symbol = decision["symbol"] or "the market"
    lines: list[str] = []

    if decision["final_action"] == "executed" and decision["proposed_action"] == "entry":
        lines.append(
            f"Opened a {decision['side']} position in {symbol} at "
            f"{decision['fill_price']:,.2f}, sized ${decision['final_size_usd']:,.0f}."
        )
    elif decision["final_action"] == "executed" and decision["proposed_action"] == "exit":
        lines.append(
            f"Closed the {decision['side']} position in {symbol} at "
            f"{decision['fill_price']:,.2f}, realising ${decision['realized_pnl_usd']:,.2f}."
        )
    elif decision["final_action"] == "rejected":
        lines.append(
            f"An entry in {symbol} was proposed and refused: {decision['rejection_reason']}."
        )
    else:
        lines.append(f"No trade was made in {symbol}: {decision['rejection_reason']}.")

    rules = evidence["triggered_rules"]
    if rules:
        lines.append("Conditions that held: " + "; ".join(rules[:6]) + ".")

    values = evidence["calculations"]
    if values:
        rendered = ", ".join(
            f"{name} = {value:.6g}" if isinstance(value, (int, float)) else f"{name} = {value}"
            for name, value in list(values.items())[:6]
            if value is not None
        )
        if rendered:
            lines.append(f"Values at that moment: {rendered}.")

    failed = [c for c in evidence["risk_checks"] if not c.get("passed")]
    if failed:
        lines.append(
            "Risk checks that did not pass: "
            + "; ".join(f"{c['name']} ({c.get('detail', '')})" for c in failed)
            + "."
        )

    sources = evidence["sources"]
    if sources:
        lines.append(
            f"Based on {len(sources)} observation(s): "
            + "; ".join(f"{s['extracted_fact']} = {s['observed_value']}" for s in sources[:5])
            + "."
        )

    for conflict in evidence["conflicts"]:
        lines.append(conflict)

    return " ".join(lines)


def explain_decision(session: Session, agent: StrategyAgent, decision: AgentDecision) -> dict:
    """Plain-language explanation, grounded strictly in the recorded evidence."""
    evidence = decision_evidence(session, decision)
    summary = factual_summary(evidence)

    if not llm.available():
        return {
            "decision_id": decision.id,
            "explanation": summary,
            "grounded_in": len(evidence["sources"]),
            "source": "deterministic",
        }

    try:
        completion = llm.complete(
            session, agent,
            system=EXPLAIN_SYSTEM,
            # Only the record is passed. The model has no other input, so it has
            # nothing to invent a reason from.
            user=(
                "Here is the complete record of one decision. Explain it.\n\n"
                f"{json.dumps(evidence, indent=2, default=str)}"
            ),
            operation="explain",
            max_tokens=2000,
            effort="low",
        )
        text = completion.text.strip()
    except (llm.LLMUnavailable, llm.LLMError):
        return {
            "decision_id": decision.id,
            "explanation": summary,
            "grounded_in": len(evidence["sources"]),
            "source": "deterministic",
        }

    return {
        "decision_id": decision.id,
        "explanation": text or summary,
        "grounded_in": len(evidence["sources"]),
        "source": "model",
    }
