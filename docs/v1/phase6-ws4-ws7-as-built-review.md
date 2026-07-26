# Phase 6 · WS4–WS7 — As-Built Review (post-implementation)

> **THIS IS A POST-IMPLEMENTATION AS-BUILT REVIEW, NOT A PRE-IMPLEMENTATION
> PLAN.** It was written on 2026-07-26 *after* WS4–WS7 were already implemented
> and locally frozen, to support the owner's audit. It does **not** represent an
> approved plan that preceded implementation. **WS4–WS7 skipped the owner
> spec-review gate and no pre-implementation plan file was written** for them
> (committed plans exist under `docs/superpowers/plans/` for WS1–WS3 only). The
> specs were self-approved under a delegated-autonomy instruction. WS4–WS7 are
> **release candidates pending owner approval**, not owner-approved workstreams.

- **Candidate heads:** backend code `7710ac8` / evidence `fec27a5`; frontend `7def01d` (+ audit type-fix `2945a1a`); agent-kit `4d937a0`.
- **Full backend suite at candidate head:** 2328 passed, 2 skipped, 0 failed (directly observed); `export_openapi.py --check` current; single Alembic head `ws2admin0001`.
- **Evidence discipline:** IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED — local execution never presented as production proof.

---

## WS4 — Reconciliation & Recovery

- **Spec:** `docs/superpowers/specs/2026-07-26-phase6-ws4-reconciliation-recovery-design.md` (self-approved; no owner review; no plan file).
- **Commits:** `29ed5d2` (code) → `cb844bb` (evidence), on `codex/v2-runtime-sdk-impl`, descending from WS3 baseline `e09dba7`.
- **Delivered behavior:** read-only recovery integrity suite (`app/v1/recovery/integrity.py::run_integrity`, `report.py`) reusing WS2 diagnostics + 6 new read-only checks (LEDGER_UNBALANCED, NAV_RECOMPUTE_DIVERGES, IDEMPOTENCY_PARTIAL, AUDIT_MISSING_FOR_MUTATION, LIVE_EXECUTION_ENABLED, HWM_INCONSISTENT); local direct-execution CLI (`tools/purp_admin` backup/restore/recovery — never HTTP/SDK/UI) with password-stripped `pg_dump`/`pg_restore` argv, sha256+metadata sidecars, and a guarded restore-verify orchestration; `PURP_BACKUP_DIR` config + `.gitignore` backup guards; backward-compatible `diagnose_migration_state(target_engine=…)`.
- **Tests:** `test_recovery_integrity.py`, `test_recovery_report_redaction.py`, `test_ws4_backup_tools.py`, `test_ws4_restore_verify.py`, `test_ws4_restore_guard.py`, `test_ws4_cli.py` (all green in the full suite; no-write spy proves read-only).
- **Evidence:** integrity suite + checksum/metadata/redaction + restore-verify orchestration = **LOCALLY EXECUTED (SQLite)** (drill: restore-verify ok, 6 stages, Alembic head, integrity ok, ~357 ms); `pg_dump`/`pg_restore` argv = **SYNTAX-VALIDATED**; real PostgreSQL backup/restore round-trip = **UNVERIFIED** (no PG/pg_dump/Docker in this env). A SQLite drill is never presented as PG verification.
- **Deviations:** diagnostic-first — **no financial-remediation writers shipped** (compensating-operation contract documented only). No PG available locally.
- **Review findings (all fixed + re-verified before freeze):** `IDEMPOTENCY_PARTIAL` was vacuous (resource_type is set only at completion) → gate removed + regression test; restore live-DB guard was exact-string/whole-URL-scan fragile → URL normalization + dbname-only isolation + guard tests; env cross-check; narrowed `.gitignore`.
- **Deferred / out of scope:** automatic financial repair; real PG round-trip.
- **Recommendation:** **ACCEPT as release candidate.** Code is read-only, honest, and thoroughly tested; the only material limitation (PG round-trip UNVERIFIED) is environmental and explicitly disclosed.

## WS5 — Deploy Config & CI

