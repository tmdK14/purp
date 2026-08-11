# Phase 6 WS5 -- Deploy Config & Environment-Separation Parity

This document is the operator-facing reference for how the Purp backend
(`apps/api`) is deployed and how development, staging, and production are kept
separate. It is written against `apps/api/app/config.py` (the `Settings` class,
`validate_metrics_config`, and the new `validate_database_config`),
`apps/api/app/main.py` (the startup validator order), the deploy manifests
(`apps/api/railway.toml`, `apps/api/railway.worker.toml`, `apps/api/Dockerfile`,
`apps/api/Dockerfile.worker`, repo-root `render.yaml`), and the WS5 design spec
`docs/superpowers/specs/2026-07-26-phase6-ws5-deploy-ci-design.md`.

## Honest evidence sentence

This is **LOCAL BUILD + VERIFY, NO DEPLOY**. The startup config guards
(`validate_metrics_config`, `validate_database_config`) and the environment
matrix below are IMPLEMENTED and LOCALLY EXECUTED (unit tests). Actual Railway /
Render / Cloudflare deployment, DNS, TLS termination, and real secret
provisioning are **UNVERIFIED**. No real credentials appear in this document.

---

## 1. Deployment topology

### Production target: Railway (Docker)

Production is **Railway**, running two separate Docker services from the same
repo, both with Root Directory `apps/api`:

- **API service** -- built from `apps/api/Dockerfile`
  (`apps/api/railway.toml`, `builder = "DOCKERFILE"`, `dockerfilePath =
  "Dockerfile"`). It serves HTTP; its `CMD` is `python start.py`, which launches
  `uvicorn app.main:app`. The API image deliberately does **not** install the
  venue signer SDKs -- an image without them cannot sign a venue order even if
  every flag were flipped on.
- **Worker service** -- built from `apps/api/Dockerfile.worker`
  (`apps/api/railway.worker.toml`, `dockerfilePath = "Dockerfile.worker"`,
  `numReplicas = 1`). Its `CMD` is `python start_worker.py`. It serves **no
  HTTP** -- do not attach a domain or a healthcheck path to it. This is the only
  image that carries the venue signer SDKs (installed via
  `requirements-execution.txt`), so an API compromise cannot reach venue keys.

Both services point at the **same** `PURP_DATABASE_URL`. Railway's Postgres
plugin injects an unprefixed `DATABASE_URL`; when `PURP_DATABASE_URL` is unset,
`_resolve_database_url` adopts that injected value automatically.

### Migrations run on API boot, API only

Schema migrations run **at API boot**: `app.main`'s lifespan calls
`init_db()` (`app/database.py:init_db` -> `migrate()`), which applies the
Alembic revisions shipped in the image (`alembic.ini` + `alembic/` are copied
into both Dockerfiles). The **worker never migrates**: `start_worker.py` calls
`wait_for_database()`, which only issues `SELECT 1` until the DB answers and then
starts its loops. This is deliberate -- two processes racing to apply the same
revision is precisely the half-applied state the migration doctor exists to
recover from, so exactly one process (the API) owns schema.

### Secondary/experimental target: Render (NOT authoritative)

Repo-root `render.yaml` is a **secondary, experimental** target on Render's free
tier. Its SQLite storage is **ephemeral** (it resets on redeploy/sleep) and the
service sleeps after ~15 min idle. It is explicitly **NOT the
accounting-authoritative production**: accounting state on an ephemeral SQLite
file would vanish on the next deploy. Treat `render.yaml` as a demo/preview
surface only.

### Frontend deploys separately

The frontend is not part of this service. It deploys separately as a static
export to **Cloudflare Pages** from the `purp-app` repository. The backend only
needs its origins allowed by CORS (see the matrix). The default
`cors_origin_regex` already matches `purp.win` and its subdomains plus the
`purp-win.pages.dev` / `purp-app.pages.dev` Pages projects and their preview
subdomains, so production origins work even if `PURP_CORS_ORIGINS` is never set.

---

## 2. `PURP_*` environment matrix

All variables use the `PURP_` env prefix (`Settings.model_config`,
`env_prefix="PURP_"`). Cells are marked **Required**, **Optional**, or
**Must-be-unset**. "Optional" means the `config.py` default is safe to keep;
override only when the deployment needs to. Defaults quoted are the literal
`config.py` values.

