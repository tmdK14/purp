// Fails if the committed generated client differs from a fresh generation off
// the committed OpenAPI contract. CI runs: export OpenAPI -> this check ->
// build both frontends -> client contract tests.
import { execSync } from "node:child_process";
import { readFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

// Resolve paths relative to THIS script, not the caller's CWD, so the check is
// runnable from any workspace (apps/app, apps/web, or packages/purp-client).
const pkgRoot = join(dirname(fileURLToPath(import.meta.url)), "..");
const openapi = join(pkgRoot, "..", "..", "openapi", "openapi.json");
const committed = join(pkgRoot, "src", "generated", "schema.ts");
const tmp = join(mkdtempSync(join(tmpdir(), "purp-client-")), "schema.ts");

// `shell: true` so `npx` resolves on Windows (npx.cmd) and POSIX alike.
execSync(
  `npx --yes openapi-typescript@7 "${openapi}" -o "${tmp}"`,
  { stdio: "inherit", shell: true }
);

const a = readFileSync(committed, "utf8");
const b = readFileSync(tmp, "utf8");
if (a !== b) {
  console.error(
    "\n✖ Generated client drift: src/generated/schema.ts is stale.\n" +
      "  Run `npm run generate` in packages/purp-client and commit the result.\n"
  );
  process.exit(1);
}
console.log("✔ Generated client is in sync with openapi/openapi.json");
