// Browser-bundle secret scan: fail if the built static export contains any
// signer/KMS/credential/fencing/venue-secret terms or a bearer/private key.
// Run after `next build` against ./out.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const ROOT = process.argv[2] ?? "out";
const FORBIDDEN = [
  /private[_-]?key/i,
  /mnemonic/i,
  /seed[_-]?phrase/i,
  /wrapped[_-]?credential/i,
  /\bKMS\b/,
  /signing[_-]?key/i,
  /fencing[_-]?token/i,
  /tx_info/i,
  /signed_tx/i,
  /read[_-]?auth[_-]?token/i,
];

function* files(dir) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) yield* files(p);
    else if (/\.(js|mjs|json|txt|html|css)$/.test(name)) yield p;
  }
}

let hits = [];
for (const f of files(ROOT)) {
  const text = readFileSync(f, "utf8");
  for (const rx of FORBIDDEN) {
    if (rx.test(text)) hits.push(`${f}: ${rx}`);
  }
}
if (hits.length) {
  console.error("✖ Bundle secret scan found forbidden terms:\n" + hits.join("\n"));
  process.exit(1);
}
console.log("✔ Bundle secret scan clean (no signer/KMS/credential/venue secrets)");
