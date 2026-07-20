import type {
  AssetVenues,
  ExecutionPreview,
  MarketDetail,
  MarketFilters,
  MarketRow,
  Opportunity,
  OrderPreview,
  OrderPreviewRequest,
  Regime,
  SeriesPoint,
  StrategyMarketplace,
  StrategyDetail,
  StrategyCandles,
  Venue,
  VenueComparison,
  AuthNonce,
  AuthSession,
  TradingAccount,
  ExecutionIntent,
} from "./types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

const DEFAULT_TIMEOUT_MS = 10000;
const DEFAULT_RETRIES = 2; // total attempts = retries + 1

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// Every request gets a hard timeout (AbortController) so a cold/slow backend can
// never hang the UI indefinitely — without this the feed sat on "Reading the
// tape…" forever during a backend restart. GETs are retried with backoff so a
// transient blip (deploy window, cold start) self-heals; non-GET (collect
// triggers) are not retried, to avoid firing a mutation twice.
async function getJson<T>(
  path: string,
  init?: RequestInit,
  opts?: { timeoutMs?: number; retries?: number },
): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase();
  const timeoutMs = opts?.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const retries = opts?.retries ?? (method === "GET" ? DEFAULT_RETRIES : 0);

  let lastErr: unknown;
  for (let attempt = 0; attempt <= retries; attempt++) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const res = await fetch(`${API_BASE}${path}`, {
        cache: "no-store",
        signal: ctrl.signal,
        ...init,
      });
      if (!res.ok) {
        throw new Error(`API ${path} failed: ${res.status} ${res.statusText}`);
      }
      return (await res.json()) as T;
    } catch (err) {
      lastErr = err;
      if (attempt < retries) await sleep(250 * (attempt + 1));
    } finally {
      clearTimeout(timer);
    }
  }
  throw lastErr instanceof Error ? lastErr : new Error(`API ${path} failed`);
}

const authHeaders = (token: string) => ({
  "Content-Type": "application/json",
  Authorization: `Bearer ${token}`,
});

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
  // V2: trade routing / venue comparison.
  venueComparison: (id: string) =>
    getJson<VenueComparison>(`/markets/${encodeURIComponent(id)}/venue-comparison`),
  executionPreview: (id: string) =>
    getJson<ExecutionPreview>(`/markets/${encodeURIComponent(id)}/execution-preview`),
  // V3: order-intent preview. POST (no retry) so a bad input fails fast; the
  // panel surfaces validation errors rather than silently retrying.
  orderPreview: (id: string, body: OrderPreviewRequest) =>
    getJson<OrderPreview>(`/markets/${encodeURIComponent(id)}/order-preview`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  assetVenues: (baseAsset: string) =>
    getJson<AssetVenues>(`/assets/${encodeURIComponent(baseAsset)}/venues`),
  collectOnce: () =>
    getJson<Record<string, unknown>>(`/jobs/collect-once`, { method: "POST" }),
  // Fire-and-forget: kicks off a background collection and returns immediately.
  collectStart: () =>
    getJson<{ started: boolean; running: boolean }>(`/jobs/collect`, { method: "POST" }),
  collectStatus: () =>
    getJson<{ running: boolean; last: Record<string, unknown> | null }>(`/jobs/collect/status`),
  // This endpoint is a server-warmed read model and carries public cache headers.
  // Cap the visible loading state at three seconds and let the page retry in the
  // background if the service is deploying or the user's connection drops.
  //
  // Three seconds is a deliberate ceiling, not a guess: a healthy backend answers
  // this in ~0.2s because it serves a pure in-memory snapshot. If this starts
  // tripping again, the cause is server-side stalling, not a too-tight budget —
  // do not raise it. (It tripped once when the collect loop rebuilt the rows read
  // model on the event loop and froze every request for 10-20s; see _run_collection.)
  strategies: () =>
    getJson<StrategyMarketplace[]>(
      "/marketplace/strategies?sort_by=featured",
      { cache: "default" },
      { timeoutMs: 3000, retries: 0 },
    ),
  // Detail is heavy on a cold cache and the DB is small; give it far more than the
  // default 10s so a slow-but-alive backend loads instead of aborting as "server
  // down". The response is cached server-side, so this only bites the rare cold miss.
  strategyDetail: (id: number) =>
    getJson<StrategyDetail>(`/marketplace/strategies/${id}/detail`, undefined, { timeoutMs: 30000 }),
  strategyCandles: (id: number, days = 7, interval = "1h") =>
    getJson<StrategyCandles>(`/marketplace/strategies/${id}/candles?days=${days}&interval=${interval}`),
  authNonce: (address: string) => getJson<AuthNonce>("/auth/nonce", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ address }),
  }),
  authVerify: (address: string, nonce: string, signature: string) => getJson<AuthSession>("/auth/verify", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ address, nonce, signature }),
  }),
  executionAccounts: (token: string) => getJson<TradingAccount[]>("/execution/accounts", {
    headers: authHeaders(token),
  }),
  createExecutionAccount: (token: string, body: Record<string, unknown>) =>
    getJson<TradingAccount>("/execution/accounts", {
      method: "POST", headers: authHeaders(token), body: JSON.stringify(body),
    }),
  setKillSwitch: (token: string, accountId: number, enabled: boolean) =>
    getJson<TradingAccount>(`/execution/accounts/${accountId}/kill-switch`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify({ enabled }),
    }),
  executionIntents: (token: string) => getJson<ExecutionIntent[]>("/execution/intents", {
    headers: authHeaders(token),
  }),
  createExecutionIntent: (token: string, accountId: number, body: Record<string, unknown>) =>
    getJson<ExecutionIntent>(`/execution/accounts/${accountId}/intents`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify(body),
    }),
  syncExecutionIntent: (token: string, intentId: number) =>
    getJson<ExecutionIntent>(`/execution/intents/${intentId}/sync`, {
      method: "POST", headers: authHeaders(token),
    }),
};
