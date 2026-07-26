# Phase 6 WS3 — Observability (Design Specification)

- **Date:** 2026-07-25
- **Status:** **Design approved** (owner decisions 1–4 of 2026-07-25 incorporated, §7). Ready for WS3 implementation planning.
- **Depends on:** WS1 frozen (backend `6d8808f`), WS2 frozen (backend code `c18ccd3` / evidence `e0b4c95`, frontend `3f1a5d3`). Master design `e0e1d59`.
- **Scope:** local build + verify, no deploy. Nothing pushed/published/deployed/merged/tagged. Paper-only; live flags stay off.
- **Evidence categories:** IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.
- **Bounded verification (carried):** focused tests per task; **one** backend full suite at workstream end; no full suite while a Critical/Important finding is open; one whole-workstream review before freeze.

---

## 0. Scope (owner-fixed)

WS3 is limited to: structured JSON logging; a Prometheus-compatible `/metrics`; metrics authentication; low-cardinality metric design; secret/identifier exclusion; background-job instrumentation; frontend operational signals; committed Prometheus alert rules; alert thresholds + deduplication docs; local syntax + behavior verification. **No external metrics scraper, alert-delivery system, or paging integration is exercised.**

Required evidence sentence (verbatim in the WS3 verification doc): *"Metrics endpoint and alert rules are implemented and locally validated. No external metrics scraper, alert delivery system, or paging integration was exercised."*

---

## 1. Baseline inventory (verified recon 2026-07-25)

- **Process model:** the API runs **single-process** — `apps/api/start.py` → `uvicorn.run("app.main:app", ...)` (no `workers=`); `render.yaml` `uvicorn app.main:app` (no `--workers`); Dockerfile `CMD ["python","start.py"]`. Code asserts single-process (`main.py:843` in-memory collector state, `metrics_timing.py` module aggregate). A **separate worker service** (`start_worker.py`, `railway.worker.toml` `numReplicas=1`, `Dockerfile.worker`) runs three asyncio loops (`agent_worker_loop`, `_reconciliation_loop`, `_source_refresh_loop`) in ONE process with **no HTTP port**.
- **Logging:** no structured logging anywhere; **39 `print()` sites** across `main.py` (21), `jobs/*`, `database.py`, `config.py`, `v1/readiness.py`. Reusable: `v1/redaction.py` (`redact_secrets`, `redact_bounded_details`, `contains_secret`), `v1/errors.py::request_id(request)` (`req_<hex>` on `request.state`, header `x-request-id` set by three middlewares).
- **Metrics:** `prometheus_client` **not** a dependency; no `/metrics` route. `v1/metrics_timing.py` in-process risk-rule timing (`snapshot()` → per-stage `{count,total_ms,avg_ms}`), docstring says "a later task may wire snapshot() to Prometheus."
- **Config:** `Settings(BaseSettings)`, `env_prefix="PURP_"`, `extra="ignore"`; secret-style fields are `str = ""` (empty = fail-closed/disabled), e.g. `admin_token`, `admin_session_pepper`.
- **Frontend:** `purp-app/lib/analytics.ts` — `trackEvent` via `navigator.sendBeacon` (fetch fallback), endpoint `NEXT_PUBLIC_ANALYTICS_ENDPOINT` (**unset by default ⇒ no-op**), 9 events, redacts `purp_`-keys + `0x…40hex` wallet addresses. `purp-app/scripts/generate-headers.mjs` CSP `connect-src = 'self' <API origin>` — **the analytics origin is NOT included** (WS1-flagged gap).

---

## 2. Settled decisions (the six owner-required points)

