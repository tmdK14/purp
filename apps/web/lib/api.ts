import type {
  MarketDetail,
  MarketFilters,
  MarketRow,
  Opportunity,
  Regime,
  SeriesPoint,
  Venue,
} from "./types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

async function getJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    cache: "no-store",
    ...init,
  });
  if (!res.ok) {
    throw new Error(`API ${path} failed: ${res.status} ${res.statusText}`);
  }
  return res.json() as Promise<T>;
}

export function buildQuery(filters: MarketFilters): string {
  const params = new URLSearchParams();
  if (filters.venue) params.set("venue", filters.venue);
  if (filters.asset) params.set("asset", filters.asset);
  if (filters.min_quality != null) params.set("min_quality", String(filters.min_quality));
  if (filters.min_interest != null) params.set("min_interest", String(filters.min_interest));
  if (filters.market_type) params.set("market_type", filters.market_type);
  if (filters.hide_dead) params.set("hide_dead", "true");
  if (filters.sort_by) params.set("sort_by", filters.sort_by);
  const q = params.toString();
  return q ? `?${q}` : "";
}

export const api = {
  markets: (filters: MarketFilters = {}) =>
    getJson<MarketRow[]>(`/markets${buildQuery(filters)}`),
  top: (limit = 25) => getJson<MarketRow[]>(`/markets/top?limit=${limit}`),
  opportunities: (bucket = "hot", limit = 30, assetClass?: string) =>
    getJson<Opportunity[]>(
      `/markets/opportunities?bucket=${encodeURIComponent(bucket)}&limit=${limit}` +
        (assetClass ? `&asset_class=${encodeURIComponent(assetClass)}` : ""),
    ),
  regime: () => getJson<Regime>("/markets/regime"),
  venues: () => getJson<Venue[]>("/venues"),
  detail: (id: string) => getJson<MarketDetail>(`/markets/${encodeURIComponent(id)}`),
  funding: (id: string) =>
    getJson<SeriesPoint[]>(`/markets/${encodeURIComponent(id)}/funding`),
  openInterest: (id: string) =>
    getJson<SeriesPoint[]>(`/markets/${encodeURIComponent(id)}/open-interest`),
  scoreHistory: (id: string) =>
    getJson<{ timestamp: string; quality_score: number; interest_score: number }[]>(
      `/markets/${encodeURIComponent(id)}/score`,
    ),
  priceVolume: (id: string) =>
    getJson<{ market_id: string; price: SeriesPoint[]; volume: SeriesPoint[] }>(
      `/markets/${encodeURIComponent(id)}/metrics`,
    ),
  collectOnce: () =>
    getJson<Record<string, unknown>>(`/jobs/collect-once`, { method: "POST" }),
  // Fire-and-forget: kicks off a background collection and returns immediately.
  collectStart: () =>
    getJson<{ started: boolean; running: boolean }>(`/jobs/collect`, { method: "POST" }),
  collectStatus: () =>
    getJson<{ running: boolean; last: Record<string, unknown> | null }>(`/jobs/collect/status`),
};
