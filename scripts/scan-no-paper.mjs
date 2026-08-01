// Release gate: fail if prohibited paper / simulated-live RUNTIME references
// exist in the active frontend apps outside approved locations
// (test fixtures, e2e, docs, and clearly-labeled historical-backtest code).
//
// Usage: node scripts/scan-no-paper.mjs
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, sep } from "node:path";

const ROOTS = ["apps/app", "apps/web"];
const SCAN_DIRS = ["app", "components", "lib", "features"];

// Paths exempt from the scan (test fixtures, e2e, generated, docs, backtest).
const EXEMPT = [
  `${sep}node_modules${sep}`,
  `${sep}.next${sep}`,
  `${sep}out${sep}`,
  `${sep}.wrangler${sep}`,
  `${sep}test${sep}`,
  `${sep}e2e${sep}`,
  `.test.`,
  `.spec.`,
  `backtest`, // historical-backtest code (labeled non-predictive) is allowed
];

// Prohibited runtime paper / simulated-live semantics.
const FORBIDDEN = [
  /\bpaper[- ]?trading\b/i,
  /simulated[- ]?fill/i,
  /shadow[- ]?execution/i,
  /mode\s*[:=]\s*["']paper["']/,
  /mode\s*[:=]\s*["']shadow["']/,
  /\bforward_paper\b/,
  /fake[- ]?(?:live[- ]?)?pnl/i,
  /paper[- ]?balance/i,
  /no real funds/i,
  /simulated unless/i,
  /paper performance/i,
  /"paper"\s*\|\s*"shadow"/,
];

function* files(dir) {
  let entries;
  try {
    entries = readdirSync(dir);
  } catch {
    return;
  }
  for (const name of entries) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) yield* files(p);
    else if (/\.(ts|tsx|js|jsx|mjs)$/.test(name)) yield p;
  }
}

const hits = [];
for (const root of ROOTS) {
  for (const d of SCAN_DIRS) {
    for (const f of files(join(root, d))) {
      if (EXEMPT.some((e) => f.includes(e))) continue;
      const text = readFileSync(f, "utf8");
      const lines = text.split(/\r?\n/);
      lines.forEach((line, i) => {
        for (const rx of FORBIDDEN) {
          if (rx.test(line)) hits.push(`${f}:${i + 1}: ${line.trim().slice(0, 100)}`);
        }
      });
    }
  }
}

if (hits.length) {
  console.error(
    `✖ Paper/simulated-live release gate found ${hits.length} prohibited reference(s):\n` +
      hits.join("\n")
  );
  process.exit(1);
}
console.log("✔ No prohibited paper/simulated-live runtime references in the active frontend apps");
