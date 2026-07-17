# Purp operations and launch gates

## Runbook: the feed is stale / "Delayed" badge

**Check storage first.** A full database volume is the failure mode that has
actually taken the feed down, and it is deceptive: every venue reports healthy,
`/health` returns `ok`, and the UI keeps serving the last good rows behind a
"Delayed · Nh" badge. Nothing in the venue status hints at the real cause.

```bash
curl -s https://<api-host>/health/venues        # last_collect_ok, last_collect_errors, janitor
curl -s https://<api-host>/jobs/collect/status  # full error text from the last pass
```

`(psycopg2.errors.DiskFull) ... No space left on device` in `last_collect_errors`
means the volume is full. Then:

1. The janitor should self-heal it — it runs at startup before the first write and
   every `PURP_RETENTION_INTERVAL_SECONDS`. Check the `janitor` block in
   `/health/venues` for what it pruned and any per-stage errors.
2. Force a pass: `curl -XPOST -H "X-Admin-Token: $T" https://<api-host>/jobs/retention-once`.
3. If the volume is so full that even chunked `DELETE`s cannot write WAL, the
   janitor cannot recover it from inside. Grow the volume in the host provider
   (Railway → service → Volume → resize), let the janitor prune, and it will
   return to steady state.

Steady state is bounded by `PURP_SNAPSHOT_RETENTION_*` and
`PURP_ALERT_RETENTION_HOURS`; see `.env.example` for the sizing arithmetic before
raising any of them.

**History (2026-07-17):** the feed froze for ~20h. `market_alerts` had no retention
at all and grew ~1.7M rows/day until the volume filled. Retention then ran *inside*
the collector's post-process block, so once `collect_once` started raising DiskFull
the prune that would have freed the space never ran — a self-perpetuating wedge.
Separately `prune_snapshots` had always failed on Postgres (unaliased subquery in
`FROM`), so the row cap never once ran in production; the tests only exercise
SQLite, which accepts that syntax. Retention now lives in `services/retention.py`
and runs independently of collection health.

## Local functional smoke test

1. Start PostgreSQL (recommended) or accept the local SQLite default.
2. In `apps/api`, install `requirements.txt`; install
   `requirements-execution.txt` only on the isolated execution service.
3. Configure `.env` from the repository `.env.example`, set an admin token and
   explicit Hyperliquid wallet seeds, then start Uvicorn.
4. Call `POST /jobs/collect-once` and `POST /jobs/wallet-intelligence-once` with
   `X-Admin-Token`. Confirm `/marketplace/strategies` has forward-only paper data.
5. Start `apps/web`, open `/vaults` and `/execution`, and sign the EIP-191 login
   challenge with the wallet that owns the venue account.

## Testnet execution activation

- Use venue agent/API keys with trading permission only; never withdrawal rights.
- Store keys in the deployment secret manager under the `key_ref` recorded for
  each account. Never send raw keys through the Purp API or UI.
- Hyperliquid: approve the agent wallet and Purp builder fee from the owner
  wallet. Purp checks `maxBuilderFee` before every order.
- Lighter: register the API key and approve the Purp integrator account with
  explicit maximum maker/taker fees and an expiry. Purp verifies those caps.
- Keep `PURP_EXECUTION_NETWORK=testnet`, set `PURP_EXECUTION_ENABLED=true`, attach
  an account with low notional/daily-loss caps, then submit one small intent.
- Confirm intent lifecycle reaches a terminal state, fills reconcile once (no
  duplicate fill rows), fees agree with venue history, and the kill switch blocks
  a subsequent intent.
- Alert on reconciliation failures, stale market data, daily-loss trips, unknown
  orders, and any executor key or builder/integrator approval mismatch.

## Robinhood Chain testnet

In `contracts/robinhood-vaults`, copy `.env.example`, use a throwaway funded
deployer, and set distinct owner, operator, guardian and three NAV reporter
addresses. Run `npm test`, then `npm run deploy:testnet`. The script refuses any
chain other than 46630. Verify both contracts in Blockscout and run a soak with
the mock testnet asset: deposit request, quorum NAV, claim, allocation, return,
redemption and stale wind-down.

## Non-negotiable mainnet gates

No real deposits or mainnet execution until all items have named owners and
written evidence:

- independent smart-contract audit and remediation;
- backend/execution penetration test and secret-management review;
- NAV methodology, independent reporter design and incident runbook review;
- at least 30 days of uninterrupted paper tracking and 14 days of capped testnet
  execution with reconciliation metrics retained;
- legal analysis for jurisdictions, derivatives access, copy trading, marketing,
  fee collection, custody/control, sanctions/KYC and privacy obligations;
- terms, risk disclosures, geo/access controls and support/escalation process;
- production multisigs, hardware-backed keys, role rotation and emergency pause;
- backup/restore drill, RPC/provider redundancy, observability and pager tests;
- explicit launch approval from engineering, security, legal and operations.

External audit and legal approval cannot be replaced by code or automated tests.
