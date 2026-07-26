# Task 8 Implementation Report

## Status

Implemented bounded runtime decisions, ingress-redacted one-event log batches,
paper-only structural trade intents, durable payload-bound replay semantics,
readiness isolation/cleanup, and server-derived evidence references.

Starting point: `e6e985ff6f9009614cecf9672b954437a9e64296` in
`C:\purp-workspace\.worktrees\phase2\purp`.

## TDD evidence

### Initial RED

Command:

`python -m pytest app/tests/test_v2_runtime_writes.py -q`

Result: **15 failed** in 4.30s. All three runtime write paths returned 404,
which was the expected missing-feature failure before schemas, services, and
routes existed.

### Refinement RED cycles

- Public readiness isolation and deterministic cleanup: **2 failed** because
  `public_trade_intents_statement` and `cleanup_readiness_intents` did not yet
  exist. Both passed after their minimum implementations.
- Full control-character normalization and configured log-item bounds:
  **2 failed** because DEL/C1 controls survived and the configured count was
  not enforced. Both passed after Unicode-category normalization and an early
  configured-count guard.
- Credential-rotation idempotency: **1 failed** with an unhandled
  deployment/idempotency unique violation. It passed after deployment-scoped
  prevalidation and exact constraint classification.
- SQLite transaction atomicity: **1 failed** because releasing a first
  savepoint committed a processing claim despite caller rollback. It passed
  after explicitly beginning SQLite's outer transaction before the savepoint.
- Restricted-live readiness: **1 failed** with `ENVIRONMENT_DENIED` instead of
  `READINESS_RESTRICTED`. It passed after the explicit automated-readiness
  environment gate.

### Final focused GREEN

Command:

`python -m pytest app/tests/test_v2_runtime_writes.py -q`

Result: **26 passed**, 1 inherited Starlette/httpx warning, in 5.92s.

## Requirement mapping

| Requirement | Implementation and evidence |
| --- | --- |
| Bounded decisions | Strict extra-forbidden schema, confidence `0..1`, normalized text, bounded structured evidence, serialized 32-KiB guard, and durable accepted-resource claim. |
| Validated optional intent linkage | The server loads the referenced intent and requires authenticated agent/version/deployment equality before creating a claim or decision. |
| One event per log batch | One `RuntimeEvent` contains the whole redacted batch; `(credential_id, log_batch_id)` is the database final defense. |
| Operational log dedup only | Replays return typed `IDEMPOTENCY_REPLAY`; no `IdempotencyRecord` is created. A deterministic competing-insert test proves one row and no operation retry. |
| Ingress and error redaction | Decision text/evidence, log messages/metadata, and intent reason/metadata pass backend redaction. V1 validation exposes field names only; semantic errors contain bounded safe constants/IDs. |
| Log limits | Four supported levels, nonempty batches, schema maximum 100, configurable maximum, 64-KiB serialized bound, bounded messages/metadata, and pre-persistence rejection. |
| Structural paper-only intents | Stored status is `received`; response and metadata say `execution_enabled=false`; deployment, credential, and vault must all be paper. |
| Fresh allowed market | Intent acceptance reuses the Task 6 bounded allowlist and normalized-cache freshness path. Unsupported, unavailable, and stale markets fail before the durable claim. |
| No execution | Focused tests prove no `RiskDecision`, `Order`, `Fill`, or `Position` is created. No risk/execution service is imported or called. |
| Durable payload-bound idempotency | Decisions and intents use credential/endpoint/key claims, canonical request hashing, explicit replay/conflict, completed resource references, and one transaction. |
| Credential rotation and concurrency | Deployment-scoped intent key uniqueness prevents reuse after key rotation; exact named/column constraint classification avoids swallowing unrelated integrity errors. |
| Transaction safety | SQLite now has a real outer transaction around the claim savepoint; caller rollback removes the claim. PostgreSQL retains its native outer-transaction semantics. |
| Server-derived attribution | Agent, immutable version, deployment, credential, environment, and vault IDs come only from `RuntimePrincipal` and stored associations; client identity fields are forbidden. |
| Readiness evidence | Active run ownership includes agent/version/deployment/credential and exact protocol/SDK/runtime claims. Logs retain request/run references; intents retain run/claim/resource references. |
| Readiness isolation | Readiness intents are flagged, limited to the approved market/notional, denied in restricted-live, excluded by the public/performance base statement, and cancelled in place without deleting evidence. |
| No auto-retry | Write services execute once. Integrity handlers only classify database uniqueness winners as replay/conflict. |

## Regression evidence

- Task 2/3/4 security, credentials, and lifecycle:
  **57 passed**, 1 inherited warning, exit 0.
- Task 5/6/7 runtime auth, reads, heartbeat, and V2 models:
  **96 passed**, 1 inherited warning, exit 0.
- OpenAPI, V1 services/routes, launchpad, marketplace, and metrics:
  **65 passed**, 1 inherited warning, exit 0.
- `python -m compileall -q app`: exit 0.
- `git diff --check`: exit 0; Git emitted only the repository's CRLF advisory.

