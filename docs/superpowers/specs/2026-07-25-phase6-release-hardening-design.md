# Phase 6 — Security, Operations, Staging & Public V1 Release (Design)

- **Date:** 2026-07-25
- **Status:** Approved by owner 2026-07-25 with seven required amendments (all incorporated below). Structure and sequencing signed off; WS1 implementation plan is the next step.
- **Repos:** `purp` (FastAPI backend), `purp-app` (Next.js 14 static-export frontend),
  `purp-agent-kit` (TypeScript SDK/CLI), all under `.worktrees/phase2/`.
- **Method (unchanged from Phase 5):** per-workstream spec → implementation plan →
  subagent-driven development with per-task review → whole-branch review → owner
  approval and freeze.

### Starting-head verification (empirically checked 2026-07-25)

| Repo | Approved Phase 5 base | Current worktree head | Commits base→head | Approved? | Tracked clean? | Untracked user files |
|---|---|---|---|---|---|---|
| purp (backend) | `1a28e12` | **`dbce167`** (Phase 6 planning head) | `dbce167` = this Phase 6 design doc | yes (this phase) | clean | `CLAUDE_HANDOFF.md` (pre-existing Phase 2 note — left untouched) |
| purp-app (frontend) | `841f826` | **`c55df9e`** | `c3ba02b` (approval record), `c55df9e` (budget-miss correction) | yes — both docs-only, named approved in the Phase 5 log | clean | none |
| purp-agent-kit | `64e1703` | **`64e1703`** | none | n/a | clean | none |

`git merge-base --is-ancestor` confirms `841f826` is an ancestor of `c55df9e` and `1a28e12`
is an ancestor of `dbce167`. The Phase 5 completion report froze the frontend at `841f826`;
`c55df9e` is that commit plus the two approved documentation-only follow-ups. Planning does not
silently start from an unproven head.

---

## 0. Scope boundary (owner-decided)

Phase 6 is executed as **local build + verify, no deploy**. Every deliverable is
code, tests, or documentation that is built and verified locally on the existing
Windows / SQLite / static-export / local-integration stack. Deployment, CI cloud
runs, live alert delivery, and production database operations are delivered as
**reviewed code + committed configuration + runbooks**, not executed against real
infrastructure.

**Prohibitions still in force (carried from every prior phase):** no push, no npm
publish, no deploy, no merge, no tag, no live/real-money execution. `restricted_live`
and `public_live` remain disabled at the flag layer and impossible at the database
layer. Developer earnings remain simulated with no payout path.

### What "done" means for each infrastructure-heavy step

| Step | Literal ask | Phase 6 local deliverable |
|---|---|---|
| 5 Alerts | Wire PagerDuty/Alertmanager | Committed Prometheus alert-rule files + documented thresholds + dedup design; **not** wired to a live pager. Evidence states no external delivery was exercised. |
| 7 Backup/restore | Production DB backup | Backup + restore **tested locally** (dump → restore into a separate staging DB → verify invariants), documented runbook. |
| 8 Deploy envs | Deploy to `*.purp.win` | Env separation + config validation that **fails the build when required production vars are absent**; documented staging/production parity. No actual deploy or DNS. |
| 9 CI/CD | Deploy staging + Cloudflare | Pipeline **definitions** extending existing `contracts.yml`; every non-deploy stage is runnable and run locally; deploy/publish stages are authored but not executed. |
| 4 Metrics | Real metrics backend | Real Prometheus-format `/metrics` endpoint (unit-tested) + structured JSON logs. No external scraper exercised. |

Any evidence document produced this phase must carry an explicit UNVERIFIED ledger
for anything not locally exercised (PostgreSQL 16, Redis 7, GitHub Actions runners,
Cloudflare/CDN, live alert delivery, real DNS, concurrent production load).

---

## 0b. Bounded verification policy (binding)

To prevent seven workstreams from repeatedly burning hours re-running the ~1,674-test
backend suite, verification is bounded by these binding rules:

