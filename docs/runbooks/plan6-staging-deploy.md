# Runbook — Plan 6 testnet-staging deployment (disabled architecture)

Project `purp-staging` (`88480e72-7a1a-408f-af82-fc652fe14691`), env `staging`
(`e7450437-…`). **Production untouched.** All submission/funding/mainnet disabled.

Precondition: the full backend suite passes on the deploy commit. Never deploy a failing
commit.

## 0. Verify current state (before modifying)
- `railway status` → services + IDs.
- `railway deployment list -s purp -e staging` → last-good deployment (currently
  `6b14952d-f304-455d-96ed-8e777950d45a`, SUCCESS 2026-07-31).
- Trading flags (verified false): `PURP_AGENT_LIVE_TRADING_ENABLED`,
  `PURP_EXECUTION_ENABLED`, `PURP_PUBLIC_LIVE_ENABLED`, `PURP_RESTRICTED_LIVE_ENABLED`.

## 1. API + worker (runs the additive migration)
The API `railway.toml` has `preDeployCommand = "python scripts/railway_migrate.py"`,
which runs INSIDE Railway (private PG reachable) and blocks an unhealthy deploy on failure.
```bash
cd apps/api
railway up -s purp        -e staging -d -y   # builds Dockerfile, runs migration preDeploy
railway up -s purp-worker -e staging -d -y   # worker (no migration)
```
Migration job prints: server version, heads, upgrade to `live13apikeybind01`, current,
single-head check, `alembic check`. It is **non-destructive** (never downgrades).

Verify:
- `railway deployment list -s purp -e staging` → new SUCCESS deployment + ID.
- `railway logs -s purp -e staging` → migration output (version, head live13apikeybind01).
- health endpoint 200; live-order loops disabled (flags false); no Lighter credential loaded.

## 2. Private signer service
```bash
railway add --service purp-lighter-signer -e staging     # create empty service
cd services/purp-lighter-signer
railway up -s purp-lighter-signer -e staging -d -y        # build + deploy Dockerfile
# service-specific staging secret (value generated, never printed/committed):
railway variables -s purp-lighter-signer -e staging \
  --set "PURP_SIGNER_INTERNAL_TOKEN=<generated>" \
  --set "PURP_LIGHTER_SUBMISSION_ENABLED=false" \
  --set "PURP_LIGHTER_VENUE_FACTS_VERIFIED=false"
```
Constraints: **do NOT** add a public/custom domain or TCP proxy (private only). Do NOT set
`LIGHTER_API_PRIVATE_KEY` (no real key this session). Do NOT add a Privy owner credential.

Verify:
- `/health` 200; `/readiness` → `{ready:false, reason:"LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"}`.
- No public domain (`railway domain -s purp-lighter-signer` shows none); external curl to any
  guessed URL fails.
- `/v1/order` (allowed op) → 503; denied op → 403; bad token → 401; expired → 400; replay → 409.

## KNOWN BLOCKER — API/worker build (monorepo editable dep)
`apps/api/requirements.txt` line 23 `-e ../../packages/purp_trading_core` cannot resolve
when the Docker build context is `apps/api` (the service's current Root Directory), so
`railway up -s purp` fails at pip install:
`ERROR: ../../packages/purp_trading_core is not a valid editable requirement`.
The last SUCCESS deploy (`6b14952d`, 2026-07-31) **predates** this editable dep (added in
`abc3d24`), so the API has never been deployed with `purp_trading_core`.

**Fix (prepared):** `Dockerfile.api` at the repo root builds from **repo-root context** and
`COPY packages /packages` so `../../packages` (=> `/packages`) resolves. Then set the Railway
`purp` **and** `purp-worker` services:
- Root Directory: `/` (repo root)
- Dockerfile Path: `Dockerfile.api`
- (move the `restartPolicy`/deploy settings into a repo-root `railway.toml` or the dashboard)
Then `railway up -s purp -e staging -d` from the repo root. The boot migration then runs
`alembic upgrade head` → `live13apikeybind01` on the staging DB.
Root Directory is a Railway **service setting** not exposed by this CLI (5.29.0); set it once
in the dashboard or via the Railway API. **Until then, the API/worker new-code deploy and the
`live13` migration on staging are blocked** (the disabled architecture is unaffected — nothing
uses the new table while submission is disabled).

## CAUTION — `railway domain` with no subcommand GENERATES a public domain
Never run bare `railway domain -s <svc>` on a private service — it creates a public Railway
domain. Use `railway domain list` / `railway domain delete <domain> --yes`. The signer must
stay private (no domain).

## 3. Rollback
See `plan6-staging-recovery.md`. `railway deployment redeploy` / dashboard rollback; the
migration is additive so no schema rollback is needed.

## Hard-disabled invariants (must remain)
Lighter submission, external funding, deposits, withdrawals, public trading, mainnet, and
fee collection stay OFF. The signer holds no real key and reports readiness=false.
