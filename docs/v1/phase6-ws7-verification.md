# Phase 6 WS7 — Release Readiness: Verification Evidence

- **Date:** 2026-07-26
- **Scope:** LOCAL BUILD + VERIFY, NO DEPLOY. Evidence categories: IMPLEMENTED / LOCALLY EXECUTED / SYNTAX-VALIDATED / DOCUMENTED / UNVERIFIED. No push/merge/tag/publish. This is the final workstream; it also assembles the whole-phase completion report.
- **Base heads:** backend `edab16b` (WS6). Frontend `87feee1`.
- **Spec:** `docs/superpowers/specs/2026-07-26-phase6-ws7-release-readiness-design.md`.

## Required honest evidence sentence
**"The release-controls flag audit, the pause/resume/rejected E2E carry, and the machine-checkable release checklist run green locally; the completion report, rollback runbooks, alpha checklist, and issue templates are authored. Performance is bounded by an enforced frontend bundle-boundary CI gate; real Lighthouse, production p50/p95, GitHub Actions execution, and any deploy remain UNVERIFIED."**

## Deliverables & evidence

| # | Deliverable | Category |
|---|---|---|
| 1 | **Flag audit** `apps/api/app/tests/test_v1_release_controls.py` — asserts security-critical flags OFF (`restricted_live`, `public_live`, `agent_live_trading`, `agent_network`, `execution`), product flags ON, financial-enable flags OFF-by-default (operator-enabled via env). **+ `agent_network_enabled` default flipped True→False** in `config.py` (four read sites in `services/agent_network.py` already fail closed; `test_agent_network.py` given an explicit enable fixture). | LOCALLY EXECUTED |
| 1 | Runtime-credential denial extended to **both** live flags (`test_v1_forbidden_capabilities.py` parametrized `restricted_live` + `public_live`). | LOCALLY EXECUTED |
| 2 | **E2E carry** `apps/api/app/tests/test_release_e2e_carry.py` — real HTTP: active runtime call 200 → owner pause 200 → same call **409 `DEPLOYMENT_UNAVAILABLE` ("paused")** → owner resume 200 → call 200 → risk-violating intent **422 `RISK_REJECTED`/`MAX_ORDER_EXCEEDED`** (durable `TradeIntent.rejected` + `RiskDecision.rejected`, no order). **1 passed.** | LOCALLY EXECUTED |
| 3 | **5 rollback runbooks** `docs/v1/runbooks/{frontend-rollback,backend-rollback,accounting-incident,market-data-outage,runtime-outage}.md`. | DOCUMENTED |
| 4 | **Closed-alpha checklist** `docs/v1/closed-alpha-checklist.md` + GitHub **issue/feedback templates** `.github/ISSUE_TEMPLATE/{bug_report.md,feedback.md,config.yml}` (YAML parses). | DOCUMENTED |
| 5 | **Machine-checkable release checklist** `apps/api/app/tests/test_release_checklist.py` — mechanically asserts flags-off, the presence of every required test/doc/runbook, OpenAPI structural validity + strict drift, and the guarded CI deploy job. All checks green after integration. | LOCALLY EXECUTED |
| 6 | **Performance / CI bundle budget** — `purp-app/.github/workflows/contracts.yml` verify job now runs the bundle-**boundary gate** (`check-bundle-boundaries.mjs`, fails on recharts/workspace in a public initial bundle) + an informational size report. Workflow parses. | SYNTAX-VALIDATED / LOCALLY-RUNNABLE (boundary) |
| 7 | **Final completion report** `docs/v1/phase6-completion-report.md` — 12 sections; the 15 acceptance criteria mapped to evidence + category; full UNVERIFIED ledger; prohibitions & sign-off. | IMPLEMENTED / DOCUMENTED |

## Decisions (autonomy)
- **Financial-enable flags kept OFF by default.** The master design's target table lists `paper_deposits/withdrawals/developer_fees = true`, but flipping them on by default is a financial-behavior change the owner did not explicitly approve and contradicts WS2's safe-by-default posture. They remain operator-enabled via env override in production; the audit asserts the safe default and documents the override (cross-ref `deploy-config.md`).
- **`agent_network_enabled` flipped True→False** (the one flag the design mandates changing; "false or allowlisted"). Low blast radius — all four read sites already fail closed; the network tests were given an explicit enable fixture so their intent is affirmative.
- **12 completion-report sections** were not enumerated in the design; defined here (see the report).
- **E2E carry pins real behavior:** the pause gate returns **409 `DEPLOYMENT_UNAVAILABLE`**, not the aspirational 423; the test asserts the actual contract and flags it.

## Launch-blocker triage
Across WS1–WS7, every independent-review finding (incl. the WS2 close-only false-release bug, the WS3 request-id correlation High, the WS4 vacuous `IDEMPOTENCY_PARTIAL` + fragile restore guard, the WS6 quickstart overstatement, and the WS7 flag flip) was fixed and re-verified before its workstream freeze. **0 unresolved Critical, 0 unresolved High.** The only open items are the externally-UNVERIFIED infrastructure exercises (real PG, GitHub Actions, Cloudflare/Railway, Lighthouse/load) that require infrastructure outside this local scope.

## Workstream verification
- **Backend full suite** (`python -m pytest -q` from `apps/api`, WS7 head): **2328 passed, 2 skipped, 0 failed** in 1013.19s (≈16m53s) — directly observed in one complete run. +38 vs the WS6 baseline 2290 (release-controls 14 + release-checklist 22 + E2E carry 1 + the parametrized public_live denial +1). Same 2 carried skips; WS7 added none. LOCALLY EXECUTED.
- **Whole-workstream review (reviewer, independent, both repos):** verdict **Ready to freeze with fixes.** Confirmed all seven must-verify checks (flag flip safe + fails closed; audit values match `config.py`; E2E carry pins real 409/422 behavior; release checklist real; both live flags un-toggleable by a runtime credential; docs honest; frontend CI wiring intact). 105 targeted tests passed under review. Fixes **applied**: (Important) the completion report + this doc's full-suite/head placeholders are filled with the directly-observed result; (Minor) the flag-audit "env-independent" claim hardened — the fixture now clears ambient `PURP_*` from `os.environ` (verified: the audit passes even with `PURP_AGENT_NETWORK_ENABLED=true` set). Informational items (E2E DB shortcut, pre-existing untracked `CLAUDE_HANDOFF.md`) accepted; `CLAUDE_HANDOFF.md` is excluded from the freeze.

## UNVERIFIED
- Real Lighthouse against a deployed site, API p50/p95 under production/concurrent load, real error rate.
- GitHub Actions execution of any workflow (parse-valid + guarded only).
- Any real Railway/Cloudflare/npm deploy or DNS; real secret provisioning.