- **Focused tests only during individual tasks.** Each task runs the narrowest test set that proves it.
- **No full suite after every commit.**
- **One relevant-repository full suite at the end of each workstream** (not per task, not per commit).
- **One final cross-repository verification matrix at the end of Phase 6.**
- **Never run duplicate full suites in parallel.**
- **Do not run a full suite while a Critical or Important finding remains open.**
- **Reviewers inspect and run focused reproductions**, not independent full-suite reruns.
- **Infrastructure-dependent commands that cannot succeed locally are syntax-validated**, not repeatedly attempted.
- **No code changes while a long verification run or independent review is in progress.**

### Evidence categories (binding — used in every evidence artifact this phase)

Every claim is tagged with exactly one category. Local execution is never conflated with production proof.

```text
IMPLEMENTED        code exists and is unit/integration covered
LOCALLY EXECUTED   actually run to green on this local stack (Windows/SQLite/static-export/local-integration)
SYNTAX-VALIDATED   config/pipeline/rule files parse and lint-validate, but the platform did not execute them
DOCUMENTED         a runbook/procedure exists; not executed here
UNVERIFIED         requires infrastructure not present locally; explicitly not proven
```

Category discipline (non-exhaustive, binding):
- A local SQLite backup+restore is **LOCALLY EXECUTED** for SQLite only; it does **not** prove PostgreSQL production recovery.
- Locally parsed GitHub Actions files are **SYNTAX-VALIDATED**; they do **not** mean CI/CD ran.
- Locally validated Prometheus rules are **SYNTAX-VALIDATED**; they do **not** mean alert delivery works.
- Committed static header files (`_headers`) are **IMPLEMENTED**; they do **not** prove Cloudflare applied them (**UNVERIFIED**).
- Local frontend event emission is **IMPLEMENTED**; it does **not** prove monitoring ingestion (**UNVERIFIED**).

---

## 1. Baseline inventory (what already exists — do not rebuild)

Grounded in a full three-repo survey at the starting heads:

- **Feature flags — EXISTS.** `apps/api/app/v1/feature_flags.py` (`FeatureFlag` StrEnum +
  `is_feature_enabled` + DB `FeatureFlagOverride` resolution + audited `set_feature_override`).
  All 11 required flags present and correctly named. Defaults in `config.py:272-316`.
- **Request-id / correlation — EXISTS.** `v1/errors.py::request_id` + three middlewares in
  `main.py` attach `x-request-id`; IDs flow into `ErrorEnvelope` and audit records.
- **Secret redaction — EXISTS.** `v1/redaction.py` (`redact_secrets`, `redact_bounded_details`,
  `contains_secret`), bounded depth/width/size.
- **Audit log — EXISTS.** `v1/audit.py::record_audit_event` + `AuditEvent` model; `services/auth.py::audit`.
- **Admin (token-only) — PARTIAL.** `require_admin` header gate (`main.py:568`), `is_admin`
  Principal set only by the admin token, `/v1/admin` router (`v1/routes.py:132`). No address roles, no UI.
- **Rate limiting — EXISTS.** `v1/rate_limit.py` (`RuntimeRateLimiter`, Redis fixed-window Lua +
  fail-closed) + `mutation_rate_limit` middleware.
- **CORS — EXISTS.** `main.py:503`, exact list + prod regex, `allow_credentials=False`.
- **Reconciliation — EXISTS.** `services/reconciliation.py`, `jobs/execution_reconciliation.py`,
  vault `invariants.py` / `nav.py`, `jobs/vault_accounting.py`; tests present.
- **Forbidden-scope enforcement — EXISTS (partial coverage).** `v1/runtime_auth.py::require_runtime_scope`
  (exact scope, denies wildcards); `tests/test_v2_runtime_auth.py` proves narrowing.
