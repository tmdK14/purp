# Plan 5 — Approval of Record

Documentation-only record collected from the final branch head after every backend
and frontend integration change. No mainnet transaction occurred; all Plan 3/4
external gates remain `BLOCKED_REQUIRED`.

- **Final Plan 5 head (pre-this-commit):** `458912b2fec3ab4545c44516d293d9327b3d2544`
- **Branch:** `live-trading/plan-5`
- **Branch point:** `dfe2032` (`Merge pull request #9 … deploy/staging-worker-image`)
- **Alembic head:** `live11walletbind01`
- **Working tree:** clean at collection time.

---

## 1. Backend-contract correction

The previous report's phrase "Backend contract unchanged/frozen" was imprecise.
Correct statement:

> **The backend contract changed once to correct a frontend-discovered integration
> defect (the funding-intent response projection), and was frozen only after that
> change was verified.** Separately, before the freeze, the backend gained the
> explicitly-requested multiple-wallet identity model.

### 1a. Funding-intent integration-defect fix

- **Commit:** `480b5e6` — "feat(frontend): funding UI + emergency-gateway link; fix funding-intent projection (Plan 5)".
- **Files changed (backend + contract):**
  - `apps/api/app/v1/live/routes_commands.py` (+25 lines)
  - `openapi/openapi.json` (regenerated, +120)
  - `packages/purp-client/src/generated/schema.ts` (regenerated, +50)
- **Previous response schema** (`POST /v1/live/agents/{agent_id}/funding/intents`, 201):
  `content.application/json.schema = {}` (untyped); body was `{"intent_id": <int>}` only.
- **Final response schema:** `$ref #/components/schemas/LiveFundingIntentOut`.
- **OpenAPI component diff:** two NEW components added (0 → present):
  - `LiveFundingIntentOut` — `intent_id, environment, chain_id, token_address,
    token_decimals, amount_base_units, amount, spender, destination_contract,
    recipient_account_index, registry_version, expires_at, state, calls[]`.
  - `LiveFundingCallOut` — `kind ("approve"|"deposit"), to, selector, calldata`.
- **Generated-client diff:** same two interfaces added to `schema.ts`; the route
  gained `response_model=S.LiveFundingIntentOut`. The browser can now render and
  verify the exact backend-generated transaction (it never builds calldata).
- **Reverted?** No — present at head; `check-drift` passes and a fresh OpenAPI
  export equals the committed file (see §4), so `schema.ts ↔ openapi.json ↔ live app`
  are all consistent.

### 1b. Other backend changes during the frontend phase (full disclosure)

`git log 54fd8ea..HEAD -- apps/api` (i.e. everything after the backend checkpoint):

| Commit | Change | Nature |
| --- | --- | --- |
| `480b5e6` | funding-intent full projection | post-freeze integration-defect fix (§1a) |
| `c259713` | `UserWalletBinding` + add/verify/list/remove commands + migration | explicitly-requested multi-wallet identity (pre-freeze) |
| `946c714` | keep synthetic pre-Alembic baseline for `auth_nonces` at historical shape | migration-support fix for the binding migration |

No other backend changes occurred during frontend integration.

---

## 2. Backend suite from the final head

Command: `apps/api $ .venv/Scripts/python.exe -m pytest -q -p no:cacheprovider`

- **Exit code:** 1 (2 known baseline failures)
- **Result:** `2 failed, 2617 passed, 2 skipped, 40 warnings in 1341.39s (0:22:21)`
- **Failing tests (exact):**
  - `app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`
  - `app/tests/test_v1_public_subresources.py::test_performance_series_never_interpolates`
