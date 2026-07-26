# Task 7 implementation report

## Status

Implemented the throttled runtime heartbeat endpoint, guarded restoration and
health transitions, healthy-sample throttling, terminal key revocation, and the
single lifespan-owned runtime health monitor. Final fresh verification and commit
are recorded below once complete.

## TDD evidence

### Initial RED

Command:

`cd apps/api && python -m pytest app/tests/test_v2_heartbeat.py -q`

Result: **24 failed** in 4.70s. The runtime heartbeat route returned 404,
`app.v1.heartbeat` and `app.jobs.runtime_health` did not exist, and the lifespan
did not own a runtime-health task. These were the expected missing-feature
failures.

### Initial GREEN

Command:

`cd apps/api && python -m pytest app/tests/test_v2_heartbeat.py -q`

Result after the minimum implementation: **24 passed**, 1 pre-existing
Starlette/httpx deprecation warning, in 4.52s.

### Refinement RED -> GREEN

Self-review found an extra, unapproved restriction requiring every replacement
boot to begin at sequence zero. The approved contract only requires a
nonnegative sequence and monotonicity within one boot epoch.

RED command:

`python -m pytest app/tests/test_v2_heartbeat.py::test_new_boot_resets_sequence_epoch_then_accepts_monotonic_sequence -q`

RED result: **1 failed** because new boot sequence 3 returned 409.

After removing only the zero-sequence restriction, the same command returned
**1 passed**, and the complete heartbeat file returned **24 passed**.

### Focused regressions

Command:

`python -m pytest app/tests/test_v2_heartbeat.py app/tests/test_v2_lifecycle.py app/tests/test_v2_runtime_auth.py app/tests/test_v2_credentials.py app/tests/test_v2_models.py app/tests/test_v2_migration.py app/tests/test_v2_security_infrastructure.py -q`

Result: **123 passed**, 1 pre-existing Starlette/httpx warning, in 48.63s.

### Full-backend diagnostic run

Command: `python -m pytest -q`

Result: **613 passed, 1 failed**. The only failure was the older Phase 1 blanket
OpenAPI assertion requiring `Idempotency-Key` on every V1 mutation. That
conflicted with the approved Phase 2 rule that heartbeat is naturally repeatable
and must not create durable replay rows. The contract test now expressly asserts
that heartbeat has no idempotency header while preserving the requirement for
all other currently declared mutations. Its focused rerun returned **2 passed**.

## Requirement mapping

| Requirement | Implementation and evidence |
| --- | --- |
| `POST /v1/runtime/heartbeat` with exact schema and scope | `HeartbeatRequest`, `HeartbeatOut`, and the `heartbeat:write` route dependency; route/validation tests in `test_v2_heartbeat.py`. |
| Exact restoration graph | `RESTORE_ON_HEARTBEAT` plus no-op guarded paused/stopping behavior; one parameterized test covers pending, starting, running, degraded, disconnected, paused, and stopping. |
| Terminal behavior | Existing runtime-auth rejection retained; stopped/killed now atomically revoke every active deployment key using database time, while failed rejects without revocation. |
| Owner resume remains starting until heartbeat | Existing lifecycle regression confirms pause/resume ends at starting; the heartbeat graph independently confirms starting -> running only on a valid heartbeat. |
| Boot and monotonic sequence validation | Strict increase within the persisted boot; a changed boot begins a new nonnegative sequence epoch and forces a projection write. Tests cover stale/equal, restart, and first nonzero connection. |
| Database server time | `database_now()` issues `SELECT CURRENT_TIMESTAMP`; a SQL capture test proves the database-clock query. All heartbeat/monitor timestamps derive from that value. |
| Projection throttling | Atomic conditional projection update honors `runtime_heartbeat_persist_seconds`, status, and `state_version`; tests prove hot heartbeats do not rewrite projection metadata. |
| Bounded/redacted metadata and errors | Projection and sample payloads use `redact_bounded_details`; degraded status text is schema-bounded and redacted before immediate `last_error` persistence. |
| Healthy-sample throttling | Conditional `last_healthy_sample_at` claim permits only the winner to append `runtime.heartbeat`; tests prove one sample per configured interval. |
| Guarded PostgreSQL transitions | `_transition_statement` uses expected status + expected `state_version` and `RETURNING`; it is compiled and asserted for PostgreSQL and SQLite. |
| Transactionally equivalent SQLite correctness | The same conditional update determines the winner and the existing unique deployment/event/state-version index is the final event guard. Sequential duplicate-monitor regression returns 1 then 0 and persists one event. |
| Monitor edges only | Bounded monitor query performs only running -> degraded and degraded -> disconnected; all other states remain unchanged in tests. |
| Exactly-once events | Only a returned update winner appends an event; insert runs in a savepoint and database uniqueness suppresses a duplicate without rolling back the state transition. |
| Scheduler safety | One `runtime_health_loop` task is created and cancelled by FastAPI lifespan; no task is created at import time. Each pass uses a fresh session and database guards make replica overlap safe. |
| Naturally repeatable, no durable idempotency | No idempotency dependency/record is used. The OpenAPI regression expressly reserves heartbeat as the declared naturally-repeatable mutation. |

