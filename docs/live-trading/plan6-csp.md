# Plan 6A.1 — Group 18: CSP policy package

6A implements CSP (report-only → enforce in testnet staging); 6D reviews/signs off the
production policy (not re-implemented). In 6A.1 the policy is **authored + locally verified**;
**staging report-only deployment + enforcement is 6A.2** (Group 24). No live Cloudflare
setting changed here — only branch-local `_headers`.

## Deployed now (branch-local, verified)

A strict `Content-Security-Policy-Report-Only` was added to `apps/app/public/_headers` and
`apps/web/public/_headers` (alongside the existing enforced `frame-ancestors 'none';
object-src 'none'; base-uri 'self'; form-action 'self'`):

```
Content-Security-Policy-Report-Only: default-src 'self'; script-src 'self'; style-src 'self';
  img-src 'self' data:; font-src 'self'; connect-src 'self' https://purp-api-production.up.railway.app;
  frame-src 'none'; worker-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self';
  frame-ancestors 'none'; manifest-src 'self'; upgrade-insecure-requests; report-uri /csp-report
```

**Local verification (executed here):** `apps/app npm run build` → out/_headers emits the
report-only line; **`npx playwright test` → 17 passed** under it. `apps/web npm run build` →
emits it; **`npx vitest run` → 20 passed**. Report-only never blocks, so this confirms no
functional regression; it will inventory violations once deployed to staging.

## Source inventory (both apps are Next `output: export` static sites)

| Directive | Sources | Notes |
|---|---|---|
| `script-src` | `'self'` **+ inline (Next hydration `__next_f`)** | Next static export injects inline bootstrap scripts → the **enforced** policy will need `'unsafe-inline'` for script (documented necessity) **or** per-build hashes / a Cloudflare transform adding nonces. **No `unsafe-eval`.** |
| `style-src` | `'self'` **+ inline** | Tailwind emits `'self'` CSS; Next/inline styles → enforced needs `'unsafe-inline'` for style or hashes |
| `font-src` | `'self'` | `next/font` self-hosts fonts at build |
| `img-src` | `'self' data:` | `cat.svg`, token logos — confirm whether any remote logo host is used (inventory in staging report-only) |
| `connect-src` | `'self'` + **API origin** | **env-aware:** the API origin differs per environment (`NEXT_PUBLIC_API_BASE_URL`); the static `_headers` value must be **templated per environment** at deploy (staging vs prod host) — the committed value is the prod host placeholder |
| `frame-src` | `'none'` | no embedded frames |
| `frame-ancestors` | `'none'` | clickjacking (already enforced) |
| `worker-src` | `'self'` | no cross-origin workers today |
| `object-src` | `'none'` | already enforced |
| `base-uri` / `form-action` | `'self'` | already enforced |
| `manifest-src` | `'self'` | |
| `upgrade-insecure-requests` | on | |

**Emergency gateway:** opened as a top-level navigation in a new tab (`target="_blank"`) to
an independent origin — a navigation, not a `connect-src`/`frame-src` fetch, so it needs no
allow-listed source.

## Enforcement plan (staging, 6A.2 Group 24)

1. Deploy report-only to staging; collect + classify violations (esp. the inline
   script/style reports).
2. Decide inline handling: prefer **hashes or a Cloudflare nonce transform**; if inline is
   unavoidable for Next static hydration, use `'unsafe-inline'` for **script-src** and
   **style-src** only, with this documented necessity and a removal plan (move to nonces or
   off static-export). **`unsafe-eval` is never used.**
3. Template `connect-src` per environment (staging vs prod API origin).
4. Flip to enforced `Content-Security-Policy`; re-run both builds + Playwright + axe under
   enforcement; require zero unjustified violations.
5. Configure a real `report-to`/`report-uri` endpoint + alerting (destination is an
   unapproved decision — BLOCKED_REQUIRED).

## `unsafe-inline` justification (if retained)

- **Directive:** `script-src`, `style-src`.
- **Reason:** Next.js `output: export` injects inline hydration scripts/styles with no build
  nonce available in a static export.
- **Alternatives considered:** per-build SHA-256 hashes (brittle across builds); a Cloudflare
  Workers/transform to inject nonces (adds edge complexity); moving off static export (large).
- **Removal plan:** adopt nonces via an edge transform, or precomputed hashes, before Plan 7
  hardening; tracked as a 6D CSP-review action.

## Decisions requiring approval

CSP **report-to/report-uri destination** + alerting sink (BLOCKED_REQUIRED); whether
`'unsafe-inline'` for script/style is accepted for launch or must be replaced by nonces/hashes
first (Security owner).
