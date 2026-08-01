import AxeBuilder from "@axe-core/playwright";
import { test, expect } from "./fixtures";

// Automated accessibility scan on the primary authenticated surfaces. Serious
// and critical WCAG violations fail the build.
const SEVERE = new Set(["serious", "critical"]);

async function scan(page: import("@playwright/test").Page) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa"])
    .analyze();
  return results.violations.filter((v) => SEVERE.has(v.impact ?? ""));
}

test.describe("Accessibility (axe, WCAG 2 A/AA)", () => {
  test("agents home has no serious/critical violations", async ({ page, mockApi }) => {
    await mockApi();
    await page.goto("/");
    await expect(page.getByTestId("agents-home")).toBeVisible();
    const violations = await scan(page);
    expect(violations, JSON.stringify(violations.map((v) => v.id))).toEqual([]);
  });

  test("agent workspace has no serious/critical violations", async ({ page, mockApi }) => {
    await mockApi();
    await page.goto("/agent/?id=1");
    await expect(page.getByTestId("agent-workspace")).toBeVisible();
    const violations = await scan(page);
    expect(violations, JSON.stringify(violations.map((v) => v.id))).toEqual([]);
  });

  test("creation flow has no serious/critical violations", async ({ page, mockApi }) => {
    await mockApi();
    await page.goto("/create/?id=1");
    await expect(page.getByTestId("creation-flow")).toBeVisible();
    const violations = await scan(page);
    expect(violations, JSON.stringify(violations.map((v) => v.id))).toEqual([]);
  });
});
