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
