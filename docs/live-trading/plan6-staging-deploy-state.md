# Plan 6 — testnet-staging deployment state (as deployed)

Captured 2026-08-03. Project `purp-staging` (`88480e72-7a1a-408f-af82-fc652fe14691`),
env `staging` (`e7450437-a411-43ee-8760-9b413b145061`). **Production untouched.**

## Services
| Service | ID | Latest deploy | Active/serving | Notes |
|---|---|---|---|---|
| purp (API) | `71cc23f8-6502-4c7a-9b25-e2bb0d732052` | **FAILED** (my `railway up`, monorepo build) | prior SUCCESS `6b14952d` (2026-07-31) | GitHub-connected `tmdK14/purp`, rootDirectory `/apps/api`. New-code deploy blocked. |
| purp-worker | `62ca50ee-5c6e-43a0-bf87-b7d481cd10dc` | FAILED (old) | prior SUCCESS | same build blocker |
| **purp-lighter-signer** | `cf3aaa63-4d48-4f23-b254-18d9f38ac774` | **SUCCESS** `1a75491a` (new) | this deploy | **private, no public domain** (deleted), fail-closed |
| Postgres16 | `9815fbbb-e189-4210-af41-aab68a6beaf7` | — | running | volume `17f0c53d-f9a5-4920-b876-de945ef463fa` |
| Redis | `13296976-fe81-4df5-8cf3-e4ec0a9e6616` | — | running | |

## Signer verification (purp-lighter-signer)
- Build + deploy: SUCCESS. Container startup logs: `Uvicorn running on http://0.0.0.0:8080`,
  `Application startup complete`.
- **Private:** `railway domain list` → "No domains found". External curl to the (deleted)
  `purp-lighter-signer-staging.up.railway.app/health` and `/readiness` → **HTTP 404** (not
  publicly reachable).
- Fail-closed: readiness=false `LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED`; submission disabled;
  `/v1/order` → 401(no token)/403(denied op or non-testnet)/400(expired/no-fence)/409(replay)/
  503(allowed op). No generic sign endpoint.
- Secret scope: `PURP_SIGNER_INTERNAL_TOKEN` (generated, 64-char, not committed) +
  `PURP_LIGHTER_SUBMISSION_ENABLED=false` + `PURP_LIGHTER_VENUE_FACTS_VERIFIED=false` only.
  **No** DATABASE_URL, no Lighter key, no Privy key on the signer.

## Trading disabled (verified on purp + purp-worker)
`PURP_AGENT_LIVE_TRADING_ENABLED=false`, `PURP_EXECUTION_ENABLED=false`,
`PURP_PUBLIC_LIVE_ENABLED=false`, `PURP_RESTRICTED_LIVE_ENABLED=false`,
`PURP_DEVELOPER_FEES_ENABLED=false`, `PURP_PAPER_TRADING_ENABLED=true`.

## Secret isolation (Priority 3, verified — names only)
- `purp-app` (frontend): only `NEXT_PUBLIC_API_BASE_URL` + Railway vars — **no** DATABASE_URL,
  **no** Lighter key, **no** signer internal token.
- `purp`/`purp-worker`: `PURP_DATABASE_URL` + peppers + admin/metrics tokens — **no** Lighter
  or Privy private key.
- `LighterApiKeyBinding` table: **no** private-key / encrypted-key / secret column (test-proven).

## Database migration (live13apikeybind01)
- Additive (creates `lighter_api_key_bindings`; no downgrade of shared DB). Round-trip
  verified locally (upgrade/downgrade/re-upgrade, single head, `alembic check` clean).
- **On staging: NOT yet applied** — it runs via the API boot migration, which is blocked by
  the API build blocker below. Nothing uses the table while submission is disabled.

## Backups (Priority 6) — honest status
- Postgres volume: `postgres16-volume` (`17f0c53d-f9a5-4920-b876-de945ef463fa`), mount
  `/var/lib/postgresql/data`. Additional volumes exist (`postgres-volume`, `redis-volume`).
