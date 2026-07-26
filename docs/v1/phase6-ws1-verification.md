# Phase 6 WS1 — Security & Forbidden Capabilities: Verification Evidence

- **Date:** 2026-07-25
- **Scope:** local build + verify, no deploy. Evidence categories: IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.
- **Heads:** backend `067408e` → **`b922cc3`** (code head; this evidence correction is committed on top and is the re-freeze head) (branch `codex/v2-runtime-sdk-impl`); frontend `c55df9e` → **`3ddf647`** (branch `codex/v2-developer-onboarding`).
- **Method:** subagent-driven — fresh implementer per task, independent task review per task, scoped fix + re-review, bounded verification (one backend full suite at workstream end).

## Task results (all reviewed clean)

| Task | Deliverable | Evidence | Category |
|---|---|---|---|
| 1 | Forbidden-capability matrix (11 caps) | 28 tests, all caps denied 401/403; no denial gap | LOCALLY EXECUTED |
| 2 (+fix) | M3 constant-time admin compare | all **6** admin-token sites → `hmac.compare_digest`; 11 tests; whole-tree grep confirms none remain | LOCALLY EXECUTED |
| 3 | M2 global body-size cap | `global_request_size_guard` 2 MiB (`PURP_MAX_REQUEST_BYTES`); runtime 1 MiB guard intact & binds first | LOCALLY EXECUTED |
| 4 (+fix) | Security-response headers | 5 headers on success/4xx/unhandled-500; HSTS flag-gated; docs CSP-exempt; 20 tests | LOCALLY EXECUTED |
| 5 | M1 session logout/revocation | `POST /auth/logout` + `/auth/logout-all`; OpenAPI +2 paths; 5 tests | LOCALLY EXECUTED |
| 6 | Frontend `out/_headers` (CSP) | build-generated + build-verified; controller ran `wrangler pages dev` — all headers served on `/`,`/agent/`, **0 CSP violations, 0 console errors** | LOCALLY EXECUTED (artifact IMPLEMENTED); **Cloudflare application UNVERIFIED** |
| 7 | Frontend logout wiring | revoke server-side then clear local state (fail-open); client re-synced; 2 tests incl. failure path | LOCALLY EXECUTED |
| 8 | `python-multipart>=0.0.18` | CVE-2024-53981 floor; installed 0.0.32 | LOCALLY EXECUTED |
| 9 | `docs/v1/security-review.md` | 29 items, 0 Critical/0 High, remediation status | IMPLEMENTED |

## Workstream verification (Task 10)

- **Backend full suite** (`python -m pytest -q` from `apps/api`, at `b922cc3`): **1727 passed, 1 skipped, 0 failed** — **directly observed in a single complete run** (886.91s ≈ 14m47s, 0 `FAILED` lines), with the declared `redis` dependency installed. LOCALLY EXECUTED.
  - **First run (before the fix) had 1 failure — environment, not code.** The initial complete run produced `1 failed, 1726 passed, 1 skipped`: `test_phase2_release_gates.py::test_service_gates_fail_closed_when_their_service_is_not_configured[redis_release_gate-...]` raised `ModuleNotFoundError: No module named 'redis'` instead of the expected `KeyError`. WS1 modified none of the release-gate files (`git log 1a28e12..HEAD -- test_phase2_release_gates.py redis_release_gate.py postgres_release_gate.py` is empty), and `redis` is a *declared* dependency (`apps/api/requirements.txt:17` `redis>=5.0,<6`) that was simply not installed locally (the traceback shows a Python 3.14 path; the package was not reinstalled after that interpreter upgrade — Phase 5's clean run had it installed).
  - **Resolution and re-run:** after `python -m pip install "redis>=5.0,<6"` (installing the already-declared dependency — not a new one), the **entire suite was re-run once in full** and directly observed **1727 passed, 1 skipped, 0 failed** at `b922cc3`. The earlier "1727 inferred" figure is now replaced by this directly-observed single-run result.
- **New WS1 tests:** backend `test_v1_forbidden_capabilities.py` (28), `test_security_hardening.py` (20, incl. M2/M3/headers/fix-waves/500-path), `test_auth_logout.py` (5); frontend `lib/wallet.test.ts` (+2), `test/generate-headers.test.ts` (10). LOCALLY EXECUTED.
- **Backend OpenAPI:** `python scripts/export_openapi.py --check` → "OpenAPI is current", exit 0; `openapi/openapi.json` tracked-clean. LOCALLY EXECUTED.
- **Frontend contract:** `npm run api:check` → "Backend OpenAPI is synchronized", exit 0 — backend/frontend contract byte-consistent after the two logout paths. LOCALLY EXECUTED.
- **Frontend build:** `npm run build` exit 0; `out/_headers` emitted and `check-headers.mjs` passed (all required directives). LOCALLY EXECUTED. (Full frontend vitest suite 589 passed + tsc clean were run during Tasks 6/7.)
- **Warnings:** the suite's 27 warnings are pre-existing framework deprecations (`StarletteDeprecationWarning` from fastapi/starlette testclient), not WS1-introduced.

## Minor findings carried to the whole-workstream / final review (triage)

- Task 2: single-line `not x or not compare_digest(...)` style at the 4 fix-wave sites vs the multi-line parenthesized form at the original 2; 3 of 4 fix-wave sites are covered by source-inspection tests only (one has a behavioral test).
- Task 3: no direct test of the global guard's streamed/chunked branch on a *non-runtime* path (code mirrors the already-tested runtime pattern).
- Task 5: double `session.commit()` in helper+handler; `revoke_session(session_id: str)` type hint vs actual `int | None`; `logout-all` audit `resource_id` is the initiating session id.
- Task 6: `@next/env` imported in a build-critical script but relies on `next`'s transitive dependency rather than an explicit `devDependencies` entry.

None are Critical or Important. Zero Critical/Important remained open at the time of the full-suite run.

## UNVERIFIED ledger (not exercised locally)

- **Cloudflare** actually applying `out/_headers` in production (locally emulated with `wrangler pages dev` only).
- **PostgreSQL 16 & Redis 7 running services** — the release gates were exercised only for their fail-closed *import/env* logic; no real Postgres/Redis server was connected. (The `redis`/`psycopg` *packages* import; live gates run in CI.)
- **GitHub Actions** runners; **live alert delivery**; **concurrent/production load**; real DNS/CDN.
- **Live developer & investor E2E** — carried to WS7 (Phase 5 release carry).

## Deferred (owner-approved) / handed off

- **EIP-712 signature domain** (audit item 4, Low) — DOCUMENTED, deferred to a dedicated task (owner decision 2026-07-25).
- **`print()` logging redaction** (audit item 27, Low) — handed to WS3 (structured logging).
- **Python dependency lockfile** (audit item 29) — DOCUMENTED recommendation.
