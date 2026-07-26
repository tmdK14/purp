# Staging Environment Matrix

**Status:** DOCUMENTED (prepared on `prep/staging-validation`, based on approved
release-candidate head `68eef88`; backend code head `7710ac8`).

**Purpose.** Authoritative inventory of every environment/configuration variable
consumed by the backend API, the worker, and the frontend, with purpose, owning
service, required environments, and secret classification — so staging can be
provisioned from the hosting provider's encrypted secret manager without
inventing variable names or leaking values.

**Single source of truth.** The backend `Settings` class in
`apps/api/app/config.py` (Pydantic v2 `pydantic_settings`, `env_prefix="PURP_"`).
Where this document and older docs disagree, `config.py` at head `68eef88` wins.
Line numbers below reference that head.

> **This document contains variable NAMES, purposes, and classifications only.
> It MUST NOT contain any secret values.** Generate fresh staging-only secrets in
> the hosting provider's encrypted secret manager. Never place secret values in
> `.env` files committed to git, CI YAML, shell history, screenshots, chat, or
> application logs.

---

## 0. Classification legend

| Tag | Meaning |
|---|---|
| **SECRET** | High-value; store only in the encrypted secret manager; never logged, never in git, never exposed to the frontend. |
| **CONFIG** | Non-secret operational configuration; safe to record in deploy config / this matrix. |
| **Required** | Must be set (to a real, environment-appropriate value) for the environment to start/behave correctly. |
| **Optional** | Has a safe default; set only to override. |
| **Must-be-unset** | Must NOT be set in this environment (dev-only escape hatch or unimplemented feature). |

Environments: `development` / `staging` / `production`. Staging column is the one
that matters for this stage; production shown for parity.

---

## 1. Environment selector & fail-closed gates

| Variable | Class | dev | staging | production | Purpose (config.py) |
|---|---|---|---|---|---|
| `PURP_ENVIRONMENT` | CONFIG | Optional (`development`) | **Required** = `staging` | **Required** = `production` | Selects environment; drives every guard. Validated at construction (`_validate_environment` :481); never inferred. |
| `PURP_METRICS_TOKEN` | **SECRET** | Optional | **Required** (non-blank) | **Required** (non-blank) | Bearer token gating `/metrics`. `validate_metrics_config` (:625) fails startup if blank in staging/prod. |
| `PURP_METRICS_ALLOW_UNAUTHENTICATED_LOOPBACK` | CONFIG | Optional (`false`) | **Must-be-unset** | **Must-be-unset** | Dev-only loopback `/metrics` exemption. |
| `PURP_DATABASE_URL` | **SECRET** | Optional (`sqlite:///./purp.db`) | **Required** (real remote Postgres) | **Required** (real remote Postgres) | DB DSN. `validate_database_config` (:642) fails startup in staging/prod if SQLite scheme or loopback/unspecified host. Railway-injected `DATABASE_URL` is adopted when this is unset. |

**Fail-closed invariants (enforced in code, not just docs):**
- `validate_metrics_config` — `config.py:642` region — blank metrics token in staging/prod → startup error.
- `validate_database_config` — `config.py:642` — SQLite or loopback/unspecified DB host in staging/prod → startup error.
- `assert_single_process` — `app/v1/observability/process_guard.py:60` — any multi-worker indicator aborts startup in **every** environment.
- Called from `app/main.py` lifespan (metrics → database → single-process).

---

## 2. Database, Redis & backup

| Variable | Class | staging | Purpose |
|---|---|---|---|
| `PURP_DATABASE_URL` | **SECRET** | **Required** (real Postgres) | See §1. |
| `DATABASE_URL` (unprefixed, Railway-injected) | **SECRET** | Provider-managed | Adopted when `PURP_DATABASE_URL` unset. Do not set by hand if the provider injects it. |
| `PURP_RUNTIME_REDIS_URL` | **SECRET** | **Required** (separate remote Redis) | Distributed runtime rate-limit backend (`config.py:171`). May embed credentials. |
| `PURP_RUNTIME_REQUIRE_REDIS` | CONFIG | **Required** = `true` | Forbids silent per-process rate-limit fallback (`:172`). |
| `PURP_BACKUP_DIR` | CONFIG (contents sensitive) | Optional | pg_dump artifact directory; CLI (`purp-admin backup`) only (`:73`). |

---

## 3. Secrets — auth, admin, peppers

All **SECRET**; each must be **distinct per environment** (never reuse a future
production secret in staging).

