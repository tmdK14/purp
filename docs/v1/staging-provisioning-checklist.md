# Staging Provisioning Checklist

**Status:** DOCUMENTED (prepared on `prep/staging-validation`, based on approved
release-candidate head `68eef88`). This is an operator runbook. Nothing here has
been executed against real infrastructure; every item is UNVERIFIED until an
operator performs it and records the result in
[`staging-validation-report.md`](staging-validation-report.md).

**Paper-only, no live execution.** `restricted_live`, `public_live`,
`agent_live_trading`, and `execution` stay OFF and impossible for this entire
stage. Use only synthetic wallets and paper balances.

Legend: `[ ]` operator action (human/owner) · `[~]` automatable once infra exists ·
`[!]` decision required from owner.

---

## Phase 0 — Preserve the release candidate (DONE locally)

- [x] Local `release/phase-6-staging` branches created at approved heads
      (purp `68eef88`, purp-app `2945a1a`, purp-agent-kit `4d937a0`); backend
      code head `7710ac8` recorded in evidence.
- [!] Add a git remote for `purp-agent-kit` (none configured).
- [!] Choose the `purp-app` remote target (`origin`=purpdotwin vs `personal`=tmdK14).
- [!] Authorize push of the three `release/phase-6-staging` branches.
- [ ] Open reviewable PRs (do NOT squash evidence history; do NOT merge to prod).
- [ ] Confirm first real CI runs happen on these PRs.

## Phase 1 — Accounts, spend, domains (owner-only)

- [!] Approve/create staging hosting accounts (Railway/Render/Cloudflare per
      `deploy-config.md`).
- [!] Approve infrastructure spending.
- [!] Choose staging domains, e.g. `staging.purp.win`, `api-staging.purp.win`.
- [ ] Configure DNS only after services exist and HTTPS certs are active.

## Phase 2 — Provision staging services (owner-only)

- [ ] PostgreSQL staging database (record version, host/provider, region,
      encryption, backups, pool limits, storage limits, authorized sources).
- [ ] Redis staging instance (runtime rate limiter requires it in staging).
- [ ] Backend API service (single process — no multi-worker).
- [ ] Separate worker service.
- [ ] Frontend deployment.
- [ ] Metrics scraper (Prometheus-compatible).
- [ ] Central log destination.
- [ ] Alert-delivery destination.

## Phase 3 — Staging secrets (owner-only, encrypted secret manager)

Use the [environment matrix](staging-environment-matrix.md). Generate FRESH
staging-only values; never reuse future production secrets.

- [ ] `PURP_ENVIRONMENT=staging`
- [ ] `PURP_DATABASE_URL` (real remote Postgres; non-loopback)
- [ ] `PURP_RUNTIME_REDIS_URL` + `PURP_RUNTIME_REQUIRE_REDIS=true`
- [ ] `PURP_METRICS_TOKEN` (fresh)
- [ ] `PURP_ADMIN_TOKEN` (machine-admin, if used)
- [ ] `PURP_AGENT_KEY_PEPPER`, `PURP_ADMIN_SESSION_PEPPER` (distinct per env)
- [ ] `PURP_ADMIN_ADDRESSES` (staging throwaway admin wallet(s))
- [ ] `PURP_CORS_ORIGINS` = staging frontend origin only
- [ ] `NEXT_PUBLIC_API_BASE_URL` = staging API HTTPS URL (frontend build)
- [ ] `NEXT_PUBLIC_ANALYTICS_ENDPOINT` unset (unless a receiver is approved)
- [ ] `PURP_AGENT_WORKER_ENABLED`: `false` on API, `true` on worker
- [ ] `PURP_SECURITY_HSTS_ENABLED=true` once HTTPS-only

## Phase 4 — Feature-flag lockdown (start OFF)

- [ ] `restricted_live=false`, `public_live=false`, `agent_live_trading=false`,
      `agent_network_enabled=false`, `execution_enabled=false`
- [ ] `paper_trading=false`, `paper_deposits=false`, `paper_withdrawals=false`,
      `developer_fees=false`

Then enable paper features one at a time, verifying disable-then-reject:
1. [ ] Enable paper deposits → test deposit quote + confirmation.
2. [ ] Disable deposits (via `purp-admin`) → verify real deposit rejection.
3. [ ] Enable paper withdrawals → test withdrawal quote + confirmation.
4. [ ] Disable withdrawals → verify no shares/ledger change.
5. [ ] Enable paper trading → test open/increase/reduce/close.
6. [ ] Disable paper trading → verify open/increase fail; reduce/close continue.

