export interface MarketRow {
  rank: number;
  market_id: string;
  db_id: number;
  symbol: string;
  venue: string;
  venue_slug: string;
  venue_type: string;
  base_asset: string;
  quote_asset: string;
  quality_score: number | null;
  interest_score: number | null;
  price: number | null;
  price_change_24h: number | null;
  volume_24h: number | null;
  open_interest: number | null;
  open_interest_usd: number | null;
  oi_change_pct: number | null;
  funding_rate: number | null;
  annualized_funding: number | null;
  spread_bps: number | null;
  basis_bps: number | null;
  age_seconds: number | null;
  stale: boolean;
  status_tags: string[];
  reason: string;
}

export interface MarketDetail {
  db_id: number;
  market_id: string;
  symbol: string;
  venue: string;
  venue_slug: string;
  base_asset: string;
  quote_asset: string;
  contract_type: string;
  quality_score: number | null;
  interest_score: number | null;
  explanation: string;
  status_tags: string[];
  latest_snapshot: Record<string, unknown> | null;
  latest_orderbook: Record<string, unknown> | null;
  latest_scores: Record<string, unknown> | null;
}

export interface MetricPill {
  label: string;
  value: string;
}

export interface Opportunity {
  rank: number;
  market_id: string;
  symbol: string;
  base_asset: string;
  venue: string;
  venue_slug: string;
  asset_class: string;
  price: number | null;
  price_change_24h: number | null;
  price_change_window: number | null;
  volume_24h: number | null;
  open_interest_usd: number | null;
  oi_change_pct: number | null;
  funding_rate: number | null;
  annualized_funding: number | null;
  spread_bps: number | null;
  quality_score: number | null;
  interest_score: number | null;
  risk_score: number | null;
  age_seconds: number | null;
  stale: boolean;
  risk_level: string;
  main_reason: string;
  risk_summary: string;
  metric_pills: MetricPill[];
  tags: string[];
}

export interface Regime {
  markets_scanned: number;
  hot: number;
  crowded_longs: number;
  crowded_shorts: number;
  thin_liquidity: number;
  oi_expansion: number;
}

export interface Venue {
  id: number;
  name: string;
  slug: string;
  type: string;
  is_active: boolean;
}

export interface SeriesPoint {
  timestamp: string;
  value: number | null;
}

// ---- V2: trade routing / venue comparison --------------------------------
export interface VenueExecutionOption {
  rank: number;
  market_id: string;
  venue: string;
  venue_slug: string;
  symbol: string;
  execution_score: number | null;
  quality_score: number | null;
  interest_score: number | null;
  spread_bps: number | null;
  funding_rate: number | null;
  annualized_funding: number | null;
  open_interest_usd: number | null;
  volume_24h: number | null;
  basis_bps: number | null;
  risk_level: string;
  stale: boolean;
  low_confidence: boolean;
  confidence_note: string;
  trade_url: string | null;
  is_deep_link: boolean;
  reason: string;
}

export interface VenueComparison {
  base_asset: string;
  selected_market_id: string | null;
  best_market_id: string | null;
  best_venue: string | null;
  summary: string;
  venues: VenueExecutionOption[];
}

export interface AssetVenues {
  base_asset: string;
  venue_count: number;
  venues: VenueExecutionOption[];
}

export interface ExecutionPreview {
  market_id: string;
  symbol: string;
  venue: string;
  execution_score: number | null;
  risk_level: string;
  stale: boolean;
  low_confidence: boolean;
  confidence_note: string;
  estimated_slippage_note: string;
  funding_note: string;
  liquidity_note: string;
  crowding_note: string;
  warnings: string[];
  trade_url: string | null;
  is_deep_link: boolean;
}

// ---- V3: order-intent preview (estimate only — no order placed) ----------
export interface OrderPreviewRequest {
  side: "long" | "short";
  size_usd?: number;
  size_base?: number;
  leverage?: number;
  holding_hours?: number;
}

export interface SlippageEstimate {
  slippage_bps: number | null;
  slippage_usd: number | null;
  beyond_book: boolean;
  basis: string;
}

export interface FundingEstimate {
  cost_usd: number | null;
  annualized_funding: number | null;
  holding_hours: number;
  basis: string;
}

