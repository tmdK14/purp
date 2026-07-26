# Phase 6 · WS5 — Deploy Config & CI (Design Specification)

- **Status:** DRAFT, self-approved under delegated autonomy (2026-07-26).
- **Base heads:** backend code `29ed5d2` (docs `cb844bb`), frontend `5eb7925`, agent-kit `64e1703`.
- **Scope stance:** LOCAL BUILD + VERIFY, NO DEPLOY. No push / merge / tag / npm publish / real deploy / DNS / Cloudflare action. Deploy & publish CI stages are **authored but never executed**. Evidence discipline binding: config guard + env-matrix are IMPLEMENTED/LOCALLY EXECUTED; CI YAML is **SYNTAX-VALIDATED** (parsed locally, GitHub Actions never run) — a parsed workflow does not mean CI/CD ran.

## 0. Scope (from the Phase 6 master design, §3 WS5 + acceptance-map #7/#8)
Three deliverables, each mapped to an existing artifact:
1. **Production fail-closed DB config** — a real staging/production deployment must not silently run on ephemeral SQLite or a localhost DB. Demonstrated locally by a test proving the prod-var-absent failure.
2. **Env-separation / staging-production parity matrix** — a documented `PURP_*` required-vs-optional-per-environment table; staging cannot reach production credentials; which target is production (Railway).
3. **CI pipeline definitions** — extend the three repos' `contracts.yml` with deploy/publish stages that are authored-not-executed, verified only by local YAML parse/lint.

Out of scope: dependency-pinning refactors, new lint tooling, changing migrate-on-boot, touching the committed `out/_headers` (WS1), any real infra action.

## 1. Deliverable 1 — Production fail-closed database config

**Design decision (BINDING):** the strict guard lives in a NEW startup function
`validate_database_config(settings)` in `apps/api/app/config.py`, called from
`app/main.py` immediately after `validate_metrics_config(settings)`. It is NOT
placed in the `_resolve_database_url` model-validator, because several tests
legitimately construct staging/production `Settings` (e.g.
`test_observability_config.py`, `test_process_guard.py`) with the default SQLite
URL; raising during `Settings()` construction would break test collection. This
exactly mirrors the existing `validate_metrics_config` pattern (lenient
construction, fail-closed at startup).

`validate_database_config(settings)` raises `RuntimeError` (fail the boot) when
`settings.environment in {"staging","production"}` AND the resolved
`database_url` is not a real remote database — specifically if it:
- uses the `sqlite` scheme (covers the ephemeral fallback that
  `_resolve_database_url` installs when the URL was empty/unresolved `${...}`), or
- resolves to a loopback host (`localhost`/`127.0.0.1`/`::1`) — a staging/prod DB
  pointing at localhost is a misconfiguration.
`development` is unaffected (SQLite is the intended local default).

`_resolve_database_url` keeps its lenient empty/unresolved→SQLite fallback (so
dev/CI/test never crash), with a one-line comment pointing at
`validate_database_config` as the production enforcement. No behavior change for
development.

**Acceptance / tests** (`apps/api/app/tests/test_deploy_config.py`,
LOCALLY EXECUTED):
- production + unset/blank DB URL (falls back to sqlite) → `validate_database_config` raises.
- production + `postgresql://…@localhost/…` → raises.
- staging + sqlite → raises.
- production + a real remote `postgresql://…@db.internal:5432/purp` → passes.
- development + sqlite default → passes (no raise).
- `postgres://`→`postgresql://` normalization still holds.

## 2. Deliverable 2 — Env-separation / parity matrix doc

New `docs/v1/deploy-config.md` (IMPLEMENTED/DOCUMENTED):
- The production target is **Railway** (Docker: `apps/api/Dockerfile` API +
  `Dockerfile.worker`; `railway.toml`/`railway.worker.toml`; migrate-on-boot via
  `app.main:init_db`→`database.migrate`, API only — the worker waits on the DB
  and never migrates). `render.yaml` is a secondary/experimental target (SQLite
  ephemeral free tier) and is documented as NOT the accounting-authoritative
  production.
