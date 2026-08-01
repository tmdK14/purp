# Plan 2 Pre-Edit Baseline

**Date:** 2026-08-01
**Branch:** `live-trading/plan-2`, branched from the approved Plan 1 head
**Plan 1 head commit:** `03a09a58b4efc547c8924428a86af470e65903bb`
**Alembic head at branch point:** `live01agent01`

## Baseline backend test result

`live-trading/plan-2` was created from `03a09a5` with no changes at the branch
point, so the full-suite result recorded at Plan 1 completion (run on that exact
commit) is the Plan 2 baseline:

```
2 failed, 2183 passed, 2 skipped in ~17:23
```

### Known pre-existing baseline failures (unchanged, accepted)

- `app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`
- `app/tests/test_v1_public_subresources.py::test_performance_series_never_interpolates`

Both concern public performance-series gap handling, predate the live-trading
program, and are unrelated to execution/reconciliation. Plan 2's exit criterion
is "no new failures relative to this baseline"; a fresh full-suite run at Plan 2
completion re-confirms the count.
