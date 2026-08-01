import { describe, expect, it } from "vitest";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const root = join(__dirname, "..");

describe("apps/web paper/simulation removal", () => {
  it("passes the repo-wide paper release gate", () => {
    const out = execFileSync(process.execPath, ["../../scripts/scan-no-paper.mjs"], {
      cwd: root, encoding: "utf8",
    });
    expect(out).toContain("No prohibited paper");
  });

  it("shared types no longer expose a paper/shadow execution mode", () => {
    const types = readFileSync(join(root, "lib/types.ts"), "utf8");
    expect(types).not.toMatch(/"paper"\s*\|\s*"shadow"/);
    expect(types).not.toMatch(/forward_paper/);
  });

  it("the vault detail page is labeled historical research, not live", () => {
    const page = readFileSync(join(root, "app/(app)/vaults/detail/page.tsx"), "utf8");
    // Required non-predictive historical labels present; no paper-as-live claim.
    expect(page.toLowerCase()).toContain("historical");
    expect(page).not.toMatch(/paper[- ]?only/i);
    expect(page).not.toMatch(/paper[- ]?trading/i);
  });
});
