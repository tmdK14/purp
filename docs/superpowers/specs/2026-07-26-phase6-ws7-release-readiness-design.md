# Phase 6 · WS7 — Release Readiness (Design Specification)

- **Status:** DRAFT, self-approved under delegated autonomy (2026-07-26).
- **Base heads:** backend code `edab16b`→(WS7), frontend `87feee1`, agent-kit `4d937a0`.
- **Scope stance:** LOCAL BUILD + VERIFY, NO DEPLOY. No push/merge/tag/publish; no live/real-money. `restricted_live`/`public_live` stay off and impossible. Evidence discipline binding. This is the FINAL workstream: it also assembles the whole-phase completion report.

## 0. Scope (master design §3 WS7, steps 13–18; acceptance criteria 1–15)
1. Release-controls **flag audit** (test) + the `agent_network_enabled` default change.
2. **E2E carry** — extend the developer E2E to pause → blocked-while-paused → resume → rejected-action feedback.
3. **5 rollback runbooks**: `frontend-rollback.md`, `backend-rollback.md`, `accounting-incident.md`, `market-data-outage.md`, `runtime-outage.md`.
4. **Closed-alpha checklist** + **feedback/issue templates**.
5. **Machine-checkable release checklist** (a test asserting readiness signals).
6. **Final performance verification** — CI bundle-budget wiring + local evidence; production Lighthouse/p95 honestly UNVERIFIED.
7. **Final completion report** (12 sections) assembling the 15 acceptance criteria.
8. **Launch-blocker triage** — record Critical/High and their resolution; confirm none unresolved.

## 1. Decision — release-controls flag audit (BINDING)