- Railway **backup schedule / retention / PITR are NOT exposed by CLI 5.29.0** and are not
  verifiable here → **PITR is NOT claimed**. Must be inspected/configured in the Railway
  dashboard or via the platform API. Restore procedure (temp DB only) is in
  `docs/runbooks/plan6-staging-recovery.md`.

## UPDATE 2026-08-03 (autonomous) — build fix VERIFIED; DB-lineage blocker

**Monorepo build fix: SOLVED and verified.** `purp` and `purp-worker` exist **only in
staging** (GraphQL `serviceInstance` for the production env → "ServiceInstance not found"),
so build settings are staging-scoped and production cannot be affected. I set staging
`purp` `rootDirectory=/` via the Railway GraphQL API and deployed from a clean 15 MB
`git archive` using the repo-root `Dockerfile.api` (+ repo-root `railway.toml`). **The
Railway build SUCCEEDED** (`-e ../../packages/purp_trading_core` now resolves via
`COPY packages /packages`). `rootDirectory` was then **reverted to `/apps/api`** so staging
is pristine; the fix (`Dockerfile.api` + `railway.toml`) stays committed and re-appliable.

**NEW blocker — divergent alembic lineage on the shared staging DB.** The API booted, ran
the boot migration, and crashed: `alembic ResolutionError: No such revision 'privy0001'`.
The staging DB `alembic_version` is stamped **`privy0001`** — a revision from a **different
branch** (commit `51e9893`, chain `ws2admin0001 → privy0001`, table `privy_identities`) that
is **NOT** in plan-6a's tree and is **NOT** an ancestor of HEAD. plan-6a's chain is
`ws2admin0001 → live01 → … → live12 → live13` (27 revisions, head `live13apikeybind01`); it
does not contain `privy0001`, and the staging DB is missing plan-6a's `live04…live13`. The
old deployment `6b14952d` keeps serving (both new deploys FAILED; **no disruption**).

Reconciling divergent migration lineages on a shared DB (re-stamping across a branch split +
applying 10 unrun migrations) is a **destructive-adjacent, judgment-requiring** operation the
autonomous rules forbid. **The shared staging DB was NOT mutated.**

**Exact next actions (human decision required):**
1. **Preferred (non-destructive):** point plan-6a staging API/worker at a **fresh** staging
   Postgres (new DB in the `staging` env), let the boot migration create the full plan-6a
   schema (`live13apikeybind01`), and leave the existing `privy0001` DB untouched. Then
   re-apply `rootDirectory=/` + `Dockerfile.api` on `purp`/`purp-worker` and deploy.
2. **Reconcile the existing DB (needs verification):** re-stamp `privy0001 → ws2admin0001`
   (common ancestor), then let the app's `_repair_stamped_but_ahead` doctor stamp past
   already-present tables while `PartialMigrationState` safely refuses any half-applied state.
   Requires first inspecting the DB's real table set; the app refuses (does not corrupt) on
   partial state.
3. Decide whether `privy_identities` (from the divergent branch) is needed in plan-6a.

Build/config next step (once a DB target is chosen): set `purp`+`purp-worker` staging
`rootDirectory=/` (GraphQL `serviceInstanceUpdate`, staging-scoped — production has no
instance), then `railway up` from a clean `git archive` (15 MB). Verified working.

## UPDATE 2026-08-03 (autonomous) — pinned PostgreSQL 16 replacement (return criterion B)

The Plan 6A parallel stack now runs on a **genuinely pinned PostgreSQL 16.14**.

- **Pinned image:** `ghcr.io/railwayapp-templates/postgres-ssl:16.14`
  **digest** `sha256:d44b61ec4441c47b046c4b2a8def1d936fbc0954a3968993fc1e1095640e3cb4`
  (SSL-enabled, digest-pinned — no floating tag).