- **CI "contracts" gates — EXISTS.** One `contracts.yml` per repo (backend: Postgres+Redis services,
  alembic, OpenAPI check, packed-SDK live gate, release gates, full pytest; frontend: api:check, tsc,
  vitest, Playwright, build; kit: matrix ubuntu+windows Node 20, test/build/protocol/pack).
- **Config — EXISTS.** `config.py` `Settings(BaseSettings)` (`PURP_` prefix), `_resolve_database_url`
  (adopts `DATABASE_URL`, **fails soft to sqlite with a loud warning**).

### Confirmed gaps to close

Structured JSON logging (only bare `print()` today); Prometheus `/metrics` endpoint;
operational alert rules; address-based admin role + the 14 controls + admin CLI;
CSP / security-response-headers; a consolidated security-review document;
backup/DR + rollback runbooks; an automated smoke-test script; a runnable staging seeder;
build-fails-without-prod-vars enforcement; explicit forbidden-capability test matrix (11 assertions).

---

## 2. Design decisions (owner-decided, binding)

### D1 — Admin authorization: config address allowlist + machine token (two principal types)

- **Human admin:** wallet session whose normalized address is in `PURP_ADMIN_ADDRESSES`.
- **Machine admin:** existing valid `X-Admin-Token`.
- Either authorizes an admin endpoint; **every request records which principal was used.**
- Default to no wallet admins when unset. Validate configured addresses at startup; **fail closed** on malformed values.
- Wallet address derived only from the verified session — never from a header or body. Normalized exact compare. Authorization entirely server-side.
- Audit fields: `principal_type`, wallet address or machine-key id, endpoint, action, target, result, request id, timestamp.
- Never expose the machine token to the frontend. No admin-grants-admin through any UI this phase.
- Tests must prove denial for: non-allowlisted wallets, expired sessions, malformed config, ordinary users.
- **Explicitly out of scope:** DB role/permission system (migrations, grant/revoke APIs, escalation surface). Deferred to a later phase when operator/support/finance/security roles actually exist.

### D2 — Admin control surface: backend endpoints + typed `purp-admin` CLI (no browser admin page)

- 14 controls as authenticated backend endpoints, each enforcing: mandatory non-empty reason (state-changing), explicit confirmation, auto idempotency key (override allowed for safe retries), audit event, safe error response.
- Driven by a typed `purp-admin` CLI (generated from / validated against OpenAPI). Machine flow uses `X-Admin-Token`; human flow uses allowlisted-wallet auth → short-lived admin authorization → CLI.
- CLI rules: no admin token in any browser storage / JS bundle / Next-exposed env / static output. Default interactive confirmation; non-interactive requires `--confirm`/`--yes`. Print target, intended change, environment, and principal before confirming. **Refuse production unless an explicit environment flag is supplied.** Return request id, audit-event id, and final state. JSON output for CI. Never print secrets.
- Every control tested against the same backend authorization/validation paths used in production.
- **Out of scope:** the minimal web admin page (deferred to a future server-rendered internal app with proper secret handling).

**Human-admin CLI authentication (must be settled in the WS2 spec before its plan is written).**
The CLI must obtain its short-lived admin authorization without ever handling signing secrets. The mechanism must **not**: accept wallet private keys or seed phrases; read signing secrets from command-line arguments; ask users to copy long-lived browser sessions; store admin sessions in plaintext; or put authentication material into shell history. Recommended (default) mechanism:

```text
purp-admin login
→ opens the existing wallet-auth flow in the browser
→ one-time nonce + loopback (127.0.0.1) callback
→ wallet signs through its normal provider
→ backend verifies the allowlisted address
→ short-lived, admin-scoped token returned to the CLI
→ token held in memory or protected OS credential storage (never plaintext on disk, never in shell history)
```

The **machine-token flow stays separate** and must identify a *bounded machine principal* (a named key identifier) in audit records — never the raw `X-Admin-Token` value.

### D3 — Observability: real Prometheus `/metrics` + structured JSON logs + committed alert rules