### D1 — Metrics authentication & environment (owner decision A)
- **`PURP_ENVIRONMENT`** (config, `PURP_` prefix) ∈ { `development`, `staging`, `production` }, default `development`. **Validated at startup — an invalid value fails startup.** Environment is **never inferred** from hostnames, database URLs, or platform variables.
- **Dedicated header:** `X-Metrics-Token` (purpose-specific; never `Authorization`; not the admin token).
- **`PURP_METRICS_TOKEN: str = ""`** (`admin_token` convention). **`staging` and `production` require a non-empty `PURP_METRICS_TOKEN`** — startup fails closed otherwise.
- **Constant-time comparison:** `hmac.compare_digest`; missing/invalid token ⇒ non-revealing denial (same generic body for "no token" and "wrong token").
- **Unauthenticated metrics exemption is allowed ONLY when ALL hold:** (1) `PURP_ENVIRONMENT == development`, AND (2) an explicit `PURP_METRICS_ALLOW_UNAUTHENTICATED_LOOPBACK` setting is enabled, AND (3) the requesting client is loopback (`127.0.0.1`/`::1`). Any other case requires the token.
- **Excluded from public OpenAPI:** `include_in_schema=False`; a test asserts `/metrics` is absent from `openapi/openapi.json`.

### D2 — Metrics process model (owner decision A)
- **API = single in-process Prometheus registry**, exposed at token-gated `/metrics`. Correct and complete because the API is single-process; **no** partial-per-process-counter risk.
- **Multi-worker API startup MUST FAIL in EVERY environment** until Prometheus multiprocess support is deliberately implemented. WS3 adds a **startup guard** that **hard-fails** (raises, aborting startup) — in development, staging, AND production — when a multi-worker indicator is detected (e.g. `WEB_CONCURRENCY>1`, a `GUNICORN_CMD_ARGS`/`--workers` worker count >1, or an unimplemented `PURP_METRICS_MULTIPROC` opt-in). WS3 does **not** implement `prometheus_client` multiprocess mode (`PROMETHEUS_MULTIPROC_DIR`); that remains **deferred** and documented. The deploy configs (`start.py`, `render.yaml`) MUST NOT add a worker count.
- **The separate worker process** (`start_worker.py`, no HTTP surface) is instrumented with **structured logging only** for V1; **scraped worker metrics are deferred** (would need a worker metrics port or pushgateway) — **DEFERRED/DOCUMENTED**. The API `/metrics` **must not imply it includes worker-process observations**: job/risk-rule metrics on `/metrics` are limited to executions **in the API process**; worker-only loops are logged, never counted in the API registry, and this boundary is documented so no partial counter is ever silently reported.

### D3 — Logging contract (owner decision B — no wallet-derived identity in logs)
- **Format:** one JSON object per line (structured, machine-parseable), emitted to stdout, replacing the operational `print()` calls (loop/job/config/db summaries). Test-only prints are out of scope.
- **Canonical fields (every record):** `timestamp` (UTC RFC3339 with milliseconds + `Z`, e.g. `2026-07-25T12:00:00.123Z`), `environment`, `service` (`purp-api` | `purp-worker`), `severity`, `event` (dotted machine name), `message` (human text).
- **Correlation fields (the ONLY generic correlation keys — none identify a wallet/user):** `request_id`, `principal_type`, `endpoint_group`, `job`, `result`, `error_code`. Present only when relevant.
- **No wallet-derived identity in logs (BINDING):** **do not log full, truncated, or hashed wallet addresses.** No generic `user_id`, `wallet`, `address`, or `actor_id` field may carry wallet-derived identity — a truncated wallet still exposes identifiable account information, and a salted hash would add a managed secret + a long-term tracking identifier WS3 does not need. Authorized admin identity attribution stays in **audit records** (`AuditEvent`), not general application logs; logs must not recreate an identity trail.
- **Internal numeric ids** (`agent_id`/`vault_id`/`deployment_id`) may appear **only in narrowly-scoped operational logs when genuinely required**, after redaction — not as default fields on every record.
- **Event-name conventions:** dotted lowercase `domain.subject.outcome`, e.g. `job.collect.completed`, `job.reconcile.failed`, `runtime.heartbeat.stale`, `risk.intent.rejected`, `vault.nav.unavailable`, `admin.control.applied`, `http.request`. `event` = stable machine key; `message` = human text.
- **Severity mapping:** `DEBUG|INFO|WARNING|ERROR|CRITICAL` → JSON `severity` + stdlib `logging` level. Job success = `INFO`, degraded/retryable = `WARNING`, failure = `ERROR`, invariant/accounting breach or startup fail-closed = `CRITICAL`.
- **Request-id propagation:** a `contextvars.ContextVar` set by the request middleware from `errors.py::request_id`, so every in-request log record carries `request_id` without threading it through call sites.
- **Redaction before serialization:** every record's `message` + any context pass through `redact_secrets` before JSON encoding; a test asserts a secret-shaped value is redacted, and a test asserts no wallet-shaped (`0x…40hex`) value survives into a log record.
- **No raw bodies by default:** the logger never logs request or response bodies; only bounded, named context fields (`redact_bounded_details` caps: depth/items/length).