| Variable | Class | staging | Purpose |
|---|---|---|---|
| `PURP_AGENT_KEY_PEPPER` | **SECRET** | **Required** | Runtime-credential hashing pepper (`:141`). |
| `PURP_AGENT_KEY_PEPPER_VERSION` | CONFIG | Optional (`1`) | Current pepper version. |
| `PURP_AGENT_KEY_PREVIOUS_PEPPERS_JSON` | **SECRET** | Optional (`{}`) | Prior peppers for rotation (≤8). |
| `PURP_ADMIN_SESSION_PEPPER` | **SECRET** | **Required** | Admin bearer-session pepper (separate from agent) (`:152`). |
| `PURP_ADMIN_SESSION_PEPPER_VERSION` | CONFIG | Optional (`1`) | Version. |
| `PURP_ADMIN_SESSION_PREVIOUS_PEPPERS_JSON` | **SECRET** | Optional (`{}`) | Rotation (≤8). |
| `PURP_ADMIN_ADDRESSES` | CONFIG | **Required** (staging admin wallets) | Admin-login allowlist, comma-separated `0x`+40 hex (`:151`). Empty ⇒ nobody can admin. |
| `PURP_ADMIN_TOKEN` | **SECRET** | Optional | Machine-admin token enabling `X-Admin-Token` job endpoints (`:112`). Unset ⇒ disabled. |
| `PURP_ADMIN_SESSION_TTL_MINUTES` | CONFIG | Optional (`15`) | Human-admin session TTL. |
| `PURP_ADMIN_CALLBACK_PATH` | CONFIG | Optional (`/purp-admin/callback`) | Loopback admin redirect path. |
| `PURP_ADMIN_LOGIN_REQUEST_TTL_SECONDS` | CONFIG | Optional (`300`) | Login-request TTL. |
| `PURP_ADMIN_EXCHANGE_CODE_TTL_SECONDS` | CONFIG | Optional (`60`) | Single-use exchange-code TTL. |
| `PURP_ADMIN_LOGIN_RATE_LIMIT_PER_MINUTE` | CONFIG | Optional (`10`) | Admin-login rate limit. |
| `PURP_AUTH_DOMAIN` | CONFIG | Optional (`purp.win`) | Wallet SIWE domain. Set to the staging domain if SIWE domain-binding is enforced. |
| `PURP_AUTH_NONCE_TTL_SECONDS` | CONFIG | Optional (`300`) | SIWE nonce TTL. |
| `PURP_AUTH_SESSION_TTL_HOURS` | CONFIG | Optional (`24`) | Wallet session TTL. |
| `PURP_MUTATION_RATE_LIMIT_PER_MINUTE` | CONFIG | Optional (`30`) | Per-principal mutation budget. |
| `PURP_MAX_REQUEST_BYTES` | CONFIG | Optional (`2097152`) | Global request-body cap. |

---

## 4. CORS & transport security

| Variable | Class | staging | Purpose |
|---|---|---|---|
| `PURP_CORS_ORIGINS` | CONFIG | **Required** = staging frontend origin ONLY | Exact allowed origins (`:464`). Default is localhost; must be narrowed to the staging frontend host. |
| `PURP_CORS_ORIGIN_REGEX` | CONFIG | Optional | Regex for prod origins (purp.win + Pages) (`:470`). Leave unset for staging unless a preview-host pattern is needed. |
| `PURP_SECURITY_HSTS_ENABLED` | CONFIG | **Required** = `true` once HTTPS-only | Emit HSTS (`:479`). Enable only after HTTPS is active. |

---

## 5. Execution / venue keys / proxy (must remain paper-only)

| Variable | Class | staging | Purpose |
|---|---|---|---|
| `PURP_EXECUTION_ENABLED` | CONFIG | **Must stay `false`** | Legacy live-exec opt-in (`:118`). |
| `PURP_EXECUTION_NETWORK` | CONFIG | Optional (`testnet`) | testnet/mainnet selector. |
| `PURP_EXECUTION_KEY_*` (e.g. `_PRIMARY`) | **SECRET** | **Must-be-unset** (staging) | Named venue signer keys; worker image only, live opt-in. Dynamic names, not `Settings` fields. |
| `PURP_HTTP_PROXY` | **SECRET** | Optional | Outbound collector proxy (may embed creds) (`:457`). |
| `PURP_PROXY_USERNAME` / `PURP_PROXY_PASSWORD` | **SECRET** | Optional | Proxy auth (`:458`–459). |

---

## 6. Release-control feature flags (staging invariants)

Field names carry an `_enabled` suffix in code. **Defaults are code-authoritative
at `68eef88`.** Begin staging with all sensitive features OFF, then enable paper
features one at a time during validation (see the provisioning checklist).

| Flag env var | Field:line | Code default | Required staging start |
|---|---|---|---|
| `PURP_RESTRICTED_LIVE_ENABLED` | `restricted_live_enabled` :357 | `False` | **false** (never enable this stage) |
| `PURP_PUBLIC_LIVE_ENABLED` | `public_live_enabled` :358 | `False` | **false** (never enable this stage) |
| `PURP_AGENT_LIVE_TRADING_ENABLED` | `agent_live_trading_enabled` :370 | `False` | **false** |
| `PURP_AGENT_NETWORK_ENABLED` | `agent_network_enabled` :385 | `False` | **false** (unless explicitly testing) |
| `PURP_EXECUTION_ENABLED` | `execution_enabled` :118 | `False` | **false** |
| `PURP_PAPER_TRADING_ENABLED` | `paper_trading_enabled` :342 | `True` | start `false`, enable during test 7 |
| `PURP_PAPER_DEPOSITS_ENABLED` | `paper_deposits_enabled` :344 | `False` | start `false`, enable during test 1 |
| `PURP_PAPER_WITHDRAWALS_ENABLED` | `paper_withdrawals_enabled` :345 | `False` | start `false`, enable during test 4 |
| `PURP_DEVELOPER_FEES_ENABLED` | `developer_fees_enabled` :346 | `False` | start `false` |