## Phase 5 — CI (real, on the PRs)

- [ ] Backend: `pytest -q`; `python scripts/export_openapi.py --check`;
      `alembic heads` (expect single head `ws2admin0001`). Confirm deploy jobs
      remain manually guarded (`PURP_ENABLE_DEPLOY` var absent).
- [ ] Frontend: `npm ci`; `npx tsc --noEmit`; `npm test`; `npm run api:check`;
      `npm run build`; `node scripts/check-bundle-boundaries.mjs`. Confirm
      `out/_headers` produced + verified.
- [ ] Agent-kit (pinned matrix backend `6f7ee468` / agent-kit `4d937a0`):
      `npm ci`; `npm test`; `npm run build`.

## Phase 6 — Database deploy + migrations

- [ ] `alembic upgrade head`; `alembic current`; `alembic heads`
      (expect current==head==`ws2admin0001`).
- [ ] Run migration doctor + ORM/schema drift checks.
- [ ] Do NOT seed real wallet/investor data.

## Phase 7 — PostgreSQL backup/restore drill (most important unverified item)

- [ ] Backup via `purp-admin backup` / `pg_dump`: produce file + SHA-256 +
      timestamp + source env + PG version + Alembic revision + size + redacted
      command record.
- [ ] Restore into a SEPARATE empty PostgreSQL DB (never over active staging):
      verify checksum → restore → check Alembic revision → schema-drift check →
      recovery integrity suite → read-only smoke → write restore report.
- [ ] Record backup/restore durations, integrity result, smoke result, warnings,
      exact PG versions. Only then may PG recovery move from UNVERIFIED.

## Phase 8 — Deploy API, worker, frontend

- [ ] API single-process; verify env=staging, non-loopback DB, SQLite rejected,
      metrics/admin tokens present, CORS = staging origin only, live flags false,
      HTTPS active, health OK, `/metrics` out of OpenAPI + token-gated.
- [ ] Worker separate; same DB; staging Redis/secrets; JSON logs; bounded job
      labels; restart-safe; idempotency intact; agent-network disabled.
- [ ] Frontend: static export; `_headers` deployed; CSP present; `connect-src`
      only staging API; no analytics origin; no console CSP violations; no
      mixed content; wallet never points to production; generated client matches
      staging OpenAPI. Smoke the main routes.

## Phase 9 — Admin CLI, smoke, seed

- [ ] `purp-admin login` full loopback/browser flow with a throwaway staging
      admin wallet (all denial/replay/expiry/allowlist checks).
- [ ] Deployed 19-check smoke against real HTTPS + Postgres (no SQLite fallback).
- [ ] Idempotent 10-agent seeder; rerun updates (not duplicates); synthetic only.

## Phase 10 — Monitoring, alerts, logs, security, emergency, rollback, perf

- [ ] Prometheus scrape with/without token; bounded cardinality; `promtool` rule
      validation.
- [ ] Alert delivery test (one safe synthetic alert; dedupe; runbook link;
      resolution).
- [ ] Structured-log validation + explicit leak search (no Authorization/Bearer/
      admin/metrics tokens, keys, seed phrases, cookies, wallet addresses, DB
      password, prompts, investor amounts); request-id header ↔ log match.
- [ ] Security denial-path matrix (§18 of the stage prompt).
- [ ] Exercise every emergency control (§19) with reason/confirm/idempotency/
      audit/effect/safe-replay.
- [ ] Rollback drills: backend image, frontend artifact, DB restore into isolated
      DB. Record durations.
- [ ] Performance: Lighthouse (deployed) + controlled low-volume backend load
      (p50/p95/p99, error rate, DB conns, mem, CPU, cardinality). Do not
      aggressively load financial mutation endpoints.

## Phase 11 — Closed alpha + report

- [ ] 3–10 testers, synthetic wallets, paper-only, no announcement; run 24–72h.
- [ ] Complete [`staging-validation-report.md`](staging-validation-report.md);
      owner approves before any production planning.

---

## Known staging-build requirements captured during local prep

1. `purp-agent-kit` has no git remote — must be added before Phase 0 push.
2. `purp-app` has two remotes; owner must select the staging target.
3. The release-candidate frontend `out/_headers` CSP `connect-src` points at the
   production Railway API; the staging frontend must be **built with the staging
   API URL** so its CSP allows only the staging API.
4. This local environment has no PostgreSQL / `pg_dump` / Docker; Phases 6–10
   backup/restore and deploy steps must run on provisioned staging infra or a
   hosted CI runner, never claimed from local execution.