export interface LiquidationEstimate {
  liquidation_price: number | null;
  distance_pct: number | null;
  basis: string;
}

export interface OpenInterestContext {
  notional_vs_oi_pct: number | null;
  basis: string;
}

export interface OrderPreview {
  market_id: string;
  symbol: string;
  venue: string;
  side: "long" | "short";
  leverage: number;
  holding_hours: number;
  reference_price: number | null;
  notional_usd: number;
  base_size: number | null;
  margin_required_usd: number;
  estimated_entry_price: number | null;
  slippage: SlippageEstimate;
  funding: FundingEstimate;
  liquidation: LiquidationEstimate;
  open_interest_context: OpenInterestContext;
  execution_score: number | null;
  risk_level: string;
  stale: boolean;
  low_confidence: boolean;
  confidence_note: string;
  warnings: string[];
  disclaimer: string;
  trade_url: string | null;
  is_deep_link: boolean;
}

export interface MarketFilters {
  venue?: string;
  asset?: string;
  min_quality?: number;
  min_interest?: number;
  market_type?: string;
  hide_dead?: boolean;
  sort_by?: string;
  // Selected status tags; applied client-side (a market matches if it has any
  // of the selected tags). Not sent to the API.
  tags?: string[];
}

export interface StrategyMarketplace {
  strategy_id: number;
  slug: string;
  name: string;
  description: string;
  status: "paper" | "guarded_live" | "paused" | "closed";
  paper: boolean;
  risk_tier: string;
  coin: string;
  track_days: number;
  observations: number;
  nav: number | null;
  return_pct: number;
  gross_return_pct: number;
  hold_return_pct: number;
  vs_hold_pct: number;
  max_drawdown_pct: number;
  turnover: number;
  current_allocation: number;
  effective_voices: number;
  min_effective_voices: number;
  contributing_wallets: number;
  independent_clusters: number;
  confidence_low: number;
  confidence_high: number;
  data_coverage: number;
  visibility_confidence: number;
  signal_age_seconds: number | null;
  expected_cost_bps: number;
  signal_reason: string;
  model_version: string;
  fees: {
    management_fee_bps_annual: number;
    performance_fee_bps: number;
    execution_fee_bps: number;
    accrued_usd: number;
    accrued_by_type: Record<string, number>;
  };
  modeled_costs: {
    funding_usd: number;
    execution_usd: number;
    total_usd: number;
  };
  minimum_allocation_usd: number;
  capacity_usd: number | null;
  featured: boolean;
  disclaimer: string;
}

export interface StrategyHistoryPoint {
  timestamp: string;
  price: number;
  raw_verdict: number;
  target_allocation: number;
  effective_voices: number;
  contributing_wallets: number;
  independent_clusters: number;
  confidence_low: number;
  confidence_high: number;
  data_coverage: number;
  visibility_confidence: number;
  signal_age_seconds: number | null;
  expected_cost_bps: number;
  signal_reason: string;
  model_version: string;
  nav: number;
  gross_nav: number;
  hold_nav: number;
  turnover: number;
  funding_cost_usd: number;
  execution_cost_usd: number;
}

export interface StrategyDriver {
  wallet_id: number;
  address: string;
  label: string;
  side: "long" | "short";
  notional_usd: number;
  account_value_usd: number;
  conviction: number;
  skill_score: number;
  copyability_score: number;
  score_confidence: number;
  visibility_confidence: number;
  leverage_safety: number;
  cluster_id: string;
}

export type TradeAction = "open" | "add" | "trim" | "flip" | "close";

export interface StrategyTrade {
  timestamp: string;
  action: TradeAction;
  side: "buy" | "sell";
  price: number;
  delta_allocation: number;
  from_allocation: number;
  to_allocation: number;
  notional_usd: number;
  nav: number;
  entry_price: number | null;
  realized_pnl_usd: number;
  execution_cost_usd: number;
  effective_voices: number;
  contributing_wallets: number;
}

export interface StrategyDetail {
  strategy: StrategyMarketplace;
  history: StrategyHistoryPoint[];
  trades: StrategyTrade[];
  drivers: StrategyDriver[];
}

