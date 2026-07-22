# Phase 2 verification evidence

## Scope and evidence status

This record distinguishes commands actually run on the local Windows workstation from
release gates that are defined in CI but were **not** run here.  A CI-defined check is
not evidence that CI has executed or passed.

Local environment: Windows 10 Pro `10.0.19045`; Node `24.13.1`; npm `11.8.0`;
Python `3.14.0`. Docker and `psql` were unavailable. `wsl --status` exited `1`, so
there was no usable local WSL/POSIX environment. Consequently, this record contains
no local PostgreSQL proof, POSIX process/signal proof, or Node 20 proof.

## Locally executed evidence

| Area | Command or probe | Result |
| --- | --- | --- |
| Backend baseline | Pre-final backend suite | `722 passed`, `26 warnings`. This is a baseline result, not the final release-matrix total. |
| Backend final suite | Full final `python -m pytest -q` collection | Passed: `734 passed`, `0 skipped`, `26 warnings` in `377.13s` (`0:06:17`). The warnings were one Starlette `TestClient` deprecation and 25 SQLAlchemy SQLite datetime-adapter deprecations. |
| OpenAPI | `python scripts/export_openapi.py --check` | Passed. Export SHA-256: `0627a840d5b320f2611e948e56b6ec6ff10d8cd1d1644be6091ed8eebbff6b34`; size: `547803` bytes. |
| Migration | Fresh SQLite database, Alembic upgrade and check | Passed at head revision `74ac0c85427e`, upgraded from `4352f7392ef0`. This is SQLite evidence only. |
| Live SDK proof | Checked out exact agent-kit revision `4ad2bde9e4555e917126775860f3c6a15dd1a6c0`; installed dependencies; built and packed protocol/SDK; installed them externally/offline; migrated fresh SQLite; ran real loopback Uvicorn | Exit `0`. Compatibility was `SUPPORTED`; observed request behavior proved the readiness header absent before a run and bound to context, decision, and finalize requests afterward. The database independently proved exactly three passed attestations with correct request/resource/authority metadata; the deliberately partial run finalized `failed`; a changed-body/same-key request returned `IDEMPOTENCY_CONFLICT`. Captured stdout and stderr were scanned before status/JSON handling for raw, URI, padded/unpadded standard and URL-safe base64, lower/upper hex, and SHA-256 representations; no credential material was emitted. The key remained in parent-process memory and the Node child environment and was never written or placed on argv. |
| Agent-kit install | `npm ci` | `169` packages installed; `174` packages audited. Warnings/findings: source-map deprecation; `7` audit vulnerabilities (`3` moderate, `3` high, `1` critical). |
| Agent-kit tests | Windows test suite | `258 passed`, `0 skipped` across `12` files. Platform tests are conditionally registered, so an off-platform case is not reported as a skip. |
| Agent-kit packaging | Build, protocol check, pack verification, external offline installation | Passed, including ESM and CommonJS probes. Produced `purp-protocol-0.2.0.tgz`, `purp-sdk-0.2.0.tgz`, `purp-cli-0.2.0.tgz`, and `purp-example-basic-agent-0.2.0.tgz`. |
| Agent-kit process behavior | Windows process tests and mutation probe | A real detached descendant emitted a heartbeat; `taskkill /t` stopped both the direct child and descendant (`1/1` focused test). Removing `/t` made the focused test fail while the descendant remained live; restoring it passed. POSIX mode `0600`, real `SIGINT`/`SIGTERM`, process-group behavior, and Node 20 remain CI-only. |
| Frontend dependency contract | Installed dependency versions | `@playwright/test` `1.45.3`; `serve` `14.2.3`. |
| Frontend type/API/unit checks | API contract, TypeScript, unit suite | API and TypeScript checks were clean; unit/structural tests were `25/25` across `6` files in `11.38s`, with zero skips. |
| Browser E2E | Chromium Playwright onboarding tests | `2/2` passed in `29.2s`. The actual-key gate observed transient/final browser stores, deep Cache/IndexedDB content, both clipboard APIs, cookies, WebSocket payloads, navigation/history, console/errors/dialogs, requests, and all 15 encoded/hashed credential forms across reload. A separately isolated canary positively exercised all 46 required observer paths and the production leak oracle before cleanup. Per-observer removal, exact per-representation removal, disabled recording/oracle, skipped clipboard cleanup, and transient SHA-256 storage mutations failed closed before restoration. Both clipboard write paths and readback proved the canary absent after cleanup and navigation before the real-key flow. |
| Static export | Production static build | Passed; `12` pages generated. Exported HTML routes: `/`, `/404` (both `404.html` and `404/index.html`), `/agent`, `/agents`, `/create`, `/developer/agent`, `/developer/create`, `/my-agents`, `/network`, and `/new`. |
| Frontend warnings | npm/build/test output | Vite CJS, `NO_COLOR`/punycode, and `whatwg-encoding`/recharts warnings; audit reports `22` inherited vulnerabilities. |

