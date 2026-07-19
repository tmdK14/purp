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
