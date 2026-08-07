/**
 * @purp/client — the single supported browser client for the Purp /v1/live API.
 *
 * All request/response/error types come from the generated OpenAPI schema
 * (`./generated/schema`) — there are NO hand-written competing interfaces. The
 * client is a thin authenticated fetch wrapper with idempotency-header support,
 * environment-aware base URL, typed errors, and query-key factories. It exposes
 * only the public live-agent surface: it never carries signer, KMS, provider,
 * or internal-service types (those are not present in the OpenAPI contract).
 */
import type { components, paths } from "./generated/schema";

export type { components, paths } from "./generated/schema";

/** All response/request projection schemas, generated from the backend. */
export type Schemas = components["schemas"];

/** The stable typed error envelope every /v1/live route returns. */
export interface LiveErrorEnvelope {
  error: { code: LiveErrorCode; message: string };
}

/** Mirror of the backend LiveErrorCode taxonomy (string union, generated-safe). */
export type LiveErrorCode =
  | "AUTHENTICATION_REQUIRED"
  | "AGENT_NOT_FOUND"
  | "AGENT_ACCESS_DENIED"
  | "ENVIRONMENT_MISMATCH"
  | "VERSION_STALE"
  | "IDEMPOTENCY_CONFLICT"
  | "INVALID_STATE_TRANSITION"
  | "MAINNET_BLOCKED"
  | "READINESS_BLOCKED"
  | "ELIGIBILITY_NOT_APPROVED"
  | "EMAIL_NOT_VERIFIED"
  | "PUSH_NOT_READY"
  | "CONTRACT_REGISTRY_UNVERIFIED"
  | "WRONG_CHAIN"
  | "WALLET_MISMATCH"
  | "DEPOSIT_INTENT_EXPIRED"
  | "DEPOSIT_CONFLICT"
  | "LIGHTER_COLLATERAL_PENDING"
  | "CREATION_FEE_REQUIRED"
  | "REFUND_OWED"
  | "EFFECTIVE_RISK_AUTHORIZATION_REQUIRED"
  | "RECONCILIATION_DIRTY"
  | "UNKNOWN_EXECUTION"
  | "EMERGENCY_EXIT_ACTIVE"
  | "EMERGENCY_EXIT_INCOMPLETE"
  | "RECOVERY_BLOCKED"
  | "MANUAL_RECOVERY_REQUIRED"
  | "CREDENTIAL_REVOCATION_PENDING_USER_ACTION"
  | "EXTERNAL_GATE_BLOCKED"
  | "VALIDATION_ERROR";

export class PurpApiError extends Error {
  readonly code: LiveErrorCode | "HTTP_ERROR";
  readonly status: number;
  constructor(status: number, code: LiveErrorCode | "HTTP_ERROR", message: string) {
    super(`${code}: ${message}`);
    this.code = code;
    this.status = status;
  }
}

export interface PurpClientConfig {
  /** Environment-aware base URL (e.g. from NEXT_PUBLIC_API_BASE_URL). */
  baseUrl: string;
  /** Returns the current bearer token, or null when unauthenticated. */
  getToken: () => string | null;
  fetchImpl?: typeof fetch;
}

export interface RequestOptions {
  query?: Record<string, string | number | boolean | undefined>;
  body?: unknown;
  /** Required on state-changing commands; sent as the Idempotency-Key header. */
  idempotencyKey?: string;
  signal?: AbortSignal;
}

function buildUrl(baseUrl: string, path: string, query?: RequestOptions["query"]): string {
  const url = new URL(path.replace(/^\//, ""), baseUrl.endsWith("/") ? baseUrl : baseUrl + "/");
  if (query) {
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined) url.searchParams.set(k, String(v));
    }
  }
  return url.toString();
}

export function createPurpClient(config: PurpClientConfig) {
  // Resolve fetch at CALL time, not creation time: a module-level client created
  // before a test harness (e.g. MSW) patches globalThis.fetch must still use the
  // patched implementation, and production picks up the real global fetch.
  const doFetch: typeof fetch = (input: any, init?: any) =>
    (config.fetchImpl ?? globalThis.fetch)(input, init);

  async function request<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
    const headers: Record<string, string> = { Accept: "application/json" };
    const token = config.getToken();
    if (token) headers["Authorization"] = `Bearer ${token}`;
    if (opts.idempotencyKey) headers["Idempotency-Key"] = opts.idempotencyKey;
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";

    const res = await doFetch(buildUrl(config.baseUrl, path, opts.query), {
      method,
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts.signal,
    });
    const text = await res.text();
    const data = text ? JSON.parse(text) : null;
    if (!res.ok) {
      const env = data as LiveErrorEnvelope | null;
      const code = env?.error?.code ?? "HTTP_ERROR";
      const message = env?.error?.message ?? res.statusText;
      throw new PurpApiError(res.status, code, message);
    }
    return data as T;
  }

  return {
    request,
    get: <T>(path: string, opts?: RequestOptions) => request<T>("GET", path, opts),
    post: <T>(path: string, opts?: RequestOptions) => request<T>("POST", path, opts),
  };
}

export type PurpClient = ReturnType<typeof createPurpClient>;

/**
 * Query-key factories for server-state caching (TanStack Query). Keys include
 * the agent id and environment where applicable; callers add the user id.
 */
export const liveKeys = {
  agents: () => ["live", "agents"] as const,
  agent: (agentId: number) => ["live", "agents", agentId] as const,
  readiness: (agentId: number) => ["live", "agents", agentId, "readiness"] as const,
  positions: (agentId: number) => ["live", "agents", agentId, "positions"] as const,
  balances: (agentId: number) => ["live", "agents", agentId, "balances"] as const,
  orders: (agentId: number) => ["live", "agents", agentId, "orders"] as const,
  fills: (agentId: number) => ["live", "agents", agentId, "fills"] as const,
  incidents: (agentId: number) => ["live", "agents", agentId, "incidents"] as const,
  feeObligations: (agentId: number) => ["live", "agents", agentId, "fee-obligations"] as const,
  eligibility: (env: string) => ["live", "eligibility", env] as const,
  notificationReadiness: (env: string) => ["live", "notification-readiness", env] as const,
  notifications: (env: string) => ["live", "notifications", env] as const,
};

// Convenience aliases for the most-used live projections (generated types).
// Only schemas actually present in the committed contract are aliased; adding a
// route that returns a new schema makes it available here after regeneration.
export type AgentDetail = Schemas["LiveAgentDetailOut"];
export type AgentSummary = Schemas["LiveAgentSummaryOut"];
export type Readiness = Schemas["LiveReadinessOut"];
export type Blocker = Schemas["LiveBlockerOut"];
export type Position = Schemas["LivePositionOut"];
export type Balance = Schemas["LiveBalanceOut"];
export type Order = Schemas["LiveOrderOut"];
export type Fill = Schemas["LiveFillOut"];
export type Eligibility = Schemas["LiveEligibilityOut"];
export type NotificationReadiness = Schemas["LiveNotificationReadinessOut"];

// Compile-time guard: the browser client must NOT reference any signer/KMS/
// provider/internal schema. These names must be ABSENT from the contract.
type _Forbidden =
  | "WrappedCredentialRef"
  | "SignerDecisionRecord"
  | "SigningRequestRecord";
type _AssertNoForbidden = Extract<keyof Schemas, _Forbidden> extends never ? true : never;
export const _noForbiddenSchemas: _AssertNoForbidden = true;