- **Spec:** `…-ws5-deploy-ci-design.md` (self-approved; no owner review; no plan file).
- **Commits:** backend `bef947c` (code) → `b4e2c6e` (evidence); frontend `87feee1`; agent-kit `4d937a0` (CI stage only).
- **Delivered behavior:** `validate_database_config(settings)` fails startup in staging/production when the resolved `database_url` is SQLite (ephemeral fallback) or a loopback/unspecified host; called from `app.main` after `validate_metrics_config` (kept OUT of the model-validator so `Settings()` construction stays lenient for tests). Env-separation/parity matrix `docs/v1/deploy-config.md`. All three repos' `contracts.yml` gained a deploy/publish job `needs:` verify/packages, guarded `if: github.ref=='refs/heads/main' && vars.PURP_ENABLE_DEPLOY=='true'` (the repo var does not exist → cannot auto-run; secrets are placeholders).
- **Tests:** `test_deploy_config.py` (13), `test_ci_workflows.py` (3). Verified in audit: workflows parse; deploy/publish jobs guarded; no literal secrets.
- **Evidence:** config guard + matrix = **IMPLEMENTED / LOCALLY EXECUTED**; CI deploy stages = **SYNTAX-VALIDATED / DOCUMENTED**; actual GitHub Actions run, Railway/Render deploy, Cloudflare apply, npm publish = **UNVERIFIED**.
- **Deviations (owner-relevant DECISION):** the master design's flag *target* lists `paper_deposits_enabled`/`paper_withdrawals_enabled`/`developer_fees_enabled` = true, but these were **kept at their committed `False` default** (not flipped) — enabling deposits/withdrawals/fees by default is a financial-behavior change not explicitly owner-approved and contradicts WS2's safe-default posture; production enables them via env override (documented). **Audit confirms these three defaults were NOT changed.**
- **Review findings (fixed):** loopback detection broadened from 3 literals to `ipaddress.is_loopback`/`is_unspecified`.
- **Deferred:** enforced numeric gzip CI budget (needs a captured baseline); real CI/deploy.
- **Recommendation:** **ACCEPT as release candidate**, contingent on the owner ratifying the financial-flag safe-default decision above.

## WS6 — Smoke, Docs & Staging Seed

- **Spec:** `…-ws6-smoke-docs-seed-design.md` (self-approved; no owner review; no plan file).
- **Commits:** `edab16b` (code) → `6e8639c` (evidence).
- **Delivered behavior:** 19-check launch smoke `scripts/smoke_launch.py` (in-process ASGI, no socket) — health/OpenAPI-match/lifecycle/runtime/paper-intent(`execution_enabled=false`, no fill)/idempotency-replay/marketplace/metrics-auth/admin-denial/forbidden-capability/live-flags-off/credential-redaction → 19/19; gated by `test_smoke_launch_gate.py` running the script as an **isolated subprocess**; idempotent 10-agent `scripts/seed_demo.py` (`demo-`-labeled, all required variety, env-guarded to non-dev/staging without `--confirm`); 18-document set + `docs/v1/README.md` index + `mkdocs.yml` scaffold.
- **Tests:** `test_smoke_launch_gate.py` (3). Audit re-ran smoke (19/19) and seeder (idempotent 10 created→10 updated).
- **Evidence:** smoke + seeder + quickstart reproduction = **LOCALLY EXECUTED** (loopback + SQLite only); docs = **DOCUMENTED**; `docs.purp.win` site build/serve/deploy = **UNVERIFIED**.
- **Deviations:** owner-side create/version/deploy/key are **seeded directly** (wallet-signature auth is out of scope for an unattended smoke) and verified via real read endpoints + authenticated runtime calls — the quickstart states this plainly. Paper intent uses the Phase-2 runtime path (`execution_enabled=false`, no fill); the SDK surfaces this as `EXECUTION_DISABLED`.
- **Review findings (fixed):** the smoke gate originally ran in-process and **contaminated the suite** → converted to a subprocess gate; quickstart overstated that the smoke drives the 4 owner-side HTTP endpoints → reworded; a wrong `smoke_launch.py` comment about `EXECUTION_DISABLED` → corrected; seeder env guard added.
- **Deferred:** live deployed-UI investor/developer walkthroughs; docs site deploy.
- **Recommendation:** **ACCEPT as release candidate.**

## WS7 — Release Readiness

