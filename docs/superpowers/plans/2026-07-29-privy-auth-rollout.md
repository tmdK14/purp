# Privy Auth — Cross-Repository Rollout Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. This plan coordinates two repositories and external Privy configuration. Steps use checkbox (`- [ ]`) syntax. Every stage has an explicit **GO / NO-GO** gate — do not proceed past a NO-GO.

**Goal:** Safely roll out the Privy hybrid login across `purp` (backend) and `purp-app` (frontend) in this strict order — **backend branch → staging deploy → migration → backend enablement + smoke → generate client from the pinned backend OpenAPI → isolated frontend-branch preview → review → merge → production** — with the frontend switched to Privy mode only after the backend exchange is proven end-to-end, and with a clean rollback at every stage. **Neither branch is merged to `main` until the frontend preview is reviewed and approved (Stage 4.5).**

**Architecture:** Two independent deploys, **both on Railway** (backend API service + the existing Railway frontend service used in the current deployment — the same `purp-app` Railway service/preview pattern already in use; **do not** introduce a Cloudflare Pages deploy unless a separate Cloudflare migration is explicitly approved). Gated by feature flags: backend `PURP_PRIVY_AUTH_ENABLED`, frontend `NEXT_PUBLIC_PURP_PRIVY_AUTH_ENABLED` (+ `NEXT_PUBLIC_PRIVY_APP_ID`). Separate Privy apps per environment. No changes to execution custody or live-trading flags at any stage.

**Depends on:** backend plan `2026-07-29-privy-auth-backend.md` and frontend plan `2026-07-29-privy-auth-frontend.md`. Staging/preview is exercised from the **feature branches** (`feat/privy-auth-backend`, `feat/privy-auth-frontend`); merge to `main` occurs only at Stage 4.5 after preview review.

## Global Constraints

- No owner_address migration; no Privy DID conversion of ownership; no wallet switching.
- No execution-key/custody changes; no live-trading flag changes (`PURP_EXECUTION_*`, `PURP_AGENT_LIVE_*` untouched at every stage).
- No delegated wallets. No token logging. No access/identity-token persistence. No automatic legacy fallback.
- Backend enabled before frontend; migration before endpoint enablement; frontend Privy mode only after backend proven.

**Base SHAs:** purp `origin/main` = `dfe203247f4a5161eda89200b556e5872c0506a3`; purp-app `origin/main` = `a8808370e9abf5d8d73a5a72453a92cae0b611c8`.

---

## Environment matrix

| Item | Preview/Staging | Production |
|------|-----------------|------------|
| Privy app | dedicated **non-prod** Privy app | dedicated **prod** Privy app |
| `NEXT_PUBLIC_PRIVY_APP_ID` | non-prod app id | prod app id |
| Backend `PURP_PRIVY_APP_ID` / `PURP_PRIVY_VERIFICATION_KEY` | non-prod values | prod values |
| `PURP_PRIVY_IDENTITY_MAX_AGE_SECONDS` | 300 | 300 |
| `PURP_PRIVY_APP_SECRET` | set only if REST fallback used | set only if REST fallback used |
| Frontend origin (Railway) | `https://<preview>.up.railway.app`, `https://purp-app-staging.up.railway.app` | `https://app.purp.win` (custom domain → Railway) |
| Backend CORS origins (`PURP_CORS_ORIGINS`) | exact preview + staging origins | exact prod origin(s) |

**Env-name note (from backend plan):** concrete backend env vars carry the `PURP_` prefix: `PURP_PRIVY_AUTH_ENABLED`, `PURP_PRIVY_APP_ID`, `PURP_PRIVY_VERIFICATION_KEY`, `PURP_PRIVY_IDENTITY_MAX_AGE_SECONDS`, `PURP_PRIVY_APP_SECRET`. The spec's logical names (`PRIVY_APP_ID`, etc.) map to these.

---

## Stage 0: Privy dashboard configuration (both environments)

