import { http, HttpResponse } from "msw";
import type { MarketRow, Venue } from "@/lib/types";

// Contract-faithful fixtures: shapes mirror lib/types.ts exactly (the backend
// contract apps/web consumes). Test-only — never a runtime simulation mode.
const BASE = "http://localhost:8000";

export const marketRow: MarketRow = {
  rank: 1, market_id: "hl:BTC", db_id: 1, symbol: "BTC", venue: "Hyperliquid",
  venue_slug: "hyperliquid", venue_type: "perp", base_asset: "BTC", quote_asset: "USD",
  quality_score: 92, interest_score: 80, price: 65000, price_change_24h: 1.5,
  volume_24h: 1_000_000, open_interest: 5000, open_interest_usd: 325_000_000,
  oi_change_pct: 2.1, funding_rate: 0.0001, annualized_funding: 10.9, spread_bps: 1.2,
  basis_bps: 3, age_seconds: 5, stale: false, status_tags: ["liquid"], reason: "top quality",
};

export const venue: Venue = { id: 1, name: "Hyperliquid", slug: "hyperliquid", type: "perp", is_active: true };

export const handlers = [
  http.get(`${BASE}/markets`, () => HttpResponse.json([marketRow])),
  http.get(`${BASE}/venues`, () => HttpResponse.json([venue])),
  http.post(`${BASE}/jobs/collect`, () => HttpResponse.json({ started: true, running: false })),
  http.get(`${BASE}/jobs/collect/status`, () => HttpResponse.json({ running: false, last: null })),
];
