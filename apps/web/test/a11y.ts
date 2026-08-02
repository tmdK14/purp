import axe from "axe-core";
import { expect } from "vitest";

// Lightweight accessibility assertion for jsdom component tests. jsdom has no
// layout engine, so color-contrast is not evaluable here (that is covered by the
// Playwright axe scans); this catches structural WCAG issues — missing labels,
// roles, alt text, duplicate ids, invalid ARIA.
export async function expectNoA11yViolations(container: HTMLElement) {
  const results = await axe.run(container, {
    resultTypes: ["violations"],
    rules: { "color-contrast": { enabled: false } },
  });
  const serious = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(serious.map((v) => v.id), JSON.stringify(serious.map((v) => ({ id: v.id, nodes: v.nodes.length })))).toEqual([]);
}