## Full backend verification

Command:

`python -m pytest -q --junitxml=C:\purp-workspace\.worktrees\phase2\task8-full-pytest.xml`

Result: **655 passed, 0 failed, 26 warnings** in 164.82s; exit 0.
The warnings are the inherited Starlette/httpx deprecation plus 25 SQLite
datetime-adapter deprecations. No new warning category appeared.

## Files changed

- `apps/api/app/v1/idempotency.py`
- `apps/api/app/v1/runtime_telemetry.py` (new)
- `apps/api/app/v1/schemas.py`
- `apps/api/app/v1/runtime_routes.py`
- `apps/api/app/tests/test_v2_runtime_writes.py` (new)
- `.superpowers/sdd/task-8-report.md` (ignored workflow evidence)

## Self-review and residual evidence

- Repository search found no pre-existing V1 public/performance query that reads
  `TradeIntent`; the only public/performance base statement introduced here has
  the mandatory `is_readiness_test IS FALSE` predicate.
- Log and intent uniqueness are PostgreSQL/SQLite database constraints, not
  Redis or process-memory correctness boundaries.
- Semantic market/environment/readiness failures occur before claims, and all
  schema/size failures occur before persistence.
- Live PostgreSQL concurrency execution remains the existing Task 16 release
  gate. Task 8 covers portable statements, SQLite transaction atomicity,
  deterministic competing log writers, and database-unique final defenses.

## Fix Gate

Starting point: `33b679959cffeccf9c8defd0228ea8872c14e75b` (the Task 8
implementation commit).

### Focused RED

Command:

`python -m pytest app/tests/test_v2_runtime_writes.py -q`

Result: **9 failed, 26 passed** in 7.13s. The expected failures proved that
mutable log/intent gates returned `PAYLOAD_TOO_LARGE` before replay
classification, nested `Cc`/`Cf` text survived normalization, secret-shaped
identifiers were accepted, and exact idempotency integrity diagnostics were
not implemented. Separate RED probes also proved the URL-safe terminal-hyphen
credential shape escaped detection, the management idempotency dependency did
not reject secret-shaped values, and normalized JSON keys could collide.
An additional bounded-JSON RED proved enormous integers could reach canonical
hashing. Final review RED was **3 failed** for distinct secret log values being
collapsed into replay, a named PostgreSQL diagnostic without SQLSTATE being
accepted, and heartbeat nested `Cc`/`Cf` controls surviving persistence.

### Fixes and requirement mapping

- Existing intent claims and log batches are now preclassified as exact replay
  or changed-payload conflict before configured size, readiness, environment,
  vault, or market validation. Only new operations evaluate mutable state.
- Log batches retain operational `(credential_id, batch_id)` uniqueness and no
  durable replay row. A credential-digest-keyed HMAC over the canonical raw
  request distinguishes exact replay from changed secret values without
  persisting plaintext; no-hash legacy events retain redacted-hash fallback.
- Secret-shaped batch IDs, client intent IDs, and `Idempotency-Key` values are
  rejected before persistence by schema, runtime/management dependency, and
  shared-claim defenses. Errors are stable and never echo the rejected value.
- Runtime text and nested structured keys/values remove all Unicode `Cc` and
  `Cf` categories, including persisted heartbeat projection/error metadata.
  Normalization collisions are rejected rather than silently overwriting
  structured decision/log/intent evidence.
- Shared integrity handling recognizes only the named PostgreSQL unique
  constraint with unique-violation SQLSTATE or the exact SQLite column tuple.
  Unrelated errors propagate; the collision winner is reloaded once with no
  recursion.
- Simultaneous intent writers produce one completed claim and one intent.
  Deployment-scoped key/client uniqueness still rejects reuse after credential
  rotation, while authentication continues to provide all server attribution.
- Structural intents remain execution-disabled, readiness-isolated, and
  atomically completed with their durable claims. No risk decision, order,
  fill, or position path is introduced.

### Focused GREEN

Command:

`python -m pytest app/tests/test_v2_runtime_writes.py -q`

Result: **41 passed**, 1 inherited Starlette/httpx warning, in 7.12s.

### Required regressions

- Idempotency/security, credentials, lifecycle, runtime authentication, market
  reads, heartbeat, and V2 models: **154 passed**, 1 inherited warning, in
  21.93s.
- Public V1 services/routes, launchpad, marketplace, metrics, and OpenAPI:
  **65 passed**, 1 inherited warning, in 25.27s.
- `python -m compileall -q app`: exit 0.
- `git diff --check`: exit 0; Git emitted only the repository's CRLF advisory.

### Full backend verification

Command:

`python -m pytest -q --junitxml=C:\purp-workspace\.worktrees\phase2\task8-fix-final-pytest.xml`

Result: **671 passed, 0 failed, 26 warnings** in 162.28s; exit 0. The
warnings are the inherited Starlette/httpx deprecation plus 25 SQLite datetime
adapter deprecations.

The final read-only rereview reported no remaining Critical, Important, or
Minor findings after the keyed exactness, strict SQLSTATE, and heartbeat
normalization fixes.