- Prometheus-compatible `/metrics` endpoint, kept **outside** generated public OpenAPI.
- **Deterministic application-level protection (binding):**
  - `PURP_METRICS_TOKEN` is **required** in staging and production (startup fails if unset there).
  - `/metrics` requires a **constant-time** token comparison.
  - The token is accepted through **one dedicated header** only.
  - Missing/invalid tokens receive a **non-revealing denial** (no hint whether the endpoint or token is the cause).
  - Local development may **explicitly opt into** unauthenticated **loopback-only** scraping.
  - Network restriction may be *added* at deploy time but must **not** be the only application-level protection.
- **Label safety (binding, with automated tests):** metric labels must have automated **cardinality** and **secret-leak** tests. **Prohibited as labels:** wallet addresses and `user`, `vault`, `agent`, `order`, `transaction`, `deployment`, and `request` ids; API keys; runtime credentials; request bodies. Use bounded labels only: endpoint group, status class, error code, execution mode, job name.
- Structured JSON logs with redaction and request ids replacing bare `print()`.
- Commit Prometheus alert rules; validate syntax locally. Document that rules are **not actively delivering alerts** until Prometheus/Alertmanager are provisioned. Sentry/PagerDuty wiring stays deployment-time config.
- Required evidence sentence: *"Metrics endpoint and alert rules are implemented and locally validated. No external metrics scraper, alert delivery system, or paging integration was exercised."*

Metric families to add (bounded-cardinality): HTTP request count/latency/5xx; auth & authz failures; rate-limit rejections; runtime heartbeat staleness; intent approve/reject counts; paper-order & fill failures; NAV unavailable/stale; accounting invariant failures; reconciliation alerts; deposit/withdrawal failures; background-job duration/success/failure; marketplace refresh age; SSE connection count/errors; DB connection & query-failure indicators.

Alert rules (examples): accounting invariant failure → critical; reconciliation alert present → critical; NAV unavailable > threshold → warning; vault accounting job delayed → warning; runtime heartbeat stale → warning; elevated 5xx → warning/critical; marketplace data stale → warning; repeated admin authz failures → warning; DB errors / exhausted pool → critical.

---

## 3. Workstreams (7), each its own spec → plan → build → review

Sequenced by dependency; earlier workstreams surface issues later ones depend on.

### WS1 — Security review & forbidden capabilities (Steps 1, 2, + CSP/headers)
- **Deliver:** `docs/v1/security-review.md` auditing all 29 listed items; fix discovered Critical/High issues; add a security-response-header layer (backend response-header middleware); dependency-vulnerability scan captured.
- **Frontend security-header artifact (binding — documentation alone is insufficient):** produce and test the actual static-host header artifact — a Cloudflare-compatible `_headers` file emitted into the static export — containing: Content-Security-Policy; `X-Content-Type-Options: nosniff`; `Referrer-Policy`; `Permissions-Policy`; frame protection via CSP `frame-ancestors`; appropriate asset caching; and no-cache for sensitive app-shell behavior where applicable. The build must **verify the artifact exists in the static export** (`out/_headers`). CSP must account for the wallet provider, the API origin, fonts, images, and required connections **without broad `unsafe-*` wildcards**. The artifact is **IMPLEMENTED**; whether Cloudflare applies it is **UNVERIFIED**.
- **Forbidden-capability test matrix (Step 2):** explicit automated tests proving a runtime credential cannot withdraw, transfer, change vault ownership, increase risk limits, change fees, rotate keys, create keys, modify another agent, read private investor data, enable live mode, or access admin endpoints (11 assertions).
- **Accept:** security-review complete; all 11 forbidden-capability tests pass; no unresolved Critical/High from the audit.