- [ ] **Create two Privy apps** (non-prod, prod). Never share app id/secret/verification key across environments.
- [ ] **Enable identity tokens** for each app (required for `linked_accounts`; the exchange fails closed without it).
- [ ] **Login providers:** enable email, Google (and any approved socials), and external wallet. Configure each social provider's **OAuth redirect domains** to the exact frontend origins for that environment (preview/staging vs prod).
- [ ] **Embedded-wallet policy:** create-on-login for users without wallets; **user-controlled only** — no delegated/authorization-key signing.
- [ ] **Allowed origins:** set each app's allowed origins to the exact frontend origins in the matrix (no wildcards).
- [ ] **Export verification keys** for each app; store them in the corresponding backend secret store (never in git).

**GO/NO-GO Gate 0:** identity tokens enabled on both apps; redirect domains match exact origins; verification keys stored as backend secrets. NO-GO if any app shares credentials across environments.

---

## Stage 1: Deploy backend BRANCH to staging, DISABLED (no merge yet)

- [ ] **Deploy the backend feature branch** `feat/privy-auth-backend` to the **staging** Railway API service directly from the branch (Railway branch/preview deploy). **Do NOT merge to `main` yet** — merge happens at Stage 4.5 after preview review.
- [ ] **Set staging backend env** with the flag OFF and Privy values present:
```bash
# Railway staging service variables
PURP_PRIVY_AUTH_ENABLED=false
PURP_PRIVY_APP_ID=<non-prod app id>
PURP_PRIVY_VERIFICATION_KEY=<non-prod PEM>
PURP_PRIVY_IDENTITY_MAX_AGE_SECONDS=300
PURP_CORS_ORIGINS=https://<preview>.up.railway.app,https://purp-app-staging.up.railway.app
```
- [ ] **Deploy backend** to staging. With the flag OFF, `POST /auth/privy/exchange` returns 404.
- [ ] **Verify no execution/live-trading env changed:** confirm `PURP_EXECUTION_ENABLED`, `PURP_AGENT_LIVE_TRADING_ENABLED` are unchanged from their prior values.

**GO/NO-GO Gate 1 (commands):**
```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST https://<staging-api>/auth/privy/exchange \
  -H "Authorization: Bearer x" -H "privy-id-token: y" -H "Content-Type: application/json" -d '{"address":"0x0","nonce":"n","signature":"s"}'
# expect: 404  (flag off)
curl -s -X POST https://<staging-api>/auth/nonce -H "Content-Type: application/json" -d '{"address":"0x0000000000000000000000000000000000000001"}' | grep -q message && echo "legacy nonce OK"
```
Expected: `404` for exchange (disabled), legacy nonce OK. NO-GO if legacy auth regressed or any execution flag changed.

---

## Stage 2: Database migration (staging, before enablement)

- [ ] **Run the additive migration** on the staging database BEFORE enabling the flag:
```bash
# in the staging backend release/one-off
cd apps/api && alembic upgrade head
alembic heads   # expect a single head: privy0001
```
- [ ] **Verify table** exists and is empty:
```bash
# staging DB (psql)
psql "$DATABASE_URL" -c "\d+ privy_identities"
psql "$DATABASE_URL" -c "SELECT count(*) FROM privy_identities;"   # expect 0
```

**GO/NO-GO Gate 2:** `privy_identities` present with PK on `privy_user_id`, UNIQUE on `primary_wallet_address`; single Alembic head. Rollback available: `alembic downgrade -1`. NO-GO if migration is not additive or head is branched.

---

## Stage 3: Enable backend exchange (staging) + integration verification

