# Phase 6 WS3 — Observability: Verification Evidence

- **Date:** 2026-07-26
- **Scope:** local build + verify, no deploy. Evidence categories: IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.
- **Heads (WS3 freeze):** backend `7c78f69` → **`aa010f9`** (branch `codex/v2-runtime-sdk-impl`); frontend `3f1a5d3` → **`5eb7925`** (branch `codex/v2-developer-onboarding`).
- **Whole-workstream review (opus, real reviewer — not controller-substituted):** *Ready to freeze — With fixes.* All security surfaces sound (auth, process guard, logging privacy, cardinality guard, frontend fail-closed). One **Important** (`database.py` emitted `op="migration"/"session"` outside the D4 set, cardinality guard blind to it) + a surfaced scope-set mismatch (`runtime_preauth`/`runtime_credential` undeclared; admin-login rejections mislabeled `other`) — **both fixed and re-reviewed clean**: `op`→`migrate`/`connect` with a real-emission-path test; scope reconciled to the true emitted set `{runtime_preauth, runtime_credential, mutation, admin_login, other}`, admin-login rejections now labeled `admin_login`, and the cardinality guard exercises the real `_scope_for_key` emissions (non-vacuous). Plus two Minors (log canonical-field shadow; job log-field drift) fixed. All carried Minors accepted into freeze.
- **Method:** subagent-driven — fresh implementer per task, independent task review per task, scoped fix + re-review, bounded verification (one backend full suite at workstream end). Frontend Task 8 was controller-implemented (worker worktree isolation cannot reach the separate `purp-app` repo) with an independent read-only reviewer.

## Required honest evidence sentence
**"Metrics endpoint and alert rules are implemented and locally validated. No external metrics scraper, alert delivery system, or paging integration was exercised."**

## Task results (all reviewed clean)

| Task | Deliverable | Fixes (re-reviewed clean) | Category |
|---|---|---|---|
| 1 | `PURP_ENVIRONMENT` (validated) + metrics-token config; startup fail-closed; deterministic multi-worker guard (fails EVERY environment) | — | LOCALLY EXECUTED |
| 2 | Structured JSON logging (contextvar request-id, redaction, **no wallet-derived identity**); operational `print()`s replaced | **High:** response-header/log request-id correlation (single server-minted id) + amount guard | LOCALLY EXECUTED |
| 3 | `prometheus_client` + 26-metric catalog (all D4-bounded labels) + HTTP middleware + risk-rule histogram at the observation point (`try/finally`, records on failure) | — (independent review completed after a service outage) | LOCALLY EXECUTED |
| 4 | Instrumented auth/rate-limit/runtime/intent/execution/vault/reconciliation/sse/db/job sites | **3 Important:** `fill_status` label, `principal_type=none`, instrument API-process job loops | LOCALLY EXECUTED |
| 5 | Token-gated `/metrics` (`X-Metrics-Token`, constant-time, dev-loopback exemption **XFF-spoof-safe**, `include_in_schema=False`, excluded from HTTP metrics) | — | LOCALLY EXECUTED |
| 6 | Cardinality + secret/id-leak enforcement tests (8 owner categories, non-vacuous) | caught+fixed a real bug (job names → D4); metrics-test isolation fix (`reset_metrics()`); log-field coherence | LOCALLY EXECUTED |
| 7 | Committed Prometheus alert rules + local validation + docs | — | SYNTAX-VALIDATED (structural + metric-name; promtool unavailable) |
| 8 | Frontend operational signals (disabled-by-default) + validated CSP analytics origin (`purp-app`) | — (independent review PASS) | LOCALLY EXECUTED |
| 9 | `docs/v1/observability.md` + this verification | — | IMPLEMENTED |

## Workstream verification (Task 9)

