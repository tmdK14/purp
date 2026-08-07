# Plan 6A.1 — Group 19: Dependency remediation (isolated branch)

Branch: `live-trading/plan-6a-dependency-remediation` from **bf58b40** (approved Plan 5
head). **Must not be merged into `plan-6a` without explicit approval.** Isolated worktree
used (`/c/purp-workspace/purp-deps`).

## Pre-change baseline (captured)
- Package manager: npm 11.8.0; node 24.13.1.
- `next`: `^14.2.35` in both `apps/app` and `apps/web`.
- Lock-file sha256 (baseline):
  - `apps/app/package-lock.json` = `aa24fae00219ab6d512229b3c3f962d67462b3939a6323e981ecf5d00ba0b508`
  - `apps/web/package-lock.json` = `6d887d91a2ff762a1169e5c78ca23829eb9245b6fd03fe316f6176ba5fc631c8`

## Accurate advisory picture (CORRECTS the earlier "3 PostCSS advisories" record)
`npm audit --package-lock-only --omit=dev` reports **2 vulnerable prod packages, both High**:
- **`next` @ 14.2.35** — a **large** advisory set folded into one package entry, incl.
  `GHSA-9g9p-9gw9-jx7f` (Image Optimizer DoS), `GHSA-h25m-26qc-wcjf` (RSC DoS),
  `GHSA-ggv3-7p47-pfv8` (rewrites request smuggling), `GHSA-3x4c-7xq6-9pq8` (image disk
  cache growth), `GHSA-q4gf-8mx6-v5v3`/`GHSA-8h8q-6873-q5fj` (RSC DoS),
  `GHSA-3g8h-86w9-wvmq` (middleware cache poisoning), `GHSA-ffhc-5mcf-pf4q` (App-Router
  **XSS** with CSP nonces), `GHSA-vfv6-92ff-j949` (RSC cache poisoning),
  `GHSA-gx5p-jg67-6x7h` (beforeInteractive **XSS**), `GHSA-h64f-5h5j-jqjh` (Image
  Optimization DoS), and more.
- **`postcss` @ <=8.5.17** (nested under `next`) — `GHSA-qx2v-qp2m-jg93`,
  `GHSA-6g55-p6wh-862q`, `GHSA-r28c-9q8g-f849` (build-time).

**Reachability note (both apps are `output: "export"` static sites, no Node server):**
the server-side `next` advisories (Image Optimizer, middleware, rewrites, RSC/SSR DoS,
request smuggling) **do not apply** to a static export with no Next.js server runtime; the
**client-relevant** items to assess are the App-Router/beforeInteractive **XSS** advisories.
`postcss` is build-time only (absent from the emitted `out/_next` bundle). **Both packages
are remediated by upgrading to `next@16` (semver-major).**

## Remediation procedure (queued to run cleanly on the isolated branch)
Executed on `plan-6a-dependency-remediation` only, after the full backend suite completes
(to avoid CPU contention skewing signal):
```
apps/app $ npm install next@16 && npm ci
apps/web $ npm install next@16 && npm ci
# per app: npm audit --omit=dev ; npm run build ; npx vitest run ; npx playwright test (app) ;
#          axe ; npm run scan:secrets ; npm run check:client-drift ; static-export verify
```
Lockfile + generated-output changes are reviewed as part of the diff; rollback reverts the
lockfiles too. **Next 16 is a major upgrade** (async request APIs and other breaking
changes) — the outcome is classified at the 6A.1 checkpoint as **recommended for merge ·
rejected and reverted · blocked · or proposed for signed risk acceptance**, with full
verification evidence. No auto-merge; explicit approval required to merge into `plan-6a`.

## Execution result (attempted `next@16` on the isolated branch)

Attempted `npm install next@16` in a clean worktree of `live-trading/plan-6a-dependency-remediation`
(base `bf58b40`), then `npm run build` (apps/app static export):

- **Install:** succeeded (`next` → `^16.2.12`).
- **Build: FAILED.** `next@16` defaults to **Turbopack** for `next build`, which fails to
  resolve this monorepo's tsconfig-path + cross-package imports:
  `Module not found: Can't resolve '../web/tailwind.config'`, `'@/lib/api'`, `'@/lib/launchpad'`,
  `'@/lib/utils'`, `'@/lib/wallet'`, `'@purp/client'` (9 errors). This is a **breaking change**
  requiring a dedicated migration (Turbopack resolution config or an explicit webpack-build
  flag + workspace-import restructuring), not a drop-in upgrade.
- **Post-upgrade audit:** `next@16` reduces the `next` advisories but `npm audit --omit=dev`
  still reports **3 High**, and the full tree (incl. dev toolchain) shows a **critical** from
  other transitive deps — so the upgrade does not cleanly clear the advisory set either.
- The failed attempt was **discarded** (not committed); the branch remains clean at `bf58b40`.

## Classification (charter Correction 6): **BLOCKED → proposed for signed risk acceptance**

`next@16` cannot be safely landed within 6A.1 (build fails; needs a dedicated Next-16/
Turbopack migration outside 6A.1 scope). Interim risk assessment: both apps are **static
exports with no Next.js server runtime**, so the numerous **server-side** `next@14`
advisories (Image Optimizer, middleware, rewrites, RSC/SSR DoS, request smuggling) **do not
apply**; the **client-relevant** App-Router/beforeInteractive **XSS** advisories require CSP
mitigation (the report-only CSP + `object-src 'none'`/no-`unsafe-eval` posture partially
mitigates) and code assessment; `postcss` is **build-time only** (absent from `out/_next`).

**Recommendation:** schedule a **dedicated Next-16 migration** (own branch, Turbopack/webpack
resolution fix + full re-verification). Until then, a **signed risk acceptance** is required
before Plan 7 — **no unresolved High may silently proceed to public launch** (charter §16).
This decision requires a named Security owner (BLOCKED_REQUIRED).
