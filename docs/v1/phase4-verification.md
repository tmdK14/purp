# Phase 4 Verification — Paper Vaults, Investor Shares, NAV and Performance Fees

Executed evidence for the Phase 4 acceptance criteria, updated for the
post-review repair wave. Environment for everything below: Windows, SQLite,
Python 3.14.0 — the same local harness Phases 2–3 were verified on.

## UNVERIFIED environments (explicit ledger)

The following have **not** been executed for Phase 4 and every claim in this
document excludes them: **PostgreSQL 16** (including real `with_for_update`
row-lock semantics, the threaded S7 capacity race in
`postgres_release_gate.py`, partial-index predicate enforcement, and the
PostgreSQL branch of `is_expected_unique_violation`), **Redis 7**,
**Ubuntu/POSIX**, **Node 20**, **Python 3.12**, and **any GitHub Actions
run**. They remain gated on the same clean-runner evidence process as
Phases 2–3.

## Downstream clients

`purp-agent-kit` and the `purp-app` frontend are **stale** against the Phase 4
contract (the runtime `/v1/runtime/` surface they consume is unchanged, but
the whole-OpenAPI generation contract has grown). They are regenerated in
Phase 4.5, not in this range.

## Baseline, repair wave and heads

- Reviewed baseline (first approval review): `5ec65f8`.
- The bounded review found two Important and five actionable Minor findings;
  the repair wave landed as one commit per repair group on top of `5ec65f8`.
- Migration revisions at the repaired head: `b7e2a9c45d10`
  (phase 4 schema, money columns now dialect-aware) followed by
  `c3f1b8d67e22` (SQLite exact-decimal affinity conversion; PostgreSQL
  no-op; lossy downgrade refused under a forward-fix policy with the
  explicit `PURP_PHASE4_ALLOW_LOSSY_DOWNGRADE=1` opt-in).

## SQLite exact-decimal storage (corrected claim)

`PreciseNumeric` stores canonical decimal text on SQLite. As originally
shipped this was true only for schemas built by `create_all` (the test
harness); **Alembic-migrated SQLite databases kept NUMERIC affinity** and
therefore still degraded 18-dp values through 64-bit floats (review finding
I-1). After the repair wave, migrated SQLite databases genuinely carry TEXT
affinity for every enumerated financial column, `alembic check` is clean on
both supported paths (fresh, and upgraded from the Phase 3 revision), exact
round-trips through the *migrated* schema are pinned by
`test_phase4_migration_affinity.py`, and PostgreSQL DDL still renders
`NUMERIC(38, 18)`. Values already degraded before the conversion keep their
current stored value verbatim; exactness applies to all subsequent writes.

## Contract

- `openapi/openapi.json` regenerated via `scripts/export_openapi.py`;
  `--check` passes at the repaired head (SHA recorded in the evidence run
  below).
- Runtime protocol remains `3.0`; Phase 4 endpoints are management/investor
  HTTP surface. Quotes are registered as naturally repeatable; every other
  Phase 4 mutation requires an `Idempotency-Key`, and keys beginning with
  `sys:` are reserved for the platform.

## Evidence classes (kept distinct)

1. **Focused review evidence** (first review, at `5ec65f8`): scenario +
   performance suites 27 passed; the twelve remaining Phase 4 files
   147 passed; OpenAPI check passed; `alembic check` FAILED (finding I-1,
   since repaired).
2. **Mutation evidence** (run serially after the reviewers, each restored,
   tree verified clean): rounding-direction, crystallization-removal,
   HWM-to-pre-fee-price, and capacity-removal mutations each broke their
   pinned tests; the owner-gate mutation broke nothing, which was itself the
   finding — the missing test now exists
   (`test_owner_gets_the_full_record_and_non_owners_get_the_card`) and is
   mutation-sensitive by construction.
3. **Repair-wave evidence**: every repair group landed test-first (RED
   confirmed for the intended reason, then GREEN), with focused suites per
   group recorded in the commit history.
4. **Final full-suite evidence** (repaired head): see the counts below.

## Acceptance criteria → proof