### D4 — Cardinality budget
- **Prohibited as metric labels (BINDING):** wallet, `user`, `agent`, `vault`, `deployment`, `request`, `order`, `fill`, `transaction`, `session`, and `idempotency` identifiers. These live in **logs**, never in metric labels.
- **Allowed bounded labels + their finite value sets:**
  - `endpoint_group` ∈ { `runtime`, `auth`, `admin`, `explore`, `investor`, `agents`, `vaults`, `jobs`, `developers`, `sse`, `other` } — derived from the matched route template (never the raw path with ids).
  - `status_class` ∈ { `2xx`, `4xx`, `5xx` } (plus `1xx`/`3xx` only if they occur).
  - `error_code` ∈ the finite `ErrorCode` enum (`v1/errors.py`) ∪ `none`.
  - `execution_mode` ∈ { `paper`, `shadow`, `restricted_live` } (live values never active in V1; **forward-looking** — reserved for execution metrics).
  - `job` ∈ { `collect`, `janitor`, `wallet_intelligence`, `wallet_discovery`, `wallet_events`, `execution_sync`, `agent_worker`, `runtime_health`, `source_refresh`, `reconcile`, `marketplace_cache`, `vault_accounting`, `paper_engine` }.
  - `result` ∈ { `success`, `failure`, `skipped`, `partial` } (per the owner Task-4 job-result gate).
  - `fill_status` (paper-order fill outcome) ∈ { `filled`, `partial`, `unfilled` } — a distinct bounded label so `result` stays uniform; used only by `purp_paper_orders_total`.
  - `principal_type` ∈ { `wallet`, `runtime`, `human_admin`, `machine_admin`, `none` } — the authentication-principal CATEGORY (never an address/id).
  - `kind` (auth-failure mechanism CATEGORY, not an identifier) ∈ { `wallet`, `runtime`, `session` } — "wallet"/"runtime"/"session" name the auth *mechanism*, not any wallet/session value.
  - `scope` (rate-limit surface) ∈ { `runtime_preauth`, `runtime_credential`, `mutation`, `admin_login`, `other` } — the real emitted set (fixed key-prefix map `preauth`/`credential`/`admin-approve` + the `mutation` literal; `other` = bounded catch-all).
  - `op` (DB operation class) ∈ { `read`, `write`, `migrate`, `connect` }.
  - `rule` (risk-rule name) ∈ the static bounded catalog in `risk/rules.py` ∪ `unknown` (dynamic/unknown names collapse to `unknown`).
- **Enforcement (owner-mandated tests):** an automated **cardinality test** asserting every registered metric's label values are drawn only from the bounded sets above, and a **secret/id-leak test** asserting no metric name or label value matches an id-shaped or secret-shaped pattern.