| Variable | development | staging | production | Notes |
|---|---|---|---|---|
| `PURP_ENVIRONMENT` | Optional (default `development`) | **Required** (`staging`) | **Required** (`production`) | Validated by `_validate_environment` to exactly one of `development`/`staging`/`production`; any other value (e.g. `prod`, `local`) fails `Settings()` construction. Gates the two fail-closed guards below. Never inferred from hostnames or DB URLs. |
| `PURP_DATABASE_URL` | Optional (default `sqlite:///./purp.db`) | **Required** (real remote Postgres) | **Required** (real remote Postgres) | Enforced by `validate_database_config`: in staging/production a SQLite scheme or a loopback host (`localhost`/`127.0.0.1`/`::1`) is rejected at startup. On Railway an unprefixed `DATABASE_URL` is adopted when this is unset. `postgres://` is normalized to `postgresql://`. |
| `PURP_METRICS_TOKEN` | Optional (default `""`) | **Required** | **Required** | Enforced by `validate_metrics_config`: a blank token in staging/production fails startup. Bearer token for `GET /metrics` (`X-Metrics-Token`). |
| `PURP_METRICS_ALLOW_UNAUTHENTICATED_LOOPBACK` | Optional (default `false`) | **Must-be-unset** (ignored) | **Must-be-unset** (ignored) | Dev-only convenience. The request-time exemption only applies when `environment == "development"` AND this is true AND the direct peer is loopback; it has no effect in staging/production. |
| `PURP_AGENT_KEY_PEPPER` | Optional (default `""`) | **Required** | **Required** | Deployment secret for runtime-credential hashing; no committed default. Must differ between staging and production. |
| `PURP_ADMIN_SESSION_PEPPER` | Optional (default `""`) | **Required** | **Required** | Separate secret from `agent_key_pepper` (a human bearer session and an agent runtime credential must not share hashing material). Must differ between staging and production. |
| `PURP_ADMIN_TOKEN` | Optional (default `""`) | Optional | Optional | Enables the admin-only blocking `/jobs/collect-once` endpoint via `X-Admin-Token`; unset = endpoint disabled. |
| `PURP_ADMIN_ADDRESSES` | Optional (default `""` = nobody) | **Required** (per-env allowlist) | **Required** (per-env allowlist) | Comma-separated `0x…40hex` login allowlist (`admin_address_list`). Empty admits nobody; a malformed entry raises (fails closed). Production and staging must use distinct allowlists. |
| `PURP_CORS_ORIGINS` | Optional (default `http://localhost:3000,http://127.0.0.1:3000`) | Optional | Optional | Exact-match origins. Production origins are already covered by `cors_origin_regex`, so this often need not be set on the host. |
| `PURP_CORS_ORIGIN_REGEX` | Optional (default matches `purp.win` + Pages projects) | Optional | Optional | Regex allow for production origins. Override only if serving from a different domain. |
| `PURP_RUNTIME_REDIS_URL` | Optional (default `redis://localhost:6379/0`) | **Required** (separate remote Redis) | **Required** (separate remote Redis) | Backs distributed runtime rate limiting. Staging and production must use separate Redis instances. |
| `PURP_RUNTIME_REQUIRE_REDIS` | Optional (default `false`) | **Required `true`** | **Required `true`** | When true, a multi-process runtime deployment must not silently fall back to per-process limits. Local dev stays usable without Redis. |
| `PURP_AGENT_WORKER_ENABLED` | Optional (default `true`) | **Required** (`false` on API service, `true` on worker service) | **Required** (`false` on API service, `true` on worker service) | Set `false` on the API service and `true` on the worker so the agent loops run in the worker only. Both claiming is safe on Postgres (`FOR UPDATE SKIP LOCKED`) but duplicates work. |
| `PURP_ENABLED_VENUES` | Optional (default `bybit,hyperliquid,dydx,aster,lighter,variational,trade-xyz,coinbase-intl,bitget,kraken-futures`) | Optional | Optional | Comma-separated connector slugs. If set in the host env (e.g. Railway) it overrides the default -- update it there too. `render.yaml` sets `binance,bybit`. |
| `PURP_SECURITY_HSTS_ENABLED` | Optional (default `false`) | **Required `true`** (once HTTPS-only) | **Required `true`** (once HTTPS-only) | Sends HSTS. Only valid once TLS is terminated in front of the API; must stay false for local/plain-HTTP. |
| `PURP_LLM_API_KEY` | Optional (default `""`) | Optional | Optional | Launchpad model provider. Unset = deterministic template fallback (no failure), so create->test stays exercisable without a key. |
| `PURP_HTTP_PROXY` / `PURP_PROXY_USERNAME` / `PURP_PROXY_PASSWORD` | Optional (default `""`) | Optional | Optional | Outbound proxy for collectors when the host IP is blocked by exchanges. Empty = direct. Prefer scheme+host+port in `PURP_HTTP_PROXY` plus username/password (credentials are URL-encoded for you). |

Feature-release flags (`PURP_RESTRICTED_LIVE_ENABLED`, etc.) are covered in
`docs/v1/feature-flags.md` and summarized in section 5 below.

---

## 3. Isolation guarantees

Staging and production are fully separate environments. They MUST NOT share:

- **Databases** -- separate `PURP_DATABASE_URL`, each a distinct persistent
  remote Postgres. Staging must never point at the production database.
- **Redis** -- separate `PURP_RUNTIME_REDIS_URL` instances.
- **Key peppers** -- separate `PURP_AGENT_KEY_PEPPER` and
  `PURP_ADMIN_SESSION_PEPPER` per environment. The two pepper families are also
  separate from each other, so rotating one never silently affects the other.