### WS2 — Admin controls & emergency ops (Step 3)
- **Deliver (per D1/D2):** the 14 controls — pause/resume one agent; close/open paper deposits; set vault close-only; revoke one key; revoke all agent keys; disable one market; global disables for paper trading / deposits / withdrawals; mark performance data under review; trigger NAV recalculation; trigger reconciliation. Address-allowlist admin principal; typed `purp-admin` CLI as **internal ops tooling** (location settled in the WS2 plan — likely `purp/scripts` or a dedicated internal package, **not** the public `@purp/cli` that developers install); audit + idempotency + safe errors.
- **Control matrix (binding — produced before WS2 implementation):** a table with **exactly 14 rows**, one per control, each row defining all of: control name · endpoint · CLI command · target type · current-state precondition · resulting state · reversible? · required reason · confirmation field · idempotency scope · human-admin permission · machine-admin permission · audit event · expected safe-replay response. This removes ambiguity around pause/resume, deposits open/closed, market disable/re-enable, and close-only state.
- **Accept:** every control has role-based authz, mandatory reason, confirmation, audit event, idempotency, safe error; the 14-row matrix is complete and matched by tests; emergency-controls tests pass; denial tests (D1) pass.

### WS3 — Observability (Steps 4, 5)
- **Deliver (per D3):** structured JSON logging with the required fields (timestamp, environment, service, request_id, user_id?, agent_id?, vault_id?, deployment_id?, severity, event, message) and redaction; Prometheus `/metrics`; committed alert rules + threshold/dedup doc; frontend runtime-error / API-timeout / wallet-error / deposit-failure / create-agent-failure signals (extend the 9 Phase-5 analytics events).
- **Accept:** `/metrics` scrapeable and unit-tested; logs structured + redacted; alert rules syntax-validated; dedup design documented.

### WS4 — Reconciliation & recovery (Steps 6, 7)
- **Deliver:** reconciliation commands + admin diagnostics covering vault cash projection, position projection, orders/fills, investor shares, vault total shares, NAV components, paper balances, fee accruals, runtime state; `docs/v1/reconciliation-runbook.md` (no mismatch fixed by deleting history); backup+restore tested locally + `docs/v1/backup-restore.md` (backup, retention, restore-into-staging, post-restore verification, secret restoration, Redis-loss behavior, background-job recovery).
- **Accept:** reconciliation across all 9 checks runs and is tested; backup→restore→verify exercised locally with evidence, recorded per the evidence categories:
  - SQLite backup/restore workflow: **LOCALLY EXECUTED**.
  - PostgreSQL `pg_dump`/restore workflow: **IMPLEMENTED** or **DOCUMENTED**, but **UNVERIFIED** unless an actual local PostgreSQL instance is exercised.
  - Production backup retention, encryption, off-site storage, and recovery-time objective: **UNVERIFIED**.

### WS5 — Deploy config & CI (Steps 8, 9)
- **Deliver:** confirmed local/staging/production env separation (separate DBs/Redis/keys/flags; staging cannot reach production creds); **build fails when required production env vars are absent** and production build cannot silently fall back to localhost (harden `_resolve_database_url` for prod); CI pipeline definitions (backend 13-stage, frontend 11-stage, agent-kit) extending `contracts.yml`, with deploy/publish stages authored-not-executed.
- **Accept:** prod-var-absent build failure demonstrated locally; env matrix documented; pipeline definitions lint/parse-valid.

### WS6 — Smoke, docs, seed (Steps 10, 11, 12)
- **Deliver:** automated launch smoke-test script (19 checks) using safe test credentials against staging/local; complete `docs.purp.win` documentation set (18 documents incl. quickstart whose outcome is a clean-env agent create→connect→heartbeat→paper-intent with no undocumented steps); runnable staging seeder producing 10 realistic, clearly-marked agents (not all profitable, incl. losing / high-drawdown / paused / disconnected / deposits-closed / multi-version / risk-rejected).
- **Accept:** smoke script runs green locally; quickstart reproduces from clean env; seeder idempotent and clearly labels demo data.

