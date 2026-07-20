"""Model-provider abstraction with budget accounting.

One narrow interface — `complete_json` — because everything the Launchpad asks a
model for is a typed object we then validate ourselves. Nothing here can trade,
read a credential, or reach the network beyond the provider endpoint.

The provider is optional. With no API key configured, `available()` is False and
callers fall back to deterministic behaviour rather than failing: the whole
create → routes → test flow stays exercisable in development and in CI.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Optional

from sqlmodel import Session, select

from ..config import settings
from ..models import AgentUsageRecord, StrategyAgent, utcnow

# Opus 4.8: $5 / $25 per million tokens. Used only for budget accounting and the
# cost figures shown to the user — never for billing.
_PRICE_PER_MTOK = {"input": 5.0, "output": 25.0}


class LLMUnavailable(RuntimeError):
    """No provider is configured, or the budget for this agent is spent."""


class LLMError(RuntimeError):
    """The provider was reached but could not produce a usable answer."""


@dataclass
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    duration_ms: int
    model: str

    @property
    def cost_usd(self) -> float:
        return (
            self.input_tokens * _PRICE_PER_MTOK["input"]
            + self.output_tokens * _PRICE_PER_MTOK["output"]
        ) / 1_000_000


def available() -> bool:
    return bool(settings.llm_api_key)


def spend_for_agent(session: Session, agent_id: int) -> float:
    records = session.exec(
        select(AgentUsageRecord.cost_usd).where(AgentUsageRecord.agent_id == agent_id)
    ).all()
    return float(sum(records))


def _client():
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover - depends on deployment
        raise LLMUnavailable("the anthropic SDK is not installed") from exc
    return anthropic.Anthropic(api_key=settings.llm_api_key)


def complete(
    session: Session,
    agent: StrategyAgent,
    *,
    system: str,
    user: str,
    operation: str,
    max_tokens: int = 16000,
    effort: str = "high",
) -> Completion:
    """One model call, budget-checked and recorded.

    The budget is enforced *before* the call, so a runaway loop costs at most one
    extra request rather than discovering the overrun after spending it.
    """
    if not available():
        raise LLMUnavailable("no model provider is configured on this deployment")

    budget = settings.llm_agent_budget_usd
    if budget > 0:
        spent = spend_for_agent(session, agent.id)
        if spent >= budget:
            session.add(AgentUsageRecord(
                agent_id=agent.id, owner_address=agent.owner_address, operation=operation,
                provider="anthropic", model=settings.llm_model, outcome="budget_exceeded",
            ))
            session.commit()
            raise LLMUnavailable(
                f"this agent has used its ${budget:.2f} model budget (${spent:.2f} spent)"
            )

    started = time.monotonic()
    try:
        # Streaming, because adaptive thinking on a large max_tokens can run long
        # enough to trip the SDK's non-streaming timeout guard.
        with _client().messages.stream(
            model=settings.llm_model,
            max_tokens=max_tokens,
            system=system,
            thinking={"type": "adaptive"},
            output_config={"effort": effort},
            messages=[{"role": "user", "content": user}],
        ) as stream:
            message = stream.get_final_message()
    except Exception as exc:  # noqa: BLE001
        session.add(AgentUsageRecord(
            agent_id=agent.id, owner_address=agent.owner_address, operation=operation,
            provider="anthropic", model=settings.llm_model, outcome="error",
            duration_ms=int((time.monotonic() - started) * 1000),
        ))
        session.commit()
        raise LLMError(f"model request failed: {type(exc).__name__}") from exc

    duration_ms = int((time.monotonic() - started) * 1000)

    # A refusal is a successful HTTP response with no usable content; reading
    # content[0] first would raise IndexError and hide the real reason.
    if message.stop_reason == "refusal":
        session.add(AgentUsageRecord(
            agent_id=agent.id, owner_address=agent.owner_address, operation=operation,
            provider="anthropic", model=message.model, outcome="error", duration_ms=duration_ms,
        ))
        session.commit()
        raise LLMError("the model declined this request")

    text = "".join(block.text for block in message.content if block.type == "text")
    completion = Completion(
        text=text,
        input_tokens=message.usage.input_tokens,
        output_tokens=message.usage.output_tokens,
        duration_ms=duration_ms,
        model=message.model,
    )
    session.add(AgentUsageRecord(
        agent_id=agent.id, owner_address=agent.owner_address, operation=operation,
        provider="anthropic", model=completion.model,
        input_tokens=completion.input_tokens, output_tokens=completion.output_tokens,
        cost_usd=completion.cost_usd, duration_ms=duration_ms, outcome="success",
    ))
    session.commit()
    return completion


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> Any:
    """Pull a JSON value out of a model response.

    Structured outputs would be preferable, but StrategySpec's condition groups
    are recursive and the structured-output schema dialect does not support
    recursion — so the model returns JSON as text and we validate it ourselves.
    """
    candidate = text.strip()
    fenced = _FENCE.search(candidate)
    if fenced:
        candidate = fenced.group(1).strip()
    else:
        # Fall back to the outermost brace pair, tolerating surrounding prose.
        start, end = candidate.find("{"), candidate.rfind("}")
        if start != -1 and end > start:
            candidate = candidate[start : end + 1]
    try:
        return json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise LLMError(f"model did not return valid JSON: {exc.msg}") from exc
