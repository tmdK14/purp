import { describe, expect, it } from "vitest";
import { execFileSync } from "node:child_process";

describe("paper/simulated-live release gate", () => {
  it("finds no prohibited paper references in the active frontend apps", () => {
    // Runs the repo-wide scanner; non-zero exit throws and fails the test.
    const out = execFileSync(process.execPath, ["../../scripts/scan-no-paper.mjs"], {
      cwd: __dirname + "/..",
      encoding: "utf8",
    });
    expect(out).toContain("No prohibited paper");
  });
});