### WS7 — Release readiness (Steps 13–18)
- **Deliver:** closed-alpha checklist + feedback/issue templates; launch-blocker triage (Critical/High severities from the prompt) with resolution evidence; final performance verification (Lighthouse public routes, bundle sizes, API p50/p95, query counts, chart load, error rate) with CI bundle budgets; release-controls flag audit (assert the exact V1 flag values, incl. resolving `agent_network_enabled` default `True` → `false or allowlisted`); rollback runbooks (`frontend-rollback.md`, `backend-rollback.md`, `accounting-incident.md`, `market-data-outage.md`, `runtime-outage.md`); machine-checkable release checklist; **final completion report** (the 12 required sections).
- **Accept:** all 15 Phase-6 acceptance criteria supported by evidence; live flags confirmed off; no unresolved Critical.
- **Release carry from Phase 5 (must execute here):** rerun the live developer E2E — agent creation, runtime-key issuance, runtime connection, pause, resume, correct rejected-action feedback.

---

## 4. Acceptance-criteria → evidence map

| # | Phase 6 acceptance criterion | Workstream | Evidence artifact |
|---|---|---|---|
| 1 | Security review completed | WS1 | `docs/v1/security-review.md` |
| 2 | Forbidden-capability tests pass | WS1 | test run output (11 assertions) |
| 3 | Accounting invariants pass | WS4 | invariant test run |
| 4 | Backup restore tested | WS4 | `docs/v1/backup-restore.md` + restore evidence |
| 5 | Reconciliation tested | WS4 | reconciliation-runbook + test run |
| 6 | Emergency controls tested | WS2 | admin control tests + audit records |
| 7 | Staging mirrors production architecture | WS5 | env matrix doc |
| 8 | CI/CD passes | WS5 | local stage runs + pipeline defs |
| 9 | Smoke tests pass | WS6 | smoke script run |
| 10 | SDK quickstart works cleanly | WS6 | clean-env quickstart transcript |
| 11 | Performance budgets measured | WS7 | Lighthouse/bundle/API-timing evidence |
| 12 | Public paper investor flow works | WS7 (carry) | live investor E2E |
| 13 | Public developer flow works | WS7 (carry) | rerun live developer E2E |
| 14 | Restricted live & public live disabled | WS7 | flag-audit test |
| 15 | No unresolved critical issue | WS7 | launch-blocker triage |

---

## 5. Release controls target (Step 16)

```text
agent_creation_enabled=true
custom_agents_enabled=true
template_agents_enabled=true
paper_trading_enabled=true
paper_deposits_enabled=true
paper_withdrawals_enabled=true
developer_fees_enabled=true
shadow_mode_enabled=true
restricted_live_enabled=false      # currently false — keep
public_live_enabled=false          # currently false — keep
agent_network_enabled=false        # currently defaults true — MUST change to false or allowlisted
```

WS7 owns a test asserting these exact production values and that the two live flags cannot be toggled on by any runtime credential.

---

## 6. Definition of done

V1 is declared shippable-for-this-scope only when every WS acceptance passes, the
final completion report's 12 sections are populated with real evidence, the live
flags are proven off, no unresolved Critical exists, and the UNVERIFIED ledger
honestly lists everything not locally exercised. As in prior phases, nothing is
pushed, published, deployed, merged, or tagged; the phase ends at owner approval
and freeze.

### Approved execution strategy (owner sign-off 2026-07-25)

```text
Amend and recommit master design      ← done at this commit
→ write WS1 implementation plan
→ execute and independently review WS1
→ freeze WS1
→ write WS2 specification
→ resolve human-admin CLI auth design (D2 mechanism) before WS2 plan
→ continue one workstream at a time
```

Two explicit sign-offs recorded: **security first — approved**; **one detailed
workstream at a time — approved and recommended**. The high-level acceptance map
(section 4) is **fixed**; later detailed plans may incorporate constraints and
evidence discovered by earlier workstreams. The seven full plans are deliberately
**not** written upfront, because findings in security, admin authorization, and
observability can change later interfaces.
