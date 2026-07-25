# Phase 6 WS3 -- Observability (Logging, Metrics, Process Model, Alerts)

This document describes what is actually implemented for observability as of
backend `7c78f69` (Phase 6 WS3, Task 7 -- alert rules committed): the
structured logging contract, the Prometheus metric catalog and its D4
cardinality budget, the `/metrics` endpoint and its auth model, the
single-process constraint and the API/worker metrics boundary, and the
committed alert rules. It is written against the approved design spec
`docs/superpowers/specs/2026-07-25-phase6-ws3-observability-design.md` and the
implementation in `apps/api/app/v1/observability/`.

## Honest evidence sentence

Metrics endpoint and alert rules are implemented and locally validated. No
external metrics scraper, alert delivery system, or paging integration was
exercised.

---

## 1. Logging contract

Implemented in `apps/api/app/v1/observability/logging.py` (`configure_logging`,
`get_logger`, `log_event`, `resolve_request_id`, the `REQUEST_ID` contextvar).

### Format

One JSON object per line, written to stdout. `log_event(logger, severity,
event, message, **fields)` builds and serializes the record itself;
`configure_logging(service=..., environment=...)` installs the stdout handler
and a fallback `_JsonFormatter` that still wraps any record emitted through
the stdlib `logging` module directly (e.g. from a library such as uvicorn)
into the same JSON envelope.

### Canonical fields (every record)

- `timestamp` -- UTC, RFC3339 with millisecond precision and a literal `Z`
  (e.g. `2026-07-25T12:00:00.123Z`; produced by `_timestamp()`).
- `environment` -- the configured `PURP_ENVIRONMENT` value, set once via
  `configure_logging`.
- `service` -- the configured service name (e.g. `purp-api`), set once via
  `configure_logging`.
- `severity` -- one of `DEBUG|INFO|WARNING|ERROR|CRITICAL`, mapped to the
  matching stdlib `logging` level via `_SEVERITY_TO_LEVEL`.
- `event` -- a dotted, lowercase machine name (`domain.subject.outcome`, e.g.
  `job.collect.completed`, `job.reconcile.failed`,
  `runtime.heartbeat.stale`, `risk.intent.rejected`,
  `vault.nav.unavailable`, `admin.control.applied`, `http.request`),
  bounded to 200 characters.
- `message` -- human-readable text, redacted and bounded to 512 characters
  (truncated with a `...[TRUNCATED]` suffix beyond that).
- `request_id` -- present whenever the request middleware's
  `REQUEST_ID` contextvar is set for the current call.

### Correlation-only fields

The only generic correlation keys a caller may pass through `**fields`, none
of which identify a wallet or user: `request_id`, `principal_type`,
`endpoint_group`, `job`, `result`, `error_code`. These are present only when
relevant to the event being logged, not on every record by default.

### No wallet-derived identity (binding rule)

`log_event` enforces this unconditionally, regardless of what a caller
passes:

- `_FORBIDDEN_FIELDS = {"user_id", "wallet", "address", "actor_id"}` --
  stripped from the record both before and after field merging (defense in
  depth: once from the incoming `fields` dict, once again from the fully
  assembled record).
- Any `0x`-prefixed 40-hex-character wallet shape appearing anywhere in a
  string, dict, or list value (including inside `message`) is replaced with
  `[REDACTED-ADDR]` by `_strip_wallets` / the wallet regex in
  `_bounded_message`.
- Investor amounts are dropped outright, not merely redacted: any top-level
  field whose name contains `amount`, `usd`, `balance`, `nav`, `notional`, or
  `shares` (case-insensitive) is excluded before serialization
  (`_is_amount_shaped`).
- Payload-shaped fields (`body`, `raw_body`, `request_body`, `response`,
  `response_body`, `prompt`, `strategy_prompt`, `cookie`, `cookies`) are also
  dropped outright, since even a truncated body/prompt can leak a sensitive
  prefix.