- **Admin allowlists and tokens** -- separate `PURP_ADMIN_ADDRESSES` and
  `PURP_ADMIN_TOKEN`.

**Binding rule: staging must NEVER hold production credentials.** A staging
service configured with any production secret (DB URL, pepper, admin token,
metrics token) is a misconfiguration.

Two of these invariants are enforced at startup rather than left to convention:

- `validate_metrics_config(settings)` -- fails the boot if staging/production
  runs with a blank metrics token.
- `validate_database_config(settings)` -- fails the boot if staging/production
  resolves to an ephemeral/local database.

### Runtime-credential (Agent Kit key) configuration

Issuing and verifying Agent Kit runtime credentials requires a versioned
credential pepper. Variables (names only; never commit values):

- `PURP_AGENT_KEY_PEPPER` -- the **current** pepper. Required for credential
  issuance; when it is blank, `POST /v1/agents/{id}/keys` fails closed with
  `503 "Credential pepper is unavailable"`.
- `PURP_AGENT_KEY_PEPPER_VERSION` -- integer identifying the current credential
  hashing generation (default `1`). Stored on every issued key so verification
  selects the matching pepper.
- `PURP_AGENT_KEY_PREVIOUS_PEPPERS_JSON` -- a bounded (`<= 8`) JSON object of
  `{"<version>": "<secret>"}` supporting controlled rotation, so keys hashed
  under a prior version keep verifying after the current pepper is rotated.

Services that share a credential database MUST share the same active pepper
version and value; a service missing it can neither issue nor verify those keys.

This configuration is guarded at readiness by `runtime_credential_config_status`
and the fail-closed **`GET /health/credentials`** endpoint (see section 4): a
missing current pepper, a malformed previous-pepper map, or a configured version
with an empty secret reports `503 {"status": "unavailable", "reason": ...}`. The
reason is a fixed operator phrase and never contains a secret, its length, or any
hash-derived material. Startup also logs a sanitized warning without aborting, so
read-only market data stays available while credential issuance is denied.

---

## 4. Startup fail-closed behavior

`app/main.py`'s lifespan runs the validators in this order, before any traffic is
served: `configure_logging` -> `validate_metrics_config` ->
`validate_database_config` -> `assert_single_process` -> runtime rate limiter
startup -> `init_db`.

The following abort startup (the container never begins serving):

1. **Invalid `PURP_ENVIRONMENT`** -- any value other than
   `development`/`staging`/`production` raises during `Settings()` construction
   (`_validate_environment`, `ValueError`). This happens at import time, before
   the lifespan even runs.
2. **Blank metrics token in staging/production** -- `validate_metrics_config`
   raises `ValueError` when `environment in {staging, production}` and
   `metrics_token` is empty. Rationale: an empty token is almost always a
   forgotten config, and silently serving `/metrics` unauthenticated leaks
   internal operational detail.
3. **SQLite or loopback DB in staging/production** -- `validate_database_config`
   raises `RuntimeError` when `environment in {staging, production}` and the
   resolved `database_url` either uses the `sqlite` scheme or points at
   `localhost`/`127.0.0.1`/`::1`. `development` is unaffected (local SQLite is
   the intended default).

**Prod-var-absent => boot fails.** If the production database env var is absent
or an unresolved `${...}` reference, `_resolve_database_url` deliberately falls
back to ephemeral SQLite (so dev/CI never crash-loop). In staging/production that
fallback is caught by `validate_database_config` and the boot fails closed -- the
service will not come up on an ephemeral database rather than silently losing
accounting state on the next deploy. The same "absent => fail" applies to the
metrics token.

Note: `validate_database_config` lives at startup (not inside the
`_resolve_database_url` model-validator) on purpose, so `Settings()` construction
stays lenient for tests that legitimately build a staging/production `Settings`
with the default SQLite URL. This mirrors the existing `validate_metrics_config`
pattern.

---

## 5. Release-control flags (cross-reference)

These are documented authoritatively in `docs/v1/feature-flags.md`; the binding
assertion that they stay off is a **WS7** concern. For operators standing up
staging/production, keep the two live-trading gates off:

- `PURP_RESTRICTED_LIVE_ENABLED` (`restricted_live_enabled`) -- must stay
  `false`.
- `PURP_PUBLIC_LIVE_ENABLED` (`public_live_enabled`) -- must stay `false`.

`PURP_AGENT_NETWORK_ENABLED` (`agent_network_enabled`) currently defaults to
`true` in `config.py`; whether that default should change is **revisited in
WS7** and is not asserted here.

---

## 6. Evidence & boundary

- **Scope:** LOCAL BUILD + VERIFY, NO DEPLOY.
- **Implemented and locally executed:** `validate_metrics_config`,
  `validate_database_config`, the `PURP_ENVIRONMENT` validation, and the matrix
  above -- exercised by unit tests in `apps/api/app/tests/`.
- **Unverified:** actual Railway API/worker deployment, the Render secondary
  target, Cloudflare Pages frontend deployment, DNS/TLS setup, and real secret
  provisioning. No production credentials or secret values appear in this
  document.
