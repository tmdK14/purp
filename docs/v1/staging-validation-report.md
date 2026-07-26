# Staging Validation Report

**Status:** SCAFFOLD — hosted evidence UNVERIFIED. Prepared on
`prep/staging-validation` from approved release-candidate head `68eef88`. This
document does **not** overwrite the local Phase 6 completion report. Every hosted
claim below starts UNVERIFIED and may change **only** after real execution
against provisioned staging infrastructure.

**Evidence labels (binding):**
`STAGING EXECUTED` · `SYNTAX-VALIDATED` · `DOCUMENTED` · `UNVERIFIED`.
Local execution is never presented as staging/production proof.

---

## 1. Deployed commits

| Repo | Release-candidate head | Deployed to staging |
|---|---|---|
| purp (backend evidence) | `68eef88` (code `7710ac8`) | UNVERIFIED |
| purp-app (frontend) | `2945a1a` | UNVERIFIED |
| purp-agent-kit | `4d937a0` | UNVERIFIED |

Local `release/phase-6-staging` branches created at these heads (immutable, no
commits). Push / PR / deploy: **UNVERIFIED** (owner-gated).

## 2. Service URLs

| Service | URL | Status |
|---|---|---|
| Staging frontend | _tbd_ | UNVERIFIED |
| Staging API | _tbd_ | UNVERIFIED |
| Metrics endpoint | _tbd_ `/metrics` | UNVERIFIED |
| Log destination | _tbd_ | UNVERIFIED |
| Alert destination | _tbd_ | UNVERIFIED |

## 3. Infrastructure versions

| Component | Detail | Status |
|---|---|---|
| PostgreSQL | version / host / region / encryption / backups / pool / storage | UNVERIFIED |
| Redis | version / host | UNVERIFIED |
| API host | provider / plan / single-process confirmed | UNVERIFIED |
| Worker host | provider / plan | UNVERIFIED |
| Frontend host | provider / CDN | UNVERIFIED |

## 4. CI results

### 4a. Local pre-PR matrix (LOCALLY EXECUTED — not CI, not staging)

Executed on this workstation at the release-candidate heads on 2026-07-26
(Windows, Python 3.14.0, Node v24.13.1, npm 11.8.0, SQLite). This is a
pre-flight dry-run of what the PR CI will exercise; it is **not** a hosted CI run.

| Suite | Command | Result | Duration | Head |
|---|---|---|---|---|
| Backend pytest | `pytest -q` (`apps/api`) | 2328 passed, 2 skipped, 0 failed | 1106 s (18m26s) | `68eef88` |
| Backend fail-closed (D) | focused `test_deploy_config` / `test_observability_config` / `test_process_guard` / `test_v1_release_controls` + direct probes | 44 passed; all invariants confirmed | 3 s | `68eef88` |
| Backend OpenAPI | `python scripts/export_openapi.py --check` | current | ~1 s | `68eef88` |
| Backend Alembic | `alembic current` / `heads` | single head `ws2admin0001` | <1 s | `68eef88` |
| Frontend deps | `npm ci` | ok (exit 0) | 57 s | `2945a1a` |
| Frontend types | `npx tsc --noEmit` | 0 errors | 5 s | `2945a1a` |
| Frontend tests | `npm test` (vitest) | 601 passed | 97 s | `2945a1a` |
| Frontend contract | `npm run api:check` | synchronized | 3 s | `2945a1a` |
| Frontend build | `npm run build` | passed; `out/_headers` written + checked | 25 s | `2945a1a` |
| Frontend bundle | `node scripts/check-bundle-boundaries.mjs` | passed | <1 s | `2945a1a` |
| Agent-kit | `npm ci` / `npm test` / `npm run build` (pinned backend `6f7ee468`) | 342 passed; build ok | ci 11 s / test 23 s / build 11 s | `4d937a0` |

Note: pinned OpenAPI SHA-256 `d85fbfe9c8f8b002…` verified equal between backend
`6f7ee468` (`openapi/openapi.json`) and agent-kit `PINNED_OPENAPI_SHA256`.

Environment provisioning note: this venv was missing the **declared** dependency
`prometheus_client` (requirements.txt:19) plus its transitive `keyring` deps; they
were installed to reproduce the declared environment before the backend run
(same class as the WS1 `redis` gap — an environment gap, not a code regression).

### 4b. Real CI on the PRs (hosted)

| Repo | GitHub Actions run | Status |
|---|---|---|
| purp | _tbd_ | UNVERIFIED |
| purp-app | _tbd_ | UNVERIFIED |
| purp-agent-kit | _tbd_ | UNVERIFIED |

Deploy/publish jobs are authored but double-gated (`main` + `PURP_ENABLE_DEPLOY`
repo var, which does not exist) → cannot auto-run: UNVERIFIED (never executed).