Authorized admin identity attribution stays in **audit records**
(`AuditEvent`), not in general application logs; logs do not reconstruct an
identity trail. Internal numeric ids (`agent_id`/`vault_id`/`deployment_id`)
may still appear in narrowly-scoped operational log calls when genuinely
needed, after redaction -- they are not default fields on every record.

### Redaction before serialization

`log_event` runs `redact_secrets` then `redact_bounded_details` (both from
`app/v1/redaction.py`) over `fields`, then strips wallet shapes, all **before**
`json.dumps`. `redact_bounded_details` bounds depth/item-count/string length
so an oversized or deeply nested context value cannot blow up a log line.
`log_event` never raises into the caller: any failure (a bad field, a broken
formatter, a full disk) is swallowed and reported once to stderr instead of
propagating into the request path or a job loop.

### Request-id propagation

`REQUEST_ID: ContextVar[str | None]` is set by the request middleware in
`main.py` (mirroring `errors.py::request_id`'s minted `req_<32-hex>` format)
and mirrored by the worker's job loops, so every log record emitted while
handling one request or job run carries the same `request_id` without
threading it through every call site. `resolve_request_id` accepts a
caller-supplied candidate (e.g. an inbound `x-request-id` header) only if it
matches the bounded shape `^[A-Za-z0-9_-]{1,64}$`; anything else is replaced
with a freshly minted id, so a malformed or oversized client value can never
be injected into structured logs.

### No raw bodies

`log_event` never logs request or response bodies by default -- only the
bounded, named correlation fields above (and any narrowly-scoped fields a
call site explicitly passes, subject to the same redaction pipeline).

---

## 2. Metric catalog

Implemented in `apps/api/app/v1/observability/metrics.py`. `REGISTRY` is a
single module-level `CollectorRegistry` (see §4, the process-model
constraint) and every collector is defined exactly once via `_get_or_create`,
which is idempotent across re-imports.

| Metric | Type | Labels |
|---|---|---|
| `purp_http_requests_total` | Counter | `endpoint_group`, `status_class`, `error_code` |
| `purp_http_request_duration_seconds` | Histogram | `endpoint_group` |
| `purp_auth_failures_total` | Counter | `kind` |
| `purp_admin_auth_failures_total` | Counter | `principal_type` |
| `purp_rate_limit_rejections_total` | Counter | `scope` |
| `purp_runtime_heartbeats_total` | Counter | `result` |
| `purp_runtime_heartbeat_stale_agents` | Gauge | (none) |
| `purp_intents_total` | Counter | `result` |
| `purp_intent_rejections_total` | Counter | `error_code` |
| `purp_paper_orders_total` | Counter | `fill_status` |
| `purp_paper_fills_total` | Counter | `result` |
| `purp_execution_failures_total` | Counter | `result` |
| `purp_risk_rule_duration_seconds` | Histogram | `rule` |
| `purp_deposits_total` | Counter | `result` |
| `purp_withdrawals_total` | Counter | `result` |
| `purp_nav_unavailable_total` | Counter | (none) |
| `purp_accounting_invariant_failures_total` | Counter | (none) |
| `purp_reconciliation_mismatch_total` | Counter | (none) |
| `purp_fee_failures_total` | Counter | (none) |
| `purp_job_runs_total` | Counter | `job`, `result` |
| `purp_job_duration_seconds` | Histogram | `job` |
| `purp_job_last_success_timestamp` | Gauge | `job` |
| `purp_marketplace_refresh_timestamp` | Gauge | (none) |
| `purp_sse_connections` | Gauge | (none) |
| `purp_sse_errors_total` | Counter | (none) |
| `purp_db_errors_total` | Counter | `op` |

Risk-rule latency (`purp_risk_rule_duration_seconds`) is a real Prometheus
`Histogram` observed at the actual per-rule execution site via
`observe_risk_rule(rule, seconds)`, with buckets `[0.001, 0.005, 0.01, 0.025,
0.05, 0.1, 0.25, 0.5, 1.0, 2.5]`. It represents **API-process executions
only** -- see §4 for the worker-process boundary. `app/v1/metrics_timing.py`
remains the separate, pre-existing in-process decimal-timing helper it always
was; it is not converted into, or replaced by, this histogram.

### D4 cardinality budget

Every label on every metric above is drawn from a small, finite,
pre-declared set. Wallet, agent, vault, deployment, request, order, fill,
transaction, session, and idempotency identifiers are **never** metric
labels -- that identity/correlation data lives only in logs (§1). The finite
allowed value sets, as implemented:

- `endpoint_group` &isin; `{runtime, auth, admin, explore, investor, agents,
  vaults, jobs, developers, sse, other}` -- derived by `endpoint_group_for`
  from the **matched route template** (`request.scope["route"].path`),
  never the raw request path, so a path containing an id (e.g.
  `/v1/agents/123`) always collapses to the same bounded group (`agents`);
  an unmatched/unrecognized route collapses to `other`.
- `status_class` &isin; `{1xx, 2xx, 3xx, 4xx, 5xx}` -- derived by
  `status_class_for` from the leading digit of the HTTP status code; any
  unparseable input collapses to `5xx`.
- `error_code` &isin; the finite `ErrorCode` enum (`app/v1/errors.py`) union
  `none`.
- `execution_mode` &isin; `{paper, shadow, restricted_live}` -- reserved,
  forward-looking; live values are never active in V1.
- `job` &isin; `{collect, janitor, wallet_intelligence, wallet_discovery,
  wallet_events, execution_sync, agent_worker, runtime_health,
  source_refresh, reconcile, marketplace_cache, vault_accounting,
  paper_engine}`.
- `result` &isin; `{success, failure, skipped, partial}`.
- `fill_status` (paper-order fill outcome only, kept distinct from `result`
  so `result` stays uniform) &isin; `{filled, partial, unfilled}`.
- `principal_type` &isin; `{wallet, runtime, human_admin, machine_admin,
  none}` -- the authentication-principal category, never an address or id.
- `kind` (auth-failure mechanism category) &isin; `{wallet, runtime,
  session}`.
- `scope` (rate-limit surface) &isin; `{runtime, mutation, admin_login}`.
- `op` (DB operation class) &isin; `{read, write, migrate, connect}`.
- `rule` (risk-rule name) &isin; the static bounded catalog in
  `app/v1/risk/rules.py` (mirrored as `RULE_CATALOG` in `metrics.py`) union
  `unknown` -- any dynamic, made-up, or unrecognized rule name collapses to
  `unknown` so the label can never grow unbounded.

Enforcement: an automated cardinality test and a secret/id-leak test assert
every registered metric's label values are drawn only from these bounded
sets, and that no metric name or label value matches an id-shaped or
secret-shaped pattern (`apps/api/app/tests/test_metrics_cardinality.py`).

---

## 3. `/metrics` endpoint and auth

Implemented in `apps/api/app/main.py` (`require_metrics_access`,
`metrics_endpoint`) and `apps/api/app/config.py`
(`Settings.metrics_token`, `Settings.metrics_allow_unauthenticated_loopback`,
`validate_metrics_config`).

- **Route:** `GET /metrics`, `include_in_schema=False` -- deliberately
  excluded from the public OpenAPI contract; a test asserts `/metrics` is
  absent from `openapi/openapi.json`. It is an operator/scrape surface, not
  part of the API's product contract.
- **Auth:** `X-Metrics-Token` only. `Authorization` and the admin token are
  never read by `require_metrics_access` -- a request presenting one of
  those instead of a valid `X-Metrics-Token` is denied via the exact same
  generic response (`401`, `{"detail": "metrics authentication failed"}`) as
  a missing or wrong token, so "no credential", "wrong token", and "wrong
  mechanism" are indistinguishable from the outside.
- **Constant-time comparison:** `hmac.compare_digest(x_metrics_token,
  settings.metrics_token)`.
- **`PURP_ENVIRONMENT`** (`Settings.environment`) is validated at startup to
  be exactly one of `development`, `staging`, `production`
  (`_validate_environment`); any other value fails `Settings` construction.
  It is never inferred from hostnames, database URLs, or other platform
  variables.
- **staging/production fail-closed:** `validate_metrics_config`, called at
  app startup, raises `ValueError` if `environment` is `staging` or
  `production` and `PURP_METRICS_TOKEN` is empty -- the API refuses to start
  rather than silently serving `/metrics` unauthenticated.
- **Development loopback exemption:** the token check is skipped only when
  **all three** conditions hold simultaneously: (1) `settings.environment ==
  "development"`, (2) `settings.metrics_allow_unauthenticated_loopback` is
  `True` (`PURP_METRICS_ALLOW_UNAUTHENTICATED_LOOPBACK`), and (3) the
  **direct** peer address (`request.client.host`, never a forwarded-for
  header) is `127.0.0.1` or `::1`. Missing any one of the three means the
  token is required exactly as it always is in staging/production.

---

## 4. Process-model constraint

Implemented in `apps/api/app/v1/observability/process_guard.py`
(`assert_single_process`), called at API startup in every environment.

- The API runs **single-process**: `apps/api/start.py` launches
  `uvicorn.run("app.main:app", ...)` with no `workers=` argument, and the
  deploy config (`render.yaml`) runs `uvicorn app.main:app` with no
  `--workers`. This makes the single in-process `CollectorRegistry` in
  `metrics.py` correct and complete -- there is no partial-per-process-counter
  risk to guard against today.
- **Multi-worker startup fails in every environment** (development,
  staging, production alike -- the guard is not environment-gated). It
  raises `RuntimeError` and aborts startup when any deterministic indicator
  names more than one worker: `WEB_CONCURRENCY > 1`, `UVICORN_WORKERS > 1`,
  a `GUNICORN_CMD_ARGS` string naming `--workers`/`-w` &gt; 1, or the
  `PURP_METRICS_MULTIPROC` opt-in being set at all (since Prometheus
  multiprocess mode is not implemented -- see below). Detection is
  deliberately based on these concrete environment-variable indicators, not
  on hostname/provider/platform guesses.
- **Prometheus multiprocess mode is deferred.** `PROMETHEUS_MULTIPROC_DIR`-
  style multi-worker-safe metrics are not implemented; enabling
  `PURP_METRICS_MULTIPROC` today is refused by the guard rather than
  silently producing wrong counters.
- **Separate worker process boundary:** `apps/api/start_worker.py` runs a
  distinct OS process (three asyncio loops: `agent_worker_loop`,
  `_reconciliation_loop`, `_source_refresh_loop`) with no HTTP port and is
  entirely outside `assert_single_process`'s scope. **That worker process is
  instrumented via structured logs only (§1) and is not represented in the
  API `/metrics` counters at all.** Job and risk-rule metrics exposed on
  `/metrics` (`purp_job_runs_total`, `purp_job_duration_seconds`,
  `purp_risk_rule_duration_seconds`, etc.) are limited to executions **in the
  API process**; worker-only loop executions are logged, never counted in the
  API registry. Anyone reading `/metrics` should not interpret it as
  covering worker-process activity -- that boundary is deliberate and
  documented so no partial or silently-wrong counter is ever reported.
  Worker-process metrics scraping (a dedicated worker metrics port or a
  pushgateway) is deferred (see the UNVERIFIED ledger, §7).

---

## 5. Alerts

Alert rules are committed at `apps/api/observability/alerts/purp.rules.yml`
and documented in full (per-rule PromQL, severity, `for:`, dedup labels,
runbook links, validation method) in `docs/v1/alerts.md`. See that document
for the complete alert table and the local validation approach
(`apps/api/app/tests/test_alert_rules.py`).

Restated honest status: alert rules are implemented and syntax/metric-name
validated locally (structural + PromQL-token validator, upgrading to
`promtool check rules` when available). No Prometheus server has scraped
this rules file, no Alertmanager instance has evaluated/grouped/routed these
alerts, and no paging/notification channel has been configured or exercised.

---

## 6. Frontend operational signals

The approved design spec (D6, §7.3) specifies a fixed, bounded contract for
frontend operational signals:

- A **fixed event allowlist** -- `frontend_runtime_error`, `api_timeout`,
  `wallet_connection_error`, `deposit_flow_failed`, `create_agent_failed` --
  each carrying only bounded, enumerated properties (e.g. a bounded
  `error_kind`/category, `route_group`, HTTP `status_class`). Wallet
  addresses, balances, positions, transaction hashes, strategy prompts,
  investor amounts, API tokens, session tokens, and free-form error text are
  never permitted properties.
- **Disabled by default:** emission stays off unless
  `NEXT_PUBLIC_ANALYTICS_ENDPOINT` is configured -- no receiver configured
  means no `sendBeacon`/`fetch` is ever attempted, and no ingestion,
  delivery, retention, or alerting is claimed.
- **Validated CSP analytics origin:** the header generator is specified to
  add the analytics origin to CSP `connect-src` only when a valid receiver
  is configured, parsing and validating the exact origin (scheme + host +
  optional port) from `NEXT_PUBLIC_ANALYTICS_ENDPOINT` -- never copying an
  arbitrary URL/path/wildcard into CSP. An invalid analytics configuration
  is specified to fail the build or disable emission safely, never to
  produce malformed CSP.

**Implementation status:** the D6 contract above is **implemented in the
separate `purp-app` frontend repository** (`lib/analytics.ts` operational-event
+ property allowlists with drop-unknown/oversized/shape-redaction, and
`scripts/generate-headers.mjs` `deriveAnalyticsOrigin` parse/validate that emits
only a normalized `scheme://host[:port]` into CSP `connect-src`, failing the
build on an invalid receiver). It is not present in *this* backend repository
because it is a frontend concern. Emission stays disabled by default (no
receiver ⇒ no request), so no ingestion is claimed. The remaining follow-up
(not part of WS3) is **wiring the allowlisted events to their trigger call
sites** in the product UI (error boundaries, API-timeout handlers, wallet-connect
failure, deposit/create-agent flows) — the transport, allowlist, and CSP
contract are in place; the emission call sites are the deferred piece.

---

## 7. UNVERIFIED / deferred ledger

- **Worker-process scraped metrics** (agent_worker/reconciliation/
  source_refresh loops) -- logged via structured logging only; Prometheus
  scraping of the worker process is deferred -- **DEFERRED/UNVERIFIED**.
- **Prometheus multiprocess mode** (multi-worker API) -- explicitly not
  implemented; multi-worker startup is rejected in every environment
  instead -- **DEFERRED**.
- **External metrics scraper / Alertmanager / paging** -- alert rules
  validated locally only; no external delivery, evaluation, or production
  alerting exercised -- **UNVERIFIED**.
- **Live analytics ingestion** -- the frontend D6 transport/allowlist/CSP
  contract is implemented in `purp-app`, but emission stays disabled by
  default (no receiver ⇒ no request), and no receiver/ingestion is
  configured or exercised -- **UNVERIFIED/DISABLED**. The event-to-call-site
  wiring in the product UI is a deferred frontend follow-up.
- Carried from prior workstreams (unchanged): PostgreSQL migration
  execution -- UNVERIFIED; live `purp-admin` login -- UNVERIFIED;
  cross-platform OS keychain -- UNVERIFIED; CI runners -- UNVERIFIED;
  frontend under-review badge rendering -- deferred frontend follow-up;
  frontend operational-signal event-to-call-site wiring -- deferred
  frontend follow-up (see §6 above).
