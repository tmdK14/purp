# Phase 5A Backend Verification — Public Marketplace Surface (Task A8 closeout)

Executed evidence for the Phase 5A public-marketplace backend closeout (Task
A8). Environment for everything below: Windows, SQLite, Python 3.14.0. Every
number in this document was either (a) measured by running the stated
command in this session, or (b) is explicitly labeled as inherited/cited
from prior work and not re-verified here. Nothing is fabricated.

Repo head at the time of this task: `a892ecb` (`feat(v1): cache headers on
public marketplace reads`), branch `codex/v2-runtime-sdk-impl`.

## 1. Full suite count (inherited, not re-run)

> 1666 passed, 1 skipped as of head `a892ecb` (controller-verified, not
> re-run in this task).

This count comes from the controller's raw pytest run at head `a892ecb`
(`1666 passed, 1 skipped, 26 warnings in 788.69s`), executed immediately
before Task A8 began. This task did not re-run the full suite (explicitly
out of scope per the Task A8 gate).

## 2. Alembic verification (executed)

A throwaway SQLite file was used — never a real/dev database — via
`PURP_DATABASE_URL`, which `app/alembic/env.py` reads through
`app.config.settings.database_url` (confirmed in `app/config.py`: pydantic
`SettingsConfigDict(env_prefix="PURP_")`, and `_resolve_database_url`
prefers `PURP_DATABASE_URL` over the Railway-injected `DATABASE_URL`).

```text
$ export PURP_DATABASE_URL="sqlite:///<scratchpad>/alembic_check.db"
$ alembic upgrade head
INFO  [alembic.runtime.migration] Context impl SQLiteImpl.
INFO  [alembic.runtime.migration] Will assume non-transactional DDL.
INFO  [alembic.runtime.migration] Running upgrade  -> 8f4d964c1df5, baseline current schema
INFO  [alembic.runtime.migration] Running upgrade 8f4d964c1df5 -> 0b1ed68b594a, agent launchpad
INFO  [alembic.runtime.migration] Running upgrade 0b1ed68b594a -> 14583331e13a, agent runtime and evidence
INFO  [alembic.runtime.migration] Running upgrade 14583331e13a -> 6d9c9b745cc9, agent network
INFO  [alembic.runtime.migration] Running upgrade 6d9c9b745cc9 -> e20dba510936, deployment last evaluated bar
INFO  [alembic.runtime.migration] Running upgrade e20dba510936 -> 05b07bf55341, stream tickets
INFO  [alembic.runtime.migration] Running upgrade 05b07bf55341 -> 4352f7392ef0, v1 foundation
INFO  [alembic.runtime.migration] Running upgrade 4352f7392ef0 -> 74ac0c85427e, phase2 runtime protocol
INFO  [alembic.runtime.migration] Running upgrade 74ac0c85427e -> a1c4f7e93b20, phase3 trade intents, risk engine and paper execution
INFO  [alembic.runtime.migration] Running upgrade a1c4f7e93b20 -> b7e2a9c45d10, phase4 paper vaults, investor shares, NAV and performance fees
INFO  [alembic.runtime.migration] Running upgrade b7e2a9c45d10 -> c3f1b8d67e22, phase4 sqlite exact-decimal affinity conversion
INFO  [alembic.runtime.migration] Running upgrade c3f1b8d67e22 -> 14ba17f09785, vault marketplace metrics
INFO  [alembic.runtime.migration] Running upgrade 14ba17f09785 -> 2f6c8a1d9e40, vault marketplace metrics rank columns

$ alembic check
INFO  [alembic.runtime.migration] Context impl SQLiteImpl.
INFO  [alembic.runtime.migration] Will assume non-transactional DDL.
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.schemas
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.tables
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.types
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.constraints
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.defaults
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.comments
No new upgrade operations detected.
```

Result: clean upgrade to head, `alembic check` reports no drift (exit 0).
The scratch database file was created only inside the session scratchpad
directory and was never pointed at `apps/api/purp.db` or
`apps/api/phase2-gate-temp.db`.

## 3. OpenAPI contract check (executed)

```text
$ python scripts/export_openapi.py --check
OpenAPI is current: C:\purp-workspace\.worktrees\phase2\purp\openapi\openapi.json
```

Result: **clean on the first check** — no drift, so no regeneration was
needed. `openapi/openapi.json` was not modified by this task.

## 4. Timing evidence (executed)

`apps/api/app/tests/test_v1_public_timing.py` seeds 30 published public
agents (each with a vault, an 11-point daily NAV history, one market, one
strategy category, and half with a display-named developer) via the same
`_make_agent`/`_make_vault`/`_snapshot`/`_markets`/`_strategy` builders and
the real `refresh_marketplace_metrics` precompute path already used by
`test_v1_public_explore.py`/`test_v1_public_developers.py`, then issues 50
requests spread across four endpoint groups (explore: mixed sorts, filters,
and a real cursor page-2 fetch; agent detail; performance-series: mixed
range/interval; developers: list, cursor page-2, and profile detail),
timing each with `time.perf_counter()` around the existing `TestClient`.