The master design's target table lists `paper_deposits_enabled=true`,
`paper_withdrawals_enabled=true`, `developer_fees_enabled=true`, but the
committed code defaults are **False** (WS2's safe-by-default posture). **Decision
(autonomy):** do NOT flip those financial-enable defaults on — enabling deposits/
withdrawals/fees by default is a financial-behavior change the owner did not
explicitly approve and contradicts the safe-default emergency-flag posture. They
remain operator-enabled via env in production. The flag-audit test therefore:

- **Asserts the security-critical FALSE invariants in code** (the release-blocking ones):
  `restricted_live_enabled`, `public_live_enabled`, `agent_live_trading_enabled`,
  and `agent_network_enabled` are all **False** by default.
- **Asserts the product-TRUE defaults:** `agent_creation_enabled`,
  `custom_agents_enabled`, `template_agents_enabled`, `paper_trading_enabled`,
  `shadow_mode_enabled` are **True**.
- **Asserts the financial-enable flags default False** (`paper_deposits_enabled`,
  `paper_withdrawals_enabled`, `developer_fees_enabled`) and documents that
  production enables them via env override (cross-ref `deploy-config.md`).
- **Asserts no runtime credential can toggle a live flag** (extends the WS1
  forbidden-capability coverage: both `restricted_live` AND `public_live`).

**Code change:** `agent_network_enabled` default `True → False` in `config.py`
(the one change the design mandates — "false or allowlisted"). Blast radius is
low: all four read sites in `app/services/agent_network.py` already fail
safe/closed when False (no-op, not crash). Before flipping, grep agent-network
tests; adjust only tests that assumed on-by-default (prefer explicit fixture
overrides so behavior is intentional).

Files: `apps/api/app/config.py` (1-line default), `apps/api/app/tests/test_v1_release_controls.py` (new).

## 2. E2E carry (pause / resume / rejected-action)
The Phase-5 `verify_live_sdk.py` covers create/key/connect/readiness/decision/
idempotency/version-rejection but NOT pause, resume, or risk-rejected feedback.
Add `apps/api/app/tests/test_release_e2e_carry.py` (TestClient, in-memory SQLite,
mirroring `test_v1_forbidden_capabilities.py` setup): create agent + version +
deployment + runtime credential → assert a runtime call works → owner
`POST /v1/agents/{id}/pause` → assert the same runtime call is now blocked (423
"paused" via `require_unpaused_deployment`) → owner `POST /v1/agents/{id}/resume`
→ assert the runtime call works again → drive a **risk-rejected** trade decision
and assert the structured rejection feedback (422 / RiskRejected) is returned.
LOCALLY EXECUTED. (This is a focused backend E2E, not a re-pack of the SDK
subprocess — it exercises the exact pause/resume/rejected surfaces the release
carry requires.)

## 3. Rollback runbooks (5)
New under `docs/v1/runbooks/`: `frontend-rollback.md` (revert the Cloudflare Pages
deployment / previous `out/` build), `backend-rollback.md` (revert the Railway
API+worker image; migration-forward-only caveat — never auto-downgrade a
migration; restore from a WS4 backup if needed), `accounting-incident.md`
(freeze via WS2 emergency flags → WS4 reconciliation diagnostics → recovery
report → compensating action), `market-data-outage.md` (stale-feed handling,
trust-guard, cross-ref `marketplace-data-stale.md`), `runtime-outage.md`
(heartbeat-stale, close-only, cross-ref `runtime-heartbeat-stale.md`). Match the
existing runbook format. DOCUMENTED.

## 4. Closed-alpha checklist + feedback/issue templates
- `docs/v1/closed-alpha-checklist.md` — operator-facing pre-alpha checklist
  (env vars set, flags audited, backups configured, smoke green, docs published).
- GitHub issue/feedback templates under `.github/ISSUE_TEMPLATE/`: `bug_report.md`,
  `feedback.md` (+ `config.yml`). DOCUMENTED.

## 5. Machine-checkable release checklist
`apps/api/app/tests/test_release_checklist.py` (new) — a test that mechanically
asserts the release-readiness signals that are checkable in this repo:
- the flag-audit invariants hold (import + assert);
- the 6 verification docs (`phase6-ws1..ws6-verification.md`) exist;
- the 5 WS7 rollback runbooks exist;
- the smoke gate + forbidden-capability tests exist;
- the two live flags cannot be enabled by a runtime credential (reuse the E2E helper);
- `openapi/openapi.json` is in sync (`export_openapi.py --check` — or assert the smoke's check 3 exists).
Each check maps to one of the 15 acceptance criteria where applicable. LOCALLY EXECUTED.

## 6. Performance verification
- **Frontend CI bundle budgets (authored):** wire `scripts/analyze-bundles.mjs`
  (with `--budget`) and `scripts/check-bundle-boundaries.mjs` into the frontend
  `contracts.yml` verify job (they exist but aren't CI-wired). LOCALLY EXECUTED
  as a YAML parse; the boundary gate is runnable locally.
- **Local bundle evidence:** reference the existing
  `purp-app/docs/v1/frontend-performance-baseline.md` + `docs/redesign-evidence/lh-*.json`.
- **Honest UNVERIFIED:** real Lighthouse against a deployed site, API p50/p95
  under production/concurrent load, real error rate — **UNVERIFIED** (no infra).
  Query-count assertions where already covered by existing tests are LOCALLY EXECUTED.

## 7. Final completion report (12 sections, orchestrator-defined)
The design mandates "12 sections" but does not enumerate them. Defined here:
`docs/v1/phase6-completion-report.md` with:
1. Executive summary & release recommendation.
2. Scope & boundaries (local build+verify, no deploy; prohibitions).
3. Workstream summaries WS1–WS7 (heads + suites).
4. The 15 acceptance criteria — evidence table (criterion → workstream → evidence → category).
5. Security posture (WS1 audit, forbidden-capability matrix).
6. Financial/accounting integrity (WS2 controls, WS4 reconciliation/recovery/backups).
7. Observability (WS3 logging/metrics/alerts).
8. Deploy & CI readiness (WS5 env matrix, fail-closed DB, authored deploy stages).
9. Release-controls flag audit (WS7 — exact asserted values).
10. Performance verification (WS7 — local budgets; UNVERIFIED ledger).
11. Known limitations & full UNVERIFIED ledger (PG, Redis, GH Actions, Cloudflare, DNS, prod load, Lighthouse, live delivery).
12. Prohibitions honored & sign-off (no push/publish/deploy/merge/tag; live impossible).

## 8. Ownership / cross-repo
Backend (config flag, flag-audit test, E2E carry, release-checklist test,
runbooks, alpha checklist, completion report) in `purp`. Issue templates in
`purp` `.github/`. Frontend bundle-budget CI wiring in `purp-app`. Orchestrator
keeps the flag change, the completion report, and the 15-criteria assembly;
delegates the runbooks/templates and the E2E carry test to workers.

## 9. Acceptance / freeze
```text
flag-audit test green (+ agent_network flip, no suite regressions)
→ E2E carry green (pause/blocked/resume/rejected)
→ release-checklist test green
→ 5 rollback runbooks + alpha checklist + issue templates authored
→ frontend bundle-budget CI wired (parse-valid) + local evidence referenced
→ completion report assembled (15 criteria, honest UNVERIFIED ledger)
→ one complete backend full suite (directly observed)
→ whole-workstream review
→ freeze (backend + frontend commits)
→ PHASE 6 COMPLETE
```

## 10. Evidence categories
Flag audit, E2E carry, release-checklist, local bundle boundary: **LOCALLY EXECUTED**.
Runbooks, alpha checklist, templates, completion report: **IMPLEMENTED/DOCUMENTED**.
CI bundle-budget wiring: **SYNTAX-VALIDATED**. Production Lighthouse/p95/load,
real deploy: **UNVERIFIED**.