- A `PURP_*` matrix: for each of development / staging / production, mark each
  var Required / Optional / Must-be-unset, sourced from `config.py`. Required in
  staging+production at minimum: `PURP_ENVIRONMENT`, `PURP_DATABASE_URL`
  (real remote Postgres — enforced by Deliverable 1), `PURP_METRICS_TOKEN`,
  `PURP_AGENT_KEY_PEPPER`, `PURP_ADMIN_SESSION_PEPPER`; plus `PURP_CORS_ORIGINS`,
  `PURP_RUNTIME_REDIS_URL`/`PURP_RUNTIME_REQUIRE_REDIS`, `PURP_AGENT_WORKER_ENABLED`
  (`false` on API service, `true` on worker).
- **Isolation:** staging and production use separate databases, Redis, key
  peppers, admin allowlists and tokens; staging must never hold production
  credentials. Document the two startup fail-closed guards
  (`validate_metrics_config`, new `validate_database_config`) and the
  `agent_network_enabled` note deferred to WS7.
- **Release-control flags** cross-referenced (authoritative assertion is WS7):
  `restricted_live_enabled=false`, `public_live_enabled=false` (must stay off).

## 3. Deliverable 3 — CI pipeline definitions (authored-not-executed)

**Design decision:** the existing `contracts.yml` in each repo is the working
verify pipeline and must keep running unchanged on PR/push. Deploy/publish
stages are added as a **guarded job that can never run in normal CI**:
`if: ${{ github.ref == 'refs/heads/main' && vars.PURP_ENABLE_DEPLOY == 'true' }}`
— the `PURP_ENABLE_DEPLOY` repo variable does not exist, so the job is always
skipped; enabling deploy is an explicit, currently-absent opt-in. Real secrets
are referenced only as `${{ secrets.* }}` placeholders (none are stored). Every
such job/step carries an `# AUTHORED, NOT EXECUTED (Phase 6: local build+verify)`
comment.

- **Backend `.github/workflows/contracts.yml`:** add a `deploy` job
  `needs: verify`, guarded as above, documenting the Railway deploy of the API +
  worker services (e.g. Railway CLI/action with `${{ secrets.RAILWAY_TOKEN }}`),
  after a re-assertion that migrations are applied on boot.
- **Frontend `purp-app/.github/workflows/contracts.yml`:** add a `deploy` job
  `needs:` the existing build job, guarded, documenting `wrangler pages deploy out`
  with `${{ secrets.CLOUDFLARE_API_TOKEN }}` / `${{ secrets.CLOUDFLARE_ACCOUNT_ID }}`
  — building on the already-committed `out/_headers` (WS1), which is not modified.
- **Agent-kit `purp-agent-kit/.github/workflows/contracts.yml`:** add a `publish`
  job guarded, documenting `npm publish --provenance` with
  `${{ secrets.NPM_TOKEN }}` — authored, never executed (no publish in Phase 6).

**Verification (SYNTAX-VALIDATED, LOCALLY EXECUTED as a parse):** a local
check parses every workflow with `yaml.safe_load` and asserts (a) it parses,
(b) the deploy/publish job exists, (c) the deploy/publish job carries the
`vars.PURP_ENABLE_DEPLOY` guard (proving it cannot auto-run). GitHub Actions is
never invoked (no runners here) — **UNVERIFIED** that CI actually executes.

## 4. Cross-repo handling
Backend edits (config, main, tests, backend `contracts.yml`, `deploy-config.md`)
are in the `purp` repo. Frontend and agent-kit `contracts.yml` edits are in the
separate `purp-app` / `purp-agent-kit` repos — the orchestrator makes those
directly (worker worktree isolation only reaches the backend repo, as in WS3
Task 8). Each repo is committed locally on its own branch; nothing pushed.

## 5. Acceptance (workstream end)
```text
prod-var-absent boot failure demonstrated locally (test)
→ env matrix doc complete
→ all three workflows parse-valid + deploy/publish guarded (authored-not-executed)
→ one complete backend full suite (directly observed)
→ whole-workstream review
→ freeze (backend + frontend + agent-kit local commits)
```
Freeze requires: full backend suite directly observed (≥ 2271 baseline, 0
failed), clean trees in all touched repos, honest evidence categories.

## 6. Evidence categories
- `validate_database_config` + tests + env-matrix doc: **IMPLEMENTED / LOCALLY EXECUTED**.
- CI workflow deploy/publish stages: **SYNTAX-VALIDATED** (parsed locally; authored-not-executed) + **DOCUMENTED**; actual CI/CD execution, Railway deploy, Cloudflare apply, npm publish: **UNVERIFIED**.
