// Shared constants used across the purp.win monorepo (frontend + tooling).
// Keeping these in one place makes adding venues / tags consistent.

export const SCORE_TIERS = {
  STRONG: 75,
  GOOD: 50,
  WEAK: 30,
} as const;

export const STATUS_TAGS = [
  "Hot",
  "Clean",
  "Crowded Longs",
  "Crowded Shorts",
  "Thin Liquidity",
  "High Volatility",
  "Basis Divergence",
  "OI Expansion",
  "Dead Market",
  "Wide Spread",
  "Strong Flow",
  "Neutral",
] as const;

export type StatusTag = (typeof STATUS_TAGS)[number];

// Connector roadmap. Only the first two are implemented in the MVP; the rest are
// placeholders that document the venue-agnostic router architecture.
export const VENUES = {
  binance: { name: "Binance Futures", type: "CEX", implemented: true },
  bybit: { name: "Bybit", type: "CEX", implemented: true },
  okx: { name: "OKX", type: "CEX", implemented: false },
  hyperliquid: { name: "Hyperliquid", type: "DEX", implemented: false },
  drift: { name: "Drift", type: "DEX", implemented: false },
  dydx: { name: "dYdX", type: "DEX", implemented: false },
} as const;
