# Plan 6 — Pre-Execution Report (planning only)

Status: **not started.** This is a pre-execution analysis. No Plan 6 code, schema,
migration, or configuration has been written. It exists to scope Plan 6 against the
items Plan 5 explicitly left blocked or deferred, and to surface prerequisites,
risks, and decisions that must be confirmed before implementation begins.

Baseline: Plan 5 approved-of-record at `bf58b40` on `live-trading/plan-5`
(see `plan5-approval-of-record.md`). Alembic head `live11walletbind01`.

## 1. What Plan 5 leaves blocked or deferred (candidate Plan 6 inputs)

These are the concrete, documented gates and deferrals — the natural Plan 6 surface.
The authoritative Plan 6 scope must be confirmed before work starts.

### External gates (remain `BLOCKED_REQUIRED`)
1. **Signing-domain verification** (Plan 3 gate) — readiness renders
   `SIGNING_DOMAIN_VERIFICATION` as `BLOCKED_REQUIRED`; mainnet stays blocked until
   the signing domain is verified out-of-band.
2. **Contract-registry verification / real funding** — funding stays UNAVAILABLE on
   `CONTRACT_REGISTRY_UNVERIFIED`; the Lighter/Robinhood Chain deposit boundary is
   unresolved. Real deposits are impossible until a verified registry entry exists.
3. **Real provider integrations** — live Lighter execution/settlement and any real
   funding rail are externally blocked.
4. **Mainnet enablement** — no mainnet transaction may occur until the above clear;
   the frontend never enables mainnet via a flag (backend-gated).

### Unimplemented / deferred by design
5. **Performance-fee collection** — obligations are accrued and shown read-only; no
   fee is actually collected/charged. Collection execution is unimplemented.
6. **Production CSP** — `script-src` and environment-aware `connect-src`, plus a CSP
   `report-uri`/`report-to` endpoint and violation monitoring, are not yet shipped
   (a reviewed production CSP is a launch gate).
7. **PostCSS advisories / framework upgrade** — 3 build-time PostCSS advisories
   (`GHSA-qx2v-qp2m-jg93`, `GHSA-6g55-p6wh-862q`, `GHSA-r28c-9q8g-f849`) whose only
   non-major fix is `next@16` (semver-major); deferred to a dedicated upgrade task.
8. **Two accepted baseline backend failures** — public performance-series tests
   (`test_v1_public_subresources.py`), unrelated to live trading; either fix or
   formally waive.

## 2. Prerequisites before Plan 6 implementation

- **Confirm the exact Plan 6 charter.** This report infers scope from deferrals; the
  real Plan 6 definition must be provided/confirmed (which of §1 items are in scope,
  and their order).
- **External artifacts required and owned outside the codebase:** verified signing
  domain; a verified contract-registry entry (chain id, token, spender, destination,
  registry version) for the target environment; live Lighter/provider credentials
  and endpoints; a decision on the fee-collection rail.
- **Safety invariants that must not regress:** fail-closed registry; no client-built
  calldata; kill-switch always visible + truthful; no optimistic financial state;
  session/cache identity isolation; readiness never locally inferred; all financial
  values backend-authoritative.

## 3. Risk register (for Plan 6)

- **Mainnet money-movement risk (High).** Any real-funding work must stay
  fail-closed, be reviewed independently, and never be exercised against mainnet in
  automated tests. Enable strictly behind verified backend gates.
- **Fee-collection correctness (High).** Collection touches real balances and HWM
  accounting; requires idempotency, reconciliation, and audit — orchestrator-owned.
- **CSP tightening breakage (Medium).** A production `script-src`/`connect-src` can
  break the app or API calls; needs per-environment templating and staged QA with a
  report-only phase before enforce.
- **Next 16 upgrade (Medium).** Major upgrade risks the static-export / Cloudflare
  Pages pipeline; isolate as its own task with full build + E2E re-verification.
- **Contract migration/schema changes (Medium).** Any new backend tables/migrations
  extend the Alembic chain past `live11walletbind01`; keep migrations reversible and
  under orchestrator control.

## 4. Proposed sequencing (subject to confirmation)

1. Confirm Plan 6 charter + external artifacts (blocking).
2. Signing-domain + contract-registry verification path (unblocks funding readiness).
3. Real funding/provider integration behind verified gates, fail-closed, testnet-first.
4. Performance-fee collection (idempotent, reconciled, audited).
5. Production CSP (report-only → enforce) + violation monitoring.
6. Next 16 / PostCSS remediation as an isolated upgrade task.
7. Resolve or formally waive the two baseline public performance-series failures.

## 5. Explicit stop

Plan 6 implementation has **not** begun and will not begin until its charter is
confirmed. No mainnet transaction will occur; all Plan 3/4 gates remain
`BLOCKED_REQUIRED` until externally verified.
