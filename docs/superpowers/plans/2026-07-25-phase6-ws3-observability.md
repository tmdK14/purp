# Phase 6 WS3 — Observability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Add structured JSON logging, a token-gated Prometheus `/metrics` endpoint with a low-cardinality metric catalog, background-job instrumentation, committed alert rules, and privacy-safe frontend operational signals — all locally verified, nothing wired to an external scraper/pager.

**Architecture:** Single-process FastAPI API exposes an in-process Prometheus registry at `/metrics`; a structured JSON logger (contextvar request-id + redaction) replaces operational `print()`s; instrumentation is additive at existing event sites. The separate worker process is logged-only (no scrape). Frontend gains a fixed allowlist of redacted operational events, disabled by default.

**Tech Stack:** Python 3.11+, FastAPI, `prometheus_client` (new dep), stdlib `logging` (JSON), pytest; Next.js 14, Vitest (frontend).

## Global Constraints

Copied verbatim from the approved spec (`docs/superpowers/specs/2026-07-25-phase6-ws3-observability-design.md`). Every task implicitly includes these.

- **Scope:** local build + verify, no deploy. Nothing pushed/published/deployed/merged/tagged. No external scraper/Alertmanager/pager exercised.
- **Bounded verification:** focused tests per task; **one** backend full suite at workstream end; no full suite while a Critical/Important finding is open; one whole-workstream review before freeze.
- **Evidence categories:** IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED.
- **Base head:** backend `purp` @ `191ab93` (branch `codex/v2-runtime-sdk-impl`); frontend `purp-app` @ `3f1a5d3` (branch `codex/v2-developer-onboarding`). Worktrees under `.worktrees/phase2/`.
- **Backend tests:** from `apps/api`, `python -m pytest -q <path>`. **Config:** `Settings(BaseSettings)`, `env_prefix="PURP_"`, `extra="ignore"`; secret-style fields are `str = ""`.
- **Environment (D1):** `PURP_ENVIRONMENT` ∈ {development, staging, production}, default development, **validated at startup (invalid ⇒ startup fails)**, **never inferred**. staging/production **require** non-empty `PURP_METRICS_TOKEN` (else startup fails). Metrics header: `X-Metrics-Token`, `hmac.compare_digest`, non-revealing denial. Unauthenticated exemption ONLY when development AND `PURP_METRICS_ALLOW_UNAUTHENTICATED_LOOPBACK` enabled AND client loopback. `/metrics` is `include_in_schema=False`.
- **Process model (D2):** single-process API; **multi-worker startup MUST FAIL in EVERY environment** (guard aborts on a multi-worker indicator); no `prometheus_client` multiprocess mode; worker process is logged-only; API `/metrics` must not imply worker-process observations.
- **Logging (D3):** JSON per line to stdout; canonical fields `timestamp`(UTC RFC3339-ms `Z`)/`environment`/`service`/`severity`/`event`/`message`; correlation-only fields `request_id`/`principal_type`/`endpoint_group`/`job`/`result`/`error_code`. **NO wallet-derived identity** — no full/truncated/hashed wallet, no `user_id`/`wallet`/`address`/`actor_id` identity field. Internal numeric ids only in narrowly-scoped logs, after redaction. Redaction before serialization; no raw request/response bodies.
- **Cardinality (D4):** prohibited-as-labels: wallet/user/agent/vault/deployment/request/order/fill/transaction/session/idempotency ids. Finite label sets: `endpoint_group`, `status_class`, `error_code`, `execution_mode`, `job`, `result`, `principal_type`, `kind`, `scope`, `op`, `rule` (per spec §D4). Automated cardinality + secret/id-leak tests.
- **Risk histogram (D4/AC5b):** `purp_risk_rule_duration_seconds{rule}` real histogram at the observation point, buckets `[0.001,0.005,0.01,0.025,0.05,0.1,0.25,0.5,1.0,2.5]`, bounded `rule`→`unknown`, API-process only.
- **Alerts (D5):** committed `apps/api/observability/alerts/*.rules.yml`, locally syntax-validated, honest "no external delivery."
- **Frontend (D6):** fixed event allowlist + bounded props (no wallet/balances/positions/tx-hashes/prompts/amounts/tokens/**free-form error text**); emission disabled by default (no endpoint ⇒ no request; no ingestion claimed); `generate-headers.mjs` adds a **parsed/validated** analytics origin to CSP `connect-src` only when configured; invalid config fails build or disables safely; tests prove default build has no analytics origin + no transmission.

---

## File structure

**Backend (`purp/apps/api/app`)**
- `config.py` — add `environment` (validated), `metrics_token`, `metrics_allow_unauthenticated_loopback`.
- Create `v1/observability/__init__.py`, `v1/observability/logging.py` (JSON logger + contextvar + severity), `v1/observability/metrics.py` (registry + catalog + helpers), `v1/observability/instrumentation.py` (event helpers), `v1/observability/process_guard.py` (multi-worker guard).
- `main.py` — install logging in lifespan; request-id/metrics HTTP middleware; register `/metrics` route (`include_in_schema=False`); call the multi-worker guard at startup; replace operational `print()`s.
- `start_worker.py` + `jobs/*` — install worker logging; replace worker `print()`s.
- Instrument event sites: `services/auth.py`, `v1/admin_auth.py`, `v1/rate_limit.py`, `v1/runtime_routes.py`, `jobs/runtime_health.py`, `v1/risk/engine.py` (+ per-rule histogram at the rule execution site in `v1/risk/rules.py`/engine), `v1/execution/paper.py`, `v1/vaults/{nav,deposits,withdrawals,invariants}.py`, `services/reconciliation.py`, `v1/sse.py`, `database.py`, the `main.py` job loops.
- `requirements.txt` — add `prometheus_client` (pinned floor).
- Create `apps/api/observability/alerts/*.rules.yml` + a local rule-syntax validator (test).
- Create `docs/v1/observability.md`, `docs/v1/alerts.md`, `docs/v1/phase6-ws3-verification.md`.
- Tests: `tests/test_observability_config.py`, `test_observability_logging.py`, `test_metrics_endpoint.py`, `test_metrics_cardinality.py`, `test_alert_rules.py`, `test_process_guard.py`, plus instrumentation assertions.

**Frontend (`purp-app`)**
- `lib/analytics.ts` — operational event allowlist + bounded props + extended redaction.
- `scripts/generate-headers.mjs` — parse/validate analytics origin into CSP when configured; fail/disable safely otherwise.
- Tests: `test/analytics.test.ts`, `test/generate-headers.test.ts` (extend).

---

## Task 1: Environment + metrics-token config + startup guards

**Files:** Modify `config.py`; Create `v1/observability/process_guard.py`; Modify `main.py` (call guards in lifespan); Test `tests/test_observability_config.py`, `tests/test_process_guard.py`.

**Interfaces — Produces:**
- `settings.environment: str` (validated ∈ {development,staging,production}); a `@model_validator` raises on invalid.
- `settings.metrics_token: str = ""`, `settings.metrics_allow_unauthenticated_loopback: bool = False`.
- `validate_metrics_config(settings) -> None` — raises at startup if `environment ∈ {staging,production}` and `metrics_token == ""`.
- `assert_single_process() -> None` (`process_guard.py`) — raises `RuntimeError` (aborting startup) in EVERY environment if a multi-worker indicator is present (`WEB_CONCURRENCY` int >1, `GUNICORN_CMD_ARGS` containing `--workers`/`-w` >1, or `UVICORN_WORKERS`/`--workers` >1, or `PURP_METRICS_MULTIPROC` set truthy — the not-yet-implemented opt-in).

- [ ] **Step 1: Write failing tests**
```python
# test_observability_config.py
def test_invalid_environment_fails_startup(monkeypatch):
    monkeypatch.setenv("PURP_ENVIRONMENT", "prod")  # not an allowed value
    with pytest.raises(Exception):
        Settings()

def test_staging_requires_metrics_token(monkeypatch):
    s = Settings(environment="staging", metrics_token="")
    with pytest.raises(Exception):
        validate_metrics_config(s)

def test_development_default_and_token_optional():
    s = Settings()
    assert s.environment == "development"
    validate_metrics_config(s)  # no raise

# test_process_guard.py
@pytest.mark.parametrize("env,val", [("WEB_CONCURRENCY","2"),("UVICORN_WORKERS","4"),("PURP_METRICS_MULTIPROC","1")])
def test_multi_worker_indicator_aborts_startup_every_environment(monkeypatch, env, val):
    for e in ("development","staging","production"):
        monkeypatch.setenv("PURP_ENVIRONMENT", e); monkeypatch.setenv(env, val)
        with pytest.raises(RuntimeError):
            assert_single_process()

def test_single_process_ok():
    assert_single_process() is None
```
- [ ] **Step 2: Run → RED.** `cd apps/api && python -m pytest -q app/tests/test_observability_config.py app/tests/test_process_guard.py`
- [ ] **Step 3: Implement** the settings (validator), `validate_metrics_config`, `assert_single_process`; call both in `main.py` lifespan startup (before serving). Follow the `admin_token` field style.
- [ ] **Step 4: Run → GREEN.** Focused files only.
- [ ] **Step 5: Commit** `feat(ws3): environment + metrics-token config, startup fail-closed + multi-worker guard`.

---

## Task 2: Structured JSON logging

**Files:** Create `v1/observability/logging.py`; Modify `main.py` (install in lifespan + request-id middleware) and `start_worker.py`; replace operational `print()`s in `main.py` loops, `jobs/*`, `config.py`, `database.py`, `v1/readiness.py`; Test `tests/test_observability_logging.py`.

**Interfaces — Produces:**
- `configure_logging(*, service: str, environment: str) -> None` — installs a JSON formatter on the root logger to stdout.
- `get_logger(name) -> logging.Logger`.
- `log_event(logger, severity, event, message, **fields)` — builds a record with canonical + allowed correlation fields, runs `message` + `fields` through `redact_secrets`, drops any wallet-shaped value, serializes JSON.
- `REQUEST_ID: ContextVar[str|None]` set by a middleware in `main.py` from `errors.py::request_id`.

- [ ] **Step 1: Write failing tests**
```python
def test_log_record_is_json_with_canonical_fields(capsys):
    configure_logging(service="purp-api", environment="development")
    log_event(get_logger("t"), "INFO", "job.collect.completed", "ok", job="collect", result="success")
    rec = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rec["event"] == "job.collect.completed" and rec["severity"] == "INFO"
    assert rec["service"] == "purp-api" and rec["environment"] == "development"
    assert rec["timestamp"].endswith("Z")
    assert set(rec) & {"user_id","wallet","address","actor_id"} == set()  # never present

def test_secret_and_wallet_values_are_redacted(capsys):
    configure_logging(service="purp-api", environment="development")
    log_event(get_logger("t"),"INFO","x","m", context={"tok":"purp_live_abc","addr":"0x"+"a"*40})
    out = capsys.readouterr().out
    assert "purp_live_abc" not in out and "0x"+"a"*40 not in out

def test_request_id_propagates(capsys): ...  # set REQUEST_ID, emit, assert request_id present
def test_no_raw_body_field(): ...  # log_event drops/【bounds】 a 'body' arg
```
- [ ] **Step 2: Run → RED.**
- [ ] **Step 3: Implement** the JSON formatter + `log_event` (UTC RFC3339-ms `Z`, severity map, redaction via `redact_secrets`, wallet-shape strip, bounded context via `redact_bounded_details`). Install in `main.py`/`start_worker.py`. Replace the operational `print()`s with `log_event` (job loops → `job.<name>.<result>` events; config/db warnings → appropriate severity). Do NOT touch test-only prints.
- [ ] **Step 4: Run → GREEN** (focused) + `-k "collect or janitor or reconcile"` to confirm loops still run.
- [ ] **Step 5: Commit** `feat(ws3): structured JSON logging + request-id contextvar; replace operational prints`.

---

## Task 3: Metrics registry + catalog + HTTP middleware + risk histogram

**Files:** `requirements.txt` (+`prometheus_client`); Create `v1/observability/metrics.py`; Modify `main.py` (HTTP metrics middleware) and the risk rule-execution site; Test `tests/test_metrics_registry.py`.

**Interfaces — Produces:**
- A module-level `REGISTRY` + the metric objects from the spec §3 catalog (counters/gauges/histograms) with the D4 bounded labels ONLY.
- `endpoint_group_for(request) -> str` (bounded set), `status_class_for(code) -> str`.
- `observe_risk_rule(rule: str, seconds: float)` — `rule` normalized against the static catalog → `unknown`; observes the histogram (buckets per spec).
- HTTP middleware in `main.py` incrementing `purp_http_requests_total{endpoint_group,status_class,error_code}` + observing `purp_http_request_duration_seconds{endpoint_group}`.

- [ ] **Step 1: Write failing tests** — metric objects exist with the exact names + only-bounded labels; `endpoint_group_for` maps sample routes to the bounded set; `observe_risk_rule("unknown_made_up")` records under `rule="unknown"`; the HTTP middleware increments the counter with a `status_class`/`endpoint_group` (no path/id label).
- [ ] **Step 2: Run → RED.**
- [ ] **Step 3: Implement** — add `prometheus_client`; build the catalog; wire the HTTP middleware; add `observe_risk_rule` and call it at the actual per-rule execution site (wrap each rule evaluation timing in `v1/risk/engine.py`/`rules.py`) with the bounded `rule` name — API-process path only. Do NOT convert `metrics_timing.snapshot()`.
- [ ] **Step 4: Run → GREEN** (focused) + `-k "risk or engine"`.
- [ ] **Step 5: Commit** `feat(ws3): prometheus metric catalog + HTTP middleware + risk-rule histogram`.

---

## Task 4: Event instrumentation at the countable sites

**Files:** Modify the event sites (auth/admin-auth/rate-limit/runtime/heartbeat/intent/execution/nav/deposit/withdrawal/invariant/reconciliation/sse/db/job loops); Test `tests/test_metrics_events.py`.

- [ ] **Step 1: Write failing tests** asserting each metric family increments at its site: an auth failure → `purp_auth_failures_total{kind}`; a rate-limit 429 → `purp_rate_limit_rejections_total{scope}`; a rejected intent → `purp_intents_total{result="rejected"}` + `purp_intent_rejections_total{error_code}`; a paper fill → `purp_paper_fills_total`; `NAV_UNAVAILABLE` → `purp_nav_unavailable_total`; a deposit → `purp_deposits_total{result}`; an invariant failure → `purp_accounting_invariant_failures_total`; a reconciliation mismatch → `purp_reconciliation_mismatch_total`; a job run → `purp_job_runs_total{job,result}` + `purp_job_duration_seconds{job}` + `purp_job_last_success_timestamp{job}`; SSE connect/disconnect → `purp_sse_connections`. Use the recon's file:line anchors.
- [ ] **Step 2: Run → RED.**
- [ ] **Step 3: Implement** minimal instrumentation calls at each site (increment/observe/set). Keep additive; no behavior change. Worker-only loops get structured logs, not API-registry counters.
- [ ] **Step 4: Run → GREEN** (focused) + targeted regressions per touched area.
- [ ] **Step 5: Commit** `feat(ws3): instrument runtime/execution/vault/job/auth event metrics`.

---

## Task 5: `/metrics` route (token-gated, dev-loopback exemption, out of OpenAPI)

**Files:** Modify `main.py` (route); Test `tests/test_metrics_endpoint.py`.

**Interfaces — Produces:** `GET /metrics` — returns `prometheus_client.generate_latest(REGISTRY)` with the prometheus content-type; `include_in_schema=False`; auth per D1.

- [ ] **Step 1: Write failing tests:**
```python
def test_metrics_excluded_from_openapi(): assert "/metrics" not in json.load(open("openapi/openapi.json"))["paths"]
def test_valid_token_serves_metrics(client): 200 + "purp_http_requests_total" in body with X-Metrics-Token
def test_missing_and_wrong_token_denied_nonrevealing(client): identical generic 401/403 body
def test_dev_loopback_exemption(client): development + allow flag + loopback → 200 without token
def test_dev_exemption_requires_all_three(client): missing any of {development, flag, loopback} → token required
def test_staging_always_requires_token(client): staging + loopback → still requires token
```
- [ ] **Step 2: Run → RED.**
- [ ] **Step 3: Implement** the route + auth dependency (`hmac.compare_digest`, loopback detection via `client_ip_of`/`request.client`, the three-part exemption). Regenerate `openapi/openapi.json` and confirm `/metrics` is absent (`include_in_schema=False`).
- [ ] **Step 4: Run → GREEN** + `python scripts/export_openapi.py --check`.
- [ ] **Step 5: Commit** `feat(ws3): token-gated /metrics endpoint (dev-loopback exemption, out of OpenAPI)`.

---

## Task 6: Cardinality + secret/id-leak enforcement tests (D4)

**Files:** Test `tests/test_metrics_cardinality.py`.

- [ ] **Step 1: Write the tests:**
```python
_ALLOWED = { "endpoint_group": {...}, "status_class": {...}, "error_code": None, ... }  # per spec D4
def test_no_prohibited_id_labels():
    for metric in REGISTRY.collect():
        for name in metric.samples[0].labels if metric.samples else []:
            assert name not in {"wallet","user","agent","vault","deployment","request","order","fill","transaction","session","idempotency","user_id","agent_id","vault_id"}
def test_all_label_values_within_bounded_sets(): exercise the app, then assert every observed label value ∈ its finite set (skip error_code=free enum, rule=catalog∪unknown)
def test_no_secret_or_id_shaped_metric_or_label(): regex-assert no sample name/label value matches id-shaped or secret-shaped patterns
```
- [ ] **Step 2: Run → RED** (if any metric violates — fix the metric, not the test).
- [ ] **Step 3: Implement/adjust** any metric whose labels violate; keep the test as the standing guard.
- [ ] **Step 4: Run → GREEN.**
- [ ] **Step 5: Commit** `test(ws3): cardinality budget + secret/id-leak enforcement`.

---

## Task 7: Alert rules + local validation + docs

**Files:** Create `apps/api/observability/alerts/purp.rules.yml`; Create `docs/v1/alerts.md`; Test `tests/test_alert_rules.py`.

- [ ] **Step 1: Write the rules** (the 9 alerts from spec §D5) with exact PromQL against the real metric names, `for:`, `labels.severity`, `annotations.summary` + `runbook_url` (→ `docs/v1/*` runbooks), split `ElevatedApi5xx` into warning + critical rule blocks. Dedup grouping by `alertname` + a bounded label.
- [ ] **Step 2: Write `test_alert_rules.py`** — validates the YAML with `promtool check rules` **if available on PATH**, else a committed structural validator (valid YAML; each rule has `alert`, `expr`, `labels.severity ∈ {warning,critical}`, `annotations.runbook_url`; every metric name referenced exists in the metric catalog module). Run → confirm.
- [ ] **Step 3: Write `docs/v1/alerts.md`** — the threshold/`for:`/dedup table + the honest status sentence ("rules validated locally; no external scraper/alert-delivery/pager exercised").
- [ ] **Step 4: Run → GREEN.**
- [ ] **Step 5: Commit** `feat(ws3): committed prometheus alert rules + local validation + docs`.

---

## Task 8: Frontend operational signals + CSP origin (purp-app)

**Files (frontend):** `lib/analytics.ts`; `scripts/generate-headers.mjs`; Test `test/analytics.test.ts`, `test/generate-headers.test.ts`.

- [ ] **Step 1: Write failing tests:**
```
- default build (NEXT_PUBLIC_ANALYTICS_ENDPOINT unset): out/_headers connect-src has NO analytics origin; trackEvent makes NO sendBeacon/fetch.
- configured valid endpoint: exactly its parsed origin (scheme+host+port) appears in connect-src; a path/wildcard/invalid URL is rejected (build fails or emission disabled) — never malformed CSP.
- operational events: only allowlisted names accepted; unknown property keys rejected; a wallet-address/amount/token/free-form-error value is redacted/stripped.
```
- [ ] **Step 2: Run → RED.**
- [ ] **Step 3: Implement** — add the 5 operational events to the allowlist with bounded enumerated props; extend `redactAnalyticsValue` (strip amount-shaped + address-shaped; reject unknown keys; no free-form error text). In `generate-headers.mjs`, parse+validate `NEXT_PUBLIC_ANALYTICS_ENDPOINT` into an exact origin and add to `connect-src` only when valid; on invalid, fail the build (or disable) — never emit malformed CSP.
- [ ] **Step 4: Run → GREEN** — `npm test` (focused) + `npm run build` (default: assert `out/_headers` has no analytics origin).
- [ ] **Step 5: Commit** `feat(ws3): frontend operational signals (disabled-by-default) + validated CSP analytics origin`.

---

## Task 9: Docs + WS3 closeout

**Files:** Create `docs/v1/observability.md`, `docs/v1/phase6-ws3-verification.md`; regenerate + check OpenAPI; run the single full backend suite.

- [ ] **Step 1: `docs/v1/observability.md`** — the logging contract, metric catalog, cardinality budget, process-model constraint (single-process; multi-worker fails; worker logged-only), `/metrics` auth, and the required honest evidence sentence.
- [ ] **Step 2: Contract checks** — `python scripts/export_openapi.py --check` (confirm `/metrics` absent); `cd ../purp-app && npm run api:check`.
- [ ] **Step 3 (only when zero Critical/Important open): the single full backend suite** — `cd apps/api && python -m pytest -q`; record the exact observed counts from one complete run (do not infer).
- [ ] **Step 4: `docs/v1/phase6-ws3-verification.md`** — per-task evidence by category; the full-suite counts; the honest "no external scraper/alert-delivery/pager exercised" statement; the UNVERIFIED ledger (worker scraping, multiprocess mode, external delivery, live ingestion; + carried PostgreSQL/live-login/keychain/CI/badge).
- [ ] **Step 5: Commit** `docs(ws3): observability reference + WS3 verification evidence`.

---

## Self-review (planner)

**Spec coverage:** D1 env/token/exemption → Task 1,5 ✓ · D2 process model/guard → Task 1 ✓ · D3 logging → Task 2 ✓ · D4 cardinality + risk histogram → Task 3,6 ✓ · D5 alerts → Task 7 ✓ · D6 frontend → Task 8 ✓ · job instrumentation → Task 4 ✓ · acceptance §5 (incl. 5b risk histogram, AC2 every-environment) → Tasks 1,3,6 ✓ · one full suite + verification → Task 9 ✓.
**Placeholders:** metric emission sites reference the recon's file:line anchors; PromQL is finalized in Task 7 against the real catalog names (all of which Task 3 defines) — not a placeholder. Two verify-first points (exact risk-rule execution site in Task 3; `promtool` availability in Task 7) are marked explicitly.
**Type consistency:** `configure_logging`/`log_event`/`REQUEST_ID`, `observe_risk_rule`, `endpoint_group_for`/`status_class_for`, `validate_metrics_config`/`assert_single_process`, and every `purp_*` metric name are used consistently across tasks and match the spec catalog + alert table.