## CI-defined release gates not executed locally

The following gates are present in workflow configuration, but no assertion is made
that a CI run occurred for this evidence snapshot.

| Gate | Defined coverage | Why it remains CI-only here |
| --- | --- | --- |
| Backend PostgreSQL 16 | Starts the PostgreSQL 16 service, requires a DSN (fails if absent), upgrades/checks at service/head, and runs tests covering idempotency, heartbeat, credential rotation, and readiness races. | No Docker, `psql`, or usable WSL/PostgreSQL service was available locally. |
| Backend contract | OpenAPI drift check, Alembic upgrade/check against the CI PostgreSQL service, executable live SDK proof against pinned agent-kit revision `4ad2bde9e4555e917126775860f3c6a15dd1a6c0` on Node 20, PostgreSQL concurrency gate, and pytest. | The OpenAPI, SQLite migration, and exact-pinned live SDK portions have local evidence above; the workflow itself and PostgreSQL/Node 20 execution do not. |
| Frontend contract | Checks out backend revision `51d6e68ffb014df92d06c4424cb252d50e1663b6`, supplies one workspace-absolute OpenAPI path, installs Chromium, then runs API contract, TypeScript, unit, E2E, and static-build checks. | Local Chromium E2E and build evidence exists, but this workflow itself was not executed. |
| Agent-kit packages | Matrix: `ubuntu-latest` and `windows-latest`, Node `20`; exact backend checkout `51d6e68ffb014df92d06c4424cb252d50e1663b6`; `npm ci`, tests, build, absolute-path protocol check, and pack verification. | Local results used Windows/Node 24.13.1. No Node 20 or POSIX evidence was fabricated. |

## Intentional capability boundaries

Restricted/public live operation, execution, money movement, provider secrets, and
provider-backed live credentials remain disabled. Runtime structural trade intents are
paper-only and report execution disabled. Package artifacts were packed and installed
for verification only; they were not released to the npm registry.

npm publication: not performed (Phase 2 release gate)

## Warnings and qualification notes

- The final backend aggregate passed locally. The real PostgreSQL gate still was not
  executed here, so the SQLite-backed aggregate is not PostgreSQL concurrency proof.
- The absence of local Node 20, POSIX, and PostgreSQL execution means this workstation
  evidence is not a substitute for the CI matrix. The Windows suite itself had zero skips.
- Frontend warnings and inherited audit findings are recorded above rather than
  suppressed. They are not represented as passing security remediation evidence.

## Requirements traceability matrix

The “verification basis” column names local evidence when available and otherwise
names the corresponding CI-defined gate or targeted test suite. It does not imply that
every named test was run locally.

