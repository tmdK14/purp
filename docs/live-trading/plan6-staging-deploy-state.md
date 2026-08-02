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

## Blocker — API/worker new-code deploy + migration
`apps/api/requirements.txt` `-e ../../packages/purp_trading_core` fails in the `apps/api`
build context. Prepared fix: repo-root-context `Dockerfile.api` + set purp/purp-worker Root
Directory `/`. Root Directory is a Railway service setting (not in CLI 5.29.0) and is
entangled with the GitHub auto-deploy (`tmdK14/purp`), so it is left for a coordinated
config change. See `docs/runbooks/plan6-staging-deploy.md`.
Exact next action: set purp + purp-worker Root Directory=`/`, Dockerfile Path=`Dockerfile.api`
(dashboard/API), ensure the GitHub watched branch also carries `Dockerfile.api`, then
`railway up -s purp -e staging -d` (boot migration applies `live13apikeybind01`).
