# Production configuration contract (Plan 7, Phase 1)

**Names only. No secret values appear here or in the repo.** Secrets are supplied
by the operator at deploy time. Every backend variable uses the `PURP_` prefix
(pydantic `env_prefix`). The production/mainnet boundary is enforced fail-closed
by `validate_production_config` in
[`apps/api/app/config.py`](../../apps/api/app/config.py) (invoked from
`app.main` at startup; a no-op for development/staging/testnet).

## Environment model

Two orthogonal axes, now bound together for production:

- Deployment axis — `PURP_ENVIRONMENT` ∈ `development | staging | production`.
- Venue axis — `PURP_LIGHTER_ENVIRONMENT` ∈ `testnet | mainnet`.

**Binding rule (fail closed):** `production ⇔ mainnet`. Production must select
mainnet; mainnet is only permitted in production. Production additionally
rejects testnet/staging URL markers, testnet confirmation phrases, reuse of the
staging Privy wallet id/address, and any implicit enabling of order submission.

## API service (`apps/api`, prefix `PURP_`)

| Variable | Purpose | Phase-1 default / state |
|---|---|---|
| `PURP_ENVIRONMENT` | deployment env | must be `production` |
| `PURP_LIGHTER_ENVIRONMENT` | venue env | must be `mainnet` |
| `PURP_MAINNET_API_URL` | RH-Lighter mainnet REST (`https://api.rh.lighter.xyz`) | required in prod |
| `PURP_MAINNET_WS_URL` | mainnet WS (`wss://api.rh.lighter.xyz/stream`) | required in prod |
| `PURP_MAINNET_ACCOUNT_INDEX` | resolved account index | `-1` (unresolved → readiness UNKNOWN) |
| `PURP_MAINNET_API_KEY_INDEX` | resolved api-key slot | `-1` (unresolved) |
| `PURP_PROD_PRIVY_APP_ID` | production Privy app id (public) | required in prod |
| `PURP_PROD_PRIVY_APP_SECRET` | production Privy app secret (SecretStr) | operator-set |
| `PURP_PROD_PRIVY_WALLET_ID` | production server wallet id (≠ staging) | operator-set |
| `PURP_PROD_PRIVY_WALLET_ADDRESS` | production wallet address (≠ staging) | operator-set |
| `PURP_SIGNER_BASE_URL` | private signer URL (internal host, no testnet marker) | operator-set |
| `PURP_SIGNER_INTERNAL_TOKEN` | internal signer token (SecretStr) | operator-set |
| `PURP_LIVE_SUBMISSION_ENABLED` | global submission switch | **false** (Phase 1 invariant) |
| `PURP_EMERGENCY_STOP_ENABLED` | production emergency stop | `false` (armable) |
| `PURP_DATABASE_URL` | production PostgreSQL (persistent, non-loopback) | operator-set |
| `PURP_METRICS_TOKEN` | metrics auth | operator-set |

## Signer service (`services/purp-lighter-signer`; not `PURP_` Settings)

| Variable | Purpose |
|---|---|
| `PURP_SIGNER_SERVICE_ID` | service identity |
| `PURP_SIGNER_INTERNAL_TOKEN` | internal token (must match API; **rotated from staging**) |
| `LIGHTER_API_PRIVATE_KEY` | durable trading key — **only** location it exists (Phase 5) |
| `PURP_LIGHTER_SUBMISSION_ENABLED` | submission gate (**false** in Phase 1) |
| `PURP_LIGHTER_VENUE_FACTS_VERIFIED` | facts-verified gate |
| `PURP_SIGNER_MASTER_KEK` | custody KEK (**new production KEK**, never staging) |
| `PURP_SIGNER_DURABLE_CUSTODY` / `PURP_SIGNER_CUSTODY_DIR` | durable custody enable + path (prod volume) |
| `PURP_EMERGENCY_STOP_ENABLED` | emergency stop |

## Worker (same codebase as API; `Dockerfile.worker` / `railway.worker.toml`)

| Variable | Purpose |
|---|---|
| `PURP_ENVIRONMENT` / `PURP_LIGHTER_ENVIRONMENT` | must be `production` / `mainnet` |
| `PURP_MAINNET_API_URL` / `PURP_MAINNET_WS_URL` | mainnet data |
| `PURP_DATABASE_URL` / `REDIS_URL` (or `PURP_REDIS_URL`) | production DB + Redis |
| `PURP_AGENT_WORKER_ENABLED` | worker enable |
| `PURP_LIVE_SUBMISSION_ENABLED` | submission gate (**false**) |
| `PURP_EMERGENCY_STOP_ENABLED` | emergency stop |

## Frontend (`purp-app`, `NEXT_PUBLIC_*`, inlined at build)

| Variable | Purpose |
|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | production API base URL |
| `NEXT_PUBLIC_ENVIRONMENT` *(new)* | production environment marker (badge correctness) |
| `NEXT_PUBLIC_NETWORK` *(new)* | mainnet network display config |
| `NEXT_PUBLIC_PRIVY_APP_ID` | production Privy **public** app id |
| `NEXT_PUBLIC_FEATURE_EXECUTION` *(new)* | execution-access feature flag (default off) |

**Never** place a signer token, Privy app secret, authorization private key, or
database URL in a `NEXT_PUBLIC_*` variable.
