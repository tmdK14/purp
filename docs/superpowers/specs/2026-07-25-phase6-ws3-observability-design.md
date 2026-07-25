# Phase 6 WS3 — Observability (Design Specification)

- **Date:** 2026-07-25
- **Status:** Design — awaiting owner review before the WS3 implementation plan is written.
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

### D1 — Metrics authentication
- **Dedicated header:** `X-Metrics-Token` (a purpose-specific header, never `Authorization`; not the admin token).
- **`PURP_METRICS_TOKEN: str = ""`** (config, `PURP_` prefix, `admin_token` convention). Empty ⇒ `/metrics` is **not publicly served**.
- **Constant-time comparison:** `hmac.compare_digest` (WS1 pattern); missing/invalid token ⇒ non-revealing denial (same generic body for "no token" and "wrong token").
- **Required in staging/production:** a `PURP_ENVIRONMENT` setting (`development` | `staging` | `production`, default `development`). **Startup fails closed** if `environment ∈ {staging, production}` and `PURP_METRICS_TOKEN` is empty.
- **Explicit loopback-only development exemption:** in `development`, `/metrics` is reachable **without** a token **only from `127.0.0.1`/`::1`**; any non-loopback client always requires the token. In staging/production the token is always required (no loopback exemption).
- **Excluded from public OpenAPI:** the route is registered with `include_in_schema=False`; a test asserts `/metrics` is absent from `openapi/openapi.json`.

### D2 — Metrics process model
- **API = single in-process Prometheus registry**, exposed at token-gated `/metrics`. This is correct and complete because the API is single-process; there is **no** partial-per-process-counter risk.
- **Multi-worker is explicitly rejected, not silently mishandled.** Running the API under multiple workers (`--workers >1`/gunicorn) would make an in-process registry report partial counters. WS3 therefore: (a) does **not** implement Prometheus multiprocess mode; (b) documents that the API MUST run single-process and the deploy configs (`start.py`, `render.yaml`) MUST NOT add a worker count; (c) adds a **startup guard** that logs a CRITICAL structured error (and, in staging/production, fails closed) if a known multi-worker indicator is detected (e.g. `WEB_CONCURRENCY>1` / `GUNICORN_CMD_ARGS` workers / an explicit `PURP_METRICS_MULTIPROC` opt-in that is unset). Enabling real multi-worker metrics (`prometheus_client` multiprocess via `PROMETHEUS_MULTIPROC_DIR`) is **deferred** and documented.
- **The separate worker process** (`start_worker.py`) has no HTTP surface. For V1 it is instrumented with **structured logging only** (job duration/success/failure as log events); **scraped worker metrics are deferred** (would require a worker metrics port or a pushgateway) and marked **UNVERIFIED/DOCUMENTED**. The API `/metrics` never claims to include worker-process counters — job metrics exposed by `/metrics` are limited to jobs that run **in the API process**; worker-only loops are logged, not counted in the API registry, and this boundary is documented so no partial counter is ever silently reported.

### D3 — Logging contract
- **Format:** one JSON object per line (structured, machine-parseable), emitted to stdout, replacing the operational `print()` calls (the loop/job/config/db summaries). Test-only prints are out of scope.
- **Canonical fields (every record):** `timestamp` (UTC RFC3339 with milliseconds + `Z`, e.g. `2026-07-25T12:00:00.123Z`), `environment`, `service` (`purp-api` | `purp-worker`), `severity`, `event` (dotted machine name), `message` (human text). **Optional context fields** (present only when relevant): `request_id`, `user_id`, `agent_id`, `vault_id`, `deployment_id`, `job`, plus a bounded `context` object.
- **Event-name conventions:** dotted lowercase `domain.subject.outcome`, e.g. `job.collect.completed`, `job.reconcile.failed`, `runtime.heartbeat.stale`, `risk.intent.rejected`, `vault.nav.unavailable`, `admin.control.applied`, `http.request`. `event` is the stable machine key; `message` is free text.
- **Severity mapping:** `DEBUG|INFO|WARNING|ERROR|CRITICAL` → the JSON `severity` field and the stdlib `logging` level. Job success = `INFO`, degraded/retryable = `WARNING`, failure = `ERROR`, invariant/accounting breach or startup fail-closed = `CRITICAL`.
- **Request-id propagation:** a `contextvars.ContextVar` set by the request middleware from `errors.py::request_id`, so every log record emitted during a request automatically carries `request_id` without threading it through call sites.
- **Optional IDs without secret/privacy leaks:** `agent_id`/`vault_id`/`deployment_id` are internal numeric ids (safe). **`user_id` is the internal user id when available; a raw wallet address is NEVER logged in full** — if only a wallet is in hand it is truncated (`0xabcd…1234`) or omitted. No field ever carries a token/secret/signature.
- **Redaction before serialization:** every record's `message` + `context` pass through `redact_secrets` before JSON encoding; a test asserts a secret-shaped value in context is redacted.
- **No raw bodies by default:** the logger never logs request or response bodies; only bounded, named context fields (bounded via `redact_bounded_details` semantics: depth/items/length caps).

