# Plan 5 — Frontend Verification Evidence

Branch: `live-trading/plan-5`. No mainnet transaction occurs anywhere in the
automated suite; all Plan 3/4 external gates remain `BLOCKED_REQUIRED`. The
fail-closed contract registry makes real mainnet deposits impossible even if
interception were bypassed.

## Automated checks (all green)

| Check | Command | Result |
| --- | --- | --- |
| apps/app unit/integration (Vitest + RTL + MSW) | `apps/app` `npx vitest run` | 43 passed / 11 files |
| apps/web unit (Vitest) | `apps/web` `npx vitest run` | 3 passed |
| apps/app E2E + a11y (Playwright + axe) | `apps/app` `npx playwright test` | 11 passed (incl. 3 axe WCAG2 A/AA scans, 0 serious/critical) |
| apps/app type check | `npx tsc --noEmit` | clean |
| apps/app production build (static export) | `npm run build` | 8 routes prerendered static |
| apps/web production build (static export) | `npm run build` | static |
| Paper/simulation release gate | `node scripts/scan-no-paper.mjs` | exit 0 |
| Emitted-bundle secret/paper scan | grep over `out/_next` | 0 matches |
| Generated-client drift | `packages/purp-client` `node scripts/check-drift.mjs` | in sync |
| `_headers` emitted to export | `test -f out/_headers` (both apps) | present |

## Security audit

- **XSS / unsafe HTML** — no `dangerouslySetInnerHTML`, `innerHTML`, `eval`,
  `new Function`, or `document.write` anywhere in `apps/app` / `apps/web` runtime.
- **Tab-nabbing** — every `target="_blank"` (5 occurrences) carries
  `rel="noopener noreferrer"`, including the independent emergency-gateway link.
- **Secrets** — no keys / mnemonics / seed phrases in source or emitted bundle.
- **Analytics / error reporting** — none in the live-agent feature/lib/app code,
  so no path leaks session tokens or wallet addresses to third parties or logs.
- **Clickjacking + hardening headers** — `apps/{app,web}/public/_headers` ships
  `X-Frame-Options: DENY`, CSP `frame-ancestors 'none'; object-src 'none';
  base-uri 'self'; form-action 'self'`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: strict-origin-when-cross-origin`, a restrictive
  `Permissions-Policy`, and `Cross-Origin-Opener-Policy: same-origin`.

## Session / identity isolation (app-shell)

- No query runs before a session exists (`enabled: hasSession`).
- Query keys are scoped by agent id + environment.
- Identity change (token/address) cancels in-flight queries, removes inactive
  user-scoped cache, and resets active queries; 401 triggers session expiry and
  is never swallowed. Covered by `test/session-safety.test.tsx` (user A → logout
  → user B; primary → secondary wallet).

## E2E lifecycle coverage (testnet / fixtures only)

`e2e/static-server.mjs` serves the built export; `e2e/fixtures.ts` seeds an
authenticated session before app scripts run and intercepts **all** `/v1` and
`/auth` traffic. Flows: agents list → open agent → workspace; readiness renders
all six blockers with `BLOCKED_REQUIRED` distinct and never inferred; kill-switch
+ independent emergency gateway pinned at top; kill-switch stays visible and
reports "Emergency exit incomplete" (never HALTED) while exposure remains;
mainnet-blocked agent never presents as funded/live-ready; restart-safe creation
progress derived from authoritative records and surviving reload; backtest
mandatory historical/non-predictive labels.

## Accepted / deferred risks

1. **`postcss` build-time advisories (2 High, GHSA-qx2v/6g55/r28c).** Transitive
   **build-time-only** dependency of Next's CSS pipeline; not shipped in the
   client bundle. The only non-breaking `npm audit fix` path is a Next 16 major
   upgrade, which would risk the static-export/Cloudflare Pages pipeline. Deferred
   rather than forced during Plan 5; track as a standalone dependency upgrade.
2. **Full `script-src` / `connect-src` CSP.** Deferred: the API host is
   `NEXT_PUBLIC_API_BASE_URL`-driven and differs per environment, so a static
   `_headers` CSP for those directives needs per-environment templating plus QA to
   avoid blocking the app's own scripts or API. The shipped CSP directives
   (`frame-ancestors`/`object-src`/`base-uri`/`form-action`) cannot break loading
   and already close the clickjacking + injection vectors.

No backend changes were made in this frontend phase; the Plan 5 backend contract
remains frozen (OpenAPI ↔ client drift-free).