- [ ] **Enable the flag** on staging backend and redeploy/restart:
```bash
PURP_PRIVY_AUTH_ENABLED=true
```
- [ ] **Backend integration smoke — via a REDACTED script (no tokens on the command line or in logs).** Do **not** paste access/identity/Purp tokens into shell history or CI logs. Use `apps/api/scripts/privy_smoke.sh` (committed; reads secrets from env/files it never echoes, prints only HTTP status codes and PASS/FAIL):
```bash
# apps/api/scripts/privy_smoke.sh  (redacted; secrets come from a git-ignored env file, never echoed)
set -euo pipefail
: "${STAGING_API:?}"; : "${SMOKE_ENV_FILE:?}"   # SMOKE_ENV_FILE holds ADDR + a signer; git-ignored
# The script: fetches a nonce, signs it with the linked wallet via a local signer, calls
# /auth/privy/exchange, then /auth/me, then /auth/logout, then /auth/me again.
# It prints ONLY: "exchange=<code> me=<code> logout=<code> me_after=<code>" and asserts 200/200/204/401.
# It NEVER prints token/nonce/signature values (set +x enforced; curl uses --data @file, -o /dev/null).
./apps/api/scripts/privy_smoke.sh    # expect: exchange=200 me=200 logout=204 me_after=401  → PASS
```
- [ ] **Negative checks (same redacted script, flags):** replay the same nonce → 401; exchange with an unlinked address → 401. These print only status codes.
- [ ] **Cross-DID / same-wallet 409 is verified by an AUTOMATED integration test, not manual smoke.** Privy typically prevents linking one ethereum wallet to two different DIDs, so this state cannot be reliably produced through real non-prod accounts. It is covered deterministically by backend `test_cross_did_same_wallet_generic_409` / `test_mismatch_is_409_structured` (Tasks 4-5) and the design §14 race matrix. Only assert the same-DID-different-wallet 409 manually if a real second linked wallet is available.
- [ ] **Confirm the mandatory Postgres concurrency job is green** (backend plan Task 7 Step 3): the required `pytest -m postgres` CI job passed for this branch (exactly-one-winner on same-nonce; single binding on concurrent first-login).
- [ ] **Generate the frontend API client from the PINNED backend OpenAPI** (only now, after the endpoint is proven on staging):
```bash
cd purp-app && NEXT_PUBLIC_API_BASE_URL=https://<staging-api> npm run api:generate
git diff --stat lib/generated/api-schema.d.ts   # should include /auth/privy/exchange
```
Commit the regenerated client on `feat/privy-auth-frontend` (still a branch — not merged).

**GO/NO-GO Gate 3:** full `nonce → sign → exchange(200) → /auth/me(200) → logout(204) → /auth/me(401)` passes; replay=401; unlinked=401; cross-DID=409; a `privy_identities` row was created for the bound wallet; the Postgres concurrency job is green; the generated client contains `/auth/privy/exchange`. NO-GO otherwise → set `PURP_PRIVY_AUTH_ENABLED=false` and investigate.

---

## Stage 4: Isolated frontend-BRANCH preview (Privy mode ON, pointed at proven staging backend)

**No merge here.** The preview is built and deployed from the `feat/privy-auth-frontend` branch (with the generated client from Stage 3) to an **isolated Railway preview service** — mirroring the existing `purp-app` Railway preview pattern. Merging to `main` is deferred to Stage 4.5.

- [ ] **Build a preview from the branch** with Privy mode ON:
```bash
cd purp-app   # on feat/privy-auth-frontend
NEXT_PUBLIC_API_BASE_URL=https://<staging-api> \
NEXT_PUBLIC_PURP_PRIVY_AUTH_ENABLED=true \
NEXT_PUBLIC_PRIVY_APP_ID=<non-prod app id> \
npm run build
```
- [ ] **Secret-free bundle check** (frontend plan Task 6, with build-time sentinel injection):
```bash
npm test -- test/bundle-no-secrets.test.ts   # expect PASS: injected sentinels + secret markers absent from out/
```
- [ ] **Deploy `out/` to an isolated Railway preview service** (branch deploy). Confirm the preview origin is in staging `PURP_CORS_ORIGINS` and in the non-prod Privy allowed origins/redirect domains. Confirm the CSP (`scripts/generate-headers.mjs`) allows the Privy origins (`connect-src`/`frame-src`/`script-src`) — see frontend plan.
- [ ] **Full browser smoke on the preview:** email/social login → embedded wallet → exchange → authenticated menu → protected page loads → sign out (Privy logout + local cleared). Repeat with an external linked wallet, and with a connected-but-not-linked wallet (must trigger linking → refresh → exchange). Confirm the existing `ConnectWallet` control (compact `compact` prop + mobile-drawer instance) is used and legacy UI is not shown.

