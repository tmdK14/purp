import { test, expect, fixtures, AGENT_ID, json } from "./fixtures";

test.describe("Creation flow (restart-safe, authoritative progress)", () => {
  test("progress is restored from saved agent records on reload", async ({ page, mockApi }) => {
    // Agent already has a strategy, mandate, and venue account → progress derived, not local.
    await mockApi();
    await page.goto("/create/?id=1");
    await expect(page.getByTestId("creation-flow")).toBeVisible();
    await expect(page.getByTestId("has-strategy")).toHaveText("yes");
    await expect(page.getByTestId("has-mandate")).toHaveText("yes");
    await expect(page.getByTestId("provisioned")).toHaveText("yes");

    // Reload: progress persists because it comes from the backend, not wizard state.
    await page.reload();
    await expect(page.getByTestId("has-strategy")).toHaveText("yes");
    await expect(page.getByTestId("provisioned")).toHaveText("yes");
  });

  test("a fresh draft shows no fabricated progress", async ({ page, mockApi }) => {
    await mockApi({
      [`GET /v1/live/agents/${AGENT_ID}`]: (r) =>
        json(r, { ...fixtures.agent(), active_strategy_version_id: null, active_mandate_version_id: null,
          venue_account_index: null, lifecycle_state: "DRAFT",
          state: { lifecycle_state: "DRAFT", readiness_state: "BLOCKED", display_state: "DRAFT", environment: "testnet" } }),
    });
    await page.goto("/create/?id=1");
    await expect(page.getByTestId("has-mandate")).toHaveText("no");
    await expect(page.getByTestId("provisioned")).toHaveText("no");
  });

  test("backtest stage always shows mandatory historical / non-predictive labels", async ({ page, mockApi }) => {
    await mockApi();
    await page.goto("/create/?id=1");
    await page.getByTestId("stage-backtest").click();
    const labels = page.getByTestId("backtest-labels");
    await expect(labels).toContainText(/historical data only/i);
    await expect(labels).toContainText(/not predictive/i);
    await expect(labels).toContainText(/not a promise or guarantee/i);
  });
});
