# Purp V1 Database Foundation

## Authority and access

PostgreSQL is the authoritative V1 database. SQLite is retained for isolated development and migration tests. The implementation uses the existing SQLModel engine and `Session` dependency; V1 does not introduce a second abstraction. Redis is optional for caches, locks, limits, and jobs and must never become the financial ledger.

Alembic owns all schema changes. `app.database.migrate()` adopts a pre-Alembic installation at the frozen baseline, repairs fully applied/stamped revisions, refuses partial revisions, and upgrades to head. The pre-Alembic `_ADDED_COLUMNS` map is frozen.

Commands from `purp/apps/api`:

```bash
python -m alembic upgrade head
python -m alembic downgrade 05b07bf55341
python -m alembic upgrade head
```

The Phase 1 revision is `alembic/versions/20260722_0202_v1_foundation.py` (`4352f7392ef0`). The Phase 2 revision is `alembic/versions/20260722_0400_phase2_runtime_protocol.py` (`74ac0c85427e`), with `4352f7392ef0` as its down-revision. The Phase 3 revision is `alembic/versions/20260723_1200_phase3_execution.py` (`a1c4f7e93b20`), which has `74ac0c85427e` as its down-revision and is the current head.

`python -m alembic check` from `purp/apps/api` must report no operations detected.

## Tables

| Table | Role |
| --- | --- |
| `users` | Stable internal identity keyed to a unique wallet address. |
| `strategy_agents` | Existing agent identity, additively extended with V1 owner, slug, ticker, publication, current-version, and vault fields. |
| `agent_versions` | Immutable-after-activation deployable versions; unique version number per agent. |
| `agent_runtimes` | Developer runtime registrations and protocol versions. |
| `agent_deployments` | Existing deployment record, additively extended with V1 version/runtime/environment/heartbeat/error fields. |
| `agent_api_keys` | Runtime key prefix/hash/scopes; no plaintext or generic secret column. |
| `vaults` | One pooled paper vault per agent. |
| `vault_risk_limits` | Platform-owned limits, one row per vault. |
| `vault_accounts` | Cached per-user share projections. |
| `vault_transactions` | Append-only money/share ledger facts and compensating entries. |
| `trade_intents` | Idempotent standardized runtime requests. |
| `risk_decisions` | One platform decision per intent. |
| `orders`, `fills`, `positions` | Execution facts/projections; Phase 1 creates no execution flow. |
| `nav_snapshots` | Append-only point-in-time vault valuations. |
| `fee_accruals` | Fixed-precision fee calculations awaiting later settlement behavior. |
| `v1_agent_decisions` | Untrusted agent reasoning/evidence associated with intent history. |
| `runtime_events` | Untrusted runtime operational messages. |
| `feature_flag_overrides` | Audited global/user/agent override records. |
| `audit_events` | Existing audit table extended with typed actor and before/after/request metadata. |

Phase 2 adds four tables and extends four existing ones additively:

| Table | Role |
| --- | --- |
| `idempotency_records` | Durable replay records scoped by actor type, actor, endpoint, and key; stores the request hash, result reference, and response metadata. |
| `readiness_runs` | Immutable server-attested readiness runs with the deployment, version, credential, protocol/SDK/runtime versions, and the validity fingerprint used to derive staleness. |
| `readiness_results` | Immutable per-test evidence: status, request ID, referenced resource type/ID, failure code, bounded diagnostics, and timestamps. |
| `runtime_heartbeat_retired_boots` | Retired runtime boot IDs, so a stale boot cannot resurrect a superseded heartbeat watermark. |

`agent_api_keys` gains `digest_algorithm`, `pepper_version`, `credential_schema_version`, `legacy_scope_version`, `replacement_key_id`, and `replaced_key_id`. `agent_deployments` gains protocol/runtime/SDK/language claims, boot ID, heartbeat sequence, projection timestamps, operational metadata, and a monotonic `state_version`. `runtime_events` gains credential, request, and readiness-run references plus log batch IDs and a transition uniqueness constraint. `trade_intents` gains a `readiness_run_id` so readiness intents are excluded from public performance and can be cleaned up deterministically.

Credential, heartbeat-authority, and readiness evidence is security-relevant and is never silently discarded. The Phase 2 downgrade runs on an empty fixture database, and raises rather than dropping data when it finds a retired boot ID, an accepted heartbeat watermark, a schema-v2 credential, a readiness run or result, or a custom deployment. Production rollback is a forward fix, not an artificial reversal.

Phase 3 (`a1c4f7e93b20`) adds the columns realistic paper execution needs — the order/fill/position execution facts, the one `risk_decisions` row per intent, a mutable `risk_states` row per vault, and per-position `position_funding_accruals` keyed `"<market>:<iso-hour>"` for idempotent funding. `trade_intents` and `orders` gain the widened Phase 3 statuses. The vocabulary changes with the schema: Phase 2 spelled a direction `buy`/`sell`; Phase 3 splits that into `action` (`open`/`increase`/`reduce`/`close`) × `side` (`long`/`short`). The two are not inter-translatable — `buy` is ambiguous between opening a long and reducing a short — so the migration **refuses to run against rows that still use the old spelling** rather than guessing (`PURP_PHASE3_PURGE_LEGACY_INTENTS=1` opts in to deleting them). `orders.execution_mode` is CHECK-constrained to `paper` or `shadow` (`ck_order_execution_mode_simulated`) — the sole database-level "no real order" gate — and a shadow order must name its `venue` (`ck_order_shadow_names_its_venue`) while a paper order leaves it `''`. The downgrade is deliberately lossy: the widened `expired` status is rewritten to `cancelled` before the narrow constraints return.

The existing `paper_vaults`, `paper_vault_snapshots`, `strategy_listings`, `execution_intents`, and `execution_fills` remain intact as legacy strategy-performance and guarded-account domains. They are not the V1 investor ledger.

## Precision

Every new money, price, quantity, share, NAV, PnL, liquidity, leverage, percentage, and fee-rate column uses `NUMERIC(38,18)` and Python `Decimal`. Basis-point fields and counts are integers. V1 HTTP contracts serialize financial decimals as strings.

Legacy market analytics and launchpad paper simulations still contain float columns. They are non-authoritative for V1 share accounting; converting their historical arithmetic is intentionally outside this additive migration.

## Integrity

- Unique agent slug.
- Unique `(agent_id, version_number)`.
- Unique V1 vault per agent.
- Unique scoped idempotency keys for vault transactions and trade intents.
- Unique API-key prefix and hash.
- Nonnegative capacity, vault shares, and account share balance.
- Performance/protocol fee basis points constrained to `0..10000`.
- Check constraints for V1 vault, intent, order, position, transaction, fee, API-key environment, and feature-override states.
- Common-path indexes for agent publication/owner, deployment status, key prefix, vault account user, transactions, intents, orders, positions, NAV, and runtime events.

Completed vault transactions are immutable in the service layer. Corrections create compensating rows. Fills, NAV snapshots, audit events, risk decisions, and completed fee records have no update endpoint.

## Migration safety

The migration adds non-null legacy-table columns with server defaults and backfills `owner_wallet_address` from `owner_address` and `audit_events.created_at` from the existing timestamp. Named constraints permit deterministic downgrade on PostgreSQL and SQLite batch mode. Tests create an empty database, upgrade to head, downgrade the V1 revision, and upgrade again.
