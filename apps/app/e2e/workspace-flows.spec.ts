import { test, expect, fixtures, AGENT_ID, json } from "./fixtures";

// Drives the real /agent workspace (which renders every live feature) to give
// the highest-risk money/safety flows direct end-to-end coverage, on top of the
// component/unit tests. Testnet fixtures only — no backend, no mainnet tx.

const INTENT = {
  intent_id: 5, environment: "testnet", chain_id: 123456, token_address: "0xUSDG",
  token_decimals: 6, amount_base_units: 20000000, amount: "20", spender: "0xZK",
  destination_contract: "0xZK", recipient_account_index: 2, registry_version: 1,
  expires_at: "2026-08-02T01:00:00Z", state: "CREATED", calls: [],
};

test.describe("Workspace money/safety flows (testnet)", () => {
  test("halt command: exposure present → halt accepted", async ({ page, mockApi }) => {
    let haltBody: unknown = null;
    await mockApi({
      [`GET /v1/live/agents/${AGENT_ID}/emergency-status`]: (r) =>
        json(r, { state: "EMERGENCY_EXIT", remaining_exposure: "500.0", signer_available: true,
          venue_available: true, stale_pricing: false, next_retry_at: null,
          current_emergency_slippage_bps: null, max_approved_slippage_bps: null }),
      [`POST /v1/live/agents/${AGENT_ID}/halt`]: async (r) => {
        haltBody = r.request().postDataJSON();
        return json(r, { ok: true, operation_reference: "halt:1" });
      },
    });
    await page.goto("/agent/?id=1");
    await expect(page.getByTestId("exposure-warning")).toContainText(/open exposure remains/i);
    await page.getByLabel("Halt reason").fill("user stop");
    await page.getByTestId("halt-button").click();
    await expect(page.getByTestId("halt-ok")).toBeVisible();
    expect(haltBody).toEqual({ reason: "user stop" });
  });

  test("funding blocked by contract registry stays unavailable", async ({ page, mockApi }) => {
    await mockApi({
      [`POST /v1/live/agents/${AGENT_ID}/funding/intents`]: (r) =>
        json(r, { error: { code: "CONTRACT_REGISTRY_UNVERIFIED", message: "unresolved" } }, 409),
    });
    await page.goto("/agent/?id=1");
    await page.getByLabel("Amount (base units)").fill("20000000");
    await page.getByLabel("Your wallet").fill("0xowner");
    await page.getByTestId("create-funding").click();
    await expect(page.getByTestId("funding-unavailable")).toContainText(/unresolved/i);
    await expect(page.getByTestId("tx-summary")).toHaveCount(0);
  });

  test("funding fails closed when no wallet/chain is connected (blocks signing)", async ({ page, mockApi }) => {
    await mockApi({
      [`POST /v1/live/agents/${AGENT_ID}/funding/intents`]: (r) => json(r, INTENT, 201),
      [`GET /v1/live/agents/${AGENT_ID}/funding/intents/5`]: (r) =>
        json(r, { intent_id: 5, state: "CREATED", settled: false }),
    });
    await page.goto("/agent/?id=1");
    await page.getByLabel("Amount (base units)").fill("20000000");
    await page.getByLabel("Your wallet").fill("0xowner");
    await page.getByTestId("create-funding").click();
    await expect(page.getByTestId("tx-summary")).toBeVisible();
    await page.getByTestId("agree").check();
    await expect(page.getByTestId("mismatch")).toContainText(/connect your funding wallet/i);
    await expect(page.getByTestId("submit-deposit")).toBeDisabled();
  });

  test("wallet management: the last/primary wallet cannot be removed", async ({ page, mockApi }) => {
    await mockApi(); // default /auth/wallets returns a single primary wallet
    await page.goto("/agent/?id=1");
    await expect(page.getByTestId("wallet-manager")).toBeVisible();
    await expect(page.getByTestId("wallet-row")).toHaveCount(1);
    await expect(page.getByTestId("primary-badge")).toBeVisible();
    await expect(page.getByTestId("last-wallet-note")).toBeVisible();
  });

  test("recovery is manual-only and never auto-resumes locally", async ({ page, mockApi }) => {
    await mockApi({
      [`GET /v1/live/agents/${AGENT_ID}/recovery`]: (r) =>
        json(r, { agent_id: AGENT_ID, state: "STABILIZING", manual_only: true,
          stability_elapsed_seconds: 120, stability_required_seconds: 300, gates: [] }),
    });
    await page.goto("/agent/?id=1");
    await expect(page.getByTestId("recovery")).toBeVisible();
    await expect(page.getByTestId("manual-only")).toBeVisible();
  });

  test("credential revocation shows 'Pending user action', never Revoked prematurely", async ({ page, mockApi }) => {
    await mockApi({
      [`GET /v1/live/agents/${AGENT_ID}/credentials/revocation`]: (r) =>
        json(r, { agent_id: AGENT_ID, state: "PENDING_USER_ACTION", venue_confirmed: false,
          signer_disabled: true, steps: [] }),
    });
    await page.goto("/agent/?id=1");
    await expect(page.getByTestId("revocation")).toBeVisible();
    await expect(page.getByTestId("revocation-state")).not.toContainText(/^Revoked$/);
  });
});
