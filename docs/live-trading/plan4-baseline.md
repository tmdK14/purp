# Plan 4 — Baseline & Branch Point

## Branch & heads
- **Plan 3 approved head:** `0823549d503826a3b979b683e1095d4e4f4090cd`.
- **Plan 4 branch:** `live-trading/plan-4`, created from documentation commit
  **`32eeab7`** (docs-only on top of the Plan 3 approved head).
- **Alembic head at branch point:** `live04sigemg01` (single head).
- **New Plan 4 migration:** `live05fundfee01`
  (`down_revision='live04sigemg01'`), tested up/down/re-up on SQLite (single
  head preserved).

## Backend baseline (pre-edit)
The Plan 4 branch point is code-identical to the Plan 3 approved head, so the
authoritative pre-edit baseline is the Plan 3 final full-suite run:

- **`2371 passed, 2 skipped, 2 failed`** (no errors), `apps/api` full suite.

### Accepted pre-existing failures (unchanged, carried from Plan 1–3)
- `app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`
- `app/tests/test_v1_public_subresources.py::test_performance_series_never_interpolates`

These two are the only accepted failures and are unrelated to Plan 4 (public
performance-series gap/interpolation). See
[plan3-baseline.md](plan3-baseline.md).

> Note: a full-suite run executed *concurrently with in-progress edits* reported
> two transient collection/teardown errors; these did not reproduce. Re-running
> the migration-head, OpenAPI-contract, model, and readiness tests against the
> committed Plan 4 schema passed cleanly (89 passed), confirming the schema does
> not regress the baseline. The definitive end-of-plan full-suite run is recorded
> in the Plan 4 completion report.

## Pre-edit records saved (required before editing)
- [plan4-funding-contract-evidence.md](plan4-funding-contract-evidence.md) —
  live-verified funding-contract evidence (2026-08-01).
- [plan4-unresolved-testnet-deposit-decision.md](plan4-unresolved-testnet-deposit-decision.md)
  — the testnet-deposit boundary blocker (fail-closed).
- [plan4-fee-collection-decision-report.md](plan4-fee-collection-decision-report.md)
  — fee-collection architecture options; **ACCRUED_UNPAID only** until an option
  is approved; no collection adapter implemented.