### D5 — Alert semantics
- **Committed rule files:** `apps/api/observability/alerts/*.rules.yml` (Prometheus alerting rules), **syntax-validated locally** (`promtool check rules` when available, else a YAML+PromQL structural validator committed as a test). **No external delivery exercised.**
- Each rule specifies **exact PromQL**, `for:` duration, `labels: { severity: warning|critical }`, `annotations: { summary, runbook_url }` (pointing to `docs/v1/*` runbooks), and **deduplication** via stable grouping labels (`alertname` + one bounded label such as `job`/`endpoint_group`).
- **Rule set (indicative; exact exprs finalized in the plan against the real metric names):**

| Alert | severity | PromQL (shape) | for |
|---|---|---|---|
| AccountingInvariantFailure | critical | `increase(purp_accounting_invariant_failures_total[5m]) > 0` | 0m |
| ReconciliationMismatch | critical | `increase(purp_reconciliation_mismatch_total[10m]) > 0` | 0m |
| NavUnavailableElevated | warning | `increase(purp_nav_unavailable_total[15m]) > 3` | 10m |
| VaultAccountingJobDelayed | warning | `time() - purp_job_last_success_timestamp{job="vault_accounting"} > 5400` | 10m |
| RuntimeHeartbeatStale | warning | `purp_runtime_heartbeat_stale_agents > 0` | 5m |
| ElevatedApi5xx | warning/critical | `sum(rate(purp_http_requests_total{status_class="5xx"}[5m])) / sum(rate(purp_http_requests_total[5m])) > 0.02 (warn) / 0.05 (crit)` | 5m |
| MarketplaceDataStale | warning | `time() - purp_marketplace_refresh_timestamp > 900` | 10m |
| RepeatedAdminAuthFailures | warning | `increase(purp_admin_auth_failures_total[10m]) > 10` | 0m |
| DatabaseErrors | critical | `increase(purp_db_errors_total[5m]) > 0` | 5m |

- **Honest status:** rules validated locally; no Prometheus/Alertmanager/pager wired.

### D6 — Frontend operational signals (owner decision A — include, emission disabled by default)
- **Fixed event allowlist + bounded properties:** extend `analytics.ts` with a FIXED allowlist of operational events — `frontend_runtime_error`, `api_timeout`, `wallet_connection_error`, `deposit_flow_failed`, `create_agent_failed` — each carrying only **bounded, enumerated** properties (e.g. a bounded `error_kind`/category, `route_group`, HTTP `status_class`). **Never** wallet addresses, balances, positions, transaction hashes, strategy prompts, investor amounts, API tokens, session tokens, **or free-form error text**. Extend `redactAnalyticsValue` to also strip amount-shaped and address-shaped values; the event schema rejects unknown property keys.
- **No receiver ⇒ no network request:** emission stays **disabled by default** (`NEXT_PUBLIC_ANALYTICS_ENDPOINT` unset ⇒ absolutely no `sendBeacon`/`fetch` attempted). WS3 stands up no receiver and **claims no ingestion, delivery, retention, or alerting.**
- **CSP compatibility (validated origin):** `generate-headers.mjs` adds the analytics origin to CSP `connect-src` **only when a valid receiver is configured**. The generator must **parse and validate the exact origin** (scheme + host + optional port) from `NEXT_PUBLIC_ANALYTICS_ENDPOINT` — never copy an arbitrary URL/path/wildcard into CSP. **Invalid analytics configuration fails the build or disables emission safely — it never produces malformed CSP.**
- **Tests:** the **default build contains NO analytics origin** in `connect-src` **and performs no analytics transmission**; when a valid endpoint is configured, exactly its parsed origin appears in `connect-src`; an invalid endpoint value fails the build (or safely disables) rather than emitting malformed CSP; events reject non-allowlisted names/properties and never carry the prohibited fields.
- The under-review badge rendering (WS2 follow-up) is **NOT** folded into WS3.

---

## 3. Metric catalog (families, all low-cardinality per D4)

