# Plan 3 Pre-Edit Baseline

**Date:** 2026-08-01
**Branch:** `live-trading/plan-3`, branched from the approved Plan 2 head
**Plan 2 head commit:** `6fb7c401a912029868d0c6ebd7f0b28bb9fc6138`
**Alembic head at branch point:** `live03coord01`
**Migration chain:** `ws2admin0001 → live01agent01 → live02exec01 → live03coord01`

## Baseline backend test result

Recorded at the branch point (Plan 2 completion run on this exact commit):

```
2 failed, 2304 passed, 2 skipped
```

### Known pre-existing baseline failures (unchanged, accepted)

- `app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`
- `app/tests/test_v1_public_subresources.py::test_performance_series_never_interpolates`

Plan 3 exit criterion: no new failures relative to this baseline.
