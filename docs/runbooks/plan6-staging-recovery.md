# Runbook — Plan 6 testnet-staging recovery & rollback

Scope: Railway project `purp-staging` (`88480e72-7a1a-408f-af82-fc652fe14691`),
environment `staging` (`e7450437-…`). **Production is out of scope for every action
here.** Never run a destructive restore against the shared staging database; restore
tests use a separate temporary database only.

## Service inventory (staging)
| Service | ID | Notes |
|---|---|---|
| purp (API) | `71cc23f8-6502-4c7a-9b25-e2bb0d732052` | Dockerfile build; `preDeployCommand` runs migrations |
| purp-worker | `62ca50ee-5c6e-43a0-bf87-b7d481cd10dc` | background worker |
| Postgres16 | `9815fbbb-e189-4210-af41-aab68a6beaf7` | volume `17f0c53d-f9a5-4920-b876-de945ef463fa` @ `/var/lib/postgresql/data` |
| Redis | `13296976-fe81-4df5-8cf3-e4ec0a9e6616` | |
| purp-lighter-signer | (to be created) | private, no public domain |

## API rollback
1. `railway deployments -s purp -e staging` → find the last-good deployment ID.
2. Railway dashboard → purp → Deployments → "Rollback" to that deployment, or
   redeploy the prior git SHA. Health-gated; the `preDeployCommand` migration must pass.

## Worker rollback
Same as API for service `purp-worker` (no migration step).

## Signer rollback (purp-lighter-signer)
Rollback to the previous deployment. If misbehaving, set
`PURP_LIGHTER_SUBMISSION_ENABLED=false` and `PURP_LIGHTER_VENUE_FACTS_VERIFIED=false`
(fail-closed) — the service then returns 503 for all order operations.

## Failed migration handling
- Migrations run in `apps/api/scripts/railway_migrate.py` as the API `preDeployCommand`.
  On failure it exits non-zero → **the new deployment never becomes healthy**; the
  previous healthy deployment keeps serving. No partial state is exposed.
- Diagnose from the deploy logs (server version, heads, upgrade output). Fix forward with
  a new migration; **do not** downgrade the shared staging DB.

## Database restore (staging)
- Never restore over the live staging volume. To validate a backup:
  1. Provision a **temporary** Postgres service in `staging`.
  2. Restore the backup/snapshot into it.
  3. Run `alembic current` + verify schema/heads there.
  4. Delete the temporary service.

## Disable the signer / order submission (fast kill)
- Signer: set `PURP_LIGHTER_SUBMISSION_ENABLED=false` (default) → 503 for orders.
- API/worker: `PURP_AGENT_LIVE_TRADING_ENABLED=false`, `PURP_EXECUTION_ENABLED=false`
  (current staging values) hard-disable live order loops.

## Revoke a future Lighter API key
- Owner-signed `change_api_key` via the Privy owner wallet (management path) rotates/
  revokes the on-venue key; set the `LighterApiKeyBinding.status='REVOKED'` (terminal).
- Until a real key exists (blocked this session), this is a documented procedure only.

## Current fail-closed state (verified)
`PURP_AGENT_LIVE_TRADING_ENABLED=false`, `PURP_EXECUTION_ENABLED=false`,
`PURP_PUBLIC_LIVE_ENABLED=false`, `PURP_RESTRICTED_LIVE_ENABLED=false`,
`PURP_DEVELOPER_FEES_ENABLED=false`, `PURP_PAPER_TRADING_ENABLED=true` on `purp` and
`purp-worker`. No Lighter/Privy private key present in any service.