- **Backend full suite** (`python -m pytest -q` from `apps/api`, at the freeze head `aa010f9`, after the whole-workstream-review fixes): **2213 passed, 2 skipped, 0 failed** in 990.86s ≈ 16m30s — **directly observed in one complete run**. LOCALLY EXECUTED. (An earlier complete run at `b637c86`, before the review fixes, was 2211 passed / 2 skipped / 0 failed.) The 2 skips: the promtool alert-rules test — promtool not on PATH; plus the one pre-existing skip carried since Phase 5. The metrics-test cross-file isolation fix (Task 6) held: no accumulation-driven failures in the full suite.
- **`/metrics` auth + OpenAPI exclusion:** token-gated, constant-time, dev-loopback exemption requires all three conditions and uses the direct peer (XFF-spoof-safe); `/metrics` confirmed **absent** from `openapi/openapi.json`. LOCALLY EXECUTED.
- **Cardinality guard:** every registered metric's labels ⊆ the D4 finite sets; no id-shaped/secret-shaped names or values; 500-input bounded-series test proves ids/unknowns collapse; duplicate-registry safe. LOCALLY EXECUTED.
- **Backend OpenAPI:** `export_openapi.py --check` current. **Frontend:** `api:check` synchronized; full unit suite **601 passed**; build green; default `out/_headers` `connect-src` has **no analytics origin** (emission disabled by default). LOCALLY EXECUTED.
- **Alert rules:** 9 alerts (ElevatedApi5xx split warn/critical), each with exact PromQL (real metric names cross-checked), `for:`, severity, dedup labels, `runbook_url`, summary+description; validated by structural + metric-name-existence checks (**promtool skipped — SYNTAX-VALIDATED**, disclosed). 7 runbook stubs committed. No external delivery/Alertmanager/paging exercised.

## Process-model boundary (documented)
The API runs single-process; multi-worker startup **fails in every environment** (deterministic guard). Prometheus multiprocess mode is **not implemented (deferred)**. The **separate worker process is instrumented via structured logs only and is NOT represented in the API `/metrics` counters** — `/metrics` reflects API-process executions only.

## UNVERIFIED / deferred
- **Worker-process scraped metrics** — logged in V1; scraping deferred — **DEFERRED**.
- **Prometheus multiprocess mode** — not implemented; multi-worker rejected — **DEFERRED**.
- **External scraper / Alertmanager / paging** — rules validated locally only — **UNVERIFIED**.
- **Live analytics ingestion** — contract implemented in `purp-app`, emission disabled by default (no receiver ⇒ no request); no ingestion configured/exercised — **UNVERIFIED/DISABLED**. **Frontend operational-signal event-to-call-site wiring** (error boundary / API-timeout / wallet-connect / deposit / create-agent) is a **deferred frontend follow-up**.
- **promtool** alert-rule validation — not on PATH locally; structural + metric-name checks ran instead — **SYNTAX-VALIDATED**.
- Carried (unchanged): PostgreSQL migration execution — UNVERIFIED; live `purp-admin` login — UNVERIFIED; cross-platform OS keychain — UNVERIFIED; CI runners — UNVERIFIED; frontend under-review badge rendering — deferred frontend follow-up.

## Minors carried to whole-workstream review triage
- Task 1: `_positive_int` fails open on a malformed worker-count env value; no `sys.argv --workers` inspection (env-var detection is the deterministic choice).
- Task 2: `resolve_request_id` now unused in the request path; amount guard is top-level-name-only.
- Task 3: stale `security_response_headers` docstring (http-metrics middleware now outermost); `_names_to_collectors` private-API dependency.
- Task 4: `agent_worker` job literal bypasses the `_JOB_CATALOG` assertion; pre-existing log-field drift for other loops.
- Task 5: hardcoded OpenAPI path in a test; CSP headers still applied to `/metrics` (disclosed).
- Task 7: `RepeatedAdminAuthFailures`/`DatabaseErrors` dedup via natural label preservation; `for: 0m` on critical alerts (intentional).
- Task 8: dead `"::1"` entry in `_LOCAL_HOSTS`.