| # | Criterion | Proving test(s) |
|---|---|---|
| 1 | User receives paper USDC | `test_phase4_paper_balances::test_initial_grant_applies_exactly_once`, `test_read_endpoint_applies_the_initial_grant` |
| 2 | Deposit debits it once | S8, invariant `deposit_debited_once`, `test_duplicate_key_replays_without_a_second_debit`, `test_same_key_with_a_different_amount_is_a_conflict` |
| 3 | Shares are minted correctly | S2–S4, `test_phase4_shares` (24 pure cases), `test_first_deposit_mints_at_one_and_debits_once` |
| 4 | Vault trades change NAV | S10/S11 (real fill path, model-derived expectations) |
| 5 | Share price changes correctly | S10/S11 + `test_phase4_nav::test_nav_formula_hand_computed` |
| 6 | Portfolio value updates | `test_phase4_investor_apis::test_portfolio_shows_balance_and_positions` |
| 7 | Withdrawal burns shares | S5/S6, `test_partial_withdrawal_at_a_hand_computed_price`, `test_full_withdrawal_empties_the_account_and_resets_the_price` |
| 8 | Paper USDC credited once | S9, invariant `withdrawal_credited_once`, `test_the_same_key_on_another_vault_is_a_fresh_deposit` |
| 9 | Flows do not distort returns | `test_phase4_returns::test_a_deposit_between_snapshots_changes_nothing`, S14–S17 |
| 10 | Fees only above high-water mark | S12/S13, `test_phase4_fees` incl. `test_a_new_investor_generation_resets_the_high_water_mark` |
| 11 | Developer/protocol splits reconcile | invariant `fee_split`, `test_phase4_earnings` incl. reversal netting |
| 12 | Invariant tests pass | `test_phase4_invariants` (**11** named checks: share_supply, share_nonnegative, paper_balance_nonnegative, paper_balance_ledger, deposit_debited_once, withdrawal_credited_once, investor_value, nav_components, vault_cash_ledger, fee_split, fee_settlement_price), per-scenario `assert_vault_invariants` |
| 13 | Concurrent transaction tests pass | S7 sequential + `postgres_release_gate::test_postgresql_concurrent_deposits_cannot_overshoot_capacity` (UNVERIFIED at runtime — needs PostgreSQL), `test_two_workers_cannot_settle_the_same_period_twice` |
| 14 | No real money enabled | `execution_mode` CHECK untouched; zero redis/restricted_live/public_live references in the vaults package; fee settlement flag defaults off |
| 15 | All tests pass | final full-suite run below |

## Review findings and their dispositions

- **I-1 (alembic drift / migrated-SQLite affinity)** — repaired; see the
  corrected claim above and `test_phase4_migration_affinity.py`.
- **I-2 (idempotency namespace collision)** — repaired; `sys:` namespace
  reserved end-to-end, system inserts savepoint-guarded into typed 409s
  (`test_phase4_system_keys.py`).
- **M (HWM survives vault restart)** — repaired; generation reset with a
  hand-computed test.
- **M (cache header, payload conflicts, cross-vault keys, owner-gate
  coverage)** — repaired in one group with per-defect tests.
- **M (documentation)** — this document.

## Performance measurements (SQLite, this machine)

- Portfolio service: ≤ 6 SQL statements for balance + positions; activity
  ≤ 2 statements per page of 25 (`count_queries`).
- NAV series over 10,000 snapshots: 500-point cap enforced, request < 2 s.
- Performance endpoint over 4,000 snapshots: p95 under the asserted 1.0 s
  ceiling on 20 consecutive runs.

## Final full-suite evidence (repaired head)

Executed once at the repaired tree (this commit's parent state; Windows/
SQLite/Python 3.14.0), after all focused suites, both alembic paths and the
OpenAPI check:

```
python -m pytest -q
1538 passed, 1 skipped, 26 warnings in 783.86s (0:13:03)
```

- Focused Phase 4 selection at the same tree: 208 passed.
- `alembic upgrade head` + `alembic check`: clean on a fresh SQLite database
  AND on a database upgraded from the Phase 3 revision (`a1c4f7e93b20`).
- `scripts/export_openapi.py --check`: `OpenAPI is current` — SHA-256
  `fa959094f1dc7ddea104129e10edf5bc9677a7a81e519addecc41f7efd8b7722`,
  698,193 bytes (unchanged by the repair wave: no contract surface changed).
- Pre-repair baseline for comparison: 1504 passed / 1 skipped at `5ec65f8`;
  the repair wave added 34 passing tests.

## Prohibitions still in force

No push, npm publish, deploy, merge, or tag has been performed. Real-money
execution remains impossible at the database layer (`execution_mode` CHECK)
and disabled at every feature flag. Developer earnings are simulated ledger
records; no payout path exists.