## Files changed

- `apps/api/app/v1/heartbeat.py` (new): heartbeat acceptance, database clock,
  validation, guarded transitions, projection/error/sample persistence, response.
- `apps/api/app/jobs/runtime_health.py` (new): bounded stale scan, guarded monitor
  transitions, exactly-once events, async loop.
- `apps/api/app/v1/schemas.py`: heartbeat request/response contracts.
- `apps/api/app/v1/runtime_routes.py`: scoped heartbeat endpoint.
- `apps/api/app/main.py`: one lifespan-owned monitor task.
- `apps/api/app/v1/runtime_auth.py`: stopped/killed active-key revocation before
  the existing typed terminal rejection; failed stays non-revoking.
- `apps/api/app/tests/test_v2_heartbeat.py` (new): 24 focused tests.
- `apps/api/app/tests/test_openapi_contract.py`: exact heartbeat exception to the
  older blanket idempotency-header assertion.

## Self-review

- Every state transition is conditional on both the expected status and
  `state_version`; no read-then-unconditional-write transition remains.
- Monitor candidates are bounded to 100 per pass and PostgreSQL uses
  `FOR UPDATE SKIP LOCKED`; SQLite relies on the conditional update winner.
- Transition events use the returned incremented version and the existing
  partial unique index. Event uniqueness is not delegated to Redis or memory.
- Healthy samples use a database conditional claim rather than an in-process
  cache, so overlapping processes cannot both emit the same interval sample.
- Stored client metadata is recursively bounded/redacted. Loop errors log only
  the exception type, not payloads or credentials.
- The monitor loop is not started at module import and creates a fresh session
  per pass. FastAPI lifespan owns one task reference and cancels it on shutdown.
- No schema migration was needed: Task 1 already added every projection field
  and the transition uniqueness index.

## Concerns / deferred evidence

- PostgreSQL SQL compilation and locking semantics are covered, but live
  PostgreSQL execution remains the plan's Task 16 release gate. SQLite executes
  the transactionally equivalent conditional-update path in this task.
- The persisted boot/sequence fields are part of the 30-second projection, so a
  successfully accepted hot heartbeat can be ahead of the persisted sequence
  until the next due projection write. Validation remains strict against the
  persisted boot epoch; this is the write-throttling tradeoff required by the
  approved `persist_projection_if_due` design.
- The backend continues to emit existing dependency deprecation warnings. No
  new warning class appeared in focused or full-suite output.

## Final verification

Fresh completion-gate command immediately before commit:

`cd apps/api && python -m compileall -q app; if ($LASTEXITCODE -eq 0) { python -m pytest -q }`

Result: compile check exited cleanly and the full backend returned **614 passed,
0 failed**, with 26 pre-existing dependency deprecation warnings, in 128.54s.

## Fix Gate

### Independent gate findings resolved

- Accepted request order now uses `accepted_runtime_boot_id` and
  `accepted_heartbeat_sequence`, advanced by a guarded database `UPDATE ...
  RETURNING` on every accepted request. Runtime/language/metadata projections and
  healthy samples retain their independent configured throttles.
- `runtime_heartbeat_retired_boots` records each superseded deployment/boot pair
  under a unique constraint. A retired boot ID is rejected permanently instead
  of being treated as another restart.
- Heartbeat rechecks terminal state after acquiring the deployment lock. A
  stopped or killed deployment commits one database-time revocation of every
  active bound key before typed rejection; failed remains non-revoking. Bound
  supported-legacy credentials now load terminal deployments and reach the same
  decision instead of being filtered out early.
- Transition-event savepoints suppress only the named PostgreSQL transition
  unique index or SQLite's exact three-column unique violation, and only when
  the exact deployment/event/state-version/from/to row exists. Other integrity
  failures propagate and roll back the guarded deployment transition.
- Lifespan shutdown cancels and awaits the runtime-health task and handles its
  `CancelledError` cleanly.

### Fix TDD evidence

Focused RED was recorded before production changes:

