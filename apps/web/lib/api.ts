import type {
  AgentMessageType,
  AgentNetworkMessage,
  AgentNetworkPermission,
  AgentSubscription,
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
  ExploreAgent,
  AgentSummary,
  AgentDetail,
  AgentRoute,
  AgentSource,
  AgentControls,
  AgentConversationMessage,
  RouteTest,
  TestType,
  AgentDeployment,
  AgentRun,
  AgentDecision,
  AgentPosition,
  AgentMetrics,
  AgentActivity,
  AgentAlert,
  DecisionEvidence,
  DecisionExplanation,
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

  // ---- Agent Launchpad ------------------------------------------------------
  // Generation and testing call a model or run a simulation server-side, so they
  // get generous timeouts and no retries: re-firing a POST that is already doing
  // paid work would double-spend the agent's budget.
  agents: (token: string) =>
    getJson<AgentSummary[]>("/launchpad/agents", { headers: authHeaders(token) }),
  exploreAgents: () =>
    getJson<ExploreAgent[]>("/launchpad/explore", { cache: "default" }, { timeoutMs: 5000 }),
  agent: (token: string, id: number) =>
    getJson<AgentDetail>(`/launchpad/agents/${id}`, { headers: authHeaders(token) }),
  createAgent: (token: string, body: { goal_text: string; name?: string; controls?: AgentControls; idempotency_key?: string }) =>
    getJson<AgentDetail>("/launchpad/agents", {
      method: "POST", headers: authHeaders(token), body: JSON.stringify(body),
    }, { timeoutMs: 120000, retries: 0 }),
  archiveAgent: (token: string, id: number) =>
    getJson<{ archived: boolean }>(`/launchpad/agents/${id}`, {
      method: "DELETE", headers: authHeaders(token),
    }),
  agentMessages: (token: string, id: number) =>
    getJson<AgentConversationMessage[]>(`/launchpad/agents/${id}/messages`, {
      headers: authHeaders(token),
    }),
  sendAgentMessage: (token: string, id: number, content: string, clientMessageId: string) =>
    getJson<AgentConversationMessage[]>(`/launchpad/agents/${id}/messages`, {
      method: "POST", headers: authHeaders(token),
      body: JSON.stringify({ content, client_message_id: clientMessageId }),
    }, { timeoutMs: 120000, retries: 0 }),
  agentSources: (token: string, id: number) =>
    getJson<AgentSource[]>(`/launchpad/agents/${id}/sources`, { headers: authHeaders(token) }),
  addAgentSource: (
    token: string, id: number,
    body: { source_type: string; value: string; title?: string; venue_slug?: string },
  ) =>
    getJson<AgentSource>(`/launchpad/agents/${id}/sources`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify(body),
    }, { timeoutMs: 45000, retries: 0 }),
  deleteAgentSource: (token: string, id: number, sourceId: number) =>
    getJson<{ deleted: boolean }>(`/launchpad/agents/${id}/sources/${sourceId}`, {
      method: "DELETE", headers: authHeaders(token),
    }),
  setAgentControls: (token: string, id: number, controls: AgentControls) =>
    getJson<AgentDetail>(`/launchpad/agents/${id}/controls`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify(controls),
    }, { timeoutMs: 120000, retries: 0 }),
  generateRoutes: (token: string, id: number, count = 3, instruction?: string) =>
    getJson<AgentRoute[]>(`/launchpad/agents/${id}/routes/generate`, {
      method: "POST", headers: authHeaders(token),
      body: JSON.stringify({ count, instruction }),
    }, { timeoutMs: 180000, retries: 0 }),
  agentRoutes: (token: string, id: number) =>
    getJson<AgentRoute[]>(`/launchpad/agents/${id}/routes`, { headers: authHeaders(token) }),
  reviseRoute: (token: string, routeId: number, instruction: string) =>
    getJson<AgentRoute>(`/launchpad/routes/${routeId}/revise`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify({ instruction }),
    }, { timeoutMs: 180000, retries: 0 }),
  testRoute: (token: string, routeId: number, testType: TestType = "historical") =>
    getJson<RouteTest>(`/launchpad/routes/${routeId}/tests`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify({ test_type: testType }),
    }, { timeoutMs: 180000, retries: 0 }),
  approveRoute: (token: string, routeId: number) =>
    getJson<AgentRoute>(`/launchpad/routes/${routeId}/approve`, {
      method: "POST", headers: authHeaders(token),
    }),

  // ---- Runtime --------------------------------------------------------------
  uploadAgentSource: async (token: string, id: number, file: File) => {
    // Multipart, so no Content-Type header — the browser must set the boundary.
    const body = new FormData();
    body.append("file", file);
    const res = await fetch(`${API_BASE}/launchpad/agents/${id}/sources/upload`, {
      method: "POST", headers: { Authorization: `Bearer ${token}` }, body,
    });
    if (!res.ok) {
      const detail = await res.json().catch(() => null);
      throw new Error(detail?.detail ?? `upload failed: ${res.status}`);
    }
    return (await res.json()) as AgentSource;
  },
  deployAgent: (
    token: string, id: number,
    body: { mode?: "paper" | "shadow" | "live"; starting_equity_usd?: number; idempotency_key?: string },
  ) =>
    getJson<AgentDeployment>(`/launchpad/agents/${id}/deployments`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify(body),
    }, { retries: 0 }),
  agentDeployments: (token: string, id: number) =>
    getJson<AgentDeployment[]>(`/launchpad/agents/${id}/deployments`, {
      headers: authHeaders(token),
    }),
  pauseDeployment: (token: string, id: number) =>
    getJson<AgentDeployment>(`/launchpad/deployments/${id}/pause`, {
      method: "POST", headers: authHeaders(token),
    }),
  resumeDeployment: (token: string, id: number) =>
    getJson<AgentDeployment>(`/launchpad/deployments/${id}/resume`, {
      method: "POST", headers: authHeaders(token),
    }),
  killDeployment: (token: string, id: number) =>
    getJson<AgentDeployment>(`/launchpad/deployments/${id}/kill`, {
      method: "POST", headers: authHeaders(token),
    }),
  runDeploymentNow: (token: string, id: number) =>
    getJson<AgentRun>(`/launchpad/deployments/${id}/run`, {
      method: "POST", headers: authHeaders(token),
    }, { timeoutMs: 120000, retries: 0 }),
  deploymentRuns: (token: string, id: number) =>
    getJson<AgentRun[]>(`/launchpad/deployments/${id}/runs`, { headers: authHeaders(token) }),
  deploymentDecisions: (token: string, id: number, action?: string) =>
    getJson<AgentDecision[]>(
      `/launchpad/deployments/${id}/decisions${action ? `?action=${action}` : ""}`,
      { headers: authHeaders(token) },
    ),
  deploymentPositions: (token: string, id: number, includeClosed = false) =>
    getJson<AgentPosition[]>(
      `/launchpad/deployments/${id}/positions?include_closed=${includeClosed}`,
      { headers: authHeaders(token) },
    ),
  deploymentMetrics: (token: string, id: number) =>
    getJson<AgentMetrics[]>(`/launchpad/deployments/${id}/metrics`, {
      headers: authHeaders(token),
    }),
  decisionEvidence: (token: string, decisionId: number) =>
    getJson<DecisionEvidence>(`/launchpad/decisions/${decisionId}/evidence`, {
      headers: authHeaders(token),
    }),
  explainDecision: (token: string, decisionId: number) =>
    getJson<DecisionExplanation>(`/launchpad/decisions/${decisionId}/explain`, {
      method: "POST", headers: authHeaders(token),
    }, { timeoutMs: 60000, retries: 0 }),
  agentActivity: (token: string, id: number) =>
    getJson<AgentActivity[]>(`/launchpad/agents/${id}/activity`, { headers: authHeaders(token) }),
  agentAlerts: (token: string, id: number) =>
    getJson<AgentAlert[]>(`/launchpad/agents/${id}/alerts`, { headers: authHeaders(token) }),

  // ---- Agent network (§13) --------------------------------------------------
  // A denied send returns 404 rather than 403, deliberately indistinguishable
  // from a recipient that does not exist — otherwise this endpoint would let
  // anyone enumerate other users' agents by probing ids.
  agentNetworkMessages: (token: string, id: number) =>
    getJson<AgentNetworkMessage[]>(`/launchpad/agents/${id}/network/messages`, {
      headers: authHeaders(token),
    }),
  sendAgentNetworkMessage: (
    token: string, id: number,
    body: {
      recipient_agent_id?: number | null; message_type: AgentMessageType; symbol?: string;
      body?: string; confidence?: number | null; ttl_seconds?: number | null;
      in_reply_to_id?: number | null;
    },
  ) =>
    getJson<AgentNetworkMessage>(`/launchpad/agents/${id}/network/messages`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify(body),
    }, { retries: 0 }),
  agentNetworkPermissions: (token: string, id: number) =>
    getJson<AgentNetworkPermission[]>(`/launchpad/agents/${id}/network/permissions`, {
      headers: authHeaders(token),
    }),
  setAgentNetworkPermission: (
    token: string, id: number,
    body: {
      counterparty_agent_id?: number | null; allow: boolean;
      allowed_types?: AgentMessageType[]; max_messages_per_hour?: number; note?: string;
    },
  ) =>
    getJson<AgentNetworkPermission>(`/launchpad/agents/${id}/network/permissions`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify(body),
    }, { retries: 0 }),
  revokeAgentNetworkPermission: (token: string, id: number, permissionId: number) =>
    getJson<{ status: string }>(
      `/launchpad/agents/${id}/network/permissions/${permissionId}`,
      { method: "DELETE", headers: authHeaders(token) },
    ),
  agentSubscriptions: (token: string, id: number) =>
    getJson<AgentSubscription[]>(`/launchpad/agents/${id}/subscriptions`, {
      headers: authHeaders(token),
    }),
  subscribeToAgent: (
    token: string, id: number,
    body: { publisher_agent_id: number; symbol?: string; active?: boolean },
  ) =>
    getJson<AgentSubscription>(`/launchpad/agents/${id}/subscriptions`, {
      method: "POST", headers: authHeaders(token), body: JSON.stringify(body),
    }, { retries: 0 }),
};
