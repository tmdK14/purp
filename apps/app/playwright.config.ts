import { defineConfig, devices } from "@playwright/test";

// Playwright E2E for the live-agent lifecycle. Uses testnet/fixtures only — no
// mainnet transaction ever occurs in automated E2E (the fail-closed contract
// registry makes real mainnet deposits impossible).
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3001",
    trace: "on-first-retry",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