### D4 — Cardinality budget
- **Prohibited as metric labels (BINDING):** wallet, `user`, `agent`, `vault`, `deployment`, `request`, `order`, `fill`, `transaction`, `session`, and `idempotency` identifiers. These live in **logs**, never in metric labels.
- **Allowed bounded labels + their finite value sets:**
  - `endpoint_group` ∈ { `runtime`, `auth`, `admin`, `explore`, `investor`, `agents`, `vaults`, `jobs`, `developers`, `sse`, `other` } — derived from the matched route template (never the raw path with ids).
  - `status_class` ∈ { `2xx`, `4xx`, `5xx` } (plus `1xx`/`3xx` only if they occur).
  - `error_code` ∈ the finite `ErrorCode` enum (`v1/errors.py`) ∪ `none`.
  - `execution_mode` ∈ { `paper`, `shadow`, `restricted_live` } (live values never active in V1).
  - `job` ∈ { `collect`, `janitor`, `wallet_intelligence`, `wallet_discovery`, `wallet_events`, `execution_sync`, `agent_worker`, `runtime_health`, `source_refresh`, `reconcile`, `marketplace_cache`, `vault_accounting`, `paper_engine` }.
  - `result` ∈ { `success`, `failure`, `skipped` }.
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

### D6 — Frontend operational signals
- **Transport boundary (no wallet/investor leak):** extend `analytics.ts` with operational-signal events — `frontend_runtime_error`, `api_timeout`, `wallet_connection_error`, `deposit_flow_failed`, `create_agent_failed` — each carrying ONLY bounded, redacted context (error type/name, route group, HTTP status). **Never** amounts, wallet addresses, investor identity, or payloads; reuse the existing `sanitizeProps`/`redactAnalyticsValue` redaction (extended to strip any numeric-amount-shaped or address-shaped values).
- **No ingestion claimed:** emission stays **disabled by default** (`NEXT_PUBLIC_ANALYTICS_ENDPOINT` unset ⇒ no-op). WS3 does not stand up a receiver and claims no ingestion.
- **CSP compatibility:** update `generate-headers.mjs` so that **when `NEXT_PUBLIC_ANALYTICS_ENDPOINT` is set**, its origin is added to CSP `connect-src` (closing the WS1 gap for the configured-collector case); when unset, no origin is added and emission stays disabled. A build-time test asserts: unset → analytics origin absent from `connect-src` and emission disabled; set → its origin present in `connect-src`.

---

## 3. Metric catalog (families, all low-cardinality per D4)

- **HTTP:** `purp_http_requests_total{endpoint_group,status_class,error_code}` (counter); `purp_http_request_duration_seconds{endpoint_group}` (histogram).
- **Auth/authz:** `purp_auth_failures_total{kind}` (kind ∈ wallet/runtime/session), `purp_admin_auth_failures_total{principal_type}`, `purp_rate_limit_rejections_total{scope}`.
- **Runtime:** `purp_runtime_heartbeats_total{result}`, `purp_runtime_heartbeat_stale_agents` (gauge), `purp_intents_total{result}` (approved/rejected), `purp_intent_rejections_total{error_code}`.
- **Execution:** `purp_paper_orders_total{result}`, `purp_paper_fills_total{result}`, `purp_execution_failures_total{result}`, plus risk-rule latency fed from `metrics_timing.snapshot()` as `purp_risk_rule_duration_seconds{rule}` (rule = bounded rule-name set).
- **Vault/accounting:** `purp_deposits_total{result}`, `purp_withdrawals_total{result}`, `purp_nav_unavailable_total`, `purp_accounting_invariant_failures_total`, `purp_reconciliation_mismatch_total`, `purp_fee_failures_total`.
- **Jobs:** `purp_job_runs_total{job,result}`, `purp_job_duration_seconds{job}`, `purp_job_last_success_timestamp{job}` (gauge), `purp_marketplace_refresh_timestamp` (gauge).
- **SSE:** `purp_sse_connections` (gauge), `purp_sse_errors_total`.
- **DB:** `purp_db_errors_total{op}` (bounded op class).

Metric families and their emission points map to the recon's file:line anchors (HTTP middleware in `main.py`; auth in `services/auth.py`/`admin_auth.py`; runtime in `runtime_routes.py`/`runtime_health.py`; risk in `risk/engine.py`; execution in `execution/paper.py`; vault in `vaults/{nav,deposits,withdrawals,invariants}.py`; reconciliation in `services/reconciliation.py`; jobs in the `main.py` loops + the admin cycle endpoints).

---

## 4. Deliverables / task shape (for the plan — subject to owner review)

1. **Config + settings:** `PURP_ENVIRONMENT`, `PURP_METRICS_TOKEN`; startup fail-closed rules; multi-worker guard.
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
2. Single-process model documented + multi-worker explicitly rejected (guard); worker-process boundary documented (no silent partial counters).
3. Structured JSON logging with the canonical contract (D3), request-id propagation, redaction-before-serialize, no raw bodies; operational `print()`s replaced. Tested.
4. Cardinality budget enforced: prohibited ids never labels; bounded label value sets; automated cardinality + secret/id-leak tests pass.
5. Background jobs instrumented (duration/result/last-success) for API-process jobs; worker loops logged.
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

## 7. Open questions for owner review

1. **`PURP_ENVIRONMENT` source (D1/D2):** introduce a dedicated `PURP_ENVIRONMENT` enum setting (recommended) vs infer from an existing signal? Recommendation: dedicated setting, default `development`, so the fail-closed metrics-token and multi-worker guards are explicit.
2. **`user_id` in logs (D3):** internal numeric user id preferred; if only a wallet address is available, truncate (`0xabcd…1234`) — confirm truncation is acceptable vs full omission.
3. **Risk-rule latency (metrics catalog):** expose `metrics_timing.snapshot()` as a Prometheus histogram/summary `purp_risk_rule_duration_seconds{rule}` (rule-name is bounded) — confirm the rule-name set is genuinely bounded (it is, per `risk/rules.py`).
4. **Frontend signals repo:** implement the operational events + CSP change in `purp-app` as part of WS3 (recommended, keeps observability coherent) vs defer with the badge-rendering follow-up? Recommendation: include the transport + CSP now (backend-independent, closes the WS1 gap), keep it emission-disabled by default.
