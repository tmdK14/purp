/**
 * The only browser API layer for the Purp `/v1/live` surface in apps/app.
 *
 * Wraps the generated `@purp/client` with wallet-session auth, environment-aware
 * base URL, and idempotency-key support. There are NO hand-written competing
 * request/response interfaces — all types come from `@purp/client`.
 */
import { createPurpClient, liveKeys } from "@purp/client";
import type { Schemas, LiveErrorCode } from "@purp/client";

export type { Schemas, LiveErrorCode };
export { liveKeys };
export { PurpApiError } from "@purp/client";

const SESSION_KEY = "purp_session";

export function getSessionToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(SESSION_KEY);
  } catch {
    return null;
  }
}

export function apiBaseUrl(): string {
  // Environment-aware, inlined at build time (NEXT_PUBLIC_API_BASE_URL).
  return process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";
}

export const purp = createPurpClient({
  baseUrl: apiBaseUrl(),
  getToken: getSessionToken,
});

/** A fresh idempotency key for a state-changing command. */
export function newIdempotencyKey(): string {
  const rnd =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : Math.random().toString(36).slice(2) + Date.now().toString(36);
  return `idem-${rnd}`;
}

// Convenience typed accessors for the most-used live projections.
export type AgentSummary = Schemas["LiveAgentSummaryOut"];
export type AgentDetail = Schemas["LiveAgentDetailOut"];
export type Readiness = Schemas["LiveReadinessOut"];
export type FundingIntent = Schemas["LiveFundingIntentOut"];
export type FundingIntentSummary = Schemas["LiveFundingIntentSummaryOut"];
export type DepositStatus = Schemas["LiveDepositStatusOut"];
export type Backtest = Schemas["LiveBacktestOut"];