> **Doc-drift correction (recorded):** `PURP_AGENT_NETWORK_ENABLED` default is
> **`False`** in `config.py:385` (WS7 flipped it True→False). Older
> `docs/v1/deploy-config.md` and root `.env.example` still say `true`; those are
> **stale**. Use `false` for staging.

Other guarded live-agent knobs (all default OFF/limited; leave at defaults for
staging): `PURP_AGENT_LIVE_BETA_ADDRESSES` (`""`), `PURP_AGENT_SHADOW_MIN_DECISIONS`
(`20`), `PURP_AGENT_LIVE_MAX_ORDER_USD` (`250.0`), `PURP_AGENT_LIVE_VENUES`
(`hyperliquid`), `PURP_AGENT_LIVE_MAX_RECONCILIATION_AGE_SECONDS` (`900`),
`PURP_V1_FEE_SETTLEMENT_ENABLED` (`False`).

Product flags that stay ON (paper product surface): `PURP_AGENT_CREATION_ENABLED`,
`PURP_CUSTOM_AGENTS_ENABLED`, `PURP_TEMPLATE_AGENTS_ENABLED`,
`PURP_LAUNCHPAD_ENABLED`. Allowlist maps `PURP_FEATURE_FLAG_USER_ALLOWLISTS` /
`PURP_FEATURE_FLAG_AGENT_ALLOWLISTS` default `{}`.

---

## 7. Service-split flag (API vs worker)

| Variable | Class | API service | worker service | Purpose |
|---|---|---|---|---|
| `PURP_AGENT_WORKER_ENABLED` | CONFIG | **`false`** | **`true`** | Runs the agent worker loop (`:366`). Must be split per `railway.worker.toml`. |
| `PURP_AGENT_WORKER_INTERVAL_SECONDS` | CONFIG | — | Optional (`60`) | Worker loop cadence. |
| `PURP_AUTO_COLLECT` / `PURP_COLLECT_INTERVAL_SECONDS` | CONFIG | per role | per role | Background collection cadence (`:246`,`:248`). |

Both API and worker use the **same** `PURP_DATABASE_URL`, staging Redis, and
staging secrets. The worker must not expose an HTTP port unnecessarily.

---

## 8. LLM (optional)

| Variable | Class | staging | Purpose |
|---|---|---|---|
| `PURP_LLM_API_KEY` | **SECRET** | Optional | LLM provider key (`:329`). Set only if agent LLM features are exercised. |
| `PURP_LLM_MODEL` | CONFIG | Optional (`claude-opus-4-8`) | Model id. |
| `PURP_LLM_AGENT_BUDGET_USD` | CONFIG | Optional (`5.0`) | Per-agent budget. |

---

## 9. Frontend (`NEXT_PUBLIC_*`, build-time inlined)

| Variable | Class | staging | Purpose |
|---|---|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | CONFIG | **Required** = staging API HTTPS URL | Backend base URL for the browser. Inlined at build time; if unset it silently falls back to localhost. |
| `NEXT_PUBLIC_ANALYTICS_ENDPOINT` | CONFIG | **Must-be-unset** unless a receiver is provisioned + approved | Analytics beacon receiver. Unset ⇒ no network. Must appear in the CSP `connect-src` allowlist if set. |
| `NODE_VERSION` / `PYTHON_VERSION` | CONFIG | Provider build pin | Toolchain versions. |

> The committed `out/_headers` CSP `connect-src` is generated at build time from
> the API origin. For staging it must be built with the **staging** API URL so the
> CSP allows only the staging API (the release-candidate artifact currently points
> at the production Railway origin — a known staging-build requirement, not a defect).

---

## 10. Non-`PURP_` environment controls (special cases)

| Variable | Purpose | Staging requirement |
|---|---|---|
| `WEB_CONCURRENCY` / `UVICORN_WORKERS` / `GUNICORN_CMD_ARGS` (`--workers`) | Server worker count | Effectively single-worker / unset (multi-worker aborts startup by design — WS3 rejects unsupported multiprocess Prometheus metrics). |
| `PURP_METRICS_MULTIPROC` | Prometheus multiprocess flag | **Must-be-unset** (feature not implemented; any truthy value aborts). |
| `DATABASE_URL` / `PORT` (provider-injected) | Managed DSN / bind port | Provider-managed; do not override by hand. |

---

## 11. Provisioning notes

1. Generate **fresh staging-only** values for every SECRET row; do not reuse
   future production secrets.
2. Store all SECRETs in the hosting provider's encrypted secret manager.
3. Set `PURP_ENVIRONMENT=staging` first — it activates the fail-closed guards.
4. Point `PURP_CORS_ORIGINS` and `NEXT_PUBLIC_API_BASE_URL` at the stable staging
   hostnames (see the provisioning checklist).
5. Keep all live-execution and financial-enable flags OFF at first boot; enable
   paper flags one at a time per the checklist.
