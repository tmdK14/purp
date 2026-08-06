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
| Mainnet read-only adapter (trades/funding/markets extensions, env-labelled, no fallback) | **planned** — extends existing `read_gateway.py` / `LighterReadClient` |
| `production-readiness` command | **planned** — template + check list defined above |
| Production emergency stop | **planned** — extends the existing 4-layer disabled-by-default gate + halt triggers |
| Frontend Phase 1 (env badge, mainnet read-only config, honest disabled state) | **planned** — exact insertion points captured (`mode-badge.tsx`, `explore-filters.tsx:38`, `accounting-state.ts`) |
| Full Phase 1 completion suite | **not yet run end-to-end** |

## Invariants held

No schema/migration change (config fields are not DB) → **PG16 matrices not
required** for this increment. Submission disabled by default in all four
existing layers. Signer stays private-only. No mainnet order, deposit,
registration, or key generation. No production Railway environment or secret was
created.