**Caveat (also stated in the test module's docstring and required by the
task brief):** TestClient in-process timing is the honest local proxy for
production request latency — not a substitute for real network/infra
measurement. It excludes TCP/TLS handshake, proxy/CDN hops, and network
jitter; it does exercise the full FastAPI dependency graph, SQLAlchemy
query execution, and Pydantic serialization.

Measured (this session, `pytest -q -s`, single run, SQLite in-memory via
`StaticPool`):

| Endpoint group | n | p50 (ms) | p95 (ms) | Budget |
| --- | --- | --- | --- | --- |
| explore | 12 | 15.474 | 15.858 | < 250 ms |
| agent_detail | 12 | 12.099 | 12.467 | < 250 ms |
| performance_series | 12 | 8.512 | 9.542 | < 250 ms |
| developers | 14 | 7.641 | 8.895 | < 250 ms |

All four groups pass the 250 ms p95 budget with wide margin under this
in-process harness. `PURP_SKIP_TIMING=1` disables the module for flaky/loaded
CI runners; it ran (not skipped) for the numbers above.

```text
$ python -m pytest app/tests/test_v1_public_timing.py -q
1 passed, 1 warning in 2.96s
```

## 5. Payload-size evidence (cited from existing tests)

`app/tests/test_v1_public_cache.py::test_explore_default_page_under_32kb`
asserts the seeded default `/v1/explore/agents` page response body is under
32 KB uncompressed (`assert len(response.content) < 32 * 1024`). This is the
only existing payload-size assertion found for the public marketplace
surface; no other test in `app/tests/` asserts a byte-size budget for these
endpoints, so no further payload-size numbers are cited here (this session
did not add new payload-size assertions — out of scope for A8's test file,
which is timing-only per the task brief).

## 6. Review-cycle outcomes (cited as given; historical, not re-verified)

The following four outcomes were supplied as given facts about A1–A6's
review history. They are recorded here as stated, not independently
re-verified in this session, with brief corroborating detail found in
`git log` where available:

- **A1 — Critical migration-doctor regression fixed.** Corroborating commit:
  `cb5e710 fix(v1): repair migration doctor data-only stamping and pin
  metric formula bounds`, immediately following `28d13fc feat(v1): precompute
  vault marketplace metrics in the accounting cycle` (the A1 feature commit).
- **A2 — rank-column redesign.** Corroborating commits: `79a8e31 feat(v1):
  public cursor-paginated explore endpoint` (A2 feature) followed by
  `a791030 fix(v1): SQL keyset ranks for explore ordering and LIKE
  escaping`, and the standalone migration `2f6c8a1d9e40, vault marketplace
  metrics rank columns` visible in the `alembic upgrade head` output above.
- **A5 — readiness-probe leak caught by guard test.** Corroborating commits:
  `ba0ea63 feat(v1): public agent detail projection`, `fff5193 feat(v1):
  public agent sub-resources and downsampled series`, `15ec3c0 test(v1):
  close public sub-resource coverage gaps`, and `373a85e fix(v1): exclude
  readiness probes from public decision and trade feeds` (the fix landing
  after the gap-closing test commit).
- **A6 — drift contract.** Corroborating commits: `9cbb9df feat(v1): public
  developer directory and profiles` (A6 feature, contains the
  keyset-drift documentation quoted in `docs/v1/api-contract.md`'s
  "Keyset-drift contract" section) and `c96d11c test(v1): pin developer
  directory tie-break, drift and privacy aggregation`.

## UNVERIFIED (explicit list)

The following have **not** been executed in this task, and every claim
above excludes them:

- **Concurrent load.** The timing evidence is sequential single-client
  requests; concurrent access to the keyset-pagination and drift paths
  under load was neither exercised nor measured.
- **PostgreSQL.** Only SQLite (in-memory `StaticPool` for the test suite;
  file-based scratch DB for the Alembic check) was exercised. No PostgreSQL
  instance was run, so `alembic check`'s PostgreSQL-specific behavior, real
  `with_for_update` semantics, and any Postgres-only migration path are
  unverified here.
- **Redis.** The codebase uses Redis elsewhere (`app/v1/rate_limit.py`,
  `app/tests/redis_release_gate.py`, `app/v1/vaults/paper_balances.py`), but
  no Redis-backed path was exercised by this task's timing test or by the
  Alembic/OpenAPI checks.
- **CDN behavior.** The `Cache-Control`/`Vary` headers documented in
  `docs/v1/api-contract.md` were verified at the application-response level
  only (via the existing `test_v1_public_cache.py` suite, cited but not
  re-run here, and by reading `app/v1/public_cache.py`). No CDN/edge cache
  was exercised — actual cache-hit behavior at a real edge is unverified.
- **Real-network latency.** Only in-process `TestClient` timing (Section 4)
  was performed. No real HTTP round trip, TLS handshake, or deployed-service
  measurement was taken; the p95 numbers above are not a substitute for
  production latency measurement.
