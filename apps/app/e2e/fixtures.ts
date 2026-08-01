import { test as base, expect, type Page, type Route } from "@playwright/test";

/**
 * E2E fixtures for the live-agent lifecycle. Every test:
 *  - seeds an authenticated session into localStorage BEFORE any script runs,
 *  - intercepts ALL /v1 traffic with in-memory fixtures (testnet only),
 *  - never permits a real backend call or a mainnet transaction.
 * The fail-closed contract registry means real mainnet deposits are impossible
 * even if interception were bypassed.
 */

export type ApiMap = Record<string, (route: Route) => unknown | Promise<unknown>>;

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

// Authoritative fixture states for a testnet agent that is mainnet-blocked.
export const AGENT_ID = 1;

export const fixtures = {
  agents: () => [
    { id: AGENT_ID, environment: "testnet", display_state: "MAINNET_BLOCKED",
      lifecycle_state: "PROVISIONED", readiness_state: "BLOCKED",
      active_strategy_version_id: 7, active_mandate_version_id: 3, venue_account_index: 2,
      created_at: "2026-08-01T00:00:00Z", updated_at: "2026-08-01T00:00:00Z" },
  ],
  agent: () => ({
    id: AGENT_ID, environment: "testnet",
    state: { lifecycle_state: "PROVISIONED", readiness_state: "BLOCKED", display_state: "MAINNET_BLOCKED", environment: "testnet" },
    display_state: "MAINNET_BLOCKED", lifecycle_state: "PROVISIONED", readiness_state: "BLOCKED",
    active_strategy_version_id: 7, active_mandate_version_id: 3, venue_account_index: 2,
    created_at: "2026-08-01T00:00:00Z", updated_at: "2026-08-01T00:00:00Z",
  }),
  readiness: () => ({
    lifecycle_state: "PROVISIONED", readiness_state: "BLOCKED", display_state: "MAINNET_BLOCKED",
    environment: "testnet", snapshot_version: "snap-1",
    blockers: [
      { code: "SIGNING_DOMAIN_VERIFICATION", status: "BLOCKED_REQUIRED", blocked_required: true, user_action_available: false },
      { code: "EMAIL_VERIFIED", status: "PENDING", blocked_required: false, user_action_available: true },
      { code: "CREATION_FEE_PAID", status: "PENDING", blocked_required: false, user_action_available: true },
      { code: "FUNDING_SETTLED", status: "PENDING", blocked_required: false, user_action_available: true },
      { code: "ELIGIBILITY_CLEARED", status: "PENDING", blocked_required: false, user_action_available: false },
      { code: "EMERGENCY_AUTHORITY_GRANTED", status: "PENDING", blocked_required: false, user_action_available: true },
    ],
  }),
  // Matches LiveEmergencyStatusOut: no exposure, signer/venue healthy, pricing
  // fresh, no pending retry → the kill-switch is dormant but still rendered.
  emergencyStatus: () => ({
    state: "IDLE", remaining_exposure: "0", signer_available: true, venue_available: true,
    stale_pricing: false, current_emergency_slippage_bps: null, max_approved_slippage_bps: null,
    next_retry_at: null,
  }),
};

export const test = base.extend<{ mockApi: (overrides?: ApiMap) => Promise<void> }>({
  page: async ({ page }, use) => {
    // Seed the session BEFORE any app code executes.
    await page.addInitScript(() => {
      localStorage.setItem("purp_session", "e2e-session-token");
      localStorage.setItem("purp_address", "0xowner");
    });
    await use(page);
  },
  mockApi: async ({ page }, use) => {
    const install = async (overrides: ApiMap = {}) => {
      const defaults: ApiMap = {
        "GET /v1/live/agents": (r) => json(r, fixtures.agents()),
        [`GET /v1/live/agents/${AGENT_ID}`]: (r) => json(r, fixtures.agent()),
        [`GET /v1/live/agents/${AGENT_ID}/readiness`]: (r) => json(r, fixtures.readiness()),
        [`GET /v1/live/agents/${AGENT_ID}/emergency-status`]: (r) => json(r, fixtures.emergencyStatus()),
        [`GET /v1/live/agents/${AGENT_ID}/strategy-versions`]: (r) => json(r, []),
        [`GET /v1/live/agents/${AGENT_ID}/backtests`]: (r) => json(r, []),
        // Endpoints whose payload nests an array the component maps over.
        [`GET /v1/live/agents/${AGENT_ID}/timeline`]: (r) => json(r, { events: [] }),
        [`GET /v1/live/agents/${AGENT_ID}/recovery`]: (r) =>
          json(r, { agent_id: AGENT_ID, state: "NONE", manual_only: true, gates: [] }),
        [`GET /v1/live/agents/${AGENT_ID}/withdrawal-readiness`]: (r) =>
          json(r, { agent_id: AGENT_ID, ready: false, conditions: [] }),
        // Wallet identity: one primary wallet distinct from any funding wallet.
        // Shape matches the WalletList contract ({ wallets: WalletBinding[] }).
        "GET /auth/wallets": (r) =>
          json(r, { wallets: [{ wallet_address: "0xowner", is_primary: true, verified_at: "2026-08-01T00:00:00Z" }] }),
      };
      const map = { ...defaults, ...overrides };
      // Intercept ALL API traffic (production host is baked into the export at
      // build time). Match by path so the real backend is never reached.
      await page.route(
        (url) => url.pathname.startsWith("/v1/") || url.pathname.startsWith("/auth/"),
        async (route) => {
          const req = route.request();
          const url = new URL(req.url());
          const key = `${req.method()} ${url.pathname}`;
          const handler = map[key];
          if (handler) return handler(route);
          // Unmapped read → empty list (most endpoints are collections; object
          // hooks use optional chaining and simply show their empty state).
          // Unmapped write → 409 fail-closed, never a silent success.
          if (req.method() === "GET") return json(route, []);
          return json(route, { error: { code: "NOT_MOCKED", message: key } }, 409);
        }
      );
    };
    await use(install);
  },
});

export { expect, json };
export type { Page };