## 5. PostgreSQL migration status

| Check | Expected | Status |
|---|---|---|
| `alembic upgrade head` on staging PG | applies cleanly | UNVERIFIED |
| `alembic current` | `ws2admin0001` | UNVERIFIED (locally on SQLite: `ws2admin0001`, single head) |
| Migration doctor / drift | clean | UNVERIFIED on PG |

## 6. PostgreSQL backup/restore drill

| Item | Status |
|---|---|
| Backup file + SHA-256 + metadata sidecar | UNVERIFIED on PG (LOCALLY EXECUTED on SQLite orchestration only) |
| Restore into isolated DB + integrity suite + smoke | UNVERIFIED on PG |
| Backup/restore durations, PG versions | UNVERIFIED |

The WS4 restore-verify orchestration is LOCALLY EXECUTED on SQLite; the real
`pg_dump`/`pg_restore` round-trip is SYNTAX-VALIDATED only. This machine has no
PostgreSQL/`pg_dump`/Docker.

## 7. Deployed 19-check smoke

| Item | Status |
|---|---|
| Smoke against real HTTPS frontend/API + PostgreSQL | UNVERIFIED |
| No SQLite/in-process fallback | UNVERIFIED |
| Timestamped result saved | UNVERIFIED |

Locally the 19-check smoke passes in-process on SQLite (Phase 6 WS6); that is not
staging proof.

## 8. Admin CLI login

| Item | Status |
|---|---|
| `purp-admin login` end-to-end (loopback/browser/keychain) | UNVERIFIED |
| Denial/replay/expiry/allowlist/TTL/revoke checks | UNVERIFIED |
| Repeated on primary operations OS | UNVERIFIED |

## 9. Monitoring

| Item | Status |
|---|---|
| Prometheus scrape with token succeeds / without token fails | UNVERIFIED |
| Bounded cardinality after smoke | UNVERIFIED |
| `promtool` rule validation | UNVERIFIED (local skip: promtool not on PATH) |

## 10. Alert delivery

| Item | Status |
|---|---|
| Synthetic alert reaches destination; severity/dedupe/runbook/resolution | UNVERIFIED |

## 11. Structured logs

| Item | Status |
|---|---|
| Logs reach central destination; UTC/request-id/event/severity/bounded | UNVERIFIED |
| Explicit secret-leak search clean | UNVERIFIED |
| Request-id header ↔ log id match | UNVERIFIED |

## 12. Security tests (deployed)

Denial-path matrix (§18 of the stage prompt): all UNVERIFIED on staging.

## 13. Performance results

| Item | Status |
|---|---|
| Deployed Lighthouse (perf/a11y/best-practices/SEO/CLS) | UNVERIFIED |
| Backend load p50/p95/p99, error rate, DB conns, mem, CPU, cardinality | UNVERIFIED |

## 14. Rollback results

| Drill | Status |
|---|---|
| Backend image/commit rollback | UNVERIFIED |
| Frontend artifact rollback | UNVERIFIED |
| DB restore into isolated DB | UNVERIFIED |
| Durations recorded | UNVERIFIED |

## 15. Emergency controls (deployed)

All 16 controls (§19): reason/confirm/idempotency/audit/effect/safe-replay/role
matrix — UNVERIFIED on staging (LOCALLY EXECUTED in Phase 6 WS2 tests).

## 16. Closed-alpha findings

| Item | Status |
|---|---|
| 3–10 testers, synthetic wallets, paper-only, 24–72 h | UNVERIFIED |
| Findings / blockers | _tbd_ |

## 17. Remaining blockers

- Owner-gated: hosting accounts, PostgreSQL/Redis, domains, DNS, spend, fresh
  secrets, staging admin wallet, alert destination, alpha testers, push/PR/deploy
  approval.
- `purp-agent-kit` has no git remote; `purp-app` staging remote unselected.
- Staging frontend must be built with the staging API URL (CSP `connect-src`).
- No local PostgreSQL/Docker → all PG and deploy steps require real infra.

## 18. Evidence categories summary

| Category | Count |
|---|---|
| STAGING EXECUTED | 0 |
| SYNTAX-VALIDATED | pg_dump/pg_restore argv; CI deploy/publish jobs |
| DOCUMENTED | environment matrix; provisioning checklist; this report |
| LOCALLY EXECUTED (not staging) | pre-PR CI matrix (§4a) |
| UNVERIFIED | everything hosted (§2–16) |

## 19. Final staging recommendation

**NOT YET RECOMMENDED for staging sign-off.** Local release candidate is intact
and its pre-PR matrix is green, but every staging exit criterion remains
UNVERIFIED pending owner-provisioned infrastructure. Do not proceed to production
planning until all staging exit criteria in the stage prompt are met and this
report is owner-approved.