Live PostgreSQL execution remains the existing Task 16 release gate; this fix
adds exact PostgreSQL diagnostic classification tests and real simultaneous
SQLite writers without claiming a live PostgreSQL run.

Fix commit: `3140a15b945047c07ffb810183d3f38f7f671c1b`
(`fix(v2): harden runtime replay boundaries`). Post-commit runtime-write plus
heartbeat verification: **75 passed**, 1 inherited warning, in 13.92s. The
tracked worktree is clean.

## Second Fix Gate

Starting point: `3140a15b945047c07ffb810183d3f38f7f671c1b` (the first
Task 8 fix commit).

### Focused RED

The seven new direct route/service/schema cases initially produced **6 failed,
1 passed** in 3.44s. The expected failures proved that completed decisions
still reached mutable size/linkage validation, redacted legacy log payloads
collapsed to replay without a keyed raw fingerprint, `sk-run-1` was rejected
as a secret, and heartbeat nested normalized-key collisions were accepted.
The passing preservation case proved that a legacy log replay remained
classifiable when normalized raw and stored-safe payloads were already equal.

### Fixes and requirement mapping

- Modern log rows continue to use the credential-digest-keyed HMAC. Legacy
  rows without `_request_hash` now replay only when the normalized incoming
  payload, its redacted safe form, and the stored safe form are structurally
  equal; redaction-changing inputs conservatively conflict.
- Completed decision claims are preclassified as exact replay or changed-body
  conflict before current payload-size and trade-intent-linkage policy. Only a
  genuinely new decision evaluates those mutable gates and creates a claim.
- Provider `sk-*` detection now recognizes high-confidence legacy OpenAI,
  project/service-account, and Anthropic API/admin token shapes. Short ordinary
  identifiers such as `sk-run-1` remain valid while realistic long secrets are
  rejected without echo or persistence.
- Heartbeat metadata now uses collision-aware nested runtime normalization at
  schema ingress. Keys that become equal after `Cc`/`Cf` removal return the
  stable validation error before heartbeat authority or projection mutation.

### Focused GREEN

Command:

`python -m pytest app/tests/test_v2_runtime_writes.py app/tests/test_v2_heartbeat.py -q`

Result: **82 passed**, 1 inherited Starlette/httpx warning, in 13.71s.

### Required regressions

- V2 security, credentials, lifecycle, runtime auth/reads/models, and public
  auth suites: **125 passed**, 1 inherited warning, in 17.72s.
- Public V1 services/routes, launchpad, marketplace, metrics, and OpenAPI:
  **65 passed**, 1 inherited warning, in 25.41s.

### Full backend verification

Command:

`python -m pytest -q --junitxml=C:\purp-workspace\.worktrees\phase2\task8-second-fix-full-pytest.xml`

Result: **678 passed, 0 failed, 26 warnings** in 166.93s; exit 0. The
warnings remain the inherited Starlette/httpx deprecation plus 25 SQLite
datetime-adapter deprecations.

## Final Fix Gate

Starting point: `b5cb91b` (`fix(v2): resolve runtime rereview gaps`).

### Focused RED

A direct schema reproduction with approximately 1,500 nested metadata levels
raised raw `RecursionError` from heartbeat's recursive
`_normalize_runtime_json` call. The three new deep/wide/route cases initially
produced **2 failed, 1 passed**: the deep schema case exhausted the Python
stack, and the wide schema case retained 12,881 nodes. The route preservation
case already proved that storage redaction bounded ordinary oversized
metadata.

### Fix and requirement mapping

- Heartbeat metadata now uses a dedicated explicit-stack normalizer before
  heartbeat authority or projection code can run. No metadata nesting depth
  consumes Python call-stack depth.
- The heartbeat path preserves its permissive telemetry contract: excessive
  depth, width, node count, and string length are deterministically truncated
  rather than rejected by Task 8's stricter decision/log/intent semantics.
- Output is capped at six nested levels, 500 visited values, and 50 values per
  container before the existing projection redaction applies its storage
  limits. Repeated validation produces the same bounded structure.
- Retained metadata keys and text still remove Unicode `Cc`/`Cf` controls.
  Keys that collide after normalization retain the stable validation error,
  and the route regression proves heartbeat authority/projection state is not
  persisted on rejection.

### Focused GREEN

- New deep/wide/collision selection: **5 passed** in 2.26s.
- Task 8 runtime writes plus heartbeat: **85 passed** in 14.18s.

### Required regressions

- V2 security, credentials, lifecycle, runtime auth/reads/models, and public
  auth suites: **125 passed** in 16.92s.
- Public V1 services/routes, launchpad, marketplace, metrics, and OpenAPI:
  **65 passed** in 25.61s.

### Full backend verification

Command:

`python -m pytest -q --junitxml=C:\purp-workspace\.worktrees\phase2\task8-third-fix-full-pytest.xml`

JUnit result: **681 passed, 0 failed, 0 errors, 0 skipped** in 168.78s.