- **Confirmation these are the two previously-accepted historical failures:** both live
  in the **public market** performance-series suite ("Task A5: public agent
  sub-resources + downsampled performance series"), reference no live-trading code
  (`live/agent/funding/wallet/paper`), and the file is **untouched** on this branch
  (`git log dfe2032..HEAD -- …test_v1_public_subresources.py` is empty). They are
  NAV-gap/interpolation fixture assertions unrelated to Plan 3/4/5. Only these two
  remain.

### Targeted subsets (rerun from final head)

| Suite | Command (under `apps/api`, `.venv` python) | Result | Exit |
| --- | --- | --- | --- |
| OpenAPI contract | `pytest app/tests/test_openapi_contract.py` | 15 passed | 0 |
| `/v1/live` route inventory + command idempotency | `pytest …/live/test_route_inventory.py …/live/test_command_routes.py` | 11 passed | 0 |
| Cross-agent authorization | `pytest …/live/test_binding_validation.py …/live/test_read_routes.py …/live/test_governance_routes.py` | 19 passed | 0 |
| Authentication + multi-wallet | `pytest test_auth.py test_auth_hardened_flow.py test_auth_challenge.py test_wallet_binding.py test_routes_wallets.py` | 32 passed | 0 |
| Creation-fee cross-agent isolation | `pytest …/live/test_creation_fee_scoping.py` | 7 passed | 0 |
| Alembic release head | `pytest app/tests/test_alembic_release_head.py` | 5 passed | 0 |

### Alembic

- `alembic heads` → `live11walletbind01 (head)`; `alembic current` (final) → `live11walletbind01 (head)`.
- Cycle (temp sqlite): `upgrade head` (→ live11walletbind01, exit 0) → `downgrade base`
  (exit 0) → `current` (empty) → `upgrade head` (→ live11walletbind01, exit 0). Clean.

### Generated client

- `check-drift` → "in sync", exit 0.
- Client typecheck: `packages/purp-client $ tsc --noEmit` → exit 0.
- OpenAPI export parity: `python scripts/export_openapi.py --check` → "OpenAPI is
  current", exit 0 (fresh export equals committed `openapi/openapi.json`).

---

## 3. Final VCS evidence

- **Final head (before this doc commit):** `458912b`
- **Branch point:** `dfe2032`
- **Total diff (branch point → head):** `462 files changed, 86988 insertions(+), 28222 deletions(-)`
  spanning `apps/` (360), `services/` (38), `docs/` (32), `packages/` (25), `scripts/` (3), root files (3).
- **Plan 5 commit range (`54fd8ea..HEAD`): 28 commits**, `104 files changed, 15797 insertions(+), 4965 deletions(-)`:

```
458912b test(e2e): direct Playwright coverage for money/safety workspace flows
9faf3dd docs: record paper-removal completion, apps/web foundation, review round 2
52ad9b3 fix(review): resolve removal-increment review findings (M1-M3, L1-L2)
80b3289 feat(kill-switch): explicit remaining-exposure warning under a HALTED label
3a79253 test(web): complete apps/web testing foundation + fix CWD-dependent drift check
f0d6be8 refactor(removal): remove forward-paper Agent Vaults surface + harden gate
a18085b docs: record independent-review outcome + final tallies (Plan 5)
70530cc fix(frontend): resolve independent-review findings (H1, M2-M4, L5-L8)
bc59458 docs: Plan 5 frontend verification evidence + accepted-risk register
58349a0 security(frontend): ship Cloudflare Pages _headers (clickjacking + hardening)
5f4e9f6 test(e2e): Playwright live-agent lifecycle + axe a11y; fix muted-text contrast
918fed1 feat(frontend): wire live-agent routes (home list, creation flow, agent workspace)
3b52033 feat(frontend): historical backtest + restart-safe staged creation flow (Plan 5)
480b5e6 feat(frontend): funding UI + emergency-gateway link; fix funding-intent projection (Plan 5)
684c06e feat(frontend): email + push + notifications + multi-wallet management (Plan 5)
b9ab6dd feat(frontend): recovery + revocation + withdrawal + eligibility (Plan 5)
73fee2e feat(frontend): two-step risk + activation + creation-fee (Plan 5)
59a232c feat(frontend): dashboard + execution timeline + strategy versions (Plan 5)
66b0eaa feat(frontend): apps/web testing foundation + production build verified (Plan 5)
1191a26 feat(frontend): execute paper/simulation removal across both apps (Plan 5)
00b32ca fix(frontend): harden app-shell session/cache identity safety (Plan 5)
4aab4d7 chore(frontend): paper/simulated-live release-gate scanner (Plan 5)
4528bb4 feat(frontend): LiveProvider in shell + readiness panel + persistent kill switch (Plan 5)
d8ad8b0 feat(frontend): live API provider + typed query/command hooks + wallet hooks (Plan 5)
2e63ccb docs(plan5): repository-wide paper/simulation frontend removal inventory
3e2fc16 feat(frontend): testing foundation + @purp/client integration for apps/app (Plan 5)
c259713 feat(auth): explicit multi-wallet identity — UserWalletBinding + add/list/remove (Plan 5)
946c714 fix(db): keep synthetic pre-Alembic baseline for auth_nonces at historical shape (Plan 5)
```

---

## 4. Verification commands + exit codes (final head)

| Check | Command | Exit | Result |
| --- | --- | --- | --- |
| apps/app unit/integration | `apps/app $ npx vitest run` | 0 | 52 passed (13 files) |
| apps/web tests | `apps/web $ npx vitest run` | 0 | 20 passed (4 files) |
| apps/app typecheck | `apps/app $ npm run typecheck` (`tsc --noEmit`) | 0 | clean |
| apps/web typecheck | `apps/web $ npm run typecheck` | 0 | clean |
| apps/app production build | `apps/app $ npm run build` (`output:export`) | 0 | 8 routes static |
| apps/web production build | `apps/web $ npm run build` | 0 | static |
| Playwright suite | `apps/app $ npx playwright test` | 0 | 17 passed |
| Accessibility (axe) | included above (3 axe specs) + jsdom axe (navbar, market-table) | 0 | 0 serious/critical |
| no-paper gate | `node scripts/scan-no-paper.mjs` | 0 | pass (CWD-independent) |
| no-paper gate self-test | `apps/web $ npx vitest run test/paper-removal.test.ts` | 0 | 12 passed (6 reintroduction probes) |
| emitted-bundle paper scan | grep over `apps/{app,web}/out/_next` | 0 | 0 matches |
| apps/app bundle secret scan | grep over `apps/app/out/_next` | 0 | 0 matches |
| apps/web bundle secret scan | `apps/web $ npm run scan:secrets` | 0 | clean |
| OpenAPI drift | `python scripts/export_openapi.py --check` | 0 | current |
| generated-client drift | `packages/purp-client $ node scripts/check-drift.mjs` | 0 | in sync |
| generated-client typecheck | `packages/purp-client $ tsc --noEmit` | 0 | clean |
| dependency scan (app) | `apps/app $ npm audit --omit=dev` | 1 | 3 postcss advisories (build-time; see §9) |
| dependency scan (web) | `apps/web $ npm audit --omit=dev` | 1 | same postcss advisories |

Backend commands and exit codes: see §2.

---

## 5. Playwright coverage matrix

17 Playwright E2E across `lifecycle.spec.ts`, `creation.spec.ts`, `workspace-flows.spec.ts`,
`accessibility.spec.ts`. "Component-tested only" = covered by Vitest+RTL/MSW rather
than E2E (a valid status; not "uncovered").

| Required flow | Status | Evidence |
| --- | --- | --- |
| Draft → provisioning | directly covered (E2E) | creation.spec "progress restored / fresh draft"; lifecycle "list→open→workspace" |
| Historical backtest | directly covered (E2E) | creation.spec "backtest stage mandatory historical labels" + `creation-backtest.test.tsx` |
| Creation fee | component-tested only | `risk-activation-fee.test.tsx` (20 USDG, REFUND_OWED, not-live-ready) |
| Refund owed | component-tested only | `risk-activation-fee.test.tsx` (REFUND_OWED → "Refund owed") |
| Funding blocked by registry | directly covered (E2E) | workspace-flows "funding blocked by contract registry" + `funding-gateway.test.tsx` |
| Wrong chain | component-tested only | `funding-gateway.test.tsx` (wrong-chain blocks submit) |
| Wallet mismatch / fail-closed | directly covered (E2E) | workspace-flows "funding fails closed" + `funding-gateway.test.tsx`/`review-fixes.test.tsx` |
| Chain confirmed but Lighter pending | component-tested only | `funding-gateway.test.tsx` ("never Funded before SETTLED") |
| Readiness blockers (6 statuses) | directly covered (E2E) | lifecycle "readiness renders all six blockers, BLOCKED_REQUIRED distinct" + `killswitch-readiness.test.tsx` |
| Testnet activation fixture | component-tested only | `risk-activation-fee.test.tsx` (activation disabled while BLOCKED) |
| Dashboard | component-tested only | `dashboard-timeline-strategy.test.tsx` |
| Execution timeline | component-tested only | `dashboard-timeline-strategy.test.tsx` (UNKNOWN wording) |
| Strategy update | component-tested only | `dashboard-timeline-strategy.test.tsx` (create+activate next cycle) |
| Two-step risk increase | component-tested only | `risk-activation-fee.test.tsx` (approved/effective/additional) |
| Immediate risk reduction | component-tested only | `risk-activation-fee.test.tsx` |
| Halt | directly covered (E2E) | workspace-flows "halt command accepted" + `features.test.tsx` |
| Emergency exit incomplete | directly covered (E2E) | lifecycle "kill-switch shows exposure while incident active" + `killswitch-readiness.test.tsx` |
| Recovery | directly covered (E2E) | workspace-flows "recovery manual-only" + `recovery-revocation-withdrawal-eligibility.test.tsx` |
| Credential revocation | directly covered (E2E) | workspace-flows "revocation Pending user action" + `recovery-…-eligibility.test.tsx` |
| Withdrawal blockers | component-tested only | `recovery-revocation-withdrawal-eligibility.test.tsx` |
| Wallet add/remove | directly covered (E2E) | workspace-flows "last/primary cannot be removed" + `comms-wallets.test.tsx` |
| Email verification | component-tested only | `comms-wallets.test.tsx` |
| Push verification | component-tested only | `comms-wallets.test.tsx` |
| Eligibility expiry | component-tested only | `recovery-revocation-withdrawal-eligibility.test.tsx` |
| Notification failure during emergency | component-tested only | `comms-wallets.test.tsx` (delivery failure never implies emergency stopped) |
| Independent emergency gateway | directly covered (E2E) | lifecycle "gateway pinned at top, independent domain" + `funding-gateway.test.tsx` |

No required flow is "not covered"; every flow is at least component-tested, and the
highest-risk money/safety flows are directly E2E-covered.

---

## 6. Feature completeness matrix

Status legend: **usable-local** (fully usable against local/mocked backend),
**ext-blocked** (implemented; gated by an external Plan 3/4 gate), **read-only**,
**fixture-verified**, **links-out** (links to an independent service).

| Feature | Route | Component | Query hook | Command hook | Backend op | Unit/component test | Playwright | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Creation flow | `/create` | `creation-flow.tsx` | useAgent/useStrategyVersions/useReadiness | draft/create | POST drafts | ✓ | ✓ | usable-local |
| Backtesting | `/create` | `backtest.tsx` | useBacktests | run backtest | POST backtests | ✓ | ✓ | usable-local (historical, labeled) |
| Mandates | `/agent` | `risk-panel.tsx` | useEffectiveRisk | createMandate | POST mandates | ✓ | (via risk) | usable-local |
| Effective-risk authorization | `/agent` | `risk-panel.tsx` | useEffectiveRisk | useAuthorizeAdditionalRisk | POST risk-authorizations | ✓ | component | usable-local |
| Creation fee | `/agent`,`/create` | `creation-fee.tsx` | useCreationFee/useFeeObligations | — | GET fee | ✓ | component | ext-blocked (never live-ready) |
| Funding | `/agent`,`/create` | `funding.tsx` | deposit-status | createIntent | POST funding/intents | ✓ | ✓ | ext-blocked (registry fail-closed) |
| Readiness | `/agent`,`/create` | `readiness-panel.tsx` | useReadiness | — | GET readiness | ✓ | ✓ | read-only |
| Activation | `/agent`,`/create` | `activation.tsx` | useReadiness | useActivation | POST activate | ✓ | component | ext-blocked (BLOCKED_REQUIRED) |
| Positions & balances | `/agent` | `dashboard.tsx` | usePositions/useBalances | — | GET positions/balances | ✓ | (workspace render) | read-only |
| Orders & fills | `/agent` | `dashboard.tsx` | useOrders/useFills | — | GET orders/fills | ✓ | (workspace render) | read-only |
| Timeline | `/agent` | `execution-timeline.tsx` | useTimeline | — | GET timeline | ✓ | component | read-only |
| Strategy updates | `/agent`,`/create` | `strategy-versions.tsx` | useStrategyVersions | create/activate | POST strategy-versions | ✓ | component | usable-local |
| Risk reductions | `/agent` | `risk-panel.tsx` | useEffectiveRisk | createMandate | POST mandates | ✓ | component | usable-local |
| Halt | `/agent` | `kill-switch.tsx` | useEmergencyStatus | useHalt | POST halt | ✓ | ✓ | usable-local |
| Emergency exit | `/agent` | `kill-switch.tsx` | useEmergencyStatus | — | GET emergency-status | ✓ | ✓ | read-only |
| Recovery | `/agent` | `recovery.tsx` | useRecovery | useRequestRecovery | POST recovery | ✓ | ✓ | usable-local |
| Credential revocation | `/agent` | `revocation.tsx` | useRevocationStatus | useRequestRevocation | POST credentials/revocation | ✓ | ✓ | usable-local |
| Withdrawal readiness | `/agent` | `withdrawal.tsx` | useWithdrawalReadiness | — | GET withdrawal-readiness | ✓ | component | read-only |
| Eligibility | `/agent` | `eligibility.tsx` | useEligibility | — | GET eligibility | ✓ | component | read-only (fails closed) |
| Email | `/agent` | `email-verification.tsx` | email-readiness | request/confirm | POST email-verification | ✓ | component | usable-local |
| Push | `/agent` | `push.tsx` | usePushReadiness | subscribe/test | POST push | ✓ | component | usable-local |
| Notifications | `/agent` | `notification-center.tsx` | useNotifications | — | GET notifications | ✓ | component | read-only |
| Multi-wallet management | `/agent` | `wallets/wallet-manager.tsx` | useWallets | add/verify/remove | /auth/wallets* | ✓ | ✓ | usable-local |
| Emergency gateway | `/agent` | `emergency-gateway-link.tsx` | — | — | (independent service) | ✓ | ✓ | links-out |

No feature is labeled complete solely because a component exists; each row lists its
route, hooks, backend op, tests, and true operational status.

---

## 7. Paper-removal final inventory

- **Routes removed → redirect stubs:** `apps/web/app/(app)/vaults/page.tsx`,
  `apps/web/app/(app)/vaults/detail/page.tsx` (each now `redirect("/feed")`, 146 B).
- **Routes redirected (destination / status):**
  - In-app: `/vaults`, `/vaults/detail` → client `NEXT_REDIRECT` to `/feed` (served
    HTML executes the redirect; confirmed in `out/vaults/index.html`).
  - Edge (`apps/web/public/_redirects`): `/vaults /feed 301` and `/vaults/* /feed 301`.
  - `apps/app/app/agents/page.tsx` (paper-era "workspace unavailable" stub) →
    `redirect("/")` (the live agents home).
- **Navigation links removed:** "Agent Vaults" `href="/vaults"` from `apps/web/components/navbar.tsx`.
- **Components deleted (as performance UI):** the vault list and vault-detail page
  bodies (recharts NAV/return/vs-hold UI) — replaced by the stubs above.
- **Components converted:** `apps/app/components/test-results.tsx` badge relabeled
  "Simulated — no capital at risk" → "Historical backtest — not live · not predictive".
- **API client methods removed:** `api.strategies`, `api.strategyDetail`,
  `api.strategyCandles` (all `/marketplace/strategies*`, paper-vault-snapshot-backed).
- **Runtime types removed:** `StrategyMarketplace`, `StrategyHistoryPoint`,
  `StrategyDriver`, `TradeAction`, `StrategyTrade`, `StrategyDetail`, `CandlePoint`,
  `StrategyCandles` (no live importers).
- **Mock datasets removed:** none present in runtime code (paper data was
  backend-served; no client-side mock dataset existed).
- **Environment flags removed:** none — no `*PAPER*`/`ENABLE_PAPER`/`USE_SIMULATION`
  flag existed in either frontend.
- **Marketing copy changed:** comments referencing "paper/shadow modes" scrubbed in
  `apps/web/lib/types.ts`, `apps/app/components/agent-workspace.tsx`,
  `apps/app/app/agents/page.tsx`.
- **Pages retained only for historical backtesting:** `apps/app/features/live-agents/backtest.tsx`
  (separate, mandatory non-predictive labels); `apps/app/components/test-results.tsx`
  (pre-deploy historical/replay backtest surface, labeled non-predictive).

### Release-gate allowlist (`scripts/scan-no-paper.mjs`)

Scans `apps/{app,web}/{app,components,lib,features}`; exempts paths containing
`node_modules`, `.next`, `out`, `.wrangler`, `test`, `e2e`, `.test.`, `.spec.`, and
`backtest` (the labeled historical-backtest code). Forbidden = paper/shadow/simulated-live
wording **plus** structural anchors for the vault surface: `api.strategies*(`,
`getJson<Strategy*`, quoted `/marketplace/strategies`, any quoted `/vaults` path,
`vault pnl`. A parametrized self-test proves the gate fails on all six reintroduction
forms; the gate resolves its roots from the script (CWD-independent).

### Remaining occurrences of flagged terms (all justified)

| Term | Remaining (runtime) | Justification |
| --- | --- | --- |
| paper | redirect-stub + dead-code removal-marker comments only (`agents/page.tsx`, `vaults/*`, `lib/api.ts`, `lib/types.ts`) | comments documenting the removal; no runtime behavior |
| simulated | none | — |
| simulation | `apps/web/lib/api.ts:187` comment ("run a simulation server-side" for model generation/backtest timeouts) | backtest/generation context, comment only |
| shadow | `globals.css` `box-shadow`; `shadow-[inset…]` Tailwind classes in tables | CSS styling, not shadow-execution |
| vault performance | none (only removal-marker comments + `launchpad-navbar.tsx:8` comment) | comments only; no route/link/data |
| backtest | `features/live-agents/backtest.tsx`, `creation-flow.tsx`, `hooks.ts`, `purp.ts`, `test-results.tsx`, `lib/launchpad.ts` (TEST_LABEL/TEST_BLURB), `types.ts` `TestType` | the explicitly-approved historical-backtest feature, labeled "not live / not predictive / not a guarantee" |

---

## 8. Independent review evidence

### Round 1 — full feature set

- **Reviewed range:** the Plan 5 feature commits through `480b5e6` (feature set +
  funding fix), surfaces: `apps/app/features/live-agents/*`, `features/wallets/*`,
  `app/*` routes, `lib/live/*`, `lib/purp.ts`, `packages/purp-client/src/index.ts`.
- **Scope:** optimistic-state avoidance, emergency/kill-switch, secrets/dangerous
  DOM/client-calldata, cross-user/agent isolation, multi-wallet contract, UX honesty.
- **Findings & fixes (all in `70530cc`, tests in `review-fixes.test.tsx`):**
  - **High H1** — funding wallet/chain guard inert without connector props → fail-closed. Regression test ✓.
  - **Medium M2** — 401 on a command swallowed → `MutationCache.onError` → session expiry. Test ✓.
  - **Medium M3** — funding amount coerced via `Number` (precision loss) → reject non-integer/unsafe. Test ✓.
  - **Medium M4** — queries firing pre-session → gated on `hasSession`. (covered by session-safety) ✓.
  - **Low L5–L8** — kill-switch UNKNOWN signal, wallet fixture shape, real mandate inputs, gateway origin validation. Fixed.
- **Verdict after fixes:** invariants upheld; no High/Medium open.

### Round 2 — removal + foundation increment

- **Reviewed range:** `f0d6be8..80b3289` (vault removal, apps/web foundation,
  gate/drift hardening, kill-switch warning).
- **Scope (explicit):** paper-removal completeness, release-gate robustness, test
  faithfulness (MSW/node-env split/axe), kill-switch behavior, shared-type regressions.
- **Findings & fixes (all in `52ad9b3`):**
  - **Medium M1** — gate missed `href={…}`/template/`location=` `/vaults` forms → generic quoted-path rule. Parametrized self-test ✓.
  - **Medium M2** — kill-switch `alwaysVisible` had no UNKNOWN branch → RESOLVED-state allowlist. Test ✓ (`killswitch-readiness.test.tsx`).
  - **Medium M3** — chip still rendered "HALTED" with exposure → shows "Exposure remains". Tests ✓ (`features.test.tsx`, e2e).
  - **Low L1–L2** — numeric zero-check + wording; parametrized gate self-test. Fixed.
  - **Informational** — `typecheck` scripts added; postcss/CSP notes.
- **Verdict after fixes:** clean; no critical/high; all Medium fixed with regression tests.

Combined, the final review scope covered: session/cache isolation, multi-wallet
identity, funding transaction verification, precision validation, paper-removal
completeness, readiness bypass resistance, kill-switch behavior, emergency UI,
cross-agent isolation, bundle secrets, unsafe HTML, external links, accessibility,
and CSP/clickjacking controls.

---

## 9. Dependency advisory record (PostCSS)

- **Advisories:**
  - `GHSA-qx2v-qp2m-jg93` — XSS via unescaped `</style>` in CSS stringify output (CVSS 6.1).
  - `GHSA-6g55-p6wh-862q` — arbitrary file read via attacker-controlled `sourceMappingURL` (CVSS 7.5).
  - `GHSA-r28c-9q8g-f849` — path traversal via previous-source-map auto-loading (CVSS 7.5).
- **Vulnerable versions:** `postcss <= 8.5.17`.
- **Dependency path:** build toolchain only — `next@14.2.35 → postcss@8.4.31`,
  `tailwindcss@3.4.6 → postcss` (via `postcss-import`/`postcss-js`/`postcss-load-config`),
  `autoprefixer@10.4.19 → postcss@8.4.39`, `@vitejs/plugin-react → vite@5 → postcss@8.5.25`.
- **Build-time only:** yes — PostCSS runs during `next build`/Tailwind CSS processing.
- **Absent from emitted bundle:** confirmed — `grep -rl postcss apps/app/out/_next`
  returns nothing; PostCSS ships no runtime code to the browser.
- **Compensating controls:** CSS inputs are first-party (no untrusted CSS is
  processed); CI runs on trusted source; static export ships only compiled CSS.
- **Remediation target:** upgrade path is `next@16.2.12` (semver-major) — deferred to
  a dedicated framework-upgrade task to avoid destabilizing the static-export /
  Cloudflare Pages pipeline during Plan 5.
- **Reconsider if:** the build ever processes untrusted/third-party CSS, or PostCSS
  becomes reachable at runtime, or a non-major fixed `postcss` becomes available.

---

## 10. CSP / security-headers record

Both apps ship an identical `public/_headers` (emitted to `out/_headers`):

```
/*
  X-Frame-Options: DENY
  Content-Security-Policy: frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
  Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=(), usb=()
  Cross-Origin-Opener-Policy: same-origin
```

**Enforced now:** frame-ancestors `'none'` (+ `X-Frame-Options: DENY`) — clickjacking;
object-src `'none'`; base-uri `'self'`; form-action `'self'`; MIME `nosniff`;
Referrer-Policy `strict-origin-when-cross-origin`; a restrictive Permissions-Policy;
COOP `same-origin`.

**Incomplete (launch gate):** production `script-src`; environment-aware `connect-src`
(the API host is `NEXT_PUBLIC_API_BASE_URL`-driven and needs per-environment
templating + QA); CSP `report-uri`/`report-to` endpoint; violation monitoring. A
reviewed production CSP remains a launch gate.

---

## 11. Standing confirmations

- **No mainnet transaction** occurred in any automated run; the fail-closed contract
  registry makes real mainnet deposits impossible.
- **All Plan 3/4 external gates remain `BLOCKED_REQUIRED`** (readiness renders
  `SIGNING_DOMAIN_VERIFICATION` as `BLOCKED_REQUIRED`; MAINNET_BLOCKED display state).
- **Performance-fee collection remains unimplemented** — fee obligations are accrued
  and surfaced read-only; no fee is actually collected/charged.
- **Real funding and real provider integrations remain externally blocked**
  (contract registry unverified; Lighter deposit boundary unresolved; funding UI
  stays UNAVAILABLE on `CONTRACT_REGISTRY_UNVERIFIED`).
