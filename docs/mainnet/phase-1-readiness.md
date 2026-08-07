# Phase 1 readiness (Plan 7 mainnet pivot)

Goal: production foundation + verified Lighter **mainnet** read-only integration,
with **submission disabled** and **no real-money action**. Testnet/staging
infrastructure is preserved unmodified.

## Landed and tested in this increment

- **Verified mainnet facts** (read-only) with full provenance —
  [`mainnet-facts.md`](mainnet-facts.md), pinned in
  [`apps/api/app/venues/lighter/mainnet_facts.py`](../../apps/api/app/venues/lighter/mainnet_facts.py).
- **Environment model + fail-closed production validation** —
  `validate_production_config` in `apps/api/app/config.py`, wired into
  `app.main`. Binds `production ⇔ mainnet`; rejects testnet/staging URLs,
  testnet confirmation phrases, reused staging Privy wallet id/address, missing
  required production vars, and any implicit submission-enable. No-op for
  development/staging/testnet (existing flows untouched).
- **Production configuration contract** (names-only) across API / signer /
  worker / frontend — [`production-configuration.md`](production-configuration.md).
- **Tests:** `app/tests/test_production_config.py` (14) +
  `app/tests/venues/lighter/test_mainnet_facts.py` (7) +
  `app/tests/test_config.py` (5) → **26 passed** (targeted run).

## production-readiness command — model (target)

A read-only `production-readiness` command (cloned from the testnet
`check_live_testnet_readiness.py` `Check`/`Probe`/`run_readiness`/`print_report`
structure, with mainnet-pinned constants) returns per-check `PASS | FAIL |
UNKNOWN` and an overall **NOT-READY** until production onboarding is explicitly
completed. Intended checks:

environment is PRODUCTION · mainnet endpoints verified · no testnet URLs · API
health · worker health · signer private-only · signer domains 0 · signer TCP
proxies 0 · submission disabled · emergency stop available · account index
unresolved/verified · api-key index unresolved/verified · Privy production
config absent/present · signer production key absent · registration status ·
collateral status · UNKNOWN commands · unreconciled orders · stale market data ·
build provenance.

## Status of the remaining Phase 1 subsystems

| Item | Status |
|---|---|
| Environment model + production validation | **done, tested** |
| Mainnet facts verification + pinned module | **done, tested** |
| Production configuration contract + docs | **done** |
| Mainnet read-only adapter (`mainnet_adapter.py`; markets/orderbook/trades/funding/account/balances/positions/orders/fills/apikeys; env-labelled `PRODUCTION`; bounded retries+jitter; no testnet fallback; no mutation) | **done, tested** |
| WebSocket read path | **VERIFIED** (live probe; subscribe format pinned in `mainnet_facts.WS_*`) |
| `production-readiness` command (`ops/production_readiness.py` + `scripts/production_ctl.py`; 25 checks; UNKNOWN never→PASS) | **done, tested** |
| Production emergency stop (`halt/production_emergency_stop.py` + dispatch guard + `production_ctl` status/activate/clear-plan) | **done, tested** |
| Frontend Phase 1 (env/network badge, mainnet read-only config, honest disabled state) | see report — `purp-app` branch |
| Full Phase 1 completion suite | run once at end of the continuation |

## Invariants held

No schema/migration change (config fields are not DB) → **PG16 matrices not
required** for this increment. Submission disabled by default in all four
existing layers. Signer stays private-only. No mainnet order, deposit,
registration, or key generation. No production Railway environment or secret was
created.