**GO/NO-GO Gate 4:** end-to-end browser flow works on the branch preview against staging; CORS + CSP pass (no preflight failures for `privy-id-token`, no CSP blocks of Privy); no Privy secret/sentinel in bundle; the existing wallet control intact. NO-GO otherwise.

---

## Stage 4.5: Review & merge (gate before production)

- [ ] **Independent review** of both branches and the preview evidence (reviewer/PR review): backend `feat/privy-auth-backend`, frontend `feat/privy-auth-frontend`, Stage 3 smoke + Postgres job, Stage 4 browser evidence.
- [ ] **Only after preview approval, merge** `feat/privy-auth-backend` → `purp` `main` and `feat/privy-auth-frontend` → `purp-app` `main` (via PR/review). The design-doc cherry-pick travels with the backend branch.

**GO/NO-GO Gate 4.5:** preview reviewed and approved; both branches merged to their respective `main`. **Do not proceed to production without this approval + merge.** NO-GO → keep on branches and iterate.

---

## Stage 5: Production backend (migrate, deploy DISABLED, then enable)

- [ ] **Deploy backend to production with the flag OFF** and prod Privy values set (verification key from prod Privy app), exact prod CORS origins.
- [ ] **Migrate prod DB before enabling:**
```bash
cd apps/api && alembic upgrade head && alembic heads   # single head privy0001
```
- [ ] **Gate 5a (disabled):** `POST /auth/privy/exchange` → 404 in prod; legacy auth healthy; execution/live-trading flags unchanged.
- [ ] **Enable prod exchange:** set `PURP_PRIVY_AUTH_ENABLED=true`, redeploy.
- [ ] **Gate 5b (enabled):** repeat the Stage 3 integration smoke against the **prod** API with a prod-Privy test account (non-destructive; use a throwaway login). Expect the same 200/204/401/409 results.

**GO/NO-GO Gate 5:** prod migration additive + single head; disabled→404 proven before enable; enabled smoke passes. Rollback: `PURP_PRIVY_AUTH_ENABLED=false` (instant), `alembic downgrade -1` (full revert).

---

## Stage 6: Enable production frontend Privy mode (only after backend proven)

- [ ] **Build prod frontend** with Privy mode ON pointing at the prod API:
```bash
NEXT_PUBLIC_API_BASE_URL=https://api.purp.win \
NEXT_PUBLIC_PURP_PRIVY_AUTH_ENABLED=true \
NEXT_PUBLIC_PRIVY_APP_ID=<prod app id> \
npm run build
npm test -- test/bundle-no-secrets.test.ts
```
- [ ] **Deploy to the production Railway frontend service** (`app.purp.win` custom domain → Railway). Confirm the prod origin is in prod `PURP_CORS_ORIGINS` and the prod Privy allowed origins/redirect domains, and that the prod CSP includes Privy origins.
- [ ] **Production smoke:** one real login → exchange → protected page → logout (redacted smoke script; no tokens logged).

**GO/NO-GO Gate 6:** prod login works end-to-end; legacy mode remains available by config rollback. NO-GO → set `NEXT_PUBLIC_PURP_PRIVY_AUTH_ENABLED` unset and rebuild (reverts to legacy login).

---

## Monitoring & audit