- **HTTP:** `purp_http_requests_total{endpoint_group,status_class,error_code}` (counter); `purp_http_request_duration_seconds{endpoint_group}` (histogram).
- **Auth/authz:** `purp_auth_failures_total{kind}` (kind ∈ wallet/runtime/session), `purp_admin_auth_failures_total{principal_type}`, `purp_rate_limit_rejections_total{scope}`.
- **Runtime:** `purp_runtime_heartbeats_total{result}`, `purp_runtime_heartbeat_stale_agents` (gauge), `purp_intents_total{result}` (approved/rejected), `purp_intent_rejections_total{error_code}`.
- **Execution:** `purp_paper_orders_total{fill_status}` (fill outcome, not job result), `purp_paper_fills_total{result}`, `purp_execution_failures_total{result}`.
- **Risk-rule latency (owner decision 4 — real histogram at the observation point, NOT a snapshot→gauge conversion):** `purp_risk_rule_duration_seconds{rule}` — a Prometheus **Histogram** `observe()`d at the actual per-rule execution site in the API process (emitting `_bucket`/`_sum`/`_count`). Buckets: `[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5]`. `rule` MUST come from the **static bounded rule catalog** (`risk/rules.py`); any unknown or dynamically-constructed name collapses to `rule="unknown"`. **No** agent/vault/wallet/deployment/order/request/market label. **API-process executions only** — risk rules that run solely in the separate worker are represented via structured logs until worker scraping exists; the API metric must not imply it includes worker-process observations. (`metrics_timing.py` remains as-is for its in-process decimal timing; it is not the source of this histogram.)
- **Vault/accounting:** `purp_deposits_total{result}`, `purp_withdrawals_total{result}`, `purp_nav_unavailable_total`, `purp_accounting_invariant_failures_total`, `purp_reconciliation_mismatch_total`, `purp_fee_failures_total`.
- **Jobs:** `purp_job_runs_total{job,result}`, `purp_job_duration_seconds{job}`, `purp_job_last_success_timestamp{job}` (gauge), `purp_marketplace_refresh_timestamp` (gauge).
- **SSE:** `purp_sse_connections` (gauge), `purp_sse_errors_total`.
- **DB:** `purp_db_errors_total{op}` (bounded op class).

Metric families and their emission points map to the recon's file:line anchors (HTTP middleware in `main.py`; auth in `services/auth.py`/`admin_auth.py`; runtime in `runtime_routes.py`/`runtime_health.py`; risk in `risk/engine.py`; execution in `execution/paper.py`; vault in `vaults/{nav,deposits,withdrawals,invariants}.py`; reconciliation in `services/reconciliation.py`; jobs in the `main.py` loops + the admin cycle endpoints).

---

## 4. Deliverables / task shape (for the plan — subject to owner review)

1. **Config + settings:** `PURP_ENVIRONMENT` (validated), `PURP_METRICS_TOKEN`, `PURP_METRICS_ALLOW_UNAUTHENTICATED_LOOPBACK` (dev-only exemption toggle); startup fail-closed rules (staging/prod require token; invalid env fails; **multi-worker fails in every environment**).
2. **Structured logging module** (`v1/logging.py`): JSON formatter, canonical fields, request-id contextvar, redaction hook, severity mapping; wire the request middleware; replace operational `print()`s (API + worker).
3. **Metrics module** (`v1/metrics.py`) + `prometheus_client` dependency: registry, the metric catalog, the HTTP middleware instrumentation, and emission at the countable event points; `metrics_timing.snapshot()` bridge.
4. **`/metrics` route** (token-gated per D1, `include_in_schema=False`, loopback dev exemption).
5. **Cardinality + secret/id-leak tests** (D4).
6. **Alert rules** (`observability/alerts/*.rules.yml`) + local syntax validation + `docs/v1/alerts.md` (thresholds, `for:`, dedup, runbook refs, honest status).
7. **Frontend signals:** analytics.ts operational events + redaction extension; `generate-headers.mjs` CSP `connect-src` conditional analytics origin; tests.
8. **Docs + verification:** `docs/v1/observability.md` (logging contract, metric catalog, cardinality budget, process-model constraint), `docs/v1/phase6-ws3-verification.md`.

