# Phase 6 WS5 — Deploy Config & CI: Verification Evidence

- **Date:** 2026-07-26
- **Scope:** LOCAL BUILD + VERIFY, NO DEPLOY. Evidence categories: IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED. No push / merge / tag / npm publish / real deploy / DNS / Cloudflare action.
- **Base heads:** backend code `29ed5d2` (docs `cb844bb`), frontend `5eb7925`, agent-kit `64e1703`.
- **Spec:** `docs/superpowers/specs/2026-07-26-phase6-ws5-deploy-ci-design.md`.

## Required honest evidence sentence
**"Production fail-closed database configuration and the environment-separation matrix are implemented and locally executed. The three repos' CI workflows now contain deploy/publish stages that are authored but never executed — parsed locally and guarded so they cannot auto-run. GitHub Actions was never invoked; actual Railway/Cloudflare/npm deployment is UNVERIFIED. Parsing a workflow does not mean CI/CD ran."**

## Deliverables & evidence

| # | Deliverable | Category |
|---|---|---|
| 1 | `apps/api/app/config.py::validate_database_config` — fails startup when `environment in {staging,production}` and the resolved `database_url` is SQLite (the ephemeral fallback) or a loopback host. Wired in `app/main.py` right after `validate_metrics_config`. `_resolve_database_url` keeps its lenient dev/CI/test fallback (comment points at the guard). | IMPLEMENTED / LOCALLY EXECUTED |
| 1 | `apps/api/app/tests/test_deploy_config.py` — **10 passed**: rejects sqlite in staging+production, rejects the empty/unresolved-`${...}`→sqlite fallback, rejects loopback (`localhost`/`127.0.0.1`/`[::1]`), accepts a real remote Postgres, accepts normalized `postgres://`, and leaves development-sqlite alone. | LOCALLY EXECUTED |
| 2 | `docs/v1/deploy-config.md` — deployment topology (Railway API + worker Docker services; migrate-on-API-boot only; Render as non-authoritative secondary; Cloudflare Pages frontend), the full `PURP_*` Required/Optional/Must-be-unset matrix across dev/staging/prod with real `config.py` defaults, isolation guarantees (separate DB/Redis/peppers/admin creds; staging never holds prod creds), and the startup fail-closed behaviors. | IMPLEMENTED / DOCUMENTED |
| 3 | Deploy/publish CI stages added to all three repos' `.github/workflows/contracts.yml`: backend `deploy` (Railway API + worker), frontend `deploy` (Cloudflare Pages `wrangler pages deploy out`), agent-kit `publish` (npm). Each `needs:` the verify/packages job and is guarded `if: ${{ github.ref == 'refs/heads/main' && vars.PURP_ENABLE_DEPLOY == 'true' }}` — the `PURP_ENABLE_DEPLOY` repo variable does not exist, so the job can never auto-run. All credentials are `${{ secrets.* }}` placeholders (none stored). | SYNTAX-VALIDATED / DOCUMENTED |
| 3 | Validation: all three workflows parse with `yaml.safe_load`; each deploy/publish job exists, carries the `PURP_ENABLE_DEPLOY` guard, and preserves the original verify/packages job. `apps/api/app/tests/test_ci_workflows.py` — **3 passed** (backend workflow parses; deploy guarded + `needs: verify`; no literal secrets). The frontend/agent-kit workflows (separate repos) were parse-validated out-of-band (all three: `jobs=[verify/packages, deploy/publish]`, guard present). | SYNTAX-VALIDATED |

## Design decisions
- The DB guard lives in a **startup function**, not the `_resolve_database_url` model-validator, because several tests legitimately construct staging/production `Settings` with the default SQLite URL; a raise during construction would break test collection. This mirrors `validate_metrics_config`. Verified: `test_observability_config.py` + `test_process_guard.py` (17 passed) unaffected.
- Deploy stages were added as **guarded jobs that can never run in normal CI** rather than embedded never-run steps, and no dependency-pinning / lint-tooling refactors were done (out of scope; avoids unrelated churn to a working pipeline).

## Workstream verification
- **Backend full suite** (`python -m pytest -q` from `apps/api`, final WS5 head): **2287 passed, 2 skipped, 0 failed** in 1000.01s (≈16m40s) — directly observed in one complete run at the freeze head (post loopback-hardening). +16 vs the WS4 baseline 2271 (13 deploy-config + 3 CI-workflow tests). Same 2 carried skips; 0 new skips. LOCALLY EXECUTED.
- **Whole-workstream review (reviewer, independent, all three repos):** verdict **Ready to freeze** — all seven must-verify checks PASS (fail-closed correctness incl. IPv6/normalization; no test-collection breakage; deploy/publish jobs double-gated by branch + nonexistent `PURP_ENABLE_DEPLOY` var and `needs:` verify, unbypassable on PR/push; no literal secrets; existing verify/packages jobs untouched pure-additions; env-matrix cells match `config.py`; evidence honest). 30 verification tests passed. One **Minor** accepted and **fixed**: loopback detection was exact-match on 3 literals — broadened to `ipaddress.is_loopback`/`is_unspecified` (now also rejects `127.0.0.0/8`, `0.0.0.0`, expanded IPv6) with 3 added test cases (13 passed). Informational (accepted): the no-literal-secrets test covers only the reachable backend workflow; the frontend/agent-kit workflows are parse-validated out-of-band.

## UNVERIFIED
- Actual GitHub Actions execution of any workflow (no runners here) — the deploy/publish stages are parse-valid and guarded, never run.
- Real Railway API/worker deploy, Render, Cloudflare Pages apply of `out/_headers`, DNS, and npm publish — **UNVERIFIED**.
- Real secret provisioning (`RAILWAY_TOKEN`, `CLOUDFLARE_*`, `NPM_TOKEN`) — placeholders only.
