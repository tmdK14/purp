import { describe, expect, it } from "vitest";
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync, rmSync } from "node:fs";
import { join } from "node:path";

const root = join(__dirname, "..");
const repoRoot = join(root, "..", "..");
const gate = join(repoRoot, "scripts", "scan-no-paper.mjs");

// The gate resolves its scan roots (apps/app, apps/web) relative to CWD, so it
// MUST run from the repo root — otherwise it scans nothing and passes vacuously.
function runGate() {
  return execFileSync(process.execPath, [gate], { cwd: repoRoot, encoding: "utf8" });
}

describe("apps/web paper/simulation removal", () => {
  it("passes the repo-wide paper release gate", () => {
    expect(runGate()).toContain("No prohibited paper");
  });

  it("shared types no longer expose a paper/shadow execution mode", () => {
    const types = readFileSync(join(root, "lib/types.ts"), "utf8");
    expect(types).not.toMatch(/"paper"\s*\|\s*"shadow"/);
    expect(types).not.toMatch(/forward_paper/);
    // The vault/strategy performance data shapes are gone.
    expect(types).not.toMatch(/export interface StrategyMarketplace/);
    expect(types).not.toMatch(/export interface StrategyDetail/);
  });

  it("the forward-paper Agent Vaults surface is a redirect stub, not a performance page", () => {
    for (const p of ["app/(app)/vaults/page.tsx", "app/(app)/vaults/detail/page.tsx"]) {
      const src = readFileSync(join(root, p), "utf8");
      expect(src).toMatch(/redirect\(["']\/feed["']\)/); // redirects to the live feed
      expect(src).not.toMatch(/useState|recharts/); // no performance UI left
    }
  });

  it("the API client no longer calls the paper-vault-backed marketplace endpoints", () => {
    const api = readFileSync(join(root, "lib/api.ts"), "utf8");
    expect(api).not.toMatch(/\bstrategies:\s*\(\)/);
    expect(api).not.toMatch(/["'`]\/marketplace\/strategies/);
  });

  it("navigation contains no link to the removed vaults surface", () => {
    const navbar = readFileSync(join(root, "components/navbar.tsx"), "utf8");
    expect(navbar).not.toMatch(/href=["']\/vaults/);
    expect(navbar).not.toMatch(/Agent Vaults/);
  });

  it("old /vaults URLs redirect at the edge (no 404 for bookmarks)", () => {
    const redirects = readFileSync(join(root, "public/_redirects"), "utf8");
    expect(redirects).toMatch(/^\/vaults\s+\/feed\s+301/m);
    expect(redirects).toMatch(/^\/vaults\/\*\s+\/feed\s+301/m);
  });

  // Each structural reintroduction (none of which contains the literal word
  // "paper") must be caught by the gate.
  const REINTRODUCTIONS: [string, string][] = [
    ["marketplace API path", 'export const x = () => fetch("/marketplace/strategies?sort_by=featured");'],
    ["api.strategies call", "export const x = () => api.strategies();"],
    ["getJson<Strategy* fetch", 'export const x = () => getJson<StrategyMarketplace[]>("/x");'],
    ["string-literal /vaults link", 'export const L = () => `<a href="/vaults">v</a>`;'],
    ["JSX-expression /vaults link", "export const L = () => <a href={`/vaults/detail`}>v</a>;"],
    ["router.push /vaults", 'export const go = (r) => r.push("/vaults");'],
  ];

  it.each(REINTRODUCTIONS)("the release gate FAILS on reintroduction: %s", (_label, code) => {
    const bait = join(root, "lib", "__gate_probe__.ts");
    writeFileSync(bait, code + "\n");
    let failed = false;
    try {
      runGate();
    } catch (e) {
      failed = true;
      const out = String((e as { stdout?: string }).stdout ?? "") + String((e as { stderr?: string }).stderr ?? "");
      expect(out).toMatch(/prohibited reference/i);
    } finally {
      rmSync(bait, { force: true });
    }
    expect(failed).toBe(true);
  });
});
