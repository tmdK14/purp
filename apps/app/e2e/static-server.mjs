// Minimal static server for the Next.js static export (`output: "export"`,
// `trailingSlash: true`). Resolves directory paths to their index.html and
// ignores query strings — matching how Cloudflare Pages serves the export.
// Used only by Playwright's webServer; never part of the shipped app.
import { createServer } from "node:http";
import { readFile, stat } from "node:fs/promises";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(fileURLToPath(new URL(".", import.meta.url)), "..", "out");
const PORT = Number(process.env.E2E_PORT ?? 3001);
const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
  ".json": "application/json", ".svg": "image/svg+xml", ".ico": "image/x-icon",
  ".woff2": "font/woff2", ".png": "image/png", ".txt": "text/plain",
};

async function resolve(pathname) {
  const clean = normalize(decodeURIComponent(pathname.split("?")[0])).replace(/^(\.\.[/\\])+/, "");
  const candidates = [];
  if (extname(clean)) candidates.push(join(ROOT, clean));
  else {
    candidates.push(join(ROOT, clean, "index.html"));
    candidates.push(join(ROOT, `${clean.replace(/\/$/, "")}.html`));
  }
  for (const c of candidates) {
    try { if ((await stat(c)).isFile()) return c; } catch {}
  }
  return join(ROOT, "404.html");
}

createServer(async (req, res) => {
  try {
    const file = await resolve(req.url ?? "/");
    const body = await readFile(file);
    res.writeHead(file.endsWith("404.html") ? 404 : 200, {
      "content-type": TYPES[extname(file)] ?? "application/octet-stream",
    });
    res.end(body);
  } catch {
    res.writeHead(500); res.end("server error");
  }
}).listen(PORT, () => console.log(`static export served on http://localhost:${PORT}`));
