# Plan 6A.1 — Group 20 / §20: Baseline backend failures (FIXED)

## Targets
- `app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points`
- `app/tests/test_v1_public_subresources.py::test_performance_series_never_interpolates`

## Reproduce
`apps/api $ .venv/Scripts/python.exe -m pytest app/tests/test_v1_public_subresources.py::test_performance_series_hourly_has_gap_points -q`

## Root cause (time-bomb test, not a product defect)
The `series_world` fixture seeds `NavSnapshot` rows anchored at a hardcoded
`FIXED_NOW = 2026-07-24T12:00Z`, but the public `/v1/public/vaults/{id}/performance-series`
endpoint reads the **wall-clock** `datetime.now(timezone.utc)` (`app/v1/public_routes.py`).
Once real time drifts more than the query window (`range=7d`) past `FIXED_NOW`, the seeded
snapshots fall outside the window, so every hourly bucket is `unavailable` and the tests'
`complete`-count / `complete_prices` assertions fail. The endpoint behaviour is correct
(it uses real now); the tests were coupled to wall-clock time. Confirmed unrelated to live
trading — this is the public paper-vault performance-series surface.

## Fix (preferred outcome: fix + regression + rerun)
Added a scoped `freeze_now` fixture that monkeypatches `app.v1.public_routes.datetime` to a
`datetime` subclass whose `now()` returns `FIXED_NOW`, applied to exactly the two affected
tests. This restores the author's intended deterministic condition and makes the tests
clock-independent (they now pass regardless of wall-clock). No production code changed.

## Verification
- The two tests: **2 passed**.
- Whole file `test_v1_public_subresources.py`: **26 passed** (no sibling regression).
- Full backend suite: rerun launched to confirm 0 failures (previously the only 2).

## Waiver
Not required — the failures are fixed. (No waiver proposal is needed; the fix is test-only
and deterministic.)