| Approved design section / requirement | Implementation tasks | Primary tests | Verification basis |
| --- | --- | --- | --- |
| Baseline: extend Phase 1 without breaking migrations, launchpad, OpenAPI, or static export | 1, 9, 10, 15, 16 | Phase 1 regression suite, launchpad SSE tests, OpenAPI check, frontend build | Local `734 passed` backend aggregate, OpenAPI check, SQLite head upgrade/check, and static export; PostgreSQL CI is defined. |
| Goals and exclusions: complete paper developer path; no execution, money movement, provider secrets, npm release, or new gateway | 4–16 | Backend, sample, pack, and Playwright tests | Local live proof, packed sample verification, and browser E2E; disabled-boundary record above. |
| Architecture: focused FastAPI services, PostgreSQL authority, Redis hot state, one-way generated clients | 1–11, 15 | Service unit tests, migration tests, dependency/contract drift tests | SQLite/local contract evidence; PostgreSQL authority and complete regression coverage are CI-defined. |
| Authentication boundary: wallet and runtime principals are absolutely disjoint and server-derived | 3, 5 | `test_v2_runtime_auth.py` | Targeted backend suite is covered by the backend regression gate; live proof attested runtime authentication. |
| Transactional agent aggregate and owner/public lifecycle authorization | 2, 4 | `test_v2_lifecycle.py` | Targeted backend regression/CI gate. |
| Credential design: fixed encoding, HMAC peppers, deployment binding, immutable scopes, lineage, no redisplay | 1–3 | `test_v2_credentials.py`, migration tests | Targeted backend regression/CI gate; browser E2E verifies no credential persistence after reload. |
| Legacy credential compatibility through `0.2.x` is metadata-driven and narrowing-only | 1, 3, 10 | Credential, migration, route deprecation, OpenAPI tests | OpenAPI check passed locally; remaining targeted backend tests are CI-defined. |
| Runtime compatibility uses required claims only for comparison | 5, 10–12 | Runtime auth, protocol contract, SDK header tests | Local live proof reported `SUPPORTED`; protocol/SDK package checks passed; backend contract gate is CI-defined. |
| Idempotency, operational deduplication, and database uniqueness remain separate | 1–4, 7–9 | Security infrastructure, credential, lifecycle, heartbeat, runtime-write, readiness tests | Local live proof returned `IDEMPOTENCY_CONFLICT` for changed-body/same-key; race/uniqueness suites are CI-defined. |
| Redis-required distributed rate limiting with safe local-only fallback | 2, 5 | Security infrastructure and runtime auth tests | Targeted backend regression/CI gate. |
| Runtime endpoint surface, scopes, payload bounds, and server-derived attribution | 5–10 | OpenAPI contract plus runtime read/write/auth suites | Local OpenAPI check and live loopback proof; full endpoint suite is CI-defined. |
| Runtime context omits owner data and avoids N+1 queries | 6 | `test_v2_runtime_reads.py` | Targeted backend regression/CI gate. |
| Heartbeat projection, complete restoration graph, throttling, and exactly-once monitor transitions | 1, 4, 7 | `test_v2_heartbeat.py` | Targeted race/heartbeat suite in the CI PostgreSQL gate. |
| Normalized market data reuses shared cache and reports freshness | 6 | Runtime market read tests | Targeted backend regression/CI gate. |
| Decisions, log batches, and redaction are bounded and backend-enforced | 2, 8, 12, 14 | Security, runtime-write, SDK redaction, sample tests | Packed sample/SDK verification and live readiness proof; complete backend suite CI-defined. |
| Structural trade intents are paper-only and never execute | 8, 9, 14 | Runtime-write, readiness, and sample integration tests | Local packed sample verification and disabled-boundary record; backend tests CI-defined. |
| Readiness evidence is immutable, server-attested, paper-isolated, and independently `CURRENT` or `STALE` | 1, 8, 9, 12–14 | `test_v2_readiness.py`, SDK readiness, CLI, sample tests | Local live proof attested the three required operation classes with `X-Purp-Readiness-Run`; complete regression is CI-defined. |
| SSE, audit, and telemetry reuse the single-use ticket and redact sensitive fields | 3, 4, 7–9 | `test_v2_sse.py`, launchpad, audit/redaction tests | Targeted backend regression/CI gate. |
| Stable error contract has bounded typed details | 2, 5, 6, 8–12 | Security, runtime endpoint, OpenAPI, protocol, SDK error tests | Local OpenAPI/protocol/SDK checks; complete endpoint/error suite is CI-defined. |
| Database migration is additive and refuses unsafe evidence destruction | 1, 10, 16 | `test_v2_migration.py`, Alembic upgrade/check | Fresh SQLite upgrade/check from `4352f7392ef0` to `74ac0c85427e` passed; PostgreSQL migration gate is CI-defined. |
| OpenAPI is the sole source for protocol and frontend DTOs | 10, 11, 15, 16 | Backend, protocol, and frontend drift tests | Local byte-stable OpenAPI check plus agent-kit and frontend API checks; CI contract gate is defined. |
| SDK has explicit `connect()` and heartbeat lifecycle, safe retries, aborts, typed errors, and dual modules | 11, 12, 14 | SDK client/heartbeat/readiness tests and external probes | Local ESM/CommonJS external probes and package verification passed; Node 20 CI matrix remains required. |
| CLI exposes six commands, keeps keys out of config, and launches safely on Windows/POSIX | 12–14, 16 | CLI/process tests and CI matrix | Windows descendant-heartbeat and `/t` mutation evidence plus packed CLI verification; POSIX real signals/process group/mode and Node 20 are CI-only. |
| Packages are exactly `0.2.0`, pack locally, install outside the monorepo, and are not released | 11–14, 16 | Manifest, tarball-content, external-install, shebang, starter tests | Four named `0.2.0` tarballs were packed and externally/offline installed; pack verification passed. |
| Basic example consumes `@purp/sdk` directly and runs a deterministic non-predictive lifecycle | 14 | Sample manifest and integration tests | Local packed external sample verification and live proof; package matrix CI-defined. |
| Frontend developer routes preserve static export and keep plaintext only in memory | 15, 16 | Component tests, Playwright, TypeScript, bundle/static-build checks | TypeScript/API clean, `25/25` unit/structural tests, `2/2` Chromium E2E, exhaustive positive controls and leak-sentinel mutation proof, and 12-page static export all passed locally; historical `passed` and current `STALE` render independently. |
| Verification gates cover backend, PostgreSQL migration, OpenAPI, SDK/CLI packaging, browser, TypeScript, and static export | 10, 14–16 | Complete command matrix | Local evidence is itemized above; CI workflows define the missing PostgreSQL, Node 20, POSIX, and complete release matrix. |
| Configuration and rollout fail closed while preserving deprecated adapters through `0.2.x` | 2, 3, 5, 10, 16 | Config, required-Redis/pepper, deprecation, CI tests | Targeted backend regression/CI gate and local OpenAPI check. |
| Declared risks: PostgreSQL concurrency, Redis availability, artifact ordering, dirty frontend, dual modules, Windows processes | 1, 2, 7, 10–16 | PostgreSQL monitor tests, CI matrix, clean pack installs, selective-staging review | Local external package ESM/CJS, Windows process, frontend, and OpenAPI evidence; PostgreSQL/POSIX/Node 20 CI coverage is defined but unexecuted. |
| Implementation-plan refinements: fixed key lengths, full restoration graph, SDK-only sample, traceability | 3, 7, 14, 16 | Credential, heartbeat, sample manifest, release-evidence tests | Local packed sample verification and this matrix; targeted backend regression/CI gate. |

## Release conclusion

Local evidence confirms the enumerated Windows/Node 24, SQLite, package, frontend, and
loopback-runtime checks. It does not close the PostgreSQL, POSIX, Node 20, or CI
execution portions of the release matrix. The final local backend suite passed with
`734 passed`, `0 skipped`, and `26 warnings`; the CI-only qualifications above remain.
