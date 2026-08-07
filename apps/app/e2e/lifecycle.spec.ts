import { test, expect, fixtures, AGENT_ID, json } from "./fixtures";

test.describe("Live-agent lifecycle (testnet, mainnet-blocked)", () => {
  test("agents list → open agent → workspace renders authoritative state", async ({ page, mockApi }) => {
    await mockApi();
    await page.goto("/");
    await expect(page.getByTestId("agents-home")).toBeVisible();
    await expect(page.getByTestId("agent-item")).toContainText("Agent #1");
    await expect(page.getByTestId("agent-state")).toHaveText("MAINNET_BLOCKED");
    await page.getByTestId(`open-${AGENT_ID}`).click();
    await expect(page).toHaveURL(/\/agent\/?\?id=1/);
    await expect(page.getByTestId("agent-workspace")).toBeVisible();
  });

  test("readiness renders all six blockers with BLOCKED_REQUIRED distinct and never inferred", async ({ page, mockApi }) => {
    await mockApi();
    await page.goto("/agent/?id=1");
    await expect(page.getByTestId("readiness-panel")).toBeVisible();
    await expect(page.getByTestId("display-state")).toHaveText("MAINNET_BLOCKED");
    await expect(page.getByTestId("blocker")).toHaveCount(6);
    // The signing-domain blocker is a hard BLOCKED_REQUIRED gate, visually distinct.
    await expect(page.getByTestId("blocked-required").first()).toBeVisible();
  });

  test("kill-switch and independent emergency gateway are pinned at the top", async ({ page, mockApi }) => {
    await mockApi();
    await page.goto("/agent/?id=1");
    await expect(page.getByTestId("kill-switch")).toBeVisible();
    const gateway = page.getByTestId("gateway-link");
    await expect(gateway).toHaveAttribute("target", "_blank");
    await expect(page.getByTestId("emergency-gateway-link")).toContainText(/does not proxy/i);
  });

  test("kill-switch stays visible and shows exposure while an incident is active", async ({ page, mockApi }) => {
    await mockApi({
      [`GET /v1/live/agents/${AGENT_ID}/emergency-status`]: (r) =>
        json(r, { state: "EMERGENCY_EXIT_INCOMPLETE", remaining_exposure: "1250.5",
          signer_available: true, venue_available: true, stale_pricing: true, next_retry_at: null,
          current_emergency_slippage_bps: null, max_approved_slippage_bps: null }),
    });
    await page.goto("/agent/?id=1");
    const kill = page.getByTestId("kill-switch");
    await expect(kill).toBeVisible();
    await expect(kill).toHaveAttribute("data-visible", "true");
    await expect(page.getByTestId("remaining-exposure")).toContainText("1250.5");
    // While exposure remains, the chip reports the exposure truthfully and never
    // a "HALTED/flat" label; the exposure warning is shown.
    await expect(page.getByTestId("emergency-state")).toHaveText("Exposure remains");
    await expect(page.getByTestId("exposure-warning")).toContainText(/position is not flat/i);
  });

  test("mainnet-blocked agent never presents itself as live/funded", async ({ page, mockApi }) => {
    await mockApi();
    await page.goto("/agent/?id=1");
    await expect(page.getByTestId("display-state")).toHaveText("MAINNET_BLOCKED");
    // Authoritative state is the only source of truth: nothing claims the agent
    // is funded while mainnet remains blocked, and the fee panel explicitly
    // states paying does NOT make the agent live-ready.
    await expect(page.getByText(/\bFunded\b(?!\s*yet)/)).toHaveCount(0);
    await expect(page.getByTestId("not-live-ready")).toContainText(/does not make the agent live-ready/i);
  });
});