- [ ] **Audit events:** confirm `auth.privy.login` and `auth.privy.primary_mismatch` appear in `audit_events` (with reason in metadata only, never tokens). Query:
```bash
psql "$DATABASE_URL" -c "SELECT action, count(*) FROM audit_events WHERE action LIKE 'auth.privy%' GROUP BY action;"
```
- [ ] **Metrics/logs:** watch exchange 401/409/503 rates for the first 24h; a spike in 503 indicates verification-infra/DB issues (fail-closed). Confirm NO tokens or keys appear in logs (grep deploy logs for `privy-id-token`/`BEGIN PUBLIC KEY` → expect none).
- [ ] **Nonce health:** 409 rate should be low; sustained 409s suggest users repeatedly signing with a non-primary wallet (expected UX path, not an error).

---

## Rollback

### Routine rollback (incident response — flags only, table INTACT)

1. **Frontend:** unset `NEXT_PUBLIC_PURP_PRIVY_AUTH_ENABLED` (or set to `false`) and rebuild/redeploy → legacy wallet login returns immediately. (No backend change needed.)
2. **Backend endpoint:** set `PURP_PRIVY_AUTH_ENABLED=false` → `/auth/privy/exchange` returns 404; legacy `/auth/verify` unaffected.

Routine rollback is **flags only**. The additive `privy_identities` table is **left in place** — it is inert when the flag is off, holds no execution/ownership-critical data, and dropping it during an incident would be a needless, irreversible data operation. Do **not** run `alembic downgrade` as part of an incident rollback.

### Final removal (planned decommission only — NOT an incident step)

Dropping `privy_identities` is a deliberate, out-of-incident operation performed only when Privy is being permanently removed:

- [ ] Take a verified database **backup** first.
- [ ] Confirm the flags have been off long enough that no rebind/support cases depend on the bindings.
- [ ] Then `cd apps/api && alembic downgrade -1` → drops `privy_identities` (additive downgrade; zero data loss to existing tables).

At no point does any rollback or removal touch execution custody, venue keys, or live-trading flags.

---

## Post-rollout cleanup

- [ ] **Remove preview origins** from staging `PURP_CORS_ORIGINS` and from the non-prod Privy allowed origins once preview testing is complete (shrink the attack surface).
- [ ] **Confirm environment separation** remains intact: non-prod Privy app id/key never present in prod config and vice-versa.
- [ ] **Confirm no execution/live-trading config drift** across all stages (diff the deploy env against the pre-rollout snapshot for `PURP_EXECUTION_*` and `PURP_AGENT_LIVE_*`).

## Self-Review (against the spec §8 + correction 11)

- **Ordering (correction 11):** backend **branch** → staging deploy DISABLED (Stage 1, no merge) → migration (Stage 2) → backend enablement + smoke + mandatory PG job (Stage 3) → generate client from pinned OpenAPI (Stage 3, after smoke) → isolated **frontend-branch** preview (Stage 4, no merge) → review → merge (Stage 4.5) → production (Stages 5-6). Frontend is **never** merged before preview approval.
- **Railway (correction 11):** both frontend and backend deploy on Railway (matrix + Stages 1/4/5/6); no Cloudflare Pages introduced.
- **Rollback (correction 11):** routine/incident rollback is **flags only**, `privy_identities` left intact; DB downgrade reclassified as a planned final-removal after backup, explicitly not an incident step.
- **Redacted smoke (correction 11):** token-bearing curl replaced by `privy_smoke.sh` printing only status codes; cross-DID/same-wallet 409 covered by an automated integration test.
- Separate Privy apps (Stage 0/matrix); identity tokens enabled (Stage 0); providers + OAuth redirect domains (Stage 0); embedded-wallet policy (Stage 0); exact CORS origins (matrix + Stages 1/4/5/6); migration before enablement (Stages 2/5); full nonce→sign→exchange→authenticated→logout smoke (Stage 3 + browser Stage 4/6); monitoring/audit (section); remove preview origins (cleanup); no execution/live-trading changes (constraints + Stage 1/6 checks). Explicit GO/NO-GO gates at every stage.
- No placeholders except deployment-specific hostnames/ids (`<staging-api>`, `<prod app id>`) which are environment values the operator supplies at run time — these are inputs, not undefined plan steps.