- `test_v2_heartbeat.py`: **7 failed, 25 passed** for auth-to-lock terminal
  races, hot duplicate/out-of-order acceptance, superseded boot reuse, the
  initial concurrent harness, and non-awaited cancellation.
- `test_v2_runtime_auth.py`: **2 failed, 32 passed** because supported legacy
  terminal bindings rejected before revoking active keys.
- `test_v2_migration.py`: **5 failed, 1 passed** because the accepted watermark
  and retired-boot schema/safe downgrade guard did not exist.
- The deterministic two-session concurrency replacement failed on the missing
  `claim_heartbeat_watermark` API, proving the database winner behavior was not
  present.
- Integrity refinement RED proved both that an unrelated event constraint
  failure was swallowed and that merely having a duplicate row could hide a
  separate NOT NULL failure.

Focused GREEN after the minimum implementation:

`python -m pytest app/tests/test_v2_heartbeat.py app/tests/test_v2_runtime_auth.py app/tests/test_v2_migration.py -q`

Result: **72 passed**, 1 pre-existing Starlette/httpx warning, in 53.29s.

The three exact/non-exact integrity regressions then returned **3 passed** after
constraint-specific error classification.

### Fix verification

Required compile and focused regression command:

`python -m compileall -q app; python -m pytest app/tests/test_v2_heartbeat.py app/tests/test_v2_lifecycle.py app/tests/test_v2_runtime_auth.py app/tests/test_v2_credentials.py app/tests/test_v2_models.py app/tests/test_v2_migration.py app/tests/test_v2_security_infrastructure.py app/tests/test_openapi_contract.py -q`

Result: compile exited cleanly and **137 passed**, 1 pre-existing
Starlette/httpx warning, in 71.30s.

Fresh full-backend command:

`python -m pytest -q`

Result: **626 passed, 0 failed**, with 26 existing dependency deprecation
warnings, in 140.26s.

Implementation commit: `975a29b fix(v2): serialize heartbeat authority`.

### Fix review notes and remaining release evidence

- The unreleased Phase 2 migration now creates and safely removes the watermark
  schema; it refuses downgrade when retired-boot authority evidence exists.
  Upgrade, supported fixture downgrade, re-upgrade, and unsafe evidence refusal
  all execute against SQLite in the migration suite.
- Deterministic concurrent SQLite sessions prove that equal hot requests have
  exactly one CAS winner. PostgreSQL statements retain row locking and
  `RETURNING`; live PostgreSQL overlap remains the existing Task 16 release gate.
- Retired-boot rows are authority history, not durable heartbeat response replay
  or idempotency records. Heartbeat remains naturally repeatable and creates no
  durable replay row.

## Second Fix Gate / Rereview

### Remaining Important finding resolved

Downgrade now checks current accepted heartbeat authority before any destructive
schema operation. It refuses with `Phase 2 heartbeat authority evidence requires
a forward fix` when any deployment has either a non-empty
`accepted_runtime_boot_id` or a non-null `accepted_heartbeat_sequence`, including
partially populated watermark states. The existing retired-boot refusal remains
in the same pre-DDL gate.

The supported legacy route-bound fixture still downgrades and re-upgrades when
its accepted watermark is exactly the safe empty state `("", None)`. Refusal
regressions confirm that a deployment with current authority and no retired rows
keeps all Phase 2 tables, both watermark columns, and their original values after
the failed downgrade.

### Second fix TDD evidence

Focused RED before the migration change:

`python -m pytest app/tests/test_v2_migration.py::test_phase2_migration_refuses_to_discard_current_heartbeat_authority -q`

Result: **3 failed** in 23.25s. Boot-only, sequence-only, and fully populated
current watermarks all downgraded successfully, proving the migration discarded
current anti-replay authority when no retired-boot row existed.

The same command after the minimum pre-DDL guard returned **3 passed** in
24.70s. The complete migration file then returned **9 passed** in 62.30s,
including the explicit empty-watermark downgrade/re-upgrade path.

### Second fix verification

Focused migration, heartbeat, model, and runtime-auth command:

`python -m pytest app/tests/test_v2_migration.py app/tests/test_v2_heartbeat.py app/tests/test_v2_models.py app/tests/test_v2_runtime_auth.py -q`

Result: **81 passed**, 1 existing Starlette/httpx deprecation warning, in
75.31s.

Fresh completion-gate command:

`python -m compileall -q app; if ($LASTEXITCODE -eq 0) { python -m pytest -q }`

Result: compile exited cleanly and the full backend returned **629 passed, 0
failed**, with 26 existing dependency deprecation warnings, in 161.54s.
