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

## Independent security & UX review

An independent reviewer audited the wired frontend against the safety invariants.
All actionable findings were fixed (commit `70530cc`) and locked with regression
tests (`test/review-fixes.test.tsx`):

- **H1 (High)** — funding wallet/chain guard was inert without connector props
  (undefined → "no mismatch"). Now fails closed: unknown connection blocks
  signing and prompts the user to connect the funding wallet.
- **M2** — a 401 on a command (halt/activation/recovery/revocation) was swallowed;
  now a `MutationCache.onError` routes 401 to `onSessionExpired` like reads do.
- **M3** — funding base-units were coerced through JS `Number` (silent rounding
  above 2^53); now non-integer/precision-losing amounts are rejected.
- **M4** — `email-readiness` / funding `deposit-status` queries now gate on
  `hasSession` (never fetch pre-session).
- **L5** — kill-switch visibility now also reflects `stale_pricing` / pending
  `next_retry_at` (real UNKNOWN-reconciliation signals).
- **L6** — e2e `/auth/wallets` fixture corrected to the `WalletList` contract.
- **L7** — mandate approval exposes every risk parameter as an explicit editable
  input (no hidden fabricated defaults).
- **L8** — emergency-gateway URL rejects empty/relative/same-origin values.

Invariants confirmed upheld by the reviewer: no optimistic authoritative state;
gateway independence; no secrets / dangerous DOM / client-built calldata;
multi-wallet contract; UX honesty (UNKNOWN, REFUND_OWED, not-live-ready, backtest
labels).

## Paper/simulation removal (completion increment)

The last residual paper surface — the forward-paper "Agent Vaults" performance
pages in apps/web (paper-vault PnL/return/vs-hold presented as a track record,
server-fed from the paper-vault snapshot estate) — was **removed**, not relabeled:

- `/vaults` and `/vaults/detail` converted to `redirect("/feed")` stubs (146 B),
  plus edge-level `/vaults` + `/vaults/*` → `/feed` 301s in `public/_redirects`
  (both mechanisms redirect, so no paper content is served regardless of which
  wins at the edge);
- "Agent Vaults" navbar link removed (no dead links);
- dead API branch removed (`api.strategies/strategyDetail/strategyCandles`,
  `/marketplace/strategies*`) and the `Strategy*`/vault types deleted (no live
  importers);
- residual paper/shadow wording scrubbed; the `/agents` paper-era stub now
  redirects to the live home; the pre-deploy test badge uses the approved
  historical/not-predictive wording.

**Release gate hardened.** `scripts/scan-no-paper.mjs` (a) was CWD-dependent and
passed *vacuously* when run from an app dir — fixed to resolve scan roots relative
to the script; (b) gained structural rules that catch reintroduction of the vault
surface even though it carries no literal "paper" string (marketplace-strategy API
branch, `Strategy*` fetch types, any quoted `/vaults` path incl. `href={…}` /
template / `location=` forms). A parametrized self-test proves the gate FAILS on
all six reintroduction forms. `check-drift.mjs` had the same CWD bug — also fixed
(drift now runs from any workspace).

## apps/web testing foundation

Contract-faithful MSW handlers typed from `lib/types.ts`; RTL component tests
(Navbar — asserts no `/vaults` link; MarketTable — renders/empty-states); axe
a11y assertions (jsdom); a node-environment API-contract test (works around the
jsdom `AbortSignal`/Node-`fetch` incompatibility and asserts removed methods are
gone); `typecheck` scripts added to both apps.

## Kill-switch hardening (review round 2)

Emergency-state chip never reads "HALTED" while exposure remains (shows "Exposure
remains"); visibility uses a RESOLVED-state allowlist so UNKNOWN/unmapped states
stay visible; numeric exposure zero-check. Two independent review rounds; every
High/Medium finding fixed and locked with tests.

## Final tallies

52 apps/app unit + 11 Playwright E2E (incl. 3 axe scans) · 20 apps/web tests
(incl. 6 gate-reintroduction probes + jsdom axe). Both production builds pass;
both typecheck clean; no-paper gate PASS (CWD-independent, self-tested); client
drift IN SYNC from every workspace; bundle secret scans clean; `_headers`
(clickjacking + hardening) emitted by both apps.

No backend changes were made in this frontend phase; the Plan 5 backend contract
remains frozen (OpenAPI ↔ client drift-free).
