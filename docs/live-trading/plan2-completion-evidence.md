# Plan 2 Completion Evidence

**Branch:** `live-trading/plan-2` (from Plan 1 head `03a09a58`)
**Alembic head:** `live03coord01` (chain: `ws2admin0001 → live01agent01 → live02exec01 → live03coord01`)
**Date:** 2026-08-01

## Commits (13, unsquashed)

```
27c7628 fix: review findings — worker import, tick units, balance recon
247a6e9 test: add read-only Robinhood Chain Lighter testnet smoke test
e297315 refactor: retire System B execution and reconciliation donor code
       (+ test: remove remaining System B reconciliation tests)
63893d1 chore: Plan 1 informational cleanups (Plan 2)
08faf1f feat: authoritative Lighter reconciliation
d475ce3 feat: order preparation/submission gateways and per-agent fencing
31350df feat: immutable execution ledger + live account-shape refinement
f38763e feat: typed Lighter read gateway and client
a711606 docs: record Plan 2 baseline and branch point
2354c53 feat: precision types, signer boundary, credential release gate
ebe026a docs: pin Robinhood Chain Lighter API contract and fixtures
```

## Test results

- Full backend suite (post-fixes): see below (target: only the 2 documented
  pre-existing baseline failures in `test_v1_public_subresources.py`).
- Targeted new-code suites: `app/tests/venues`, `app/tests/signer`,
  `app/tests/trading` (Lighter adapter, reconciliation, execution gateways,
  coordination) — all pass.

## Migration verification

SQLite up/down/re-up on a disposable DB (`live01→live02→live03`, full downgrade
to base, re-upgrade) and `alembic check` (model/migration parity) — clean.

**Disposable PostgreSQL:** could not be run in this environment (no Docker, no
local Postgres, nothing on :5432). The migrations are written PostgreSQL-first
(composite FKs via `batch_alter_table`, `NUMERIC(38,18)` with a SQLite string
variant, multi-NULL `venue_order_index` unique index). Ready-to-run command
once a PG instance is available:

```bash
PURP_DATABASE_URL=postgresql+psycopg2://USER:PASS@HOST:5432/DB \
  python -m alembic upgrade head && \
PURP_DATABASE_URL=... python -m alembic downgrade live01agent01 && \
PURP_DATABASE_URL=... python -m alembic upgrade head && \
PURP_DATABASE_URL=... python -m alembic check
```

(The repo's CI already provisions `postgres:16` and runs the equivalent via
`PURP_TEST_POSTGRES_DSN`; this migration should be run there before mainnet.)

## Credential boundary

- Repo search for venue private-key env access in runtime code (excluding
  tests): the only match is a *prohibition docstring* in `app/signer/__init__.py`
  — no runtime code reads a venue private key, constructs a `SignerClient`, or
  passes `api_private_keys`.
- Gate: `app/tests/trading/test_credential_boundary.py` (empty System B
  quarantine; asserts the donor files are deleted; venue/signer packages read
  no environment; entrypoints do not import System B).

## System B removal

All five files deleted and confirmed gone:
`services/execution.py`, `services/reconciliation.py`, `services/agent_live.py`,
`jobs/execution_reconciliation.py`, `api/routes_execution.py`. No runtime
importer remains; `main.py` and `start_worker.py` have no System B startup
hooks; dead schemas/config removed.

## Retained legacy tables (justification)

`agent_trading_accounts`, `execution_intents`, `execution_fills`,
`position_reconciliations` are **retained** per the retirement decision — no
writers/readers remain (only table definitions in `app/models.py` and comments
in `reconciliation_diagnostics.py`). Their drop is deferred to a later explicit
migration after retention/rollback review.

## Manual testnet smoke test

`scripts/lighter_testnet_smoke.py`, run live against `api.rh-testnet.lighter.xyz`
(account_index 3, a populated subaccount):

```
[PASS] systemConfig reachable: code 200
[PASS] market metadata: 3 markets
[PASS] nextNonce (public): nonce present=True
[PASS] account snapshot: collateral=5991661789.646661 decimals; positions=2
[SKIP] active/inactive orders, trades (auth): obtained only behind the Plan 3 signer
[PASS] positions + balances: positions=2
[PASS] reconciliation preview: exposure_change_allowed=False; incident_reasons=['POSITION_MISMATCH']
6/6 checks passed (3 skipped) — RESULT: OK
```

Read-only: no API-key creation, no signing-key binding, no signing, no
transaction, no order amendment, no venue state change. Gated by
`PURP_LIGHTER_SMOKE`; skips safely (exit 0) when unset. Not part of normal CI.

## Independent review

Verdict progression: request-changes → all findings fixed in `27c7628`:
- HIGH: `start_worker.py` imported the retired `_reconciliation_loop` (worker
  boot crash) — fixed + regression test.
- MEDIUM: reconciler stored `remaining_cancelled_qty` in raw ticks — fixed to
  Decimal size; the enshrining test corrected.
- LOW: balance reconciliation was a no-op — now compares against the last
  snapshot + negative test.
- Informational: Plan 3 fencing-lease TODOs added at the gateway boundaries.

## OpenAPI

Regenerated (`scripts/export_openapi.py`); committed contract in sync
(`test_committed_openapi_contract_is_not_drifted` passes in the suite).