Migrations: **none** expected (observability is additive; no schema change). If any arises it stays under orchestrator control.

---

## 5. Acceptance criteria (WS3)

1. `/metrics` serves Prometheus text, token-gated (constant-time), loopback-dev exemption, `include_in_schema=False` (absent from OpenAPI), fail-closed when required in staging/production. Tested.
2. Single-process model documented + **multi-worker API startup fails in EVERY environment (development, staging, production)** via the guard; worker-process boundary documented (no silent partial counters). Tested (the guard aborts startup on a multi-worker indicator).
3. Structured JSON logging with the canonical contract (D3), request-id propagation, redaction-before-serialize, no raw bodies; operational `print()`s replaced. Tested.
4. Cardinality budget enforced: prohibited ids never labels; every catalog metric's labels drawn only from the D4 finite value sets; automated cardinality + secret/id-leak tests pass.
5. Background jobs instrumented (duration/result/last-success) for API-process jobs; worker loops logged.
5b. **Risk-rule latency** exposed as a real Prometheus **histogram** at the observation point (`purp_risk_rule_duration_seconds{rule}`, given bucket set, bounded `rule` → `unknown` collapse, **API-process executions only**, no id labels). Tested.
6. Committed alert rules syntax-validated locally; thresholds/`for:`/dedup/runbooks documented; honest "no external delivery" status.
7. Frontend operational signals with no wallet/investor leak; emission disabled by default (no ingestion claimed); CSP `connect-src` includes the analytics origin only when configured. Tested.
8. One backend full suite at workstream end; zero Critical/Important open before it; whole-workstream review before freeze.

---

## 6. UNVERIFIED / deferred (carried, do not reopen prior workstreams)

- **Worker-process scraped metrics** (agent_worker/reconciliation/source_refresh loops) — logged in V1; Prometheus scraping of the worker deferred — **DEFERRED/UNVERIFIED**.
- **Prometheus multiprocess mode** (multi-worker API) — explicitly not implemented; rejected + documented — **DEFERRED**.
- **External scraper / Alertmanager / paging** — rules validated locally only — **UNVERIFIED**.
- **Live analytics ingestion** — no receiver configured; emission disabled by default — **UNVERIFIED**.
- Carried from prior workstreams (unchanged): PostgreSQL migration execution — UNVERIFIED; live `purp-admin login` — UNVERIFIED; cross-platform OS keychain — UNVERIFIED; CI runners — UNVERIFIED; frontend under-review badge rendering — deferred frontend follow-up.

---

## 7. Resolved design decisions (owner, 2026-07-25)

1. **Environment source:** dedicated **`PURP_ENVIRONMENT`** (validated at startup; invalid fails; never inferred). staging/production require `PURP_METRICS_TOKEN`; unauthenticated exemption only when development + explicit setting + loopback. **Multi-worker API startup fails in EVERY environment** until multiprocess is implemented. (D1/D2)
2. **`user_id` in logs:** **omit entirely** — no full/truncated/hashed wallet-derived identity in any `user_id`/`wallet`/`address`/`actor_id` field; correlate via `request_id`/`event`/`principal_type`/`endpoint_group`/`job`/`result`/`error_code`; admin identity stays in audit records. (D3)
3. **Frontend signals:** **include in WS3**, emission disabled by default (no receiver ⇒ no request; no ingestion claimed); fixed event allowlist + bounded props (no free-form error text); CSP adds a **parsed/validated** analytics origin only when configured; invalid config fails/disables safely; default-build tests prove no origin + no transmission. Under-review badge stays deferred. (D6)
4. **Risk-rule latency:** **include** as a Prometheus **histogram at the observation point** (`purp_risk_rule_duration_seconds{rule}`, bounded `rule` → `unknown` collapse, API-process only, given bucket set). (metrics catalog §3)

All resolved — no open questions remain for the implementation plan.