- **Postgres16-plan6a** service `5fbcdceb-1325-4c7c-8f9c-1b0fb065289e`, volume
  `7b595870-fa25-42ae-9dfb-544bebac777b` (volume-instance `081ae7df-…`) @
  `/var/lib/postgresql/data` (PGDATA `/var/lib/postgresql/data/pgdata`), deployment
  `c8feb45c`. Private-only (no public proxy). UTF-8. Password generated in-script (never printed/committed).
- The mislabeled PG18 service was renamed **`Postgres16-plan6a` → `Postgres18-plan6a-temporary`**
  (`2bfcd3ab`, actual 18.4) and retained as a rollback layer (contents untouched).
- **Migration:** full Alembic chain applied on the fresh PG16 DB → head **`live13apikeybind01`**,
  single head, `alembic check` clean. PG16 release-gate evidence (via API container): boolean
  default `active`=`'false'` (the `sa.false()` fix), `live11` `TRUE` backfill executed, chain
  reaches `live13apikeybind01`; 129 tables; `lighter_api_key_bindings` 18 cols, **no secret
  column**, `uq_lighter_apikey_slot` + `uq_lighter_apikey_active_agent`.
- **API/worker switched:** `purp-api-plan6a` + `purp-worker-plan6a` `PURP_DATABASE_URL` now
  reference `Postgres16-plan6a` (nested Railway refs; password never exposed). Redeployed:
  API `43c5cf93` SUCCESS (health 200, PG 16.14), worker `2f20a795` SUCCESS.
- **Smoke (PG16-backed):** DB read/write on 16.14 OK; signer over private net — health 200,
  no-token 401, cancel 503, withdraw 403, transfer 403, mainnet 403, expired 400, replay 409.
- **Backups:** schedule DAILY+WEEKLY+MONTHLY enabled; manual backup `ee089a5c` (name
  `plan6a-pg16-post-migration`) created post-migration. **PITR NOT claimed** (Railway snapshots,
  not WAL/PITR).
- **Rollback layers:** (1) original staging stack (untouched); (2) `Postgres18-plan6a-temporary`
  (PG18); (3) new PG16 stack. To revert API/worker: set `PURP_DATABASE_URL` back to the PG18 ref.
- **Frontend cutover:** NOT performed (retained; see `plan6a-seed-data-assessment.md`).

## UPDATE 2026-08-03 (autonomous) — staging seed + frontend cutover to PG16 stack

- **Deployed app commit:** `945b7d2` (the running API image contains both migration fixes —
  verified in-container: `sa.false()` in live03, `TRUE` in live11). `f21a02c`/`14f155d` are
  docs+seed-script only (not app code). API image `sha256:e2326fdb…`, worker `sha256:7e7e0fdc…`.
- **Seed (idempotent, staging-only):** `apps/api/scripts/seed_staging.py` — creates public
  paper agents + vaults via `create_agent_aggregate` (service layer); env-guarded to staging;
  RUN1 created=3, RUN2 unchanged=3 (no duplicates). DB: 3 public+published agents, 3 vaults.
  No wallet/Lighter key/order/funding. Marketplace-ranked `/v1/explore` populates via the paper
  worker's NAV/metrics over time (not statically seedable).
- **Frontend cutover (staging `purp-app` `bf857d6d` only; production/Cloudflare untouched):**
  `NEXT_PUBLIC_API_BASE_URL`: `https://purp-staging.up.railway.app` → **`https://purp-api-plan6a-staging.up.railway.app`**.
  Rebuild `ce883c49` SUCCESS. Live `/_headers` CSP `connect-src` → plan6a API (15 route rules,
  0 old-API refs). Home 200. Live bundle secret scan clean.
- **Rollback:** set staging `purp-app` `NEXT_PUBLIC_API_BASE_URL` back to
  `https://purp-staging.up.railway.app` (prior deployment `d6cb48a3`); no DB change, no downgrade.
- **Post-cutover backend safety:** signer private (no domains); flags
  LIVE_TRADING/EXECUTION/PUBLIC_LIVE/RESTRICTED_LIVE/DEVELOPER_FEES=false; no Lighter/Privy key
  on any plan6a service; signer rejection matrix (401/503/403/403/403/400/409) green on PG16.
