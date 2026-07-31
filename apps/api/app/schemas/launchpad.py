"""Request and response models for the Agent Launchpad API."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class AgentCreateRequest(BaseModel):
    goal_text: str = Field(min_length=1, max_length=20_000)
    name: Optional[str] = Field(default=None, max_length=120)
    controls: Optional[dict] = None
    idempotency_key: str = Field(default="", max_length=120)


class MessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=10_000)
    client_message_id: str = Field(default="", max_length=120)


class ControlsRequest(BaseModel):
    """The small set of controls §5 exposes. All optional; all upper bounds.

    These are ceilings the validator enforces against every proposed route — the
    model cannot raise them, and a route exceeding one is marked invalid.
    """

    risk_level: Optional[Literal["conservative", "balanced", "aggressive"]] = None
    trade_frequency: Optional[Literal["low", "medium", "high"]] = None
    max_leverage: Optional[float] = Field(default=None, ge=1.0, le=10.0)
    per_trade_fraction: Optional[float] = Field(default=None, gt=0.0, le=0.5)
    max_daily_loss_pct: Optional[float] = Field(default=None, gt=0.0, le=0.25)
    max_drawdown_pct: Optional[float] = Field(default=None, gt=0.0, le=0.5)
    direction: Optional[Literal["long_only", "short_only", "long_short"]] = None
    venues: Optional[list[Literal["hyperliquid", "lighter"]]] = None
    use_wallet_signals: Optional[bool] = None
    use_market_signals: Optional[bool] = None
    use_news: Optional[bool] = None
    consult_other_agents: Optional[bool] = None
    require_trade_approval: Optional[bool] = None
    mode: Optional[Literal["paper", "live"]] = None


class SourceCreateRequest(BaseModel):
    source_type: Literal["text", "csv", "json", "url", "wallet", "market"]
    value: str = Field(min_length=1, max_length=2_000_000)
    title: str = Field(default="", max_length=300)
    venue_slug: Literal["hyperliquid", "lighter"] = "hyperliquid"


class RouteGenerateRequest(BaseModel):
    count: int = Field(default=3, ge=1, le=5)
    instruction: Optional[str] = Field(default=None, max_length=2000)


class RouteReviseRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=2000)


class RouteTestRequest(BaseModel):
    # Historical backtesting only; forward simulation was removed (Plan 1).
    test_type: Literal["historical", "replay"] = "historical"


class ConversationMessageOut(BaseModel):
    id: int
    agent_id: int
    role: str
    content: str
    action: str = ""
    action_ref: str = ""
    created_at: datetime


class SourceOut(BaseModel):
    id: int
    agent_id: int
    source_type: str
    provider: str
    title: str
    canonical_url: str
    retrieved_at: datetime
    published_at: Optional[datetime]
    content_hash: str
    parse_status: str
    parse_error: str
    freshness_status: str
    byte_size: int
    excerpt: str
    normalized: dict
    created_at: datetime


class RouteTestOut(BaseModel):
    id: int
    agent_id: int
    route_version_id: int
    test_type: str
    status: str
    error: str = ""
    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    net_return_pct: Optional[float] = None
    gross_return_pct: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    risk_adjusted_return: Optional[float] = None
    trade_count: int = 0
    win_rate: Optional[float] = None
    fees_usd: float = 0.0
    funding_usd: float = 0.0
    slippage_usd: float = 0.0
    data_coverage: float = 0.0
    test_confidence: float = 0.0
    cost_model: str = ""
    failure_cases: list[str] = Field(default_factory=list)
    equity_curve: list[dict] = Field(default_factory=list)
    trades: list[dict] = Field(default_factory=list)
    created_at: datetime
    finished_at: Optional[datetime] = None


class RouteOut(BaseModel):
    id: int
    agent_id: int
    label: str
    thesis: str
    status: str
    derivation: str
    version_id: Optional[int]
    version: int
    spec_hash: str
    validation_status: str
    validation: dict
    unsupported: list[str]
    change_summary: str
    approved_at: Optional[datetime]
    spec: dict
    tests: list[RouteTestOut] = Field(default_factory=list)
    created_at: datetime


class AgentSummaryOut(BaseModel):
    id: int
    name: str
    status: str
    status_reason: str = ""
    goal_text: str
    goal_summary: str = ""
    route_count: int = 0
    created_at: datetime
    updated_at: datetime


class ExploreAgentOut(BaseModel):
    """Public, read-only launch row for a running community agent.

    This is intentionally a market-style summary rather than the private
    workspace payload: it exposes performance and the strategy's public face,
    never conversation history, sources, controls, or a full owner address.
    """

    id: int
    deployment_id: int
    name: str
    description: str = ""
    status: str
    mode: str
    owner_label: str
    markets: list[str] = Field(default_factory=list)
    strategy: str = ""
    risk_tier: str = ""
    cadence: str = ""
    equity_usd: float
    net_return_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    trade_count: int = 0
    win_rate: Optional[float] = None
    open_positions: int = 0
    current_side: str = "flat"
    last_trade_at: Optional[datetime] = None
    last_run_at: Optional[datetime] = None
    created_at: datetime


class AgentDetailOut(AgentSummaryOut):
    profile: Optional[dict] = None
    routes: list[RouteOut] = Field(default_factory=list)
    sources: list[SourceOut] = Field(default_factory=list)
    # Surfaced so the UI can say plainly that routes are generic templates
    # rather than a tailored interpretation.
    model_provider_available: bool = False
    model_spend_usd: float = 0.0
    model_budget_usd: float = 0.0


# ---- Phase 6: runtime, decisions and evidence -------------------------------


class DeploymentCreateRequest(BaseModel):
    # Paper is the default. Shadow runs the full live path and stops before
    # submitting, recording what would have been sent; live additionally requires
    # every readiness gate, including a shadow history.
    mode: Literal["paper", "shadow", "live"] = "paper"
    starting_equity_usd: float = Field(default=10_000.0, gt=0, le=10_000_000)
    trading_account_id: Optional[int] = None
    idempotency_key: str = Field(default="", max_length=120)


class PositionOut(BaseModel):
    symbol: str
    side: str
    size_usd: float
    entry_price: float
    mark_price: Optional[float] = None
    unrealized_pnl_usd: float = 0.0
    opened_at: Optional[datetime] = None
    paper: bool = True
    status: str = "open"


class MetricsOut(BaseModel):
    equity_usd: float
    net_return_pct: float
    max_drawdown_pct: float
    open_positions: int
    gross_exposure_usd: float
    trade_count: int
    win_rate: Optional[float] = None
    fees_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    unrealized_pnl_usd: float = 0.0
    timestamp: datetime


class DeploymentOut(BaseModel):
    id: int
    agent_id: int
    route_version_id: int
    spec_hash: str
    mode: str
    status: str
    status_reason: str = ""
    starting_equity_usd: float
    equity_usd: float
    peak_equity_usd: float
    evaluation_interval_seconds: int
    last_run_at: Optional[datetime] = None
    next_run_at: Optional[datetime] = None
    consecutive_errors: int = 0
    created_at: datetime
    stopped_at: Optional[datetime] = None
    open_positions: list[PositionOut] = Field(default_factory=list)
    metrics: Optional[MetricsOut] = None


class RunOut(BaseModel):
    id: int
    deployment_id: int
    agent_id: int
    trigger: str
    status: str
    skip_reason: str = ""
    error: str = ""
    markets_evaluated: int = 0
    decisions_made: int = 0
    duration_ms: int = 0
    started_at: datetime
    finished_at: Optional[datetime] = None


class DecisionOut(BaseModel):
    id: int
    run_id: int
    deployment_id: int
    agent_id: int
    symbol: str
    proposed_action: str
    final_action: str
    side: str = ""
    rationale: str = ""
    triggered_rules: list[str] = Field(default_factory=list)
    calculations: dict = Field(default_factory=dict)
    risk_checks: list[dict] = Field(default_factory=list)
    rejection_reason: str = ""
    proposed_size_usd: float = 0.0
    final_size_usd: float = 0.0
    price: Optional[float] = None
    fill_price: Optional[float] = None
    fees_usd: float = 0.0
    slippage_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    portfolio_after: dict = Field(default_factory=dict)
    paper: bool = True
    created_at: datetime


class DecisionEvidenceOut(BaseModel):
    decision: dict
    triggered_rules: list[str] = Field(default_factory=list)
    calculations: dict = Field(default_factory=dict)
    risk_checks: list[dict] = Field(default_factory=list)
    portfolio_after: dict = Field(default_factory=dict)
    sources: list[dict] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


class ActivityOut(BaseModel):
    id: int
    agent_id: int
    deployment_id: Optional[int] = None
    decision_id: Optional[int] = None
    kind: str
    summary: str
    severity: str
    detail: dict = Field(default_factory=dict)
    created_at: datetime


class AlertOut(BaseModel):
    id: int
    agent_id: int
    deployment_id: Optional[int] = None
    alert_type: str
    severity: str
    message: str
    detail: dict = Field(default_factory=dict)
    acknowledged_at: Optional[datetime] = None
    created_at: datetime


class ExplainOut(BaseModel):
    decision_id: int
    explanation: str
    grounded_in: int
    # "deterministic" means it was assembled from the record without a model.
    source: Literal["deterministic", "model"]


# ---- Phase 6: agent network -------------------------------------------------


class NetworkMessageRequest(BaseModel):
    """One outbound agent message.

    `recipient_agent_id` may be omitted only for broadcast types; the service
    rejects anything else without a recipient rather than quietly widening it.
    """

    recipient_agent_id: Optional[int] = None
    message_type: str
    symbol: str = ""
    body: str = ""
    payload: dict = Field(default_factory=dict)
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    evidence: list[dict] = Field(default_factory=list)
    ttl_seconds: Optional[int] = Field(default=None, ge=1)
    in_reply_to_id: Optional[int] = None


class NetworkMessageOut(BaseModel):
    id: int
    sender_agent_id: int
    sender_name: str = ""
    recipient_agent_id: Optional[int] = None
    message_type: str
    symbol: str
    body: str
    payload: dict = Field(default_factory=dict)
    confidence: Optional[float] = None
    evidence: list[dict] = Field(default_factory=list)
    in_reply_to_id: Optional[int] = None
    status: str
    # The recipient's own verdict, never the sender's claim about itself.
    trust_status: str
    direction: Literal["inbound", "outbound"]
    expired: bool
    sent_at: datetime
    expires_at: datetime
    responded_at: Optional[datetime] = None


class NetworkPermissionRequest(BaseModel):
    """Grant or revoke another agent's ability to send to this one."""

    # Omitted means "any agent" — how an owner opens an agent up as a public
    # signal provider without enumerating peers.
    counterparty_agent_id: Optional[int] = None
    allow: bool = True
    allowed_types: list[str] = Field(default_factory=list)
    max_messages_per_hour: int = Field(default=60, ge=0)
    note: str = ""


class NetworkPermissionOut(BaseModel):
    id: int
    agent_id: int
    counterparty_agent_id: Optional[int] = None
    counterparty_name: str = ""
    allow: bool
    allowed_types: list[str] = Field(default_factory=list)
    max_messages_per_hour: int
    note: str = ""
    created_at: datetime
    updated_at: datetime


class SubscriptionRequest(BaseModel):
    publisher_agent_id: int
    symbol: str = ""
    message_types: list[str] = Field(default_factory=list)
    active: bool = True


class SubscriptionOut(BaseModel):
    id: int
    subscriber_agent_id: int
    publisher_agent_id: int
    publisher_name: str = ""
    symbol: str
    message_types: list[str] = Field(default_factory=list)
    active: bool
    created_at: datetime
