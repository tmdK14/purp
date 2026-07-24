# Phase 4 Verification — Paper Vaults, Investor Shares, NAV and Performance Fees

Executed evidence for the Phase 4 acceptance criteria. Environment: Windows,
SQLite, Python 3.14.0 (the same local harness Phases 2–3 were verified on).
PostgreSQL/Redis release gates remain to be executed on a real service, as
disclosed for every prior phase; the Phase 4 additions to
`postgres_release_gate.py` (S7 deposit race, end-of-gate invariant sweep) run
with that gate.

## Contract

- `openapi/openapi.json` regenerated via `scripts/export_openapi.py`;
  `--check` passes at the final head.
- SHA-256 `fa959094f1dc7ddea104129e10edf5bc9677a7a81e519addecc41f7efd8b7722`,
  698,193 bytes.
- Runtime protocol remains `3.0`; Phase 4 endpoints are management/investor
  HTTP surface. Quotes are registered as naturally repeatable in the
  idempotency contract test; every other Phase 4 mutation requires an
  `Idempotency-Key`.

## Test suites

- Full backend suite at the final Phase 4 head: **1504 passed, 1 skipped,
  26 warnings in 670.30s** (`python -m pytest app/tests -q`; SQLite/Windows/
  Python 3.14.0). Phase 3 closed at 1326 passed + 1 skipped; Phase 4 added
  178 passing tests.
- Phase 4 files: `test_phase4_migration.py`, `test_phase4_shares.py`,
  `test_phase4_paper_balances.py`, `test_phase4_nav.py`,
  `test_phase4_deposits.py`, `test_phase4_withdrawals.py`,
  `test_phase4_invariants.py`, `test_phase4_fees.py`,
  `test_phase4_returns.py`, `test_phase4_investor_apis.py`,
  `test_phase4_earnings.py`, `test_phase4_jobs.py`,
  `test_phase4_scenarios.py` (S1–S25), `test_phase4_performance.py`.

## Acceptance criteria → proof

| # | Criterion | Proving test(s) |
|---|---|---|
| 1 | User receives paper USDC | `test_phase4_paper_balances::test_initial_grant_applies_exactly_once`, `test_read_endpoint_applies_the_initial_grant` |
| 2 | Deposit debits it once | S8 (`test_s08_duplicate_deposit_request`), invariant `deposit_debited_once`, `test_duplicate_key_replays_without_a_second_debit` |
| 3 | Shares are minted correctly | S2–S4, `test_phase4_shares` (24 pure cases), `test_first_deposit_mints_at_one_and_debits_once` |
| 4 | Vault trades change NAV | S10/S11 (real fill path, model-derived expectations) |
| 5 | Share price changes correctly | S10/S11 + `test_phase4_nav::test_nav_formula_hand_computed` |
| 6 | Portfolio value updates | `test_phase4_investor_apis::test_portfolio_shows_balance_and_positions` |
| 7 | Withdrawal burns shares | S5/S6, `test_partial_withdrawal_at_a_hand_computed_price`, `test_full_withdrawal_empties_the_account_and_resets_the_price` |
| 8 | Paper USDC credited once | S9, invariant `withdrawal_credited_once` |
| 9 | Flows do not distort returns | `test_phase4_returns::test_a_deposit_between_snapshots_changes_nothing`, S14–S17 (settlement-timing value-neutrality) |
| 10 | Fees only above high-water mark | S12/S13, `test_phase4_fees` (hand-computed 20/18/2 split, recovery cases) |
| 11 | Developer/protocol splits reconcile | invariant `fee_split` (subtraction-exact), `test_phase4_earnings` incl. reversal netting |
| 12 | Invariant tests pass | `test_phase4_invariants` (10 named checks, corruption drills), per-scenario `assert_vault_invariants` |
| 13 | Concurrent transaction tests pass | S7 sequential form + `postgres_release_gate::test_postgresql_concurrent_deposits_cannot_overshoot_capacity` (threaded, real locks; runs with the PostgreSQL gate), `test_two_workers_cannot_settle_the_same_period_twice` |
| 14 | No real money enabled | `execution_mode` CHECK untouched (Phase 3 gates still green); `grep -rn "redis" app/v1/vaults` → 0 hits; `restricted_live/public_live` flags untouched → 0 hits in the vaults package; fee settlement flag defaults off |
| 15 | All tests pass | full-suite run below |

## Findings the process caught (recorded honestly)

- **S14 exposed the global-HWM crystallization defect** in the first fee
  design: a deposit above the mark grew the accrued fee against the
  depositor's own principal and moved the share price at deposit time. Fixed
  by crystallizing due fees before every mint/burn (price-neutral, auditable
  `flow:` settlements); S14–S17 pin the fairness properties.
- **SQLite silently degraded 18-dp values to 64-bit floats** through NUMERIC
  affinity — the exact-ledger claim was untestable on the dev database.
  `PreciseNumeric` now stores canonical decimal text on SQLite (PostgreSQL
  unchanged); Phase 3's `stored()` test seam became the identity.
- **The module-level mutation rate-limit window leaked across tests**,
  starving later fixtures into 429s that surfaced as misleading 409s; Phase 4
  fixtures now clear it the way the Phase 3 owner-reads fixture always did.

## Performance measurements (SQLite, this machine)

- Portfolio service: ≤ 6 SQL statements for balance + positions
  (`test_portfolio_uses_a_bounded_query_count`, `count_queries`).
- Activity page: ≤ 2 statements per page of 25.
- NAV series over 10,000 snapshots: 500-point cap enforced; single request
  < 2 s including seeding overheads (typically far less).
- Performance endpoint over 4,000 snapshots: p95 < 1.0 s ceiling asserted;
  observed well under it on 20 consecutive runs.

## Suite count (recorded at the final head)

```
1504 passed, 1 skipped, 26 warnings in 670.30s (0:11:10)
```

## Prohibitions still in force

No push, npm publish, deploy, merge, or tag has been performed. Real-money
execution remains impossible at the database layer (`execution_mode` CHECK)
and disabled at every feature flag. Developer earnings are simulated ledger
records; no payout path exists.