- **Spec:** `…-ws7-release-readiness-design.md` (self-approved; no owner review; no plan file).
- **Commits:** backend `7710ac8` (code) → `fec27a5` (evidence); frontend `7def01d`.
- **Delivered behavior:** release-controls flag audit `test_v1_release_controls.py` (security-critical flags OFF, product flags ON, financial-enable flags OFF-by-default) + **`agent_network_enabled` default `True→False`** (all four `services/agent_network.py` read sites fail closed; network tests given an explicit enable fixture); runtime-credential denial for **both** live flags; E2E carry `test_release_e2e_carry.py` (pause → **409 DEPLOYMENT_UNAVAILABLE** → resume → risk-rejected **422 RISK_REJECTED/MAX_ORDER_EXCEEDED**, durable state); machine-checkable `test_release_checklist.py`; 5 rollback runbooks; closed-alpha checklist; GitHub issue/feedback templates; frontend bundle-boundary CI gate; the 12-section completion report.
- **Tests:** `test_v1_release_controls.py` (14), `test_release_e2e_carry.py` (1), `test_release_checklist.py` (22), parametrized `test_runtime_credential_cannot_enable_live_mode` (both live flags). Audit re-verified all flag invariants (env-cleared `Settings`) = all False; financial defaults unchanged.
- **Evidence:** flag audit / E2E carry / release checklist = **LOCALLY EXECUTED**; runbooks/checklist/templates/report = **DOCUMENTED**; CI bundle-budget wiring = **SYNTAX-VALIDATED**; production Lighthouse / p50-p95 / concurrent load / real deploy = **UNVERIFIED**.
- **Deviations (owner-relevant):** the 12 completion-report sections were **orchestrator-defined** (the design mandated "12 sections" but did not enumerate them); financial-enable flags kept OFF (see WS5); the E2E carry pins the **real** 409 (the design anticipated 423, which does not exist in the code).
- **Review findings (fixed):** completion-report/verification full-suite + head placeholders filled with the directly-observed result; flag-audit "env-independent" claim hardened (fixture clears ambient `PURP_*`).
- **Deferred:** real Lighthouse/load; live E2E against a deployed site; SDK protocol-pin refresh (see cross-repo note).
- **Recommendation:** **ACCEPT as release candidate, pending owner review** (this workstream also asserts the release-controls; the owner should ratify the flag posture and the orchestrator-defined report structure).

---

## Cross-repo audit notes

- **Frontend `tsc --noEmit`:** the strict type-check gate had **6 pre-existing errors inherited from the approved WS3 baseline `5eb7925`** (frontend source unchanged through WS4–WS7; only `contracts.yml` differed). These were fixed in audit remediation commit **`2945a1a`** (test-fixture `under_review`, `analyticsEndpoint` args, and a types-only JSDoc — no production behavior change, no type weakening). `npx tsc --noEmit` now exits 0; `npm test` 601 passed; `api:check` synchronized (no generated-client drift); `build` + `out/_headers` (a gitignored build-generated artifact) + bundle-boundary gate all pass.
- **Agent-kit protocol pin:** `npm test` shows 1 local failure — the `generate-protocol-hash` test reads the sibling backend at `../purp` (my worktree = `fec27a5`, newer) instead of the pinned commit. Verified in an **isolated checkout with the backend at the exact pinned ref `6f7ee468`**: the pinned OpenAPI hashes to `d85fbfe9…` (identical to the agent-kit's `PINNED_OPENAPI_SHA256`), `generate-protocol.mjs --check` reports "no drift", and the `generate-protocol-hash` test **passes (2/2)**. The pin is valid; **it must not be moved.** (It does indicate the SDK's backend-contract pin is stale relative to the Phase-6 backend — relevant only at a future SDK release.)

## Overall recommendation

WS4–WS7 are, on the merits of the code, **fit to ACCEPT as release candidates**:
backend suite 2328/2/0, OpenAPI current, single Alembic head, all release-control
flags off and un-toggleable by runtime credentials, financial defaults unchanged,
recovery diagnostic-first, evidence honestly classified. **However, owner
approval is still required** — the owner spec-review and pre-implementation-plan
gates were not performed for WS4–WS7, and the externally-UNVERIFIED items
(real PostgreSQL restore, GitHub Actions execution, Cloudflare/Railway deploy,
live login, keychain, deployed smoke, Lighthouse/production load) require real
infrastructure outside this local scope.
