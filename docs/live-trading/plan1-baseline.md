# Plan 1 Pre-Edit Baseline

**Date:** 2026-08-01
**Branch:** `live-trading/plan-1` (created from `docs/privy-auth-integration` head `1955399`, which contains `main` + 207 integration commits; `main` itself is stale)

## Alembic

- Current head before any Plan 1 migration: **`ws2admin0001`**
- Plan 1 adds only new revisions with functioning downgrades; applied history is never rewritten.

## Baseline backend test run

Command (from `apps/api`, project venv, Python 3.14.0 / pytest 9.1.1):

```
python -m pytest -q
```

Result:

```
2 failed, 2333 passed, 2 skipped, 42 warnings in 1030.70s (0:17:10)
```

### Pre-existing failures (not caused by Plan 1; present at branch point)

- `app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`
- `app/tests/test_v1_public_subresources.py::test_performance_series_never_interpolates`

Both concern public performance-series gap handling and are unrelated to
execution, simulation removal, or the live-trading domain. They are excluded
from Plan 1 acceptance: the Plan 1 exit criterion is "no *new* failures
relative to this baseline."