export interface CandlePoint {
  timestamp: string;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface StrategyCandles {
  coin: string;
  interval: string;
  source: "hyperliquid" | "snapshot";
  candles: CandlePoint[];
}

export interface AuthNonce { nonce: string; message: string; expires_at: string }
export interface AuthSession { token: string; address: string; scopes: string[]; expires_at: string }
export interface TradingAccount {
  id: number; name: string; venue_slug: "hyperliquid" | "lighter"; owner_address: string;
  agent_address: string; key_ref: string; venue_account_index: number | null;
  venue_api_key_index: number | null; status: string; kill_switch: boolean;
  max_notional_usd: number; max_leverage: number; max_daily_loss_usd: number;
  builder_address: string; builder_fee_tenths_bps: number;
  integrator_account_index: number | null; integrator_taker_fee: number; integrator_maker_fee: number;
  live_execution_enabled: boolean;
}
export interface ExecutionIntent {
  id: number; account_id: number; idempotency_key: string; plan_id: string; market_id: string;
  coin: string; side: string; notional_usd: number; base_size: number | null;
  limit_price: number | null; leverage: number; reduce_only: boolean; status: string;
  venue_order_id: string; filled_size: number; average_fill_price: number | null;
  fees_usd: number; last_synced_at: string | null; error: string; created_at: string;
}

// ---- Agent Launchpad --------------------------------------------------------

export type AgentStatus =
  | "draft" | "profiling" | "routing" | "testing" | "ready"
  | "paper" | "live" | "paused" | "failed";

export interface AgentProfile {
  id: number;
  agent_id: number;
  version: number;
  name: string;
  goal_summary: string;
  markets: string[];
  venues: string[];
  time_horizon: string;
  trading_style: string;
  risk_posture: string;
  operating_frequency: string;
  data_sources: string[];
  capabilities: string[];
  limitations: string[];
  missing_info: string[];
  controls: AgentControls;
  created_by: string;
  created_at: string;
}

export interface AgentControls {
  risk_level?: "conservative" | "balanced" | "aggressive";
  trade_frequency?: "low" | "medium" | "high";
  max_leverage?: number;
  per_trade_fraction?: number;
  max_daily_loss_pct?: number;
  max_drawdown_pct?: number;
  direction?: "long_only" | "short_only" | "long_short";
  venues?: ("hyperliquid" | "lighter")[];
  use_wallet_signals?: boolean;
  use_market_signals?: boolean;
  use_news?: boolean;
  consult_other_agents?: boolean;
  require_trade_approval?: boolean;
  mode?: "paper" | "live";
}

export interface ValidationIssue {
  code: string;
  message: string;
  severity: "error" | "warning";
  field: string;
}

export interface RouteValidation {
  status: "valid" | "approximated" | "invalid";
  issues: ValidationIssue[];
  unsupported: string[];
  approximations: string[];
  coverage: Record<string, unknown>;
  resolved_symbols: string[];
  validator_version: string;
}

/** Which method produced a result. Historical and replay numbers are NOT
 *  comparable evidence, so every surface that shows one must show this too. */
export type TestType = "historical" | "replay" | "forward_paper";

export interface RouteTest {
  id: number;
  agent_id: number;
  route_version_id: number;
  test_type: TestType;
  status: "queued" | "running" | "complete" | "failed";
  error: string;
  period_start: string | null;
  period_end: string | null;
  net_return_pct: number | null;
  gross_return_pct: number | null;
  max_drawdown_pct: number | null;
  risk_adjusted_return: number | null;
  trade_count: number;
  win_rate: number | null;
  fees_usd: number;
  funding_usd: number;
  slippage_usd: number;
  data_coverage: number;
  /** Confidence in the TEST, not in future profitability. */
  test_confidence: number;
  cost_model: string;
  failure_cases: string[];
  equity_curve: { t: string; equity: number }[];
  trades: AgentTestTrade[];
  created_at: string;
  finished_at: string | null;
}

export interface AgentTestTrade {
  symbol: string;
  side: string;
  entry_at: string;
  entry_price: number;
  exit_at: string | null;
  exit_price: number | null;
  size_usd: number;
  fees_usd: number;
  funding_usd: number;
  slippage_usd: number;
  net_pnl_usd: number;
  gross_pnl_usd: number;
  exit_reason: string;
  entry_rules: string[];
}

export interface AgentRoute {
  id: number;
  agent_id: number;
  label: string;
  thesis: string;
  status: "proposed" | "selected" | "rejected";
  derivation: string;
  version_id: number | null;
  version: number;
  spec_hash: string;
  validation_status: "valid" | "approximated" | "invalid" | "";
  validation: RouteValidation;
  unsupported: string[];
  change_summary: string;
  approved_at: string | null;
  spec: Record<string, any>;
  tests: RouteTest[];
  created_at: string;
}

export interface AgentSource {
  id: number;
  agent_id: number;
  source_type: string;
  provider: string;
  title: string;
  canonical_url: string;
  retrieved_at: string;
  published_at: string | null;
  content_hash: string;
  parse_status: "ok" | "partial" | "failed" | "unsupported";
  parse_error: string;
  freshness_status: "fresh" | "aging" | "stale" | "unknown";
  byte_size: number;
  excerpt: string;
  normalized: Record<string, unknown>;
  created_at: string;
}

export interface AgentConversationMessage {
  id: number;
  agent_id: number;
  role: "user" | "agent" | "system";
  content: string;
  action: string;
  action_ref: string;
  created_at: string;
}

export interface AgentSummary {
  id: number;
  name: string;
  status: AgentStatus;
  status_reason: string;
  goal_text: string;
  goal_summary: string;
  route_count: number;
  created_at: string;
  updated_at: string;
}

export interface ExploreAgent {
  id: number;
  deployment_id: number;
  name: string;
  description: string;
  status: "running" | "paused";
  mode: "paper" | "shadow" | "live";
  owner_label: string;
  markets: string[];
  strategy: string;
  risk_tier: string;
  cadence: string;
  equity_usd: number;
  net_return_pct: number;
  max_drawdown_pct: number;
  trade_count: number;
  win_rate: number | null;
  open_positions: number;
  current_side: string;
  last_trade_at: string | null;
  last_run_at: string | null;
  created_at: string;
}

export interface AgentDetail extends AgentSummary {
  profile: AgentProfile | null;
  routes: AgentRoute[];
  sources: AgentSource[];
  /** False means routes are generic templates, not a tailored interpretation. */
  model_provider_available: boolean;
  model_spend_usd: number;
  model_budget_usd: number;
}

// ---- Phase 6: runtime, decisions and evidence -------------------------------

export interface AgentPosition {
  symbol: string;
  side: string;
  size_usd: number;
  entry_price: number;
  mark_price: number | null;
  unrealized_pnl_usd: number;
  opened_at: string | null;
  paper: boolean;
  status: string;
}

export interface AgentMetrics {
  equity_usd: number;
  net_return_pct: number;
  max_drawdown_pct: number;
  open_positions: number;
  gross_exposure_usd: number;
  trade_count: number;
  win_rate: number | null;
  fees_usd: number;
  realized_pnl_usd: number;
  unrealized_pnl_usd: number;
  timestamp: string;
}

export type DeploymentStatus = "running" | "paused" | "killed" | "failed";

export interface AgentDeployment {
  id: number;
  agent_id: number;
  route_version_id: number;
  spec_hash: string;
  /** Paper and live results must be unmistakably distinguishable (§2). */
  // Shadow runs the full live path and stops before submitting.
  mode: "paper" | "shadow" | "live";
  status: DeploymentStatus;
  status_reason: string;
  starting_equity_usd: number;
  equity_usd: number;
  peak_equity_usd: number;
  evaluation_interval_seconds: number;
  last_run_at: string | null;
  next_run_at: string | null;
  consecutive_errors: number;
  created_at: string;
  stopped_at: string | null;
  open_positions: AgentPosition[];
  metrics: AgentMetrics | null;
}

export interface AgentRun {
  id: number;
  deployment_id: number;
  agent_id: number;
  trigger: string;
  status: "running" | "complete" | "failed" | "skipped";
  skip_reason: string;
  error: string;
  markets_evaluated: number;
  decisions_made: number;
  duration_ms: number;
  started_at: string;
  finished_at: string | null;
}

export interface RiskCheck {
  name: string;
  passed: boolean;
  detail: string;
  value: number | null;
  limit: number | null;
}

export interface AgentDecision {
  id: number;
  run_id: number;
  deployment_id: number;
  agent_id: number;
  symbol: string;
  proposed_action: string;
  /** A rejected or no-trade decision is as informative as an executed one. */
  final_action: "executed" | "rejected" | "skipped" | "no_trade";
  side: string;
  rationale: string;
  triggered_rules: string[];
  calculations: Record<string, number | null>;
  risk_checks: RiskCheck[];
  rejection_reason: string;
  proposed_size_usd: number;
  final_size_usd: number;
  price: number | null;
  fill_price: number | null;
  fees_usd: number;
  slippage_usd: number;
  realized_pnl_usd: number;
  portfolio_after: Record<string, unknown>;
  paper: boolean;
  created_at: string;
}

export interface DecisionSourceLink {
  id: number;
  source_id: number | null;
  role: "trigger" | "confirmation" | "rejection" | "context";
  influence: "decisive" | "supporting" | "context" | "contradicting";
  origin: string;
  extracted_fact: string;
  observed_value: string;
  observed_at: string | null;
  age_seconds: number | null;
  freshness: "fresh" | "aging" | "stale" | "unknown";
  canonical_url: string;
  title: string;
  provider: string;
}

export interface DecisionEvidence {
  decision: Record<string, any>;
  triggered_rules: string[];
  calculations: Record<string, number | null>;
  risk_checks: RiskCheck[];
  portfolio_after: Record<string, unknown>;
  sources: DecisionSourceLink[];
  conflicts: string[];
}

export interface AgentActivity {
  id: number;
  agent_id: number;
  deployment_id: number | null;
  decision_id: number | null;
  kind: string;
  summary: string;
  severity: "info" | "warning" | "critical";
  detail: Record<string, unknown>;
  created_at: string;
}

export interface AgentAlert {
  id: number;
  agent_id: number;
  deployment_id: number | null;
  alert_type: string;
  severity: "info" | "warning" | "critical";
  message: string;
  detail: Record<string, unknown>;
  acknowledged_at: string | null;
  created_at: string;
}

export interface DecisionExplanation {
  decision_id: number;
  explanation: string;
  grounded_in: number;
  /** "deterministic" means assembled from the record without a model. */
  source: "deterministic" | "model";
}

// ---- Phase 6: agent network -------------------------------------------------

export type AgentMessageType =
  | "market_observation"
  | "signal_request"
  | "signal_response"
  | "risk_warning"
  | "data_request"
  | "strategy_challenge";

/** A typed message between two agents.
 *
 * `body`, `payload` and `confidence` are authored by the *sending* agent and are
 * untrusted — the UI renders them as quoted claims, never as statements of fact.
 * `trust_status` is the receiving side's own verdict and is the only field here
 * the recipient produced.
 */
export interface AgentNetworkMessage {
  id: number;
  sender_agent_id: number;
  sender_name: string;
  recipient_agent_id: number | null;
  message_type: AgentMessageType;
  symbol: string;
  body: string;
  payload: Record<string, unknown>;
  confidence: number | null;
  evidence: { source_id: number | null; canonical_url: string; claim: string; observed_at: string }[];
  in_reply_to_id: number | null;
  status: "sent" | "responded" | "expired" | "rejected";
  trust_status: "verified" | "unverified" | "untrusted";
  direction: "inbound" | "outbound";
  expired: boolean;
  sent_at: string;
  expires_at: string;
  responded_at: string | null;
}

export interface AgentNetworkPermission {
  id: number;
  agent_id: number;
  counterparty_agent_id: number | null;
  counterparty_name: string;
  allow: boolean;
  allowed_types: AgentMessageType[];
  max_messages_per_hour: number;
  note: string;
  created_at: string;
  updated_at: string;
}

export interface AgentSubscription {
  id: number;
  subscriber_agent_id: number;
  publisher_agent_id: number;
  publisher_name: string;
  symbol: string;
  message_types: AgentMessageType[];
  active: boolean;
  created_at: string;
}
